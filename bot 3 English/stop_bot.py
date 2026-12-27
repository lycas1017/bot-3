"""
stop_bot.py
-----------
Stops the bot calmly: creates the STOP file and waits for the bot to finish (up to 90 seconds).
The open positions stay. You start it again from "AI Forest - start" on the desktop.
(stop_bot.cmd and "AI Forest - stop" on the desktop do the same.)
"""

import sys
import time

import config
from trading_core import bot_running, running_bot_pids

WAIT_SECONDS = 90


def anything_running() -> bool:
    return bot_running() or bool(running_bot_pids())


def main() -> int:
    if not anything_running():
        print("Ботът не работи в момента. Няма какво да спирам.")
        return 0
    open(config.STOP_FILE, "w").close()
    print("Помолих бота да спре (файл STOP). Чакам да приключи...")
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if not anything_running():
            print("Ботът спря. Отворените позиции остават.")
            return 0
        time.sleep(1)
    print(f'Ботът още не е спрял след {WAIT_SECONDS} секунди. Затвори прозореца му "AI Forest bot" ръчно.')
    return 1


if __name__ == "__main__":
    code = main()
    time.sleep(5)  # so that the message can be read before the window closes
    sys.exit(code)
