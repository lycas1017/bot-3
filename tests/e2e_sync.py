"""
Пълен тест: sync_bot.py с отделен процес за сметката, изкуствен пазар (tests/fake) с часовник,
който тече 60 пъти по-бързо (една свещ H1 = 1 минута), и сървърът за телефона, който трябва да
се рестартира сам, защото кодът му е по-нов. Само за Linux/macOS тест среда:
    python tests/e2e_sync.py [секунди]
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
    # понеделник 30.11.2026, 09:58:30 по брокера; 1 s = 1 мин на брокера
    json.dump({"server_start": 1795996800 + 9 * 3600 + 58 * 60 + 30, "real_start": time.time(), "speed": 60.0,
               "spread": 0.30, "base": 3600.0}, open(scenario, "w"))
    env = {**os.environ, "PYTHONPATH": os.path.join(HERE, "fake"), "FAKE_MT5_SCENARIO": scenario,
           "PYTHONUNBUFFERED": "1"}
    py = sys.executable
    print("папка:", bot)

    subprocess.Popen([py, "phone_app.py"], cwd=bot, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT,
                             start_new_session=True)
    pid_file = os.path.join(bot, "logs", "phone_app.pid")
    for _ in range(100):
        if os.path.exists(pid_file):
            break
        time.sleep(0.1)
    old_pid = open(pid_file).read().strip()
    time.sleep(1.2)
    os.utime(os.path.join(bot, "phone_app.py"))  # "обновеният" код е по-нов от пускането на сървъра
    print("сървър за телефона (стар):", old_pid)

    log = open(os.path.join(tmp, "sync_stdout.txt"), "w", encoding="utf-8")
    proc = subprocess.Popen([py, "sync_bot.py", "--yes"], cwd=bot, env=env, stdout=log, stderr=subprocess.STDOUT)
    time.sleep(SECONDS)
    open(os.path.join(bot, "STOP"), "w").close()
    code = proc.wait(timeout=60)
    print("sync_bot код:", code)

    new_pid = open(pid_file).read().strip() if os.path.exists(pid_file) else None
    token = open(os.path.join(bot, ".phone_token")).read().strip()
    api = None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:8765/{token}/api/status", timeout=5) as r:
            api = json.load(r)
    except Exception as e:
        print("телефонът не отговаря:", e)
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
