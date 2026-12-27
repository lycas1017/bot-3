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
        raise SystemExit(f"MT5_ACCOUNT в .env трябва да е номер на сметка, а е {value!r}.")


def trading_cycle(settings, model, scaler, session, current_bar):
    # If the connection was lost, the new bar is seen late: then the signal is old.
    tick = mt5.symbol_info_tick(session.symbol)
    if tick is None:
        log.warning(f"Няма текуща цена за {session.symbol} - пропускам тази свещ.")
        return
    delay = bar_close_delay(tick.time, current_bar)
    if delay < 0:  # the price is from before the new bar: MT5 is still synchronising after a lost connection
        log.warning("Последната цена е по-стара от новата свещ (връзката току-що се е върнала?) - "
                    "не се вижда колко е закъсняла свещта, пропускам я.")
        return
    if delay > config.MAX_SIGNAL_DELAY_SECONDS:
        log.warning(f"Свещта е затворена преди {delay / 60:.0f} мин (връзката е прекъсвала?) - "
                    "сигналът е закъснял, изчаквам следващата свещ.")
        return

    # Only CLOSED bars: the model was trained and backtested on exactly such bars.
    df = add_features(get_rates(session.symbol, config.TIMEFRAME, n_bars=300))
    last_closed = df.index[-1]

    bar_seconds = df.index.to_series().diff().median().total_seconds()
    if is_stale(last_closed, current_bar, bar_seconds, MAX_SIGNAL_AGE_BARS):
        log.info(f"Пазарът току-що е отворил след пауза (последна свещ {last_closed}) - "
                 f"сигналът е стар, изчаквам следващата свещ.")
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
    log.warning("Няколко поредни грешки - опитвам повторно свързване с MT5...")
    try:
        disconnect()
        info = connect(path=os.getenv("MT5_PATH"))
        log.info(f"Свързан отново (сметка {info.login}).")
    except Exception as e:
        log.error(f"Повторното свързване не успя: {e} Ще пробвам пак.")


def main():
    parser = argparse.ArgumentParser(description="AI бот за ЕДНА сметка в MetaTrader 5")
    parser.add_argument("--yes", action="store_true",
                        help="не питай за потвърждение при разрешени реални сметки (автоматичен старт)")
    args = parser.parse_args()

    if not acquire_instance_lock():
        log.error("Друг бот от тази папка (sync_bot.py или live_bot.py) вече работи - втори не пускам. "
                  "За рестарт: спри го (stop_bot.cmd или файл STOP) и пусни отново.")
        raise SystemExit(3)
    clear_stop_file(log)  # an old STOP file from a previous stop
    connect_from_env()
    tf_name = TIMEFRAME_NAMES.get(config.TIMEFRAME, config.TIMEFRAME)
    log.info(f"Символ={config.SYMBOL} | Timeframe={tf_name} | DRY_RUN={config.DRY_RUN}")
    log.info("Разходи (execution_costs.py): " + ec.guards_text(ec.guard_settings(config), datetime.now(timezone.utc))
             + ". Спредът и поръчките се записват в logs/spread_*.csv и logs/executions_*.csv.")
    real_confirmed = False
    if config.DRY_RUN:
        log.info("DRY_RUN=True -> ботът НЯМА да праща реални поръчки, само ще логва какво би направил.")
    else:
        log.warning("DRY_RUN=False -> ботът ЩЕ праща поръчки в демо сметки! В реални - само ако са в "
                    "REAL_ACCOUNTS_ALLOWED и потвърдиш. Увери се, че си тествал достатъчно на демо сметка.")
        # The Algo Trading button is checked by AccountSession at every account check.
        real_confirmed = confirm_real_trading(config.REAL_ACCOUNTS_ALLOWED, args.yes, log)

    settings = signal_engine.signal_settings(config)
    bundle = load_model_bundle() if signal_engine.needs_model(settings) else {"model": None, "scaler": None}
    model, scaler = bundle["model"], bundle["scaler"]
    log.info(f"Активна стратегия: {signal_engine.describe(settings)}.")
    session = AccountSession(log=log, pinned_login=pinned_login(), preferred_symbol=config.SYMBOL,
                             dry_run=config.DRY_RUN, real_logins_allowed=config.REAL_ACCOUNTS_ALLOWED,
                             real_confirmed=real_confirmed)

    last_bar_time = None
    errors = 0
    write_pid("live_bot")
    if keep_awake(True):
        log.info("Компютърът няма да заспи, докато ботът работи (екранът пак може да изгасне). "
                 "Изключва се с KEEP_PC_AWAKE = False в config.py.")
    try:
        while True:
            if stop_requested():
                log.info("Намерен файл STOP - спирам. (Файлът се изтрива сам при следващото пускане.)")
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
                        log.info(f"Текущата свещ ({bar_time}) още се формира - първият сигнал ще е при затварянето ѝ.")
                    elif bar_time != last_bar_time:
                        last_bar_time = bar_time
                        trading_cycle(settings, model, scaler, session, bar_time)
                    errors = 0
                elif session.state == "offline" and mt5.terminal_info() is None:
                    raise RuntimeError(session.reason)  # the connection to the terminal is lost -> reconnect
            except Exception as e:
                # A temporary problem (connection, terminal, data) must not stop the bot.
                errors += 1
                log.exception(f"Грешка в цикъла (поредна #{errors}): {e}")
                if errors >= 3:
                    reconnect()
                    errors = 0

            time.sleep(config.CHECK_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        log.info("Спиране по заявка на потребителя (Ctrl+C).")
    finally:
        keep_awake(False)
        disconnect()
        remove_pid("live_bot")
        log.info("Връзката към MT5 е затворена.")


if __name__ == "__main__":
    main()
