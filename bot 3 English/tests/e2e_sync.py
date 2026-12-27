"""
Full test: sync_bot.py with a separate process for the account, an artificial market (tests/fake) with a
clock that runs 60 times faster (one H1 bar = 1 minute), and the phone server, which must restart
by itself because its code is newer. Only for a Linux/macOS test environment:
    python tests/e2e_sync.py [seconds]
"""
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.dirname(HERE)
SECONDS = int(sys.argv[1]) if len(sys.argv) > 1 else 270


def main():
    tmp = tempfile.mkdtemp(prefix="forest_e2e_")
    bot = os.path.join(tmp, "bot")
    shutil.copytree(SRC, bot, ignore=shutil.ignore_patterns("logs", "tests", "__pycache__", "backup_*"))
    os.makedirs(os.path.join(bot, "logs"))
    cfg = os.path.join(bot, "config.py")
    text = open(cfg, encoding="utf-8").read()
    text = text.replace("PROB_THRESHOLD = 0.40", "PROB_THRESHOLD = 0.0").replace(
        "CHECK_INTERVAL_SECONDS = 30", "CHECK_INTERVAL_SECONDS = 2").replace(
        "COST_REPORT_REFRESH_MINUTES = 10", "COST_REPORT_REFRESH_MINUTES = 1")
    open(cfg, "w", encoding="utf-8").write(text)
    with open(os.path.join(bot, "accounts.toml"), "w", encoding="utf-8") as f:
        f.write(f"[defaults]\nmode = \"live\"\n\n[[account]]\nname = \"main\"\nterminal = '{sys.executable}'\n"
                "signal_source = true\n")
    scenario = os.path.join(tmp, "scenario.json")
    # Monday 30 Nov 2026, 09:58:30 by the broker; 1 s = 1 min at the broker
    json.dump({"server_start": 1795996800 + 9 * 3600 + 58 * 60 + 30, "real_start": time.time(), "speed": 60.0,
               "spread": 0.30, "base": 3600.0}, open(scenario, "w"))
    env = {**os.environ, "PYTHONPATH": os.path.join(HERE, "fake"), "FAKE_MT5_SCENARIO": scenario,
           "PYTHONUNBUFFERED": "1"}
    py = sys.executable
    print("folder:", bot)

    subprocess.Popen([py, "phone_app.py"], cwd=bot, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                             start_new_session=True)
    pid_file = os.path.join(bot, "logs", "phone_app.pid")
    for _ in range(100):
        if os.path.exists(pid_file):
            break
        time.sleep(0.1)
    old_pid = open(pid_file).read().strip()
    time.sleep(1.2)
    os.utime(os.path.join(bot, "phone_app.py"))  # the "updated" code is newer than the server's start
    print("phone server (old):", old_pid)

    log = open(os.path.join(tmp, "sync_stdout.txt"), "w", encoding="utf-8")
    proc = subprocess.Popen([py, "sync_bot.py", "--yes"], cwd=bot, env=env, stdout=log, stderr=subprocess.STDOUT)
    time.sleep(SECONDS)
    open(os.path.join(bot, "STOP"), "w").close()
    code = proc.wait(timeout=60)
    print("sync_bot exit code:", code)

    new_pid = open(pid_file).read().strip() if os.path.exists(pid_file) else None
    token = open(os.path.join(bot, ".phone_token")).read().strip()
    api = None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8765/{token}/api/status", timeout=5) as r:
            api = json.load(r)
    except Exception as e:
        print("the phone server does not answer:", e)
    open(os.path.join(bot, "logs", "phone_app.stop"), "w").close()
    time.sleep(2)
    for pid in {old_pid, new_pid} - {None}:
        try:
            os.kill(int(pid), signal.SIGTERM)
        except OSError:
            pass
    print(json.dumps({"tmp": tmp, "old_panel": old_pid, "new_panel": new_pid,
                      "api_state": api and api.get("state"),
                      "api_has_costs": bool(api and (api.get("bot") or {}).get("accounts")
                                            and api["bot"]["accounts"][0].get("snapshot", {}).get("costs"))},
                     ensure_ascii=False))


if __name__ == "__main__":
    main()
