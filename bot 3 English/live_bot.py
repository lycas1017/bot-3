"""
live_bot.py
-----------
The main loop for automated trading in ONE account: waits for a bar to
close, calculates the indicators, takes the decision of the strategy from config.py
(signal_engine.py, BOT_STRATEGY), checks risk management and sends (or only
logs, with DRY_RUN=True) an order to MT5.

It follows which account is logged in to MT5. If you switch the account (File -> Login
to Trade Account), the bot goes on with the new one without a restart or changes: a new
daily limit, the exact symbol name at that broker, a check whether it is demo or
real. In a real account it trades only if that is explicitly allowed (see
REAL_ACCOUNTS_ALLOWED in config.py); otherwise it only watches there.
If .env has MT5_ACCOUNT, the bot trades ONLY in that account and pauses
while MT5 is on another one (it never switches the account by itself).

For several accounts at once see sync_bot.py.

Run (after train_model.py and a look at backtest.py):
    python live_bot.py
    python live_bot.py --yes     (no question about real accounts, e.g. with an automatic start)

Stop with Ctrl+C or by creating a file named STOP in the bot's folder (it stays until you
start a bot again). The bot closes the connection cleanly and does NOT close open positions.
"""

import argparse
import logging
import os
import time
from datetime import datetime, timezone

import MetaTrader5 as mt5
from dotenv import load_dotenv

import config
import execution_costs as ec
import signal_engine
from data_utils import connect, connect_from_env, current_bar_time, disconnect, get_rates
from features import add_features
from model_io import load_model_bundle
from trading_core import (TIMEFRAME_NAMES, AccountSession, acquire_instance_lock, bar_close_delay,
                          clear_stop_file, confirm_real_trading, is_stale, keep_awake, remove_pid,
                          stop_requested, timeframe_seconds, write_pid)

load_dotenv(config.ENV_FILE)
os.makedirs(config.LOG_DIR, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[logging.FileHandler(config.LOG_FILE, encoding="utf-8"), logging.StreamHandler()],
)
log = logging.getLogger("ai_bot")

# If there are more than this many bars between the last closed bar and the current one
# (weekend, holiday), the signal is old and we do not trade on it.
MAX_SIGNAL_AGE_BARS = 2


def pinned_login():
    value = (os.getenv("MT5_ACCOUNT") or "").strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        raise SystemExit(f"MT5_ACCOUNT in .env must be an account number, but it is {value!r}.")


def trading_cycle(settings, model, scaler, session, current_bar):
    # If the connection was lost, the new bar is seen late: then the signal is old.
    tick = mt5.symbol_info_tick(session.symbol)
    if tick is None:
        log.warning(f"There is no current price for {session.symbol} - skipping this bar.")
        return
    delay = bar_close_delay(tick.time, current_bar)
    if delay < 0:  # the price is from before the new bar: MT5 is still synchronising after a lost connection
        log.warning("The last price is older than the new bar (did the connection just come back?) - "
                    "it is not known how late the bar is, skipping it.")
        return
    if delay > config.MAX_SIGNAL_DELAY_SECONDS:
        log.warning(f"The bar closed {delay / 60:.0f} min ago (was the connection lost?) - "
                    "the signal is late, waiting for the next bar.")
        return

    # Only CLOSED bars: the model was trained and backtested on exactly such bars.
    df = add_features(get_rates(session.symbol, config.TIMEFRAME, n_bars=300))
    last_closed = df.index[-1]

    bar_seconds = df.index.to_series().diff().median().total_seconds()
    if is_stale(last_closed, current_bar, bar_seconds, MAX_SIGNAL_AGE_BARS):
        log.info(f"The market has just opened after a break (last bar {last_closed}) - "
                 f"the signal is old, waiting for the next bar.")
        return

    d = signal_engine.decide(df, settings, model, scaler)
    log.info(d.text)
    if d.side is None:
        return
    options = {"threshold": d.threshold, "sl_mult": config.SL_ATR_MULT, "tp_mult": config.TP_ATR_MULT, **d.options}
    session.execute(d.signal, deviation=config.DEVIATION_POINTS, magic=config.MAGIC_NUMBER,
                    bar_seconds=timeframe_seconds(config.TIMEFRAME), **options)


def reconnect():
    """Only attaches to the terminal again. Sends no password and does not switch the account:
    if you switched the account in MT5 by hand, the bot goes on with it."""
    log.warning("Several errors in a row - trying to connect to MT5 again...")
    try:
        disconnect()
        info = connect(path=os.getenv("MT5_PATH"))
        log.info(f"Connected again (account {info.login}).")
    except Exception as e:
        log.error(f"Connecting again did not succeed: {e} I will try again.")


def main():
    parser = argparse.ArgumentParser(description="AI bot for ONE account in MetaTrader 5")
    parser.add_argument("--yes", action="store_true",
                        help="do not ask for confirmation when real accounts are allowed (automatic start)")
    args = parser.parse_args()

    if not acquire_instance_lock():
        log.error("Another bot from this folder (sync_bot.py or live_bot.py) is already running - not starting a "
                  "second one. "
                  "To restart: stop it (stop_bot.cmd or a STOP file) and start it again.")
        raise SystemExit(3)
    clear_stop_file(log)  # an old STOP file from a previous stop
    connect_from_env()
    tf_name = TIMEFRAME_NAMES.get(config.TIMEFRAME, config.TIMEFRAME)
    log.info(f"Symbol={config.SYMBOL} | Timeframe={tf_name} | DRY_RUN={config.DRY_RUN}")
    log.info("Costs (execution_costs.py): " + ec.guards_text(ec.guard_settings(config), datetime.now(timezone.utc))
             + ". The spread and the orders are written to logs/spread_*.csv and logs/executions_*.csv.")
    real_confirmed = False
    if config.DRY_RUN:
        log.info("DRY_RUN=True -> the bot will NOT send real orders, it will only log what it would do.")
    else:
        log.warning("DRY_RUN=False -> the bot WILL send orders in demo accounts! In real ones only if they are in "
                    "REAL_ACCOUNTS_ALLOWED and you confirm. Make sure you have tested enough on a demo account.")
        # The Algo Trading button is checked by AccountSession at every account check.
        real_confirmed = confirm_real_trading(config.REAL_ACCOUNTS_ALLOWED, args.yes, log)

    settings = signal_engine.signal_settings(config)
    bundle = load_model_bundle() if signal_engine.needs_model(settings) else {"model": None, "scaler": None}
    model, scaler = bundle["model"], bundle["scaler"]
    log.info(f"Active strategy: {signal_engine.describe(settings)}.")
    session = AccountSession(log=log, pinned_login=pinned_login(), preferred_symbol=config.SYMBOL,
                             dry_run=config.DRY_RUN, real_logins_allowed=config.REAL_ACCOUNTS_ALLOWED,
                             real_confirmed=real_confirmed)

    last_bar_time = None
    errors = 0
    write_pid("live_bot")
    if keep_awake(True):
        log.info("The computer will not go to sleep while the bot is running (the screen can still turn off). "
                 "Turn this off with KEEP_PC_AWAKE = False in config.py.")
    try:
        while True:
            if stop_requested():
                log.info("Found a STOP file - stopping. (The file is deleted by itself at the next start.)")
                break
            try:
                if session.refresh():
                    session.sample_spread()   # the spread (logs/spread_*.csv) and the cost report
                    session.refresh_costs()
                    bar_time = current_bar_time(session.symbol, config.TIMEFRAME)
                    if session.consume_login_change() or last_bar_time is None:
                        # We do not trade right away: the signal from the last closed bar may be
                        # almost an hour old. We wait for the current bar to close (H1 -> up to 60 min).
                        last_bar_time = bar_time
                        log.info(f"The current bar ({bar_time}) is still forming - the first signal will be at "
                                 "its close.")
                    elif bar_time != last_bar_time:
                        last_bar_time = bar_time
                        trading_cycle(settings, model, scaler, session, bar_time)
                    errors = 0
                elif session.state == "offline" and mt5.terminal_info() is None:
                    raise RuntimeError(session.reason)  # the connection to the terminal is lost -> reconnect
            except Exception as e:
                # A temporary problem (connection, terminal, data) must not stop the bot.
                errors += 1
                log.exception(f"Error in the loop (number {errors} in a row): {e}")
                if errors >= 3:
                    reconnect()
                    errors = 0

            time.sleep(config.CHECK_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        log.info("Stopping on the user's request (Ctrl+C).")
    finally:
        keep_awake(False)
        disconnect()
        remove_pid("live_bot")
        log.info("The connection to MT5 is closed.")


if __name__ == "__main__":
    main()
