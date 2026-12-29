"""
account_worker.py
-----------------
One process = one MT5 terminal (the MetaTrader5 package keeps one connection per
process). sync_bot.py starts one such process for every account in
accounts.toml and sends it commands through a queue:
  bar_time - when the current bar opened (only the source terminal is asked)
  rates    - the last closed bars (for the signal)
  signal   - execute the signal in this account (its own lot, limits and checks)
  stop     - close the connection and exit
Every 5 seconds it also sends the balance and the open positions (for the phone, phone_app.py),
records the spread (logs/spread_*.csv) and refreshes the cost report (execution_costs.py).
Not meant to be started by hand.
"""

import logging
import logging.handlers
import multiprocessing as mp
import queue
import time

import MetaTrader5 as mt5

import mt5_autostart
from data_utils import connect, current_bar_time, get_rates, remember_terminal
from execution_costs import broker_offset
from manual_trades import ManualTrades
from trading_core import AccountSession

HOUSEKEEPING_SECONDS = 5   # check of the connection and the account (+ balance and positions for the phone)
MAX_BACKOFF_SECONDS = 60   # reconnecting: 5, 10, 20, 40, 60, 60... s
MAX_POSITIONS = 30         # at most this many positions are sent to the phone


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
        self.manual = ManualTrades(log)  # 28 Dec: the trades opened by hand, only for the screen
        self.algo_watch = mt5_autostart.AlgoWatch()  # Algo Trading: at start and later during the day

    # ---------- connection to the terminal ----------
    def ensure_attached(self) -> bool:
        if self.stop_event.is_set():
            return False  # when stopping we do not start MT5 again
        if self.attached:
            if mt5.terminal_info() is not None:
                return True
            self.log.warning("The connection to the terminal was lost (is MT5 closed?) - I will try again.")
            self.attached = False
            mt5.shutdown()
        now = time.monotonic()
        if now < self.next_attempt:
            return False
        try:
            connect(path=self.spec["terminal"], portable=self.spec["portable"])
        except Exception as e:
            self.last_connect_error = str(e)
            self.log.warning(f"Cannot connect to {self.spec['terminal']}: {e} Next attempt in {self.backoff} s.")
            self.next_attempt = now + self.backoff
            self.backoff = min(self.backoff * 2, MAX_BACKOFF_SECONDS)
            return False
        self.attached, self.backoff = True, 5
        self.last_connect_error = ""
        self.log.info(f"Connected to the terminal {self.spec['terminal']}")
        return True

    def ready(self) -> bool:
        return self.ensure_attached() and self.session.refresh()

    def housekeeping(self):
        if self.ready():
            if self.session.consume_login_change() and self.spec["terminal"]:
                info = mt5.account_info()
                if info is not None:
                    remember_terminal(self.spec["terminal"], info)  # is it a demo: for the next start of MT5
            if self.fix_algo_trading():
                return  # MT5 is restarting: the connection starts again at the next check
            self.session.sample_spread()   # both keep their errors to themselves: trading goes on
            self.session.refresh_costs()
            # 10 Dec: on Friday evening the AI bot closes its positions (it does not hold them over the weekend)
            self.session.weekend_close(self.settings.get("magic"), self.settings.get("deviation"))
        self.send_status()
        self.send_snapshot()

    def fix_algo_trading(self) -> bool:
        """The account is a demo and should send orders, but the Algo Trading button in MT5 is off: MT5 is
        closed normally and starts again with the button on. Right after the bot starts (and after the
        daily restart), and later, if it is turned off during the day, by the rules of mt5_autostart.AlgoWatch
        (after 30 s, at most once every 15 min, up to 8 times in 24 hours; MT5_KEEP_ALGO_ON = False turns
        this off). Never with a real account or in DRY RUN. True = MT5 was closed and will be started again."""
        if not mt5_autostart.enabled():
            return False
        term, s, watch = mt5.terminal_info(), self.session, self.algo_watch
        if term is None or s.state != "ok":
            return False
        if s.kind != "demo" or not s.live_allowed() or not self.spec["terminal"]:
            watch.started = True  # the button is only in your hands
            return False
        restart = watch.decide(bool(term.trade_allowed))
        if watch.note:
            (self.log.warning if watch.note_is_warning else self.log.info)(watch.note)
        if not restart:
            return False
        mt5.shutdown()
        self.attached = False
        if not mt5_autostart.restart_with_algo(self.spec["terminal"], self.spec["portable"], logger=self.log):
            self.next_attempt = 0.0  # MT5 did not close: the connection starts again right away, nothing changed
        return True

    # ---------- balance and positions for the phone ----------
    def snapshot(self):
        """The account as the phone sees it. None if there is no connection to the terminal."""
        if not self.attached:
            return None
        info, term = mt5.account_info(), mt5.terminal_info()
        if info is None or term is None:
            return None
        risk = self.session.risk
        same = self.session.identity == (info.login, info.server)
        positions = sorted(mt5.positions_get() or (), key=lambda p: p.time)
        offset = self.session.spread.offset if self.session.spread is not None else None
        offset = broker_offset(time.time()) if offset is None else offset
        return {
            "event": "snapshot", "time": time.time(), "login": info.login, "server": info.server,
            "balance": float(info.balance), "equity": float(info.equity), "profit": float(info.profit),
            "margin_free": float(info.margin_free), "currency": info.currency,
            "connected": bool(term.connected), "algo_trading": bool(term.trade_allowed),
            "day_start_equity": risk.day_start_equity if risk is not None and same else None,
            "costs": self.session.costs if same else None,  # the cost report (execution_costs.py)
            "manual": self.manual.get(mt5, offset, positions, (info.login, info.server)),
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
        except Exception as e:  # the phone is secondary: an error here does not stop trading
            if not self.snapshot_error_logged:
                self.snapshot_error_logged = True
                self.log.warning(f"Cannot get the balance and the positions for the phone: {e}")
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

    # ---------- commands ----------
    def handle(self, cmd):
        op, rid = cmd.get("op"), cmd.get("id")
        s = self.settings
        try:
            if op == "ping":
                data = self.status()
            elif op in ("bar_time", "rates"):
                if not self.ready():
                    raise RuntimeError(self.session.reason or "no connection to the terminal")
                ses = self.session
                data = {"login": ses.login, "server": ses.server}  # which account the bars come from
                if op == "bar_time":
                    tick = mt5.symbol_info_tick(ses.symbol)
                    data.update(bar=current_bar_time(ses.symbol, s["timeframe"]),
                                tick=int(tick.time) if tick is not None else None)
                else:
                    data.update(df=get_rates(ses.symbol, s["timeframe"], n_bars=s["n_bars"]))
            elif op == "signal":
                if self.stop_event.is_set():
                    data = {"status": "skipped", "text": "the bot is stopping"}
                elif not self.ensure_attached():
                    data = {"status": "skipped", "text": "no connection to the terminal"}
                else:
                    data = self.session.execute(cmd["signal"], threshold=cmd.get("threshold", s["threshold"]),
                                                sl_mult=cmd.get("sl_mult", s["sl_mult"]),
                                                tp_mult=cmd.get("tp_mult", s["tp_mult"]),
                                                deviation=s["deviation"], magic=s["magic"],
                                                max_delay=s["max_delay"], bar_seconds=s["bar_seconds"],
                                                comment=cmd.get("comment", "ai-signal"),
                                                max_entry_deviation_atr=cmd.get("max_entry_deviation_atr"))
            else:
                raise ValueError(f"unknown command {op!r}")
            self.reply_q.put({"id": rid, "ok": True, "data": data})
        except Exception as e:
            if op == "signal":
                self.log.exception(f"Error while executing the signal: {e}")
            self.reply_q.put({"id": rid, "ok": False, "error": str(e)})
        self.send_status()

    def run(self, cmd_q):
        parent = mp.parent_process()
        last_house = 0.0
        while not self.stop_event.is_set():  # when stopping, waiting signals are not executed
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
                    self.log.warning("The main process (sync_bot.py) is gone - stopping.")
                    break
                self.housekeeping()


def worker_main(spec, settings, cmd_q, reply_q, log_q, stop_event):
    """Entry point of the process for one account (called by sync_bot.py)."""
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
    except KeyboardInterrupt:  # Ctrl+C in the console reaches this process too
        pass
    finally:
        mt5.shutdown()
        log.info("The connection to the terminal is closed.")
