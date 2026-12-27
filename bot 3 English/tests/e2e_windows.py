"""
The whole bot on Windows with real separate processes and a fake MetaTrader, in a temporary folder (about 6
minutes): signal -> order, crashed city -> restart, STOP file -> clean end.

    python tests/e2e_windows.py        (needs model.pkl from python train_model.py)

Nothing reaches the real MT5: the fake module is in the temporary folder itself, the "terminal" is an empty file,
and the MT5 autostart, the phone and the internet are off. If the fake module is not the one that loads, the test
stops at once.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time

SRC = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ROOT = os.path.realpath(tempfile.mkdtemp(prefix="forest_e2e_"))
sys.stdout.reconfigure(encoding="utf-8")
bot = os.path.join(ROOT, "bot")
shutil.copytree(SRC, bot, ignore=shutil.ignore_patterns("logs", "tests", ".git", "__pycache__", "backup_*", "*.zip",
                                                               ".env", "accounts.toml", ".phone_token", "STOP"))
shutil.copy(os.path.join(SRC, "tests", "fake", "MetaTrader5.py"), bot)
os.makedirs(os.path.join(bot, "logs"))
dummy = os.path.join(ROOT, "terminal64.exe")
open(dummy, "w").close()
with open(os.path.join(bot, "config.py"), "a", encoding="utf-8") as f:
    f.write('\n# --- only for this test ---\nBOT_STRATEGY = "ml"\nPROB_THRESHOLD = 0.0\nCHECK_INTERVAL_SECONDS = 2\nMT5_AUTO_ALGO = MT5_KEEP_ALGO_ON = False\n'
            'PHONE_APP = KEEP_PC_AWAKE = NEWS_FETCH = NEWS_GUARD = REPORTS_ENABLED = TELEGRAM_NOTIFY = False\nALPACA_KEYS_SEARCH = []\n'
            'ROLLOVER_GUARD = False\nCITY_MT5_WAIT_SECONDS = CITY_MT5_REATTACH_SECONDS = 0\nCITY_WORKERS = [w for w in CITY_WORKERS if w["broker"] == "mt5" and w["symbols"][0] == "XAUUSD"]\n')
with open(os.path.join(bot, "accounts.toml"), "w", encoding="utf-8") as f:
    f.write(f"[defaults]\nmode = \"live\"\n\n[[account]]\nname = \"main\"\nterminal = '{dummy}'\nsignal_source = true\n")
sc = os.path.join(ROOT, "scenario.json")  # Monday 30 Nov 2026, 09:50 by the broker; 1 s = 30 s at the broker
with open(sc, "w") as f:
    json.dump({"server_start": 1795996800 + 9 * 3600 + 50 * 60, "real_start": time.time(), "speed": 30.0, "spread": 0.30,
               "base": 3600.0}, f)
env = {k: v for k, v in os.environ.items() if k != "AI_FOREST_RUNTIME_DIR"}
env.update(FAKE_MT5_SCENARIO=sc, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
           PYTHONWARNINGS="ignore")
where = subprocess.run([sys.executable, "-c", "import MetaTrader5 as m, config; print(m.__file__); print(config.LOG_DIR)"],
                       cwd=bot, env=env, capture_output=True, text=True, encoding="utf-8").stdout.split("\n")
if os.path.dirname(where[0].strip()) != bot or not where[1].strip().startswith(bot):
    raise SystemExit(f"Stopping: the fake MetaTrader is not the one that loads ({where}).")
logf = os.path.join(bot, "logs", "sync_bot.log")
pidfile = os.path.join(bot, "logs", "city_bot.pid")


def read(path=logf):
    if not os.path.exists(path):
        return ""
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def wait_for(rx, seconds, what):
    t0 = time.time()
    while time.time() - t0 < seconds:
        m = re.search(rx, read())
        if m:
            print(f"  OK  {what} ({time.time() - t0:.0f} s): {m.group(0)[:150]}")
            return
        if p.poll() is not None:
            break
        time.sleep(0.5)
    print(f"  FAIL  {what}\n" + "\n".join(read().splitlines()[-25:]))
    raise SystemExit(1)


def city_pid(old=None, seconds=60):
    t0 = time.time()
    while time.time() - t0 < seconds:
        m = re.search(r"\d+", read(pidfile))
        if m and int(m.group(0)) != old:
            return int(m.group(0))
        time.sleep(0.5)
    raise SystemExit("the city process is missing")


def alive(pid):
    return str(pid) in subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout


out = open(os.path.join(ROOT, "stdout.txt"), "w", encoding="utf-8")
p = subprocess.Popen([sys.executable, "sync_bot.py", "--yes"], cwd=bot, env=env, stdout=out, stderr=subprocess.STDOUT)
try:
    wait_for(r"Active strategy: .*", 90, "the settings come from signal_engine")
    wait_for(r"The city is up.*", 90, "the city is started")
    first, t0 = city_pid(), time.time()
    while not os.path.exists(os.path.join(bot, "logs", "city.json")) and time.time() - t0 < 90:
        time.sleep(0.5)
    print("  OK  the city writes:", [(w["name"], w["mode"]) for w in json.loads(read(os.path.join(bot, "logs", "city.json")))["workers"]])
    subprocess.run(["taskkill", "/F", "/PID", str(first)], capture_output=True)  # a "crash" of only the test's city
    wait_for(r"The city stopped unexpectedly.*", 60, "the crash is noticed")
    wait_for(r"Starting the city again \(attempt 1/5\)", 60, "the city is started again")
    second = city_pid(first)
    wait_for(r"Bar .*bars from 'main'.*", 400, "a decision on a closed bar")
    wait_for(r"Result by accounts -> main: FILLED.*", 600, "the order is filled in the fake demo")
    open(os.path.join(bot, "STOP"), "w").close()
    code = p.wait(90)
    time.sleep(2)
    again = len(re.findall("Starting the city again", read())) - 1
    errors = [x[:200] for x in read().splitlines() + read(os.path.join(bot, "logs", "city_bot.log")).splitlines()
              if "Traceback" in x or ("[ERROR]" in x and "The city stopped unexpectedly" not in x)]
    clean = code == 0 and not alive(second) and again == 0 and not errors
    print(f"  {'OK' if clean else 'FAIL'}  STOP: code {code}, city still running: {alive(second)}, starts after STOP: {again}, "
          f"errors: {errors[:5]}")
    ok = clean
finally:
    if p.poll() is None:
        open(os.path.join(bot, "STOP"), "w").close()
        try:
            p.wait(60)
        except subprocess.TimeoutExpired:
            p.kill()
    out.close()
print("Everything passed." if ok else "There is a problem.", "Temporary folder:", ROOT)
sys.exit(0 if ok else 1)
