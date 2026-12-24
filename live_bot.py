"""
live_bot.py
-----------
Основният цикъл за автоматизирана търговия в ЕДНА сметка: чака да се затвори
свещ, изчислява индикатори, взима решението на стратегията от config.py
(signal_engine.py, BOT_STRATEGY), проверява risk management и праща (или само
логва, при DRY_RUN=True) поръчка към MT5.

Следи коя сметка е логната в MT5. Ако смениш сметката (File -> Login to Trade
Account), ботът продължава с новата без рестарт и без промени: нов дневен
лимит, точното име на символа при този брокер, проверка дали е демо или
реална. В реална сметка търгува само ако е изрично разрешена (виж
REAL_ACCOUNTS_ALLOWED в config.py); иначе там само наблюдава.
Ако в .env има MT5_ACCOUNT, ботът търгува САМО в тази сметка и спира на пауза,
докато MT5 е на друга (никога не сменя сметката сам).

За няколко сметки наведнъж виж sync_bot.py.

Пусни (след train_model.py и преглед на backtest.py):
    python live_bot.py
    python live_bot.py --yes     (без въпрос за реални сметки, напр. при автоматичен старт)

Спри с Ctrl+C или със създаване на файл STOP в папката на бота (остава, докато не
пуснеш бот отново). Ботът затваря връзката чисто, НЕ затваря отворени позиции.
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

# Ако между последната затворена свещ и текущата има повече от толкова свещи
# (уикенд, празник), сигналът е стар и не търгуваме по него.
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
    # Ако връзката е прекъсвала, новата свещ се вижда късно: тогава сигналът е стар.
    tick = mt5.symbol_info_tick(session.symbol)
    if tick is None:
        log.warning(f"Няма текуща цена за {session.symbol} - пропускам тази свещ.")
        return
    delay = bar_close_delay(tick.time, current_bar)
    if delay < 0:  # цената е отпреди новата свещ: MT5 още се синхронизира след прекъсване
        log.warning("Последната цена е по-стара от новата свещ (връзката току-що се е върнала?) - "
                    "не се вижда колко е закъсняла свещта, пропускам я.")
        return
    if delay > config.MAX_SIGNAL_DELAY_SECONDS:
        log.warning(f"Свещта е затворена преди {delay / 60:.0f} мин (връзката е прекъсвала?) - "
                    "сигналът е закъснял, изчаквам следващата свещ.")
        return

    # Само ЗАТВОРЕНИ свещи: точно върху такива е трениран и бектестван моделът.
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
    """Само се закача отново към терминала. Не праща парола и не сменя сметката:
    ако си сменил/а сметката в MT5 ръчно, ботът продължава с нея."""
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
    clear_stop_file(log)  # стар STOP файл от предишно спиране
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
        # Бутонът Algo Trading се проверява от AccountSession при всяка проверка на сметката.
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
                    session.sample_spread()   # спредът (logs/spread_*.csv) и отчетът за разходите
                    session.refresh_costs()
                    bar_time = current_bar_time(session.symbol, config.TIMEFRAME)
                    if session.consume_login_change() or last_bar_time is None:
                        # Не търгуваме веднага: сигналът от последната затворена свещ може да е
                        # отпреди почти цял час. Чакаме текущата свещ да се затвори (H1 -> до 60 мин).
                        last_bar_time = bar_time
                        log.info(f"Текущата свещ ({bar_time}) още се формира - първият сигнал ще е при затварянето ѝ.")
                    elif bar_time != last_bar_time:
                        last_bar_time = bar_time
                        trading_cycle(settings, model, scaler, session, bar_time)
                    errors = 0
                elif session.state == "offline" and mt5.terminal_info() is None:
                    raise RuntimeError(session.reason)  # връзката с терминала е изгубена -> reconnect
            except Exception as e:
                # Временен проблем (връзка, терминал, данни) не трябва да спира бота.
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
