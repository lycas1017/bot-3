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
        print("The bot is not running at the moment. There is nothing to stop.")
        return 0
    open(config.STOP_FILE, "w").close()
    print("Asked the bot to stop (the STOP file). Waiting for it to finish...")
    deadline = time.monotonic() + WAIT_SECONDS
    while time.monotonic() < deadline:
        if not anything_running():
            print("The bot stopped. The open positions stay.")
            return 0
        time.sleep(1)
    print(f'The bot has not stopped after {WAIT_SECONDS} seconds. Close its window "AI Forest bot" by hand.')
    return 1


if __name__ == "__main__":
    code = main()
    time.sleep(5)  # so that the message can be read before the window closes
    sys.exit(code)
