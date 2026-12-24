"""
account_worker.py
-----------------
Един процес = един терминал MT5 (пакетът MetaTrader5 държи една връзка на
процес). sync_bot.py пуска по един такъв процес за всяка сметка от
accounts.toml и му праща команди през опашка:
  bar_time - кога е отворила текущата свещ (пита се само терминалът-източник)
  rates    - последните затворени свещи (за сигнала)
  signal   - изпълни сигнала в тази сметка (собствен лот, лимити и проверки)
  stop     - затвори връзката и излез
На всеки 5 секунди праща и баланса и отворените позиции (за телефона, phone_app.py),
записва спреда (logs/spread_*.csv) и обновява отчета за разходите (execution_costs.py).
Не се пуска ръчно.
"""

import logging
import logging.handlers
import multiprocessing as mp
import queue
import time

import MetaTrader5 as mt5

import mt5_autostart
from data_utils import connect, current_bar_time, get_rates, remember_terminal
from trading_core import AccountSession

HOUSEKEEPING_SECONDS = 5   # проверка на връзката и сметката (+ баланс и позиции за телефона)
MAX_BACKOFF_SECONDS = 60   # повторно свързване: 5, 10, 20, 40, 60, 60... s
MAX_POSITIONS = 30         # толкова позиции най-много се пращат към телефона


class _AccountTag(logging.Filter):
    def __init__(self, name):
        super().__init__()
        self.account = name

    def filter(self, record):
        record.account = self.account
        return True


class Worker:
    def __init__(self, spec, settings, reply_q, stop_event, log):
        self.spec, self.settings, self.reply_q, self.stop_event, self.log = spec, settings, reply_q, stop_event, log
        dry_run = settings["dry_run_all"] or spec["mode"] != "live"
        real_ok = {spec["login"]} if spec["allow_real"] and spec["login"] else set()
        self.session = AccountSession(
            log=log, pinned_login=spec["login"], pinned_server=spec.get("server"),
            preferred_symbol=spec["symbol"] or settings["symbol"],
            risk_percent=spec["risk_percent"], max_daily_loss_percent=spec["max_daily_loss_percent"],
            max_positions=spec["max_open_positions"], dry_run=dry_run, real_logins_allowed=real_ok,
            real_confirmed=settings["real_confirmed"])
        self.attached = False
        self.backoff = 5
        self.next_attempt = 0.0
        self.last_status = None
        self.last_connect_error = ""
        self.snapshot_error_logged = False
        self.algo_watch = mt5_autostart.AlgoWatch()  # Algo Trading: при пускане и после през деня

    # ---------- връзка с терминала ----------
    def ensure_attached(self) -> bool:
        if self.stop_event.is_set():
            return False  # при спиране не пускаме MT5 отново
        if self.attached:
            if mt5.terminal_info() is not None:
                return True
            self.log.warning("Връзката с терминала се изгуби (затворен ли е MT5?) - ще опитам отново.")
            self.attached = False
            mt5.shutdown()
        now = time.monotonic()
        if now < self.next_attempt:
            return False
        try:
            connect(path=self.spec["terminal"], portable=self.spec["portable"])
        except Exception as e:
            self.last_connect_error = str(e)
            self.log.warning(f"Не мога да се свържа с {self.spec['terminal']}: {e} Нов опит след {self.backoff} s.")
            self.next_attempt = now + self.backoff
            self.backoff = min(self.backoff * 2, MAX_BACKOFF_SECONDS)
            return False
        self.attached, self.backoff = True, 5
        self.last_connect_error = ""
        self.log.info(f"Свързан с терминала {self.spec['terminal']}")
        return True

    def ready(self) -> bool:
        return self.ensure_attached() and self.session.refresh()

    def housekeeping(self):
        if self.ready():
            if self.session.consume_login_change() and self.spec["terminal"]:
                info = mt5.account_info()
                if info is not None:
                    remember_terminal(self.spec["terminal"], info)  # демо ли е: при следващото пускане на MT5
            if self.fix_algo_trading():
                return  # MT5 се рестартира: връзката тръгва отново на следващата проверка
            self.session.sample_spread()   # и двете пазят грешките за себе си: търговията продължава
            self.session.refresh_costs()
            # 10.12: в петък вечер AI ботът затваря своите позиции (не ги държи през уикенда)
            self.session.weekend_close(self.settings.get("magic"), self.settings.get("deviation"))
        self.send_status()
        self.send_snapshot()

    def fix_algo_trading(self) -> bool:
        """Сметката е демо, трябва да праща поръчки, а бутонът Algo Trading в MT5 е изключен: MT5 се
        затваря нормално и тръгва отново с включен бутон. Веднага след пускането на бота (и след
        дневния рестарт), а после, ако се изключи през деня, по правилата на mt5_autostart.AlgoWatch
        (след 30 s, най-често веднъж на 15 мин, до 8 пъти за 24 часа; MT5_KEEP_ALGO_ON = False го
        спира). С реална сметка и в DRY RUN - никога. True = MT5 е затворен и ще се пусне отново."""
        if not mt5_autostart.enabled():
            return False
        term, s, watch = mt5.terminal_info(), self.session, self.algo_watch
        if term is None or s.state != "ok":
            return False
        if s.kind != "demo" or not s.live_allowed() or not self.spec["terminal"]:
            watch.started = True  # бутонът е само в твоите ръце
            return False
        restart = watch.decide(bool(term.trade_allowed))
        if watch.note:
            (self.log.warning if watch.note_is_warning else self.log.info)(watch.note)
        if not restart:
            return False
        mt5.shutdown()
        self.attached = False
        if not mt5_autostart.restart_with_algo(self.spec["terminal"], self.spec["portable"], logger=self.log):
            self.next_attempt = 0.0  # MT5 не се затвори: връзката тръгва отново веднага, без промяна
        return True

    # ---------- баланс и позиции за телефона ----------
    def snapshot(self):
        """Сметката, както я вижда телефонът. None, ако няма връзка с терминала."""
        if not self.attached:
            return None
        info, term = mt5.account_info(), mt5.terminal_info()
        if info is None or term is None:
            return None
        risk = self.session.risk
        same = self.session.identity == (info.login, info.server)
        positions = sorted(mt5.positions_get() or (), key=lambda p: p.time)
        return {
            "event": "snapshot", "time": time.time(), "login": info.login, "server": info.server,
            "balance": float(info.balance), "equity": float(info.equity), "profit": float(info.profit),
            "margin_free": float(info.margin_free), "currency": info.currency,
            "connected": bool(term.connected), "algo_trading": bool(term.trade_allowed),
            "day_start_equity": risk.day_start_equity if risk is not None and same else None,
            "costs": self.session.costs if same else None,  # отчетът за разходите (execution_costs.py)
            "positions": [{
                "ticket": int(p.ticket), "symbol": p.symbol, "side": "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL",
                "volume": float(p.volume), "price_open": float(p.price_open), "price_current": float(p.price_current),
                "sl": float(p.sl), "tp": float(p.tp), "profit": float(p.profit), "swap": float(p.swap),
                "time": int(p.time), "bot": p.magic == self.settings["magic"], "magic": int(p.magic),
            } for p in positions[-MAX_POSITIONS:]],
        }

    def send_snapshot(self):
        try:
            snap = self.snapshot()
        except Exception as e:  # телефонът е второстепенен: грешка тук не спира търговията
            if not self.snapshot_error_logged:
                self.snapshot_error_logged = True
                self.log.warning(f"Не мога да взема баланса и позициите за телефона: {e}")
            return
        if snap is not None:
            self.reply_q.put(snap)

    def status(self):
        s = self.session
        return {"attached": self.attached, "state": s.state if self.attached else "offline",
                "reason": s.reason if self.attached else (self.last_connect_error or s.reason),
                "login": s.login, "server": s.server, "kind": s.kind, "symbol": s.symbol,
                "mode": s.mode_text() if s.login else None}

    def send_status(self, force=False):
        st = self.status()
        if force or st != self.last_status:
            self.last_status = st
            self.reply_q.put({"event": "status", **st})

    # ---------- команди ----------
    def handle(self, cmd):
        op, rid = cmd.get("op"), cmd.get("id")
        s = self.settings
        try:
            if op == "ping":
                data = self.status()
            elif op in ("bar_time", "rates"):
                if not self.ready():
                    raise RuntimeError(self.session.reason or "няма връзка с терминала")
                ses = self.session
                data = {"login": ses.login, "server": ses.server}  # от коя сметка са свещите
                if op == "bar_time":
                    tick = mt5.symbol_info_tick(ses.symbol)
                    data.update(bar=current_bar_time(ses.symbol, s["timeframe"]),
                                tick=int(tick.time) if tick is not None else None)
                else:
                    data.update(df=get_rates(ses.symbol, s["timeframe"], n_bars=s["n_bars"]))
            elif op == "signal":
                if self.stop_event.is_set():
                    data = {"status": "skipped", "text": "ботът спира"}
                elif not self.ensure_attached():
                    data = {"status": "skipped", "text": "няма връзка с терминала"}
                else:
                    data = self.session.execute(cmd["signal"], threshold=cmd.get("threshold", s["threshold"]),
                                                sl_mult=cmd.get("sl_mult", s["sl_mult"]),
                                                tp_mult=cmd.get("tp_mult", s["tp_mult"]),
                                                deviation=s["deviation"], magic=s["magic"],
                                                max_delay=s["max_delay"], bar_seconds=s["bar_seconds"],
                                                comment=cmd.get("comment", "ai-signal"),
                                                max_entry_deviation_atr=cmd.get("max_entry_deviation_atr"))
            else:
                raise ValueError(f"непозната команда {op!r}")
            self.reply_q.put({"id": rid, "ok": True, "data": data})
        except Exception as e:
            if op == "signal":
                self.log.exception(f"Грешка при изпълнение на сигнала: {e}")
            self.reply_q.put({"id": rid, "ok": False, "error": str(e)})
        self.send_status()

    def run(self, cmd_q):
        parent = mp.parent_process()
        last_house = 0.0
        while not self.stop_event.is_set():  # при спиране чакащите сигнали не се изпълняват
            try:
                cmd = cmd_q.get(timeout=1.0)
            except queue.Empty:
                cmd = None
            if cmd is not None:
                if cmd.get("op") == "stop" or self.stop_event.is_set():
                    break
                self.handle(cmd)
            if time.monotonic() - last_house >= HOUSEKEEPING_SECONDS:
                last_house = time.monotonic()
                if parent is not None and not parent.is_alive():
                    self.log.warning("Главният процес (sync_bot.py) го няма - спирам.")
                    break
                self.housekeeping()


def worker_main(spec, settings, cmd_q, reply_q, log_q, stop_event):
    """Входна точка на процеса за една сметка (вика се от sync_bot.py)."""
    handler = logging.handlers.QueueHandler(log_q)
    handler.addFilter(_AccountTag(spec["name"]))
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(logging.INFO)
    log = logging.getLogger("ai_bot")
    worker = Worker(spec, settings, reply_q, stop_event, log)
    try:
        worker.housekeeping()
        worker.run(cmd_q)
    except KeyboardInterrupt:  # Ctrl+C в конзолата стига и до този процес
        pass
    finally:
        mt5.shutdown()
        log.info("Връзката с терминала е затворена.")
