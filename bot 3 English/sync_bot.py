"""
sync_bot.py
-----------
The same trade in several MetaTrader 5 accounts at the same time (demo and real).

How it works:
  * accounts.toml says which terminals/accounts take part (see accounts.example.toml).
    If the file is missing, it is created with the MT5 that is open at the moment (DRY RUN only).
  * A separate process (account_worker.py) is started for each account, because the Python
    package MetaTrader5 keeps one connection to one terminal per process.
  * The signal is calculated ONCE, from the bars of the source terminal
    (signal_source = true, otherwise the first ready account). If it crashes or
    loses the connection, the bot moves on to the next account.
  * The signal goes to all accounts at the same time. Each one trades with its own lot
    (by its balance and risk_percent), its own daily limit and its own checks.
  * Each account follows which account is logged in to its terminal: if you switch it in MT5,
    it goes on with the new one (unless accounts.toml pins it with login).
  * If an account's process crashes, it is restarted after 10 s (up to 5 times in 15 min).

Run:
    python sync_bot.py            normal work
    python sync_bot.py --check    only checks accounts.toml and stops
    python sync_bot.py --yes      no question about real accounts (automatic start)
Stop: Ctrl+C or a STOP file in the bot's folder (deleted automatically at the next start).
The open positions stay.
"""

import argparse
import logging
import multiprocessing as mp
import os
import queue
import subprocess
import sys
import time
from datetime import datetime, timezone

import config
import execution_costs as ec
import news_guard
import signal_engine
from account_worker import worker_main
from accounts import AccountsError, load_accounts, write_default_accounts
from features import add_features
from model_io import load_model_bundle
from phone_status import EventsHandler, StatusBoard
from signal_copier import start_copier
from trading_core import (TIMEFRAME_NAMES, acquire_instance_lock, bar_close_delay, clear_stop_file,
                          confirm_real_trading, is_stale, keep_awake, remove_pid, stop_requested, timeframe_seconds,
                          will_ask_yes, write_pid)

RESTART_BACKOFF_SECONDS = 10
MAX_RESTARTS = 5
RESTART_WINDOW_SECONDS = 15 * 60
REPLY_TIMEOUT_SECONDS = 30
RESULTS_TIMEOUT_SECONDS = 60
SOURCE_COOLDOWN_SECONDS = 60   # an account that did not answer is not a source for this long
MAX_SIGNAL_AGE_BARS = 2
N_BARS = 300

log = logging.getLogger("sync")
EVENTS = EventsHandler()  # the last lines of the log for the phone (phone_app.py)
BOARD = StatusBoard()     # logs/status.json for the phone


class _Formatter(logging.Formatter):
    def format(self, record):
        if not hasattr(record, "account"):
            record.account = "sync"
        return super().format(record)


def setup_logging():
    os.makedirs(config.LOG_DIR, exist_ok=True)
    fmt = _Formatter("%(asctime)s [%(levelname)s] [%(account)s] %(message)s")
    handlers = [logging.FileHandler(config.SYNC_LOG_FILE, encoding="utf-8"), logging.StreamHandler()]
    for h in handlers:
        h.setFormatter(fmt)
    root = logging.getLogger()
    root.handlers[:] = handlers + [EVENTS]
    root.setLevel(logging.INFO)


class WorkerHandle:
    """The process of one account, as seen from the main process."""

    def __init__(self, ctx, spec, settings, order, stop_event):
        self.ctx, self.spec, self.settings, self.order, self.stop_event = ctx, spec, settings, order, stop_event
        self.name = spec["name"]
        self.proc = None
        self.status = {}
        self.snapshot = None  # balance and positions (for the phone)
        self.restarts = []
        self.dead_since = None
        self.gave_up = False
        self.cooldown_until = 0.0
        self._id = 0
        self._replies = {}

    def start(self):
        # New queues at every start: a process killed in the middle of a write can damage the old one.
        self.cmd_q, self.reply_q, self.log_q = self.ctx.Queue(), self.ctx.Queue(), self.ctx.Queue()
        self.status, self.snapshot, self._replies = {}, None, {}
        self.proc = self.ctx.Process(target=worker_main, name=f"account-{self.name}", daemon=True,
                                     args=(self.spec, self.settings, self.cmd_q, self.reply_q, self.log_q,
                                           self.stop_event))
        self.proc.start()

    def alive(self):
        return self.proc is not None and self.proc.is_alive()

    def ready(self):
        return self.alive() and self.status.get("state") == "ok"

    def cooling_down(self):
        """It has just failed to answer: it becomes a source of bars only if there is no other ready account."""
        return time.monotonic() < self.cooldown_until

    def send(self, op, **kw):
        self._id += 1
        self.cmd_q.put({"op": op, "id": self._id, **kw})
        return self._id

    def pump(self):
        """Passes on the logs, statuses and replies from the account's process (without waiting)."""
        if self.proc is None:
            return
        for q, handle in ((self.log_q, self._on_log), (self.reply_q, self._on_message)):
            while True:
                try:
                    item = q.get_nowait()
                except (queue.Empty, EOFError, OSError):
                    break
                handle(item)

    @staticmethod
    def _on_log(record):
        logging.getLogger(record.name).handle(record)

    def _on_message(self, msg):
        if msg.get("event") == "status":
            self.status = msg
        elif msg.get("event") == "snapshot":
            self.snapshot = msg
        else:
            self._replies[msg.get("id")] = msg

    def wait_reply(self, rid, timeout):
        deadline = time.monotonic() + timeout
        while True:
            self.pump()
            if rid in self._replies:
                for old in [k for k in self._replies if k is not None and k < rid]:
                    del self._replies[old]
                return self._replies.pop(rid)
            if not self.alive() or time.monotonic() >= deadline:
                return None
            time.sleep(0.05)


def describe_account(a):
    parts = [f"Сметка '{a.name}'", "ВКЛЮЧЕНА" if a.enabled else "изключена", a.terminal,
             f"режим {a.mode}", f"риск {a.risk_percent}%", f"дневен лимит {a.max_daily_loss_percent}%",
             (f"само сметка {a.login}" + (f" на {a.server}" if a.server else "")) if a.login
             else "следва логнатата в MT5 сметка"]
    if a.allow_real:
        parts.append("реалната сметка е разрешена")
    if a.signal_source:
        parts.append("източник на свещи")
    return " | ".join(parts)


def describe_result(res):
    st, lot = res.get("status"), res.get("lot")
    if st == "done":
        return f"ИЗПЪЛНЕНА {lot} лота"
    if st == "dry_run":
        return f"DRY RUN {lot} лота ({'брокерът би я приел' if res.get('check_ok') else 'брокерът би я отказал'})"
    if st == "no_trade":
        return "без сделка"
    return f"{'пропусната' if st == 'skipped' else 'ГРЕШКА'}: {res.get('text', '')}"


def create_accounts_file(path):
    """accounts.toml with the MT5 open at the moment, if the file is missing."""
    import MetaTrader5 as mt5
    from data_utils import account_kind

    log.info(f"Няма {os.path.basename(path)} - създавам го с отворения в момента MT5...")
    if not mt5.initialize():
        code, desc = mt5.last_error()
        log.error(f"Не мога да се свържа с MT5 ({code}): {desc}. Отвори MT5 и влез в сметката, "
                  "или копирай accounts.example.toml като accounts.toml.")
        sys.exit(2)
    try:
        term, info = mt5.terminal_info(), mt5.account_info()
        exe = os.path.join(term.path, "terminal64.exe")
        write_default_accounts(path, exe, info.login if info else "?", info.server if info else "?",
                               account_kind(info) if info else "?")
    finally:
        mt5.shutdown()
    log.info(f"Създадох {path}: една сметка ('main', терминал {exe}), само DRY RUN.")


def wait(handles, seconds) -> bool:
    """Waits while passing on the logs. True if someone created a STOP file."""
    deadline = time.monotonic() + seconds
    while True:
        for h in handles:
            h.pump()
        BOARD.maybe_write(handles)
        if stop_requested():
            log.info("Намерен файл STOP - спирам всички сметки. (Файлът се изтрива сам при следващото пускане.)")
            return True
        left = deadline - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(0.2, left))


def supervise(handles):
    """Restarts crashed processes: after 10 s, at most 5 times in 15 minutes."""
    now = time.monotonic()
    for h in handles:
        if h.gave_up or h.alive():
            continue
        if h.dead_since is None:
            h.pump()
            h.dead_since = now
            log.error(f"Процесът на '{h.name}' спря неочаквано (код {h.proc.exitcode}). "
                      f"Рестарт след {RESTART_BACKOFF_SECONDS} s.")
            continue
        if now - h.dead_since < RESTART_BACKOFF_SECONDS:
            continue
        h.restarts = [t for t in h.restarts if now - t < RESTART_WINDOW_SECONDS]
        if len(h.restarts) >= MAX_RESTARTS:
            h.gave_up = True
            log.error(f"'{h.name}' падна {MAX_RESTARTS} пъти за {RESTART_WINDOW_SECONDS // 60} мин - спирам опитите "
                      "за тази сметка. Виж грешките по-горе; другите сметки продължават.")
            continue
        h.restarts.append(now)
        h.dead_since = None
        log.warning(f"Рестартирам '{h.name}' (опит {len(h.restarts)}/{MAX_RESTARTS}).")
        h.start()


def pick_source(handles):
    """The account the bars come from: signal_source = true, otherwise the first ready one. An account that
    has just failed to answer gives way to the others but stays the source if it is the only ready one
    (otherwise with one account the bot had no source for a whole minute and missed the close of a bar)."""
    ready = [h for h in handles if h.ready() and not h.gave_up]
    return min(ready, key=lambda h: (h.cooling_down(), not h.spec["signal_source"], h.order)) if ready else None


def dedupe_targets(handles):
    """The accounts we send the signal to. Two processes with the same account (number + server)
    would trade twice: the second one is skipped (there is also an OS-level lock in trading_core)."""
    targets, seen, skipped = [], {}, []
    for h in sorted((h for h in handles if h.alive() and not h.gave_up), key=lambda h: h.order):
        ident = (h.status.get("login"), h.status.get("server"))
        if ident[0] is not None and ident in seen:
            skipped.append(f"{h.name} (същата сметка {ident[0]} като '{seen[ident]}')")
            continue
        if ident[0] is not None:
            seen[ident] = h.name
        targets.append(h)
    return targets, skipped


def on_new_bar(src, ident, handles, model, scaler, settings, bar) -> bool:
    """Signal on the bar that has just closed. False = the source changed halfway (start over)."""
    reply = src.wait_reply(src.send("rates"), REPLY_TIMEOUT_SECONDS)
    if not reply or not reply["ok"]:
        log.warning(f"'{src.name}' не върна свещите ({reply['error'] if reply else 'няма отговор'}) - "
                    "пропускам тази свещ.")
        src.cooldown_until = time.monotonic() + SOURCE_COOLDOWN_SECONDS
        return True
    data = reply["data"]
    if (src.name, data["login"], data["server"]) != ident:
        log.warning(f"Сметката в '{src.name}' се смени точно сега - пропускам тази свещ.")
        return False
    df = add_features(data["df"])
    last_closed = df.index[-1]
    bar_seconds = df.index.to_series().diff().median().total_seconds()
    if is_stale(last_closed, bar, bar_seconds, MAX_SIGNAL_AGE_BARS):
        log.info(f"Пазарът току-що е отворил след пауза (последна свещ {last_closed}) - "
                 "сигналът е стар, изчаквам следващата свещ.")
        return True

    d = signal_engine.decide(df, settings, model, scaler)
    log.info(f"{d.text} (свещи от '{src.name}')")
    BOARD.record_signal(d.signal, d.threshold, src.name, strategy=settings["strategy"], reason=d.reason)
    if d.side is None:
        BOARD.maybe_write(handles, force=True)
        return True

    targets, duplicates = dedupe_targets(handles)
    ids = {h.name: h.send("signal", signal=d.signal, **d.options) for h in targets}  # all at once
    deadline = time.monotonic() + RESULTS_TIMEOUT_SECONDS
    parts, results = [], []
    for h in targets:
        r = h.wait_reply(ids[h.name], max(0.1, deadline - time.monotonic()))
        if r is None:
            status, text = "error", "няма отговор"
        elif not r["ok"]:
            status, text = "error", f"ГРЕШКА ({r['error']})"
        else:
            status, text = r["data"].get("status"), describe_result(r["data"])
        parts.append(f"{h.name}: {text}")
        results.append({"account": h.name, "status": status, "text": text})
    if duplicates:
        log.warning("Пропуснати като дубликати: " + "; ".join(duplicates))
    down = [h.name for h in handles if not h.alive() or h.gave_up]
    if down:
        parts.append(f"не работят: {', '.join(down)}")
    log.info("Резултат по сметки -> " + " | ".join(parts))
    BOARD.record_results(results)
    BOARD.maybe_write(handles, force=True)
    return True


def run(handles, model, scaler, settings, check_interval, city=None):
    started = time.monotonic()
    # The city downloads the news calendar; if it has been down for long, the file is refreshed from here.
    news = news_guard.NewsGuard(fetch=not getattr(config, "CITY_ENABLED", False), backup=True, logger=log)
    source, last_bar, waiting_logged = None, None, False  # source = (name, account, server)
    while True:
        if wait(handles, check_interval):
            return
        supervise(handles)
        if city is not None:
            city.check()
        try:
            news.refresh()
        except Exception as e:  # the calendar never stops the bot
            log.warning(f"Календарът с новините: {e}")
        src = pick_source(handles)
        if src is None:
            if not waiting_logged and time.monotonic() - started > 60:
                log.warning("Нито една сметка не е готова (свързана с брокера) - чакам...")
                waiting_logged = True
            # source and last_bar stay: once the connection is back, a bar that closed in the meantime is
            # traded if it closed less than max_delay ago (the check below).
            continue
        waiting_logged = False

        reply = src.wait_reply(src.send("bar_time"), REPLY_TIMEOUT_SECONDS)
        if not reply or not reply["ok"]:
            if not src.cooling_down():  # otherwise the same error is repeated at every check
                log.warning(f"'{src.name}' не отговори за текущата свещ ({reply['error'] if reply else 'няма отговор'}).")
                src.cooldown_until = time.monotonic() + SOURCE_COOLDOWN_SECONDS
            continue
        data = reply["data"]
        ident = (src.name, data["login"], data["server"])
        BOARD.note_bar(data["bar"])
        if ident != source:
            BOARD.note_source(src.name, data["login"], data["server"])
            if source is None:
                log.info(f"Свещите за сигнала идват от '{src.name}' (сметка {data['login']}, {data['server']}).")
            else:
                log.warning(f"Източникът на свещи вече е '{src.name}' (сметка {data['login']}, {data['server']}).")
            # Another server (another broker) may be in another time zone, and the bar time may "jump":
            # then we start over and wait for a new bar. On the same server the clock is the same, so
            # we go on: a bar that closes just while the source is changing is not missed.
            if source is None or source[2] != ident[2]:
                last_bar = None
            source = ident
        bar = data["bar"]
        if last_bar is None:
            last_bar = bar
            log.info(f"Текущата свещ ({bar}) още се формира - първият сигнал ще е при затварянето ѝ.")
            continue
        if bar <= last_bar:  # the same bar (or a terminal lagging behind after the source changed)
            continue
        last_bar = bar
        if data["tick"] is None:
            log.warning("Няма текуща цена при източника - пропускам тази свещ.")
            continue
        delay = bar_close_delay(data["tick"], bar)
        if delay < 0:  # the price is from before the new bar: MT5 is still synchronising after a lost connection
            log.warning("Последната цена при източника е по-стара от новата свещ (връзката току-що се е "
                        "върнала?) - не се вижда колко е закъсняла свещта, пропускам я.")
            continue
        if delay > settings["max_delay"]:
            log.warning(f"Свещта е затворена преди {delay / 60:.0f} мин (връзката е прекъсвала?) - "
                        "сигналът е закъснял, изчаквам следващата свещ.")
            continue
        try:
            if not on_new_bar(src, ident, handles, model, scaler, settings, bar):
                source, last_bar = None, None
        except Exception as e:
            log.exception(f"Грешка при обработка на свещта: {e}")


def stop_all(handles, timeout=15):
    if handles:
        handles[0].stop_event.set()  # shared by all: waiting signals are no longer executed
    for h in handles:
        if h.alive():
            try:
                h.cmd_q.put({"op": "stop"})
            except Exception:
                pass
    deadline = time.monotonic() + timeout
    for h in handles:
        if h.proc is None:
            continue
        while h.proc.is_alive() and time.monotonic() < deadline:
            h.pump()
            h.proc.join(0.2)
        h.pump()
        if h.proc.is_alive():
            log.warning(f"'{h.name}' не спря навреме - прекратявам процеса.")
            h.proc.terminate()
            h.proc.join(5)


def main():
    parser = argparse.ArgumentParser(description="Един сигнал - сделка в няколко MT5 сметки едновременно")
    parser.add_argument("--accounts", default=config.ACCOUNTS_FILE, help="път до accounts.toml")
    parser.add_argument("--check", action="store_true", help="само провери accounts.toml и спри")
    parser.add_argument("--yes", action="store_true",
                        help="не питай за потвърждение при разрешени реални сметки (автоматичен старт)")
    args = parser.parse_args()

    setup_logging()
    if not args.check:
        if not acquire_instance_lock():  # the status is not touched here: it belongs to the running bot
            log.error("Друг бот от тази папка (sync_bot.py или live_bot.py) вече работи - втори не пускам. "
                      "За рестарт: спри го (stop_bot.cmd или файл STOP) и пусни отново.")
            sys.exit(3)
        clear_stop_file(log)  # an old STOP file from a previous stop
        BOARD.events = EVENTS
        BOARD.write_phase(config.STATUS_FILE, "starting")  # the phone: "starting", not "not responding"
        refresh_phone_panel()
    try:
        prepared = prepare(args)
    except BaseException as e:
        if not args.check:
            report_startup_end(e)
        raise
    if prepared is None:
        return
    accounts, enabled, bundle, settings = prepared
    run_accounts(accounts, enabled, bundle, settings)


def refresh_phone_panel(wait_seconds=10.0):
    """The phone server keeps running when the bot stops, so after an update of the code it
    shows the old page. If it was started before the last change, it is restarted here.
    The bot does not depend on this: an error here stops nothing."""
    if not getattr(config, "PHONE_APP", True):
        return
    try:
        import phone_app
        if not phone_app.panel_running() or not phone_app.panel_outdated():
            return
        log.info("Кодът на сървъра за телефона е обновен - рестартирам го, за да покаже новата страница.")
        open(phone_app.STOP_FLAG, "w").close()
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            time.sleep(0.3)
            if not phone_app.panel_running():
                phone_app.launch_panel()
                log.info("Сървърът за телефона е пуснат отново. В телефона обнови страницата (дръпни надолу).")
                return
            if not phone_app.panel_outdated():  # start_bot.cmd has already started a new server in place of the old one
                log.info("Сървърът за телефона вече работи с новия код. В телефона обнови страницата (дръпни надолу).")
                return
        log.warning("Сървърът за телефона не спря навреме: новата страница ще се появи след рестарт на компютъра.")
    except Exception as e:
        log.warning(f"Не мога да рестартирам сървъра за телефона ({e}). Ботът продължава нормално.")


def startup_error_text(e):
    """Why the bot did not start, in words (for the phone)."""
    text = _startup_error_text(e)
    return text if len(text) <= 300 else text[:297] + "..."


def _startup_error_text(e):
    if isinstance(e, SystemExit) and isinstance(e.code, str):
        return e.code
    errors = [ev["text"] for ev in EVENTS.events if ev["level"] in ("ERROR", "CRITICAL")]
    if errors:
        return errors[-1]
    if isinstance(e, SystemExit):
        return f"изход с код {e.code}"
    return f"{type(e).__name__}: {e}"


def report_startup_end(e):
    """The bot stopped before the accounts started: let the phone see why."""
    if isinstance(e, KeyboardInterrupt) or (isinstance(e, SystemExit) and e.code in (0, None)):
        BOARD.write_phase(config.STATUS_FILE, "stopped", running=False)
    else:
        BOARD.write_phase(config.STATUS_FILE, "error", error=startup_error_text(e), running=False)


def prepare(args):
    """Accounts, model and settings. None with --check."""
    if not os.path.exists(args.accounts):
        create_accounts_file(args.accounts)
    try:
        accounts = load_accounts(args.accounts)
    except AccountsError as e:
        log.error(f"{os.path.basename(args.accounts)}: {e}")
        sys.exit(2)
    try:
        signals = signal_engine.signal_settings(config)
    except ValueError as e:
        log.error(f"config.py: {e}")
        sys.exit(2)
    enabled = [a for a in accounts if a.enabled]
    for a in accounts:
        log.info(describe_account(a))
    if args.check:
        log.info(f"{os.path.basename(args.accounts)} е наред: {len(enabled)} включени сметки.")
        return None

    if config.DRY_RUN:
        log.info("DRY_RUN=True в config.py: никоя сметка не праща поръчки, само се логва (главен прекъсвач).")
    log.info("Разходи (execution_costs.py): " + ec.guards_text(ec.guard_settings(config), datetime.now(timezone.utc))
             + ". Спредът и поръчките се записват в logs/spread_*.csv и logs/executions_*.csv.")
    real_live = [a.login for a in enabled if a.allow_real and a.mode == "live" and not config.DRY_RUN]
    if will_ask_yes(real_live, args.yes):
        BOARD.write_phase(config.STATUS_FILE, "waiting_yes")  # the phone: "waiting for YES on the computer"
    real_confirmed = confirm_real_trading(real_live, args.yes, log) if real_live else False

    bundle = None
    if signal_engine.needs_model(signals):
        try:
            bundle = load_model_bundle()
        except (Exception, SystemExit) as e:
            if signals["strategy"] == "ml":
                raise
            log.warning(f"Моделът няма да потвърждава сигналите: {e}")
    log.info(f"Активна стратегия: {signal_engine.describe(signals)} (DRY_RUN={config.DRY_RUN}).")
    settings = {
        **signals, "symbol": config.SYMBOL, "timeframe": config.TIMEFRAME, "n_bars": N_BARS,
        "sl_mult": config.SL_ATR_MULT, "tp_mult": config.TP_ATR_MULT,
        "deviation": config.DEVIATION_POINTS, "magic": config.MAGIC_NUMBER,
        "max_delay": config.MAX_SIGNAL_DELAY_SECONDS, "dry_run_all": config.DRY_RUN,
        "real_confirmed": real_confirmed, "bar_seconds": timeframe_seconds(config.TIMEFRAME),
    }
    return accounts, enabled, bundle, settings


def start_city():
    """The city (city_bot.py, the scalper robots) in a separate process without a window: its own connection to
    MT5 and its own log (logs/city_bot.log). It stops by itself with the STOP file or when this process stops."""
    if not getattr(config, "CITY_ENABLED", False):
        return None
    kw = dict(cwd=config.BASE_DIR, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
              close_fds=True)
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        proc = subprocess.Popen([sys.executable, os.path.join(config.BASE_DIR, "city_bot.py"), "--parent",
                                 str(os.getpid())], **kw)
    except OSError as e:
        log.warning(f"Градът не тръгна ({e}). AI ботът продължава нормално.")
        return None
    log.info("Градът тръгна: роботите-скалпери в сесията на САЩ (лог: logs/city_bot.log; 3D: бутон 'Град' в телефона).")
    return proc


def stop_city(proc):
    if proc is None:
        return
    try:
        proc.wait(20 if stop_requested() else 3)  # with the STOP file the city stops by itself and saves its state
    except subprocess.TimeoutExpired:
        proc.terminate()
        try:
            proc.wait(5)
        except subprocess.TimeoutExpired:
            proc.kill()


class CityProcess:
    """Looks after the city's process. If it crashes (or goes silent), starts it again like the accounts: after 10 s,
    up to 5 times in 15 min. If it stops on purpose (STOP file, turned off in config.py, another city is already
    running), it is left alone."""
    ON_PURPOSE = (0, 3)       # the exit codes of city_bot.main()
    SILENT_SECONDS = 600      # this long without a new logs/city.json = hung (only while the computer is awake)

    def __init__(self, start=start_city, status_file=None):
        self.start_fn, self.status_file = start, status_file or os.path.join(config.LOG_DIR, "city.json")
        self.proc = start()
        self.dead_since, self.restarts, self.gave_up = None, [], self.proc is None
        self._seen, self._quiet, self._last_check = None, 0.0, None

    def _silent(self, now):
        """How many seconds the city's file has not changed. Gaps over a minute (computer asleep) do not count."""
        step = 0.0 if self._last_check is None else min(60.0, now - self._last_check)
        self._last_check = now
        try:
            m = os.path.getmtime(self.status_file)
        except OSError:
            m = None
        self._quiet = 0.0 if m != self._seen else self._quiet + step
        self._seen = m
        return self._quiet

    def check(self):
        if self.gave_up or stop_requested():
            return
        now = time.monotonic()
        code = self.proc.poll()
        if code is None:
            if self._silent(now) < self.SILENT_SECONDS:
                return
            log.error(f"Градът не е писал нищо от {self.SILENT_SECONDS // 60} мин (увиснал) - прекратявам процеса.")
            self.proc.kill()
            self._quiet = 0.0
            return
        if code in self.ON_PURPOSE:
            log.info(f"Градът приключи сам (код {code}): не го пускам отново.")
            self.gave_up = True
            return
        if self.dead_since is None:
            self.dead_since = now
            log.error(f"Градът спря неочаквано (код {code}). Рестарт след {RESTART_BACKOFF_SECONDS} s.")
            return
        if now - self.dead_since < RESTART_BACKOFF_SECONDS:
            return
        self.restarts = [t for t in self.restarts if now - t < RESTART_WINDOW_SECONDS]
        if len(self.restarts) >= MAX_RESTARTS:
            self.gave_up = True
            log.error(f"Градът падна {MAX_RESTARTS} пъти за {RESTART_WINDOW_SECONDS // 60} мин - спирам опитите. "
                      "Виж logs/city_bot.log; AI ботът продължава.")
            return
        self.restarts.append(now)
        self.dead_since, self._quiet = None, 0.0
        log.warning(f"Пускам града отново (опит {len(self.restarts)}/{MAX_RESTARTS}).")
        self.proc = self.start_fn() or self.proc

    def stop(self):
        stop_city(self.proc)


def run_accounts(accounts, enabled, bundle, settings):
    ctx = mp.get_context("spawn")  # every process is a clean Python with its own connection to MT5
    stop_event = ctx.Event()
    handles = [WorkerHandle(ctx, a.as_dict(), settings, i, stop_event) for i, a in enumerate(enabled)]
    BOARD.enable(config.STATUS_FILE, events=EVENTS, disabled=[a for a in accounts if not a.enabled], meta={
        "dry_run": config.DRY_RUN, "symbol": config.SYMBOL, "timeframe": TIMEFRAME_NAMES.get(config.TIMEFRAME),
        "threshold": settings["threshold"] if settings["strategy"] == "ml" else signal_engine.RULE_THRESHOLD,
        "strategy": settings["strategy"],
        "bar_seconds": settings["bar_seconds"],
        "check_interval": config.CHECK_INTERVAL_SECONDS})
    BOARD.maybe_write(handles, force=True)
    write_pid("sync_bot")
    if keep_awake(True):
        log.info("Компютърът няма да заспи, докато ботът работи (екранът пак може да изгасне). "
                 "Изключва се с KEEP_PC_AWAKE = False в config.py.")
    for h in handles:
        h.start()
    log.info(f"Пуснати {len(handles)} сметки. Спиране: Ctrl+C или файл STOP в {config.BASE_DIR}")
    copier = city = None
    try:
        copier = start_copier(enabled)  # signals from Telegram (TELEGRAM_CHANNEL); None = off
        city = CityProcess()  # the scalper robots (city_bot.py)
        run(handles, bundle["model"] if bundle else None, bundle["scaler"] if bundle else None,
            settings, config.CHECK_INTERVAL_SECONDS, city)
    except KeyboardInterrupt:
        log.info("Спиране по заявка на потребителя (Ctrl+C).")
    finally:
        if copier is not None:
            copier.stop()
        if city is not None:
            city.stop()
        stop_all(handles)
        BOARD.maybe_write(handles, force=True, running=False)
        keep_awake(False)
        remove_pid("sync_bot")
        log.info("Всички сметки са спрени. Отворените позиции остават.")


if __name__ == "__main__":
    main()
