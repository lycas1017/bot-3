"""
city_bot.py
-----------
"The city": scalper robots in the US stock exchange session (9:30-16:00 New York).
Every robot watches 1-minute bars and waits for a close above/below a level (VWAP, the 50 EMA or
the range of the first 15 minutes). Above the level = BUY (call), below it = SELL (put).
  - MT5 demo: gold (and indexes, if the broker has them) as CFDs, SL/TP by ATR.
  - Alpaca paper: real options on QQQ/SPY/IWM (ATM, 1 day to expiry), if .env
    has keys. Without keys the options robots run dry: a simulation with an estimated price.
  - 369 Time & Price (24 Dec, Worker369): gold, EUR/USD and GBP/USD, 02:30-16:00 New York. The signal, the stop
    and the target come from strategy_369_detector.py; the trade is held to the stop, the target or the day's end.
Every robot has a daily goal: once it gets there, it "clocks out" until tomorrow. There is also a loss
limit (for the robot and for the whole city). Everything is closed before the exchange closes.

Started by sync_bot.py (together with the AI bot) or by hand: python city_bot.py
Writes logs/city.json (the 3D city on the phone reads it), logs/city_trades.csv (every trade),
logs/city_days.json (the results by day) and logs/city_bot.log.
"""
import argparse
import csv
import json
import logging
import logging.handlers
import os
import statistics
import sys
import time
from collections import deque
from datetime import date, datetime, timedelta, timezone

import bot_reports
import config
import news_guard
import scalp_strategies as ss
from notifier import notify
from phone_status import write_json_atomic
from scalp_brokers import (AlpacaClient, EquityFeed, HttpError, Mt5Desk, alpaca_key_files, alpaca_keys,
                           import_alpaca_key_file, mask_key)
from strategy_369_detector import Feed369

log = logging.getLogger("city")

STATE_FILE = os.path.join(config.LOG_DIR, "city_state.json")
CITY_FILE = os.path.join(config.LOG_DIR, "city.json")
DAYS_FILE = os.path.join(config.LOG_DIR, "city_days.json")
TRADES_FILE = os.path.join(config.LOG_DIR, "city_trades.csv")
CONTROL_FILE = os.path.join(config.LOG_DIR, "city_control.json")
MARKETS_FILE = os.path.join(config.LOG_DIR, "city_markets.json")
FIX_FILE = os.path.join(config.LOG_DIR, "city_fix.json")  # a one-time correction that comes with an update
LOG_FILE = os.path.join(config.LOG_DIR, "city_bot.log")
BRAKE_FILE = None  # 8 Dec: the emergency brake, logs/brake.json (the AI bot reads it too); None = in config.LOG_DIR


def brake_path():
    return BRAKE_FILE or os.path.join(config.LOG_DIR, "brake.json")


INSTANCE_LOCK = "city_instance.lck"
COLORS = ["#22d3ee", "#e879f9", "#a3e635", "#fbbf24", "#a78bfa", "#f472b6", "#2dd4bf", "#fb923c", "#38bdf8",
          "#fb7185", "#facc15", "#4ade80"]
TRADE_HEADER = ["Date (New York)", "Robot", "Strategy", "Market", "Mode", "Direction", "Instrument", "Quantity",
                "Opened", "Entry price", "Closed", "Exit price", "Profit", "Profit %", "Reason"]
EXIT_TEXT = {"tp": "target (TP)", "sl": "stop (SL)", "invalid": "the setup faded", "time": "too long in the trade",
             "eod": "end of the session", "stop": "the city stopped", "server": "SL/TP at the broker",
             "gone": "closed outside the bot", "user": "from the phone", "lock": "locked profit",
             "goal": "session goal (locked)", "brake": "emergency brake (drop from the peak)",
             "battery": "the battery is running out"}
# The thoughts and signs in the city are as in the clip (short); the CSV has the fuller texts above.
EXIT_EN = {"tp": "target hit", "sl": "stop hit", "invalid": "setup faded", "time": "too long in trade",
           "eod": "closing bell", "stop": "city stopped", "server": "closed at the broker", "gone": "closed outside the bot",
           "user": "closed from the phone", "lock": "profit locked", "goal": "session goal locked",
           "brake": "drawdown brake", "battery": "battery running out"}
SIM_KINDS = ("mt5sim", "optsim")
LEGACY_EXIT_BUFFER_ATR = 0.10  # the exit of the 27 Nov version (one bar back): only for the old trades
STRAT_SHORT = {"vwap": "VWAP", "ema50": "TREND", "orb": "ORB", "f369": "369"}
MARKET_LABEL = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "EURUSD": "EUR/USD"}


def cfg(name, default):
    return getattr(config, name, default)


CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD")


def launch_export_fx():
    """10 Dec: export_fx.py in a background process, without a window; its output goes to logs/export_fx.log."""
    script = os.path.join(config.BASE_DIR, "export_fx.py")
    if not os.path.exists(script):
        log.warning("export_fx.py is not in the bot's folder.")
        return False
    import subprocess
    os.makedirs(config.LOG_DIR, exist_ok=True)
    kw = dict(cwd=config.BASE_DIR, stdin=subprocess.DEVNULL, stderr=subprocess.STDOUT, close_fds=True,
              env=dict(os.environ, PYTHONIOENCODING="utf-8"))
    if os.name == "nt":
        kw["creationflags"] = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    try:
        with open(os.path.join(config.LOG_DIR, "export_fx.log"), "w", encoding="utf-8") as out:
            subprocess.Popen([sys.executable, script, "--keep"], stdout=out, **kw)
        return True
    except OSError as e:
        log.warning(f"export_fx.py did not start: {e}")
        return False


def currency_legs(market, side):
    """10 Dec: which currencies the trade bets on. BUY EURUSD -> {"EUR": 1, "USD": -1} (euro up, dollar
    down); SELL USDJPY -> {"USD": -1, "JPY": 1}. Metals (XAUUSD) and everything else -> {}: they have
    their own groups in CITY_EXPOSURE_GROUPS."""
    m = str(market or "").upper()
    base, quote = m[:3], m[3:6]
    if not side or base not in CURRENCIES or quote not in CURRENCIES or base == quote:
        return {}
    s = 1 if side > 0 else -1
    return {base: s, quote: -s}


def fmt_money(x, cur="USD"):
    return f"{'+' if x > 0 else ''}{x:,.2f} {cur}".replace(",", " ")


def usd(x, cur="USD"):
    """+$1,016 / -$263 (whole dollars, as in the clip)."""
    x = float(x or 0.0)
    sign = "+" if x > 0.5 else "-" if x < -0.5 else ""
    return f"{sign}${abs(x):,.0f}" if cur == "USD" else f"{sign}{abs(x):,.0f} {cur}"


def arrow(side):
    return "▲" if side > 0 else "▼"


def span_text(secs):
    """2d 19h / 5h 05m / 12m"""
    m = max(0, int(secs // 60))
    d, h, mm = m // 1440, m % 1440 // 60, m % 60
    return f"{d}d {h}h" if d else f"{h}h {mm:02d}m" if h else f"{mm}m"


def local_day_hhmm(ts):
    """Sat 15:18 (the computer's time)"""
    return datetime.fromtimestamp(ts).strftime("%a %H:%M")


def default_power():
    from trading_core import power_status
    return power_status()


def local_hhmm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def fmt_px(x):
    """Price for the descriptions: 2 decimals (gold, stocks), 5 for currencies."""
    if x is None:
        return "-"
    x = float(x)
    return f"{x:.2f}" if abs(x) >= 20 else f"{x:.3f}" if abs(x) >= 5 else f"{x:.5f}"


def et_hhmm(ts):
    """New York time as in the clip (9:35 ET); Windows has no %-H, so it is done by hand."""
    d = ss.to_et(datetime.fromtimestamp(ts, tz=timezone.utc))
    return f"{d.hour}:{d.minute:02d} ET"


def default_workers():
    return list(cfg("CITY_WORKERS", []))


# ---------- one robot ----------
class Worker:
    scalper = True          # up to 45 min in a trade, trailing stop, exit when the setup is gone (not for 369)
    separate_test = False   # its simulated trades do not block those of the other robots, and vice versa (369)

    def __init__(self, spec, index, engine):
        self.spec, self.engine = spec, engine
        self.name = spec["name"]
        self.id = spec.get("id") or "".join(c if c.isalnum() else "-" for c in self.name.lower()).strip("-")
        self.strategy = spec["strategy"]
        self.broker = spec["broker"]  # "mt5" | "options"
        self.magic = spec.get("magic")
        self.optional = bool(spec.get("optional"))
        self.color = spec.get("color") or COLORS[index % len(COLORS)]
        self.underlying = spec.get("underlying")
        self.base_sessions = tuple(spec.get("sessions") or ("asia", "us"))  # 10 Dec: from config.py
        self.symbol = None
        self.missing = False
        self.reading = ss.Reading()
        self.thoughts = deque(maxlen=14)
        self.status, self.status_text = "init", ""
        self.error = ""
        self.paused = False
        self.retry_at = 0.0  # after a rejected order: no new attempt before this time
        self._charge_prev, self._peak, self._intro_day = 0.0, 0.0, None
        self.reset_day(None)

    def word(self, side):
        if self.broker == "options":
            return "CALL" if side > 0 else "PUT"
        return "BUY" if side > 0 else "SELL"

    def level_text(self, side):
        if self.strategy == "orb":
            return "range high" if side > 0 else "range low"
        return self.reading.level_name or STRAT_SHORT.get(self.strategy, self.strategy)

    @property
    def market(self):
        return self.underlying or self.symbol or (self.spec.get("symbols") or ["?"])[0]

    @property
    def asia(self):
        """The gold robots also trade in the Asian session (Tokyo 09:00 - Hong Kong 16:00), 4 Dec."""
        return (self.broker == "mt5" and bool(self.spec.get("gold") or self.spec.get("asia"))
                and "asia" in self.sessions and bool(cfg("CITY_GOLD_ASIA", True)))

    @property
    def london(self):
        """8 Dec (24/5): the MT5 robots also trade in the London session (10:00 - 16:30 in Sofia)."""
        return self.broker == "mt5" and "london" in self.sessions and bool(cfg("CITY_LONDON", True))

    @property
    def sessions(self):
        """4 Dec: which sessions the robot trades in ("asia", "london", "us"); "asia" and "us" by default."""
        return tuple(self.spec.get("sessions") or ("asia", "us"))

    def sessions_text(self):
        names = {"asia": "Asia", "london": "London", "us": "New York", "f369": "London + New York"}
        return " + ".join(names.get(k, k) for k in self.sessions)

    @staticmethod
    def orb_key(side, kind):
        """The day's breakout: separate for every session (Asian, London, US; the old records are just the side)."""
        return f"{kind}{side}" if kind in ("asia", "london") else side

    # ---------- day ----------
    def reset_day(self, day):
        self.day = day
        self.realized, self.trades, self.wins, self.losses = 0.0, 0, 0, 0  # real trades only
        self.risk_baseline = 0.0  # changes only when the daily City stop is explicitly resumed
        self.history = []
        # 4 Dec: the test (simulated) trades are separate: they do not count in the result, the account or the limits.
        self.test = {"pnl": 0.0, "trades": 0, "wins": 0, "losses": 0}
        self.test_history = []
        self.clocked_out = None
        self.orb_done = []
        self.last_bar = 0
        self.last_exit = 0.0
        self.pos = getattr(self, "pos", None)
        self.thoughts.clear()  # yesterday's thoughts no longer apply: their times would look like today's

    def load(self, st):
        if not st:
            return
        self.day = date.fromisoformat(st["day"]) if st.get("day") else None
        for k in ("realized", "trades", "wins", "losses", "history", "clocked_out", "orb_done", "last_bar", "last_exit",
                  "pos", "risk_baseline"):
            if k in st:
                setattr(self, k, st[k])
        for th in (st.get("thoughts") or [])[-self.thoughts.maxlen:]:
            if isinstance(th, dict) and th.get("text"):
                self.thoughts.append(th)
        if isinstance(st.get("test"), dict):
            self.test.update({k: st["test"][k] for k in self.test if isinstance(st["test"].get(k), (int, float))})
        self.test_history = [h for h in (st.get("test_history") or []) if isinstance(h, dict)]
        # An older file: the simulated trades were mixed with the real ones. (The old trades repaired from the
        # bars by the versions up to 1 Dec, marked "fixed", stay where they are.)
        moved = [h for h in (self.history or []) if h.get("kind") in SIM_KINDS and not h.get("fixed")]
        if moved:
            self.history = [h for h in self.history if not (h.get("kind") in SIM_KINDS and not h.get("fixed"))]
            for h in moved:
                pnl = float(h.get("pnl") or 0.0)
                self.realized = round(self.realized - pnl, 2)
                self.trades = max(0, self.trades - 1)
                self.test["pnl"] = round(self.test["pnl"] + pnl, 2)
                self.test["trades"] += 1
                if pnl > 0:
                    self.wins, self.test["wins"] = max(0, self.wins - 1), self.test["wins"] + 1
                else:
                    self.losses, self.test["losses"] = max(0, self.losses - 1), self.test["losses"] + 1
            self.test_history = (self.test_history + moved)[-60:]

    @staticmethod
    def exit_thought(pnl, why, cur):
        """The thought at closing (and when it is restored after a restart): text and kind."""
        if why in ("tp", "lock") and pnl >= 0:
            return f"profit locked {usd(pnl, cur)}", "win"
        if why == "sl":
            return f"stopped out {usd(pnl, cur)}", "loss"
        return f"{EXIT_EN.get(why, why)}, closed {usd(pnl, cur)}", "win" if pnl >= 0 else "loss"

    def seed_thoughts(self):
        """A restart without saved thoughts (an older file): the thoughts are rebuilt from the robot's trades today,
        so that the room is not empty. Only from the history: it is the repaired one, the old events may not be."""
        cur = self.engine.currency(self.broker)
        out = []
        for h in self.history:
            side, qty, entry = h.get("side") or 0, h.get("qty"), h.get("entry")
            if h.get("opened") and entry is not None:
                q = f" ×{qty}" if qty not in (None, "") else ""
                out.append({"t": int(h["opened"]), "text": f"{arrow(side)} {self.word(side)}{q} @ {float(entry):.2f}",
                            "kind": "fire"})
            if h.get("t"):
                text, kind = self.exit_thought(float(h.get("pnl") or 0.0), h.get("why"), cur)
                if h.get("fixed") is True:
                    text += " · recounted on the candles"
                out.append({"t": int(h["t"]), "text": text, "kind": kind})
        last = max((x["t"] for x in out), default=0)
        if last and self.clocked_out == "goal":
            out.append({"t": last, "text": f"daily goal {usd(self.realized, cur)} · clocked out", "kind": "goal"})
        elif last and self.clocked_out == "max_loss":
            out.append({"t": last, "text": f"daily loss limit {usd(self.realized, cur)} · done for today", "kind": "stop"})
        out.sort(key=lambda x: x["t"])
        self.thoughts.extend(out[-self.thoughts.maxlen:])

    def dump(self):
        return {"day": self.day.isoformat() if self.day else None, "realized": self.realized,
                "risk_baseline": self.risk_baseline, "trades": self.trades,
                "wins": self.wins, "losses": self.losses, "history": self.history[-40:],
                "clocked_out": self.clocked_out, "orb_done": self.orb_done, "last_bar": self.last_bar,
                "last_exit": self.last_exit, "pos": self.pos, "thoughts": list(self.thoughts),
                "test": self.test, "test_history": self.test_history[-60:]}

    # ---------- money ----------
    def goal_and_limit(self):
        eq = self.engine.day_equity(self.broker)
        if self.broker == "options":
            g, m = cfg("CITY_OPTION_GOAL_PERCENT", 0.5), cfg("CITY_OPTION_MAX_LOSS_PERCENT", 0.8)
        else:
            g, m = cfg("CITY_GOAL_PERCENT", 0.3), cfg("CITY_MAX_LOSS_PERCENT", 0.5)
        return round(eq * g / 100, 2), round(eq * m / 100, 2)

    def verdict_pnl(self):
        """The result by which the robot finishes for the day (goal / loss limit). If it traded live today
        (or can trade live now), only the real trades count: the ones simulated while Algo Trading was
        off do not stop it (on 3 Dec at 19:57 GOLD TREND finished because of a simulated profit of +1443 USD).
        A simulation-only robot (USTEC / US500 on MetaQuotes-Demo): all trades, as before."""
        if self.history or self.live:
            return round(self.realized - self.risk_baseline, 2)
        return self.test["pnl"]  # a test-only robot: the test trades stop it, as before

    def day_trades(self):
        """The number of trades for the CITY_MAX_TRADES limit: the real ones (test ones only for a test-only robot)."""
        return self.trades if (self.history or self.live) else self.test["trades"]

    def recheck_clock_out(self, now):
        """The robot has finished for the day (goal, loss limit or number of trades), and the limits in config.py were
        raised afterwards (the evening of 3 Dec, with the same day in the state): if today's result no longer
        reaches them, the robot goes back to work. With the same limits nothing changes."""
        goal, max_loss = self.goal_and_limit()
        verdict = ss.day_verdict(self.verdict_pnl(), goal, max_loss) or (
            "max_trades" if self.day_trades() >= cfg("CITY_MAX_TRADES", 6) else None)
        if verdict is not None:
            return False
        old, self.clocked_out = self.clocked_out, None
        self.think("new daily limits · back to work", now, "info")
        log.info(f"{self.name}: with the new daily limits the robot goes back to work (it had finished: {old}).")
        self.engine.dirty = True
        return True

    def unrealized(self):
        """The open profit of the REAL position (the test one is not in the account)."""
        p = self.pos or {}
        return 0.0 if p.get("kind") in SIM_KINDS else float(p.get("pnl") or 0.0)

    def test_unrealized(self):
        p = self.pos or {}
        return float(p.get("pnl") or 0.0) if p.get("kind") in SIM_KINDS else 0.0

    def entry_reason(self, side):
        """Why the robot enters (for the trade's description)."""
        r = self.reading
        if self.strategy == "orb":
            edge = r.or_hi if side > 0 else r.or_lo
            return (f"breakout {'up' if side > 0 else 'down'}: 1-min close {fmt_px(r.close)} "
                    f"{'above' if side > 0 else 'below'} the opening range {fmt_px(edge)}")
        return (f"1-min close {fmt_px(r.close)} crossed {'above' if side > 0 else 'below'} "
                f"{r.level_name or STRAT_SHORT.get(self.strategy, self.strategy)} {fmt_px(r.level)}")

    def describe(self, p, exit_px, pnl, why):
        """The description of the closed trade: what, why it entered, how it exited, how much, where."""
        opt = p["kind"] in ("option", "optsim")
        if opt:
            what = f"{'CALL' if p['side'] > 0 else 'PUT'} x{p.get('qty')} {p.get('contract') or self.underlying}"
        else:
            what = f"{'BUY' if p['side'] > 0 else 'SELL'} {p.get('lot')} lot {p.get('symbol') or self.symbol}"
        where = ("TEST: simulation, not sent to the broker" if p["kind"] in SIM_KINDS else
                 "Alpaca paper" if opt else "MT5 demo")
        why_in = p.get("why_in") or f"{STRAT_SHORT.get(self.strategy, self.strategy)} signal"
        fp = (lambda v: "-" if v is None else f"{float(v):.2f}") if opt else fmt_px  # options: the contract's price
        return (f"{what} @ {fp(p.get('entry'))} -> {fp(exit_px)} · {EXIT_EN.get(why, why)} · "
                f"{usd(pnl, self.engine.currency(self.broker))} · in: {why_in} · {where}")

    @property
    def live(self):
        # City signals that are not approved stay in shadow simulation. An empty allowlist is fail-closed.
        if self.broker == "mt5" and self.id not in set(cfg("CITY_LIVE_ALLOWLIST", []) or []):
            return False
        if self.engine.live_reason(self.broker):
            return False
        return not (self.broker == "mt5" and self.engine.symbol_block(self))

    def options_market_open(self, now):
        """10 Dec: Alpaca accepts option orders only during regular hours (9:30-16:00 in New York, with the
        holidays and short days from the calendar). Without a calendar we stop nothing: the broker will refuse."""
        try:
            return ss.market_clock(now, self.engine.calendar or None).state == "open"
        except Exception:  # noqa: BLE001
            return True

    def think(self, text, now=None, kind="info"):
        if text and (not self.thoughts or self.thoughts[-1]["text"] != text):
            self.thoughts.append({"t": int(now or self.engine.now()), "text": text, "kind": kind})

    # ---------- what it sees ----------
    def read(self, bars, sess, now):
        """The last closed bar through the strategy's eyes."""
        return ss.read_market(self.strategy, bars, sess, now, break_atr=cfg("CITY_BREAK_ATR", 0.05),
                              or_minutes=cfg("CITY_OR_MINUTES", 15))

    replay_read = read  # when going through missed bars (replay)

    # ---------- the main loop ----------
    def step(self, now, clock):
        if self.missing:
            self.status, self.status_text = "missing", "market not offered by this broker"
            return
        if self.broker == "options" and not cfg("CITY_ALLOW_PAPER_OPTIONS", False):
            self.status, self.status_text = "off", "Alpaca paper disabled · only MT5 demo orders are enabled"
            return
        if self.pos and self.pos.get("kind") in SIM_KINDS and not cfg("CITY_ALLOW_SIMULATION", False):
            self.pos = None
            self.engine.dirty = True
            self.think("old virtual position discarded · simulation is disabled", now, "warn")
        gap_from = None
        if self.pos and self.pos.get("kind") in SIM_KINDS:
            # How long has the position not been watched (the computer was asleep/off)?
            seen = self.pos.get("seen") or max(self.pos["opened"], (self.last_bar + 60) if self.last_bar else 0)
            if now - seen > cfg("CITY_GAP_SECONDS", 120):
                gap_from = seen
        if self.broker == "mt5" and not self.engine.live_reason("mt5"):
            blk = self.engine.symbol_block(self)
            if blk:
                self.engine.note_block(self, blk, now)
        bars = self.engine.bars_for(self)
        sess = clock.today
        self.reading = self.read(bars, sess, now)
        self.bars_tail = ss.closed_bars(bars, now)[-90:]
        new_bar = bool(self.reading.t) and self.reading.t != self.last_bar
        if new_bar:
            self.last_bar = self.reading.t
            if sess.trading and sess.open_ts <= now < sess.close_ts and not self.clocked_out:
                self.reflect(now)
        if not self.pos and self.clocked_out in ("goal", "max_loss", "max_trades"):
            self.recheck_clock_out(now)
        if self.pos:
            if gap_from is not None and not self.catch_up(now, clock, gap_from):
                self.update_status(now, clock)
                return  # the bars for the missed time are not there yet: we do not close at today's price
            if self.pos and now >= self.pos.get("retry_at", 0):
                try:
                    self.manage(now, clock, new_bar)
                except HttpError as e:
                    if self.pos:
                        self.pos["retry_at"] = now + 30
                    self.think(f"broker not responding ({e.text}), retry in 30 s", now, "warn")
                    log.warning(f"{self.name}: {e}")
        elif new_bar and self.reading.signal:
            self.try_enter(now, clock)
        self.update_status(now, clock)

    def reflect(self, now):
        """Thoughts as in the clip: 'setup forming' when the signal is building up, 'setup faded,
        standing down' when the charge drops without a shot. No stream of notes every minute."""
        r = self.reading
        if self._intro_day != self.day and r.atr:
            self._intro_day = self.day
            self.think(f"on shift · {STRAT_SHORT.get(self.strategy, self.strategy)} on "
                       f"{MARKET_LABEL.get(self.market, self.market)}", now, "info")
        c = r.charge or 0.0
        if self.pos or r.signal:
            self._charge_prev, self._peak = c, 0.0
            return
        if r.ready_side and c >= 0.5 > self._charge_prev:
            d = abs(r.dist_atr) if r.dist_atr is not None else 0.0
            self.think(f"setup forming: {arrow(r.ready_side)} {self.word(r.ready_side)} at "
                       f"{self.level_text(r.ready_side)}, {d:.2f} ATR away", now, "setup")
        if c >= 0.75:
            self._peak = max(self._peak, c)
        elif c < 0.3:
            if self._peak >= 0.75:
                self.think("setup faded, standing down", now, "fade")
            self._peak = 0.0
        self._charge_prev = c

    def update_status(self, now, clock):
        r = self.reading
        if self.error:
            self.status, self.status_text = "error", self.error
        elif self.pos:
            p = self.pos
            self.status = "in_trade"
            self.status_text = (f"{arrow(p['side'])} {self.word(p['side'])} for "
                                f"{STRAT_SHORT.get(self.strategy, self.strategy)} · open {usd(p.get('pnl'))}")
        elif self.clocked_out == "goal":
            self.status, self.status_text = "clocked_out", "daily goal hit · clocked out"
        elif self.clocked_out:
            self.status, self.status_text = "stopped", {"max_loss": "done: daily loss limit",
                                                        "max_trades": "done: trade limit for today",
                                                        "city": "done: city loss limit"}.get(
                self.clocked_out, "done for today")
        elif self.paused:
            self.status, self.status_text = "off", ("benched: it was losing · turn it on from the phone"
                                                    if self.id in self.engine.benched else "paused from the phone")
        elif not self.engine.broker_ok(self.broker):
            self.status, self.status_text = "offline", "no data from the broker"
        elif clock.today.kind not in self.sessions:
            self.status, self.status_text = "closed", ("trades only in the Asian session" if self.sessions == ("asia",)
                                                       else f"trades in {self.sessions_text()}")
        elif clock.state == "closed":
            self.status, self.status_text = "closed", f"market closed{f' ({clock.today.holiday})' if clock.today.holiday else ''}"
        elif clock.state == "pre" and clock.today.kind == "asia":
            self.status, self.status_text = "pre", f"Asia (Tokyo) opens at {local_hhmm(clock.today.open_ts)}"
        elif clock.state == "pre" and clock.today.kind == "london":
            self.status, self.status_text = "pre", f"London opens at {local_hhmm(clock.today.open_ts)}"
        elif clock.state == "pre":
            self.status, self.status_text = "pre", f"opens at {et_hhmm(clock.today.open_ts)}"
        elif clock.state == "after" and clock.today.kind == "asia":
            self.status, self.status_text = "closed", ("Asia session over · next: London" if self.london
                                                       else "Asia session over · next: New York")
        elif clock.state == "after" and clock.today.kind == "london":
            self.status, self.status_text = "closed", "London session over · next: New York"
        elif clock.state == "after":
            self.status, self.status_text = "closed", f"session over · opens {et_hhmm(clock.next_open_ts)}"
        else:
            self.status, self.status_text = self.idle_status(r)

    def idle_status(self, r):
        """In a session, without a trade: what it is waiting for."""
        if r.atr is None or (r.level is None and self.strategy != "orb"):
            return "warming", "warming up indicators"
        if r.charge >= 0.5 and r.ready_side:
            return ("ready" if r.charge >= 0.75 else "scanning",
                    f"charging {arrow(r.ready_side)} {self.word(r.ready_side)} {r.charge * 100:.0f}%")
        return "scanning", "watching"

    # ---------- entry ----------
    def may_enter(self, sess, now):
        """Time for an entry: after the first minutes and not right before the end of the session."""
        return ss.entry_window(self.strategy, sess, now, start_after_min=cfg("CITY_START_AFTER_MINUTES", 5),
                               or_minutes=cfg("CITY_OR_MINUTES", 15),
                               stop_before_close_min=cfg("CITY_STOP_ENTRIES_BEFORE_CLOSE", 30))[0]

    def stop_and_target(self, side, entry, spread):
        """The distances from the entry to the stop and to the target."""
        a = self.reading.atr
        return max(cfg("CITY_SL_ATR", 1.5) * a, 4 * spread), cfg("CITY_TP_ATR", 2.5) * a

    def try_enter(self, now, clock):
        r, sess = self.reading, clock.today
        side = r.signal
        word = f"{arrow(side)} {self.word(side)}"
        start_min = cfg("CITY_OR_MINUTES", 15) if self.strategy == "orb" else cfg("CITY_START_AFTER_MINUTES", 5)
        ok = self.may_enter(sess, now)
        reason = None
        if sess.kind not in self.sessions:
            reason = "this robot trades only in Asia" if self.sessions == ("asia",) else "not in this session"
        elif not ok:
            reason = ("market not open" if not sess.trading or now < sess.open_ts else
                      f"entries start at {(local_hhmm if sess.kind in ('asia', 'london') else et_hhmm)(sess.open_ts + start_min * 60)}"
                      if now < sess.open_ts + start_min * 60 else "no new trades near the close")
        elif self.paused:
            reason = "paused from the phone"
        elif not self.live and not cfg("CITY_ALLOW_SIMULATION", False):
            reason = (self.engine.live_reason(self.broker) or self.engine.symbol_block(self)
                      or "simulation is disabled")
        elif self.clocked_out:
            reason = "done for today"
        elif self.day_trades() >= cfg("CITY_MAX_TRADES", 6):
            reason = "trade limit for today"
        elif now - self.last_exit < cfg("CITY_COOLDOWN_MINUTES", 3) * 60:
            reason = "cooling down after the last trade"
        elif now < self.retry_at:
            reason = f"the broker rejected the last order, next try at {et_hhmm(self.retry_at)}"
        elif self.strategy == "orb" and self.orb_key(side, sess.kind) in self.orb_done:
            reason = "this breakout was already traded"
        elif self.engine.halted.get(self.broker):
            reason = "city loss limit hit"
        elif self.engine.session_lock:
            reason = self.engine.session_lock_text()
        elif self.live and self.engine.brake_tripped(self.broker):  # 24 Dec: the simulation does not touch the account
            reason = "drawdown brake: paused until you tap Resume on the phone"
        elif self.engine.battery_hold:
            reason = "battery almost empty: no new trades until the charger is in"
        elif not self.engine.broker_ok(self.broker):
            reason = "broker offline"
        elif (news := self.engine.news.reason(now, self.market)):
            reason = news  # 8 Dec: a pause around important news
        elif (self.live or not self.separate_test) and (crowd := self.engine.exposure_block(self, side)):
            reason = crowd  # 8 Dec: no stacking in related markets
        self._peak = 0.0
        if reason:
            if reason not in ("done for today", "paused from the phone", "trade limit for today",
                              "this robot trades only in Asia", "not in this session"):
                self.think(f"{word} signal skipped: {reason}", now, "skip")  # robots that have finished keep quiet
            return
        try:
            if self.broker == "mt5":
                self.enter_mt5(now, side, word, sess.kind)
            else:
                self.enter_option(now, side, word, clock)
        except HttpError as e:
            self.think(f"order rejected: {e.text}", now, "warn")
            log.warning(f"{self.name}: the order did not go through ({e}).")

    def _ref(self, side):
        """ORB: the boundary that was broken (for 'setup faded'); VWAP/EMA follow their level."""
        r = self.reading
        if self.strategy == "orb":
            return r.or_hi if side > 0 else r.or_lo
        return None

    def enter_mt5(self, now, side, word, sess_kind="us"):
        desk, r = self.engine.mt5, self.reading
        bid, ask = desk.quote(self.symbol)
        if bid is None:
            self.think("no price from MT5, skipping", now, "skip")
            return
        spread = ask - bid
        sl, tp = self.stop_and_target(side, ask if side > 0 else bid, spread)
        if sl <= 0 or sl < 4 * spread:
            self.think(f"{word} signal skipped: the stop is too close for this spread", now, "skip")
            return
        typical = self.engine.typical_spread(self.symbol)
        if typical and spread > cfg("CITY_MAX_SPREAD_MULTIPLE", 3.0) * typical:
            self.think(f"{word} signal skipped: spread {spread / typical:.1f}x normal", now, "skip")
            return
        if tp <= 0 or spread / tp > cfg("CITY_MAX_COST_SHARE", 0.15):
            self.think(f"{word} signal skipped: spread eats the target", now, "skip")
            return
        lot = desk.lot_for_risk(self.symbol, sl, cfg("CITY_RISK_PERCENT", 0.25))
        target = cfg("CITY_TRADE_TARGET_USD", 0)
        if lot > 0 and target > 0:  # 4 Dec: small trades, the TP brings about target (never above the risk)
            lot = min(lot, desk.lot_for_target(self.symbol, tp, target))
        # 8 Dec: the funds in MT5 (QQQM, VOO, IWM) have no leverage (margin = the full value), so the robot
        # can have its own cap, "max_margin_percent" (otherwise 5% of the balance = 19 shares and trades of $2 each).
        cap_pct = self.spec.get("max_margin_percent", cfg("CITY_MAX_MARGIN_PERCENT", 0))
        cap = desk.lot_for_margin(self.symbol, side, cap_pct) if lot > 0 else None
        if cap is not None:  # 4 Dec: low leverage, the trade's margin is at most this % of the balance
            lot = min(lot, cap)
        if lot <= 0:
            self.think("lot below the minimum for this risk, skipping", now, "skip")
            return
        entry = ask if side > 0 else bid
        pos = {"kind": "mt5sim", "symbol": self.symbol, "side": side, "lot": lot, "entry": entry, "opened": now,
               "sl": entry - sl if side > 0 else entry + sl, "tp": entry + tp if side > 0 else entry - tp,
               "mpp": desk.money_per_price(self.symbol), "now": entry, "pnl": 0.0, "atr": r.atr, "spread": spread,
               "best": entry, "ref": self._ref(side), "seen": now, "u_entry": entry, "sess": sess_kind,
               "why_in": self.entry_reason(side)}
        if self.live:
            if self.engine.brake_tripped(self.broker):  # second check, right before the order
                return
            blk = desk.trade_block(self.symbol, side)
            if blk:
                self.think(f"{word} signal skipped: {blk}", now, "skip")
                return
            from trading_core import account_lock
            with account_lock(desk.account_key, timeout=10):
                res = desk.open(self.symbol, side, lot, sl, tp, self.magic, f"city {self.name}")
            if res.get("status") != "done":
                why = desk.note_reject(self.symbol, res.get("retcode"))
                if why and getattr(desk, "one_side_block", lambda s: 0)(self.symbol) == side:
                    # 8 Dec: the broker refuses only this direction (e.g. shorting a fund): no test trade,
                    # the other direction stays real
                    self.think(f"{word} signal skipped: {why} · {'BUY' if side < 0 else 'SELL'} trades stay real",
                               now, "skip")
                    return
                if not why:  # another refusal (stops, money, closed market): a new attempt in a few minutes
                    self.retry_at = now + cfg("CITY_REJECT_RETRY_MINUTES", 5) * 60
                    self.think(f"order failed: {res.get('text', '')} · next try at {et_hhmm(self.retry_at)}", now,
                               "warn")
                    return
                self.engine.note_block(self, why, now)
                if not cfg("CITY_ALLOW_SIMULATION", False):
                    self.think(f"{why} · waiting for MT5 demo trading; no simulation", now, "warn")
                    return
            else:
                p = next((p for p in desk.positions(self.magic) or [] if p.ticket == res.get("ticket")), None)
                pos.update(kind="mt5", ticket=res.get("ticket"), lot=res.get("lot", lot))
                if p is not None:
                    pos.update(entry=float(p.price_open), sl=float(p.sl), tp=float(p.tp), now=float(p.price_current))
                    pos.update(best=pos["entry"], u_entry=pos["entry"])
        self.pos = pos
        test = pos["kind"] in SIM_KINDS
        tag = "TEST " if test else ""
        extra = {"act": "test_open"} if test else {}
        self.engine.event(f"{self.name} {tag}{word} {pos['lot']} lot @ {fmt_px(pos['entry'])}"
                          + (" · simulation" if test else ""), "info" if test else "open", self, side=side,
                          qty=pos["lot"], px=pos["entry"], **extra)
        self.think(f"{tag}FIRE {word} {pos['lot']} lot @ {fmt_px(pos['entry'])} (SL {fmt_px(pos['sl'])} · "
                   f"TP {fmt_px(pos['tp'])}) · {pos.get('why_in', '')}", now, "fire")
        log.info(f"{self.name}: {word} {pos['lot']} {self.symbol} @ {pos['entry']} SL {pos['sl']} TP {pos['tp']} "
                 f"({'demo' if pos['kind'] == 'mt5' else 'simulation'})")

    def enter_option(self, now, side, word, clock):
        eng = self.engine
        kind = "C" if side > 0 else "P"
        spot = eng.last_price(self)
        dte = int(cfg("CITY_OPTION_DTE", 1))
        expiry = ss.next_trading_day(clock.today.day, dte, eng.calendar) if dte > 0 else clock.today.day
        budget = eng.day_equity("options") * cfg("CITY_OPTION_BUDGET_PERCENT", 2.0) / 100
        client = eng.alpaca_client()
        if self.live and client is not None:
            if not self.options_market_open(now):  # 10 Dec: outside exchange hours Alpaca refuses
                self.think(f"{word} signal skipped: the options market is closed", now, "skip")
                return
            width = max(5.0, spot * 0.015)
            c = ss.pick_contract(client.contracts(self.underlying, kind, expiry, expiry + timedelta(days=10),
                                                  spot - width, spot + width), spot, kind, expiry)
            if c is None:
                self.think(f"{word} signal skipped: no contract (expiry from {expiry})", now, "skip")
                return
            bid, ask = client.option_quote(c["symbol"])
            if not ask:
                self.think(f"{word} signal skipped: no quote for {c['symbol']}", now, "skip")
                return
            if bid and (ask - bid) / ((ask + bid) / 2) > cfg("CITY_OPTION_MAX_SPREAD", 0.15):
                self.think(f"{word} signal skipped: option spread too wide ({bid:.2f}/{ask:.2f})", now, "skip")
                return
            qty = ss.option_qty(budget, ask)
            if qty < 1:
                self.think(f"{word} signal skipped: contract {ask:.2f} is over the budget ${budget:,.0f}", now, "skip")
                return
            order = client.submit(c["symbol"], qty, "buy", limit=round(ask, 2), client_id=f"city-{self.id}-{int(now)}")
            self.pos = {"kind": "option", "contract": c["symbol"], "side": side, "qty": qty, "entry": ask,
                        "limit": ask, "order_id": order.get("id"), "state": "pending", "opened": now,
                        "strike": float(c["strike_price"]), "expiry": str(c["expiration_date"]), "now": ask, "pnl": 0.0,
                        "spot": spot, "u_entry": spot, "best_ret": 0.0, "ref": self._ref(side), "seen": now,
                        "why_in": self.entry_reason(side)}
            self.think(f"FIRE {word} ×{qty} @ {ask:.2f} ({self.underlying} {spot:.2f}) · waiting for the fill", now,
                       "fire")
            log.info(f"{self.name}: order {qty} x {c['symbol']} @ {ask} (Alpaca paper)")
            return
        strike = float(round(spot))
        years = ss.years_to_expiry(now, expiry, eng.calendar)
        sigma = cfg("CITY_OPTION_SIGMA", {}).get(self.underlying, 0.22)
        ask = round(ss.bs_price(kind, spot, strike, years, sigma) * 1.02 + 0.01, 2)
        qty = ss.option_qty(budget, ask)
        if qty < 1:
            self.think(f"{word} signal skipped: price {ask:.2f} is over the budget", now, "skip")
            return
        self.pos = {"kind": "optsim", "contract": ss.occ_symbol(self.underlying, expiry, kind, strike), "side": side,
                    "qty": qty, "entry": ask, "opened": now, "strike": strike, "expiry": expiry.isoformat(),
                    "sigma": sigma, "now": ask, "pnl": 0.0, "spot": spot, "state": "open", "u_entry": spot,
                    "best_ret": 0.0, "ref": self._ref(side), "seen": now, "why_in": self.entry_reason(side)}
        self.engine.event(f"{self.name} TEST bought {qty} {self.word(side)} @ {ask:.2f} · simulation", "info", self,
                          side=side, qty=qty, px=ask, act="test_open")
        self.think(f"FIRE {word} ×{qty} @ {ask:.2f} ({self.underlying} {spot:.2f})", now, "fire")
        log.info(f"{self.name}: {word} {qty} x {self.pos['contract']} @ {ask} (simulation)")

    # ---------- managing the trade ----------
    def lock_mt5(self, p, fav):
        """Locks the profit (MT5): after +CITY_LOCK_ATR ATR the stop moves past the entry and then
        trails CITY_TRAIL_ATR ATR behind the best price. It only moves in the trade's favour."""
        a, s = p.get("atr"), p["side"]
        if not a or not self.scalper:
            return
        best = p.get("best", p["entry"])
        best = max(best, fav) if s > 0 else min(best, fav)
        p["best"] = best
        if (best - p["entry"]) * s < cfg("CITY_LOCK_ATR", 1.0) * a:
            return
        keep, trail = cfg("CITY_LOCK_KEEP_ATR", 0.1) * a, cfg("CITY_TRAIL_ATR", 1.0) * a
        if s > 0:
            p["lock"] = max(p.get("lock") or -1e18, p["entry"] + keep, best - trail)
        else:
            p["lock"] = min(p.get("lock") or 1e18, p["entry"] - keep, best + trail)

    def lock_option(self, p, ret):
        """Options: after a +CITY_OPTION_LOCK profit the lower limit becomes +CITY_OPTION_LOCK_KEEP and then
        trails CITY_OPTION_TRAIL below the best result."""
        best = max(p.get("best_ret") or 0.0, ret)
        p["best_ret"] = best
        if best >= cfg("CITY_OPTION_LOCK", 0.12):
            floor = max(cfg("CITY_OPTION_LOCK_KEEP", 0.02), best - cfg("CITY_OPTION_TRAIL", 0.10))
            p["floor"] = max(p["floor"] if p.get("floor") is not None else -1.0, floor)

    def exit_reason(self, now, clock, new_bar, p=None, legacy=False):
        """legacy=True: the rules of the 27 Nov version (no locking, exit on one bar back
        by 0.10 ATR), for recalculating the trades it opened."""
        p, sess = p or self.pos, clock.today
        if p.get("sess") in ("asia", "london") and sess.kind != p.get("sess"):
            sess = self.engine.kind_clock(p["sess"], now).today  # an Asian/London trade: the end of its own session applies
        opened_day = ss.session_day(p["opened"], sess.kind)
        if sess.trading and now >= sess.open_ts:
            # Everything is closed before the close; a position from an earlier day, right at the open.
            if opened_day != sess.day or now >= sess.close_ts - cfg("CITY_FLAT_BEFORE_CLOSE", 5) * 60:
                return "eod"
        if self.engine.halted.get(self.broker):
            return "stop"
        if p.get("flatten") == "goal":
            return "goal"  # 4 Dec: the session reached its goal, the profit is taken
        if p.get("flatten") in ("brake", "battery"):
            return p["flatten"]  # 8 Dec: the emergency brake / the battery is running out
        if p.get("flatten"):
            return "user"
        if p["kind"] in ("option", "optsim") and p.get("entry"):
            ret = (p["now"] - p["entry"]) / p["entry"]
            if not legacy:
                self.lock_option(p, ret)
            if ret >= cfg("CITY_OPTION_TP", 0.25):
                return "tp"
            if ret <= -cfg("CITY_OPTION_SL", 0.20):
                return "sl"
            if p.get("floor") is not None and ret <= p["floor"]:
                return "lock"
        if not self.scalper:
            return None
        if now - p["opened"] >= cfg("CITY_MAX_HOLD_MINUTES", 45) * 60:
            return "time"
        if legacy:
            return "invalid" if new_bar and ss.invalidated(self.reading, p["side"], LEGACY_EXIT_BUFFER_ATR) else None
        # "Setup faded": several closes in a row on the wrong side and at least a few minutes in the trade
        # (one 1-min bar back is noise: that is how trades were lost within a minute).
        if (new_bar and now - p["opened"] >= cfg("CITY_MIN_HOLD_MINUTES", 5) * 60
                and ss.setup_faded(self.reading, p["side"], buffer_atr=cfg("CITY_FADE_BUFFER_ATR", 0.25),
                                   bars_needed=int(cfg("CITY_FADE_BARS", 3)), ref=p.get("ref"))):
            return "invalid"
        return None

    def manage(self, now, clock, new_bar):
        kind = self.pos["kind"]
        if kind == "mt5":
            self.manage_mt5(now, clock, new_bar)
        elif kind == "mt5sim":
            self.manage_mt5sim(now, clock, new_bar)
        elif kind == "option":
            self.manage_option(now, clock, new_bar)
        else:
            self.manage_optsim(now, clock, new_bar)

    @staticmethod
    def mt5_pnl(p, px):
        return round((px - p["entry"]) * p["side"] * p["mpp"] * p["lot"], 2)

    def mt5sim_hits(self, p, op, adverse, fav, legacy=False):
        """SL / locked profit / TP for a simulated MT5 position when the price moves op -> adverse -> fav.
        If one bar holds both the stop and the target, the stop is taken as first (the stricter choice).
        -> (reason, exit price) or (None, None)."""
        s = p["side"]
        stops = [x for x in (p.get("sl"), p.get("lock")) if x]
        stop = (max(stops) if s > 0 else min(stops)) if stops else None

        def past_stop(x):
            return stop is not None and ((x <= stop) if s > 0 else (x >= stop))

        def past_tp(x):
            return bool(p.get("tp")) and ((x >= p["tp"]) if s > 0 else (x <= p["tp"]))

        def tag(x):
            return "lock" if p.get("lock") and stop == p["lock"] and (x - p["entry"]) * s >= 0 else "sl"
        if past_stop(op):
            return tag(op), op
        if past_tp(op):
            return "tp", op
        if past_stop(adverse):
            return tag(stop), stop
        if not legacy:
            self.lock_mt5(p, fav)
        if past_tp(fav):
            return "tp", p["tp"]
        return None, None

    def manage_mt5sim(self, now, clock, new_bar):
        p, desk = self.pos, self.engine.mt5
        bid, ask = desk.quote(p["symbol"]) if desk and desk.ok else (None, None)
        if bid is None:
            return
        px = bid if p["side"] > 0 else ask
        p["seen"] = now
        why, xpx = self.mt5sim_hits(p, px, px, px)
        p["now"], p["pnl"] = px, self.mt5_pnl(p, px)
        why = why or self.exit_reason(now, clock, new_bar)
        if why:
            xpx = px if xpx is None else xpx
            self.book(now, xpx, self.mt5_pnl(p, xpx), why)

    def manage_mt5(self, now, clock, new_bar):
        p, desk = self.pos, self.engine.mt5
        if not desk.ok:
            return
        rows = desk.positions(self.magic)
        if rows is None:
            return
        live = next((x for x in rows if x.ticket == p["ticket"]), None)
        if live is None:  # closed at the broker (SL/TP) or by us a moment ago
            closed = desk.closed_trades(self.magic, p["opened"] - 120) or []
            mine = [d for d in closed if d["position"] == p["ticket"]]
            if not mine and now - p.get("closing_at", p["opened"]) < 60:
                return  # the history in MT5 sometimes arrives seconds later
            pnl = sum(d["profit"] for d in mine) + desk.entry_cost(p["ticket"]) if mine else p.get("pnl", 0.0)
            px = mine[-1]["price"] if mine else p.get("now", p["entry"])
            why = p.get("closing") or ({4: "sl", 5: "tp"}.get(mine[-1]["reason"], "server") if mine else "gone")
            self.book(now, px, round(pnl, 2), why)
            return
        p["now"], p["pnl"] = float(live.price_current), round(float(live.profit) + float(live.swap), 2)
        p["seen"] = now
        if p.get("closing"):
            return
        self.lock_mt5(p, p["now"])  # the lock is "soft": we close it ourselves, the broker's SL/TP stay
        locked = p.get("lock") and ((p["now"] <= p["lock"]) if p["side"] > 0 else (p["now"] >= p["lock"]))
        why = "lock" if locked else self.exit_reason(now, clock, new_bar)
        if why:
            from trading_core import account_lock
            with account_lock(desk.account_key, timeout=10):
                res = desk.close(live, f"city {why}")
            if res["status"] == "done":
                p["closing"], p["closing_at"] = why, now
                self.think(f"closing: {EXIT_EN.get(why, why)}", now, "info")
            else:
                p["retry_at"] = now + 30
                self.think(f"close failed ({res['text']}), retry in 30 s", now, "warn")

    def _spot(self):
        return self.engine.last_price(self)

    def option_value(self, p, spot, t):
        """Estimate of the option (bid) by Black-Scholes: for the simulation without a broker."""
        years = ss.years_to_expiry(t, date.fromisoformat(p["expiry"]), self.engine.calendar)
        kind = "C" if p["side"] > 0 else "P"
        return round(max(0.01, ss.bs_price(kind, spot, p["strike"], years, p["sigma"]) * 0.98), 2)

    def manage_optsim(self, now, clock, new_bar):
        p = self.pos
        spot = self._spot()
        if spot:
            p["now"] = self.option_value(p, spot, now)
            p["pnl"] = round((p["now"] - p["entry"]) * 100 * p["qty"], 2)
            p["spot_now"] = spot
        p["seen"] = now
        why = self.exit_reason(now, clock, new_bar)
        if why:
            self.book(now, p["now"], p["pnl"], why)

    def manage_option(self, now, clock, new_bar):
        p, client = self.pos, self.engine.alpaca_client()
        if client is None:
            return
        if p["state"] == "pending":
            o = client.order(p["order_id"])
            st = o.get("status")
            if st == "filled":
                p["entry"] = float(o.get("filled_avg_price") or p["limit"])
                p["qty"] = int(float(o.get("filled_qty") or p["qty"]))
                p["state"], p["opened"] = "open", now
                self.engine.event(f"{self.name} bought {p['qty']} {self.word(p['side'])} @ {p['entry']:.2f}", "open",
                                  self, side=p["side"], qty=p["qty"], px=p["entry"])
                self.think(f"filled ×{p['qty']} @ {p['entry']:.2f}", now, "fire")
            elif st in ("canceled", "expired", "rejected", "done_for_day") or now - p["opened"] > 45:
                if st not in ("canceled", "expired", "rejected"):
                    client.cancel(p["order_id"])
                    o = client.order(p["order_id"])
                    if o.get("status") == "filled" or float(o.get("filled_qty") or 0) > 0:
                        p["state"], p["entry"] = "open", float(o.get("filled_avg_price") or p["limit"])
                        p["qty"] = int(float(o.get("filled_qty") or p["qty"]))
                        return
                self.think(f"order not filled ({st or 'timed out'}), standing down", now, "fade")
                self.pos = None
            return
        positions = self.engine.alpaca_positions()
        if positions is None:
            return
        live = positions.get(p["contract"])
        if p["state"] == "closing":
            o = client.order(p["exit_order"]) if p.get("exit_order") else {}
            if o.get("status") == "filled" or live is None:
                px = float(o.get("filled_avg_price") or p["now"])
                self.book(now, px, round((px - p["entry"]) * 100 * p["qty"], 2), p["closing"])
            elif o.get("status") in ("canceled", "expired", "rejected"):
                p["state"] = "open"  # we try again on the next cycle
            return
        if live is None:
            self.book(now, p["now"], p["pnl"], "gone")
            return
        # The position in Alpaca is shared per contract: if another robot holds the same contract, the quantity
        # and the profit belong to both. So the profit is only for our contracts and we sell only those.
        p["now"] = float(live.get("current_price") or p["now"])
        p["pnl"] = round((p["now"] - p["entry"]) * 100 * p["qty"], 2)
        p["spot_now"] = self._spot()
        p["seen"] = now
        why = self.exit_reason(now, clock, new_bar)
        if why and not self.options_market_open(now):
            # 10 Dec: outside exchange hours Alpaca refuses (HTTP 422). On 5 Dec (Saturday) SPY tried to
            # sell 32 times in 16 min. Now it waits for the open and looks again every 5 minutes, without orders.
            p["retry_at"] = now + cfg("CITY_CLOSED_RETRY_SECONDS", 300)
            if p.get("wait_open") != why:
                p["wait_open"] = why
                self.think(f"want to sell ({EXIT_EN.get(why, why)}), but the options market is closed · "
                           "selling at the next open", now, "warn")
                log.warning(f"{self.name}: the options market is closed - the sale ({why}) waits for the opening.")
            return
        if why:
            p.pop("wait_open", None)
            held = int(float(live.get("qty") or p["qty"]))
            o = client.close_position(p["contract"], qty=max(1, min(p["qty"], held))) or {}
            p["state"], p["closing"], p["exit_order"] = "closing", why, o.get("id")
            self.think(f"selling: {EXIT_EN.get(why, why)}", now, "info")

    # ---------- after an outage (computer asleep / off) ----------
    def flat_ts(self, p):
        """The latest time the position is closed: 5 min before the end of the session on the entry day."""
        if p.get("sess") == "asia":
            s = self.engine.asia_clock(p["opened"]).today
        elif p.get("sess") == "london":
            s = ss.london_session(ss.utc_date(p["opened"]))
        else:
            day = ss.ny_date(datetime.fromtimestamp(p["opened"], tz=timezone.utc))
            s = (ss.f369_session if p.get("sess") == "f369" else ss.session_for)(day, self.engine.calendar or None)
        return s.close_ts - cfg("CITY_FLAT_BEFORE_CLOSE", 5) * 60 if s.trading else p["opened"] + 86400

    def replay(self, p, bars, since, until, legacy=False):
        """Goes through the 1-min bars between since and until with the exit rules (SL/TP, locked profit,
        time, end of the session, setup gone). -> (number of bars, (time, price, profit, reason) or None).
        The position p is updated (seen, now, pnl, lock), but nothing is recorded."""
        todo = [i for i, b in enumerate(bars) if since < b.t + ss.BAR_SECONDS <= until]
        saved, n = self.reading, 0
        cal = self.engine.calendar or None
        try:
            for i in todo:
                b, t1 = bars[i], bars[i].t + ss.BAR_SECONDS
                n += 1
                clock = self.engine.clock_for(self, t1, ss.market_clock(t1, cal))
                self.reading = self.replay_read(bars[max(0, i - 520):i + 1], clock.today, t1 + 1)
                res = (self._replay_mt5(p, b, clock, legacy) if p["kind"] == "mt5sim"
                       else self._replay_opt(p, b, clock, legacy))
                if res:
                    return n, (max(res[0], since),) + tuple(res[1:])  # not before the last sign of life
        finally:
            self.reading = saved
        return n, None

    def _replay_mt5(self, p, b, clock, legacy=False):
        s = p["side"]
        add = (p.get("spread") or 0.0) if s < 0 else 0.0  # the bars are bid; a SELL exits at the ask
        op, hi, lo, cl = b.o + add, b.h + add, b.l + add, b.c + add
        why, xpx = self.mt5sim_hits(p, op, lo if s > 0 else hi, hi if s > 0 else lo, legacy)
        if why:
            return (b.t if xpx == op else b.t + 30), xpx, self.mt5_pnl(p, xpx), why
        t1 = b.t + ss.BAR_SECONDS
        p["now"], p["pnl"], p["seen"] = cl, self.mt5_pnl(p, cl), t1
        why = self.exit_reason(t1, clock, True, p, legacy)
        return (t1, cl, p["pnl"], why) if why else None

    def _replay_opt(self, p, b, clock, legacy=False):
        s, e, t0, t1 = p["side"], p["entry"], b.t, b.t + ss.BAR_SECONDS
        u_adv, u_fav = (b.l, b.h) if s > 0 else (b.h, b.l)
        v_op, v_adv, v_fav = self.option_value(p, b.o, t0), self.option_value(p, u_adv, t1), self.option_value(p, u_fav, t1)
        sl_v = e * (1 - cfg("CITY_OPTION_SL", 0.20))
        stop_v = max(sl_v, e * (1 + p["floor"])) if p.get("floor") is not None else sl_v
        tp_v = e * (1 + cfg("CITY_OPTION_TP", 0.25))

        def tag(v):
            return "lock" if p.get("floor") is not None and stop_v > sl_v and v >= e else "sl"
        hit = None
        if v_op <= stop_v:
            hit = (t0, v_op, tag(v_op), b.o)
        elif v_op >= tp_v:
            hit = (t0, v_op, "tp", b.o)
        elif v_adv <= stop_v:
            hit = (t0 + 30, round(stop_v, 2), tag(stop_v), u_adv)
        else:
            if not legacy:
                self.lock_option(p, (v_fav - e) / e)
            if v_fav >= tp_v:
                hit = (t0 + 30, round(tp_v, 2), "tp", u_fav)
        if hit:
            t, v, why, u = hit
            p["spot_now"] = u
            return t, v, round((v - e) * 100 * p["qty"], 2), why
        p["now"], p["spot_now"], p["seen"] = self.option_value(p, b.c, t1), b.c, t1
        p["pnl"] = round((p["now"] - e) * 100 * p["qty"], 2)
        why = self.exit_reason(t1, clock, True, p, legacy)
        return (t1, p["now"], p["pnl"], why) if why else None

    def catch_up(self, now, clock, since):
        """A simulated position after an outage: goes through the missed bars and closes where the
        robot would have closed, not at the price on waking up. False = the bars are not there yet."""
        p = self.pos
        first = p.setdefault("gap_t", now)
        bars = ss.closed_bars(self.engine.history_bars(self, since), now)
        need = min(now - 90, self.flat_ts(p))
        if (not bars or bars[-1].t + ss.BAR_SECONDS < need - 60) and now - first < cfg("CITY_GAP_WAIT_SECONDS", 180):
            return False
        last = next((b for b in reversed(bars) if b.t + ss.BAR_SECONDS <= since), None)
        ref_px, a = p.get("now") or p.get("entry"), p.get("atr") or 0.0
        if p["kind"] == "mt5sim" and last and ref_px and abs(last.c - ref_px) > 4 * a + (p.get("spread") or 0) + 0.002 * ref_px:
            log.warning(f"{self.name}: the bars do not match the last price ({last.c:.2f} / {ref_px:.2f}) - "
                        f"no recalculation after the outage.")
            bars = []  # we leave it alone: it goes on normally at the current price
        n, res = self.replay(p, bars, since, now)
        p.pop("gap_t", None)
        if res:
            t, px, pnl, why = res
            log.info(f"{self.name}: after an outage ({n} min without the bot) the trade is closed by the bars: "
                     f"{datetime.fromtimestamp(t):%H:%M} @ {px:.2f} ({why}).")
            self.book(t, px, pnl, why)
        else:
            p["seen"] = now
            if n:
                self.think(f"back online · caught up {n} missed minutes", now, "info")
        return True

    def repair_trade(self, h, now, marks):
        """An old trade closed after an outage at the price on waking up (before this version):
        it is recalculated from the bars. -> True (repaired), False (not needed/possible), None (no bars)."""
        eng = self.engine
        row = eng.find_trade_row(self.name, h["opened"])
        if row is None or len(row) < 15 or row[4] not in bot_reports.SIM_MODES or h.get("exit") in (None, h.get("entry")):
            h["fixed"] = "skip"
            return False
        start = max(h["opened"], eng.alive_before(h["t"], marks) or h["opened"])
        bars = ss.closed_bars(eng.history_bars(self, h["opened"] - 3600), now)
        if not bars or bars[-1].t + ss.BAR_SECONDS < min(h["t"], self.flat_ts(h)) - 120 or bars[0].t > h["opened"] - 900:
            return None
        clock = eng.clock_for(self, h["opened"], ss.market_clock(h["opened"], eng.calendar or None))
        r0 = ss.read_market(self.strategy, [b for b in bars if b.t <= h["opened"]][-600:], clock.today, h["opened"],
                            break_atr=cfg("CITY_BREAK_ATR", 0.05), or_minutes=cfg("CITY_OR_MINUTES", 15))
        side, entry = h["side"], h["entry"]
        ref = (r0.or_hi if side > 0 else r0.or_lo) if self.strategy == "orb" else None
        if self.broker == "mt5":
            if not r0.atr:
                h["fixed"] = "skip"
                return False
            if abs(r0.close - entry) > 4 * r0.atr + 0.002 * entry:
                # The bars do not match the entry price (e.g. a wrong time zone): nothing is written.
                log.warning(f"{self.name}: the bars around {datetime.fromtimestamp(h['opened']):%H:%M} "
                            f"({r0.close:.2f}) do not "
                            f"match the entry ({entry:.2f}) - the trade is not recalculated.")
                h["fixed"] = "mismatch"
                return False
            bid, ask = eng.mt5.quote(self.symbol) if eng.mt5 and eng.mt5.ok else (None, None)
            spread = eng.typical_spread(self.symbol) or ((ask - bid) if bid else 0.0)
            sl = max(cfg("CITY_SL_ATR", 1.5) * r0.atr, 4 * spread)
            p = {"kind": "mt5sim", "symbol": self.symbol, "side": side, "lot": 1.0, "entry": entry,
                 "mpp": h["pnl"] / ((h["exit"] - entry) * side), "opened": h["opened"], "atr": r0.atr, "spread": spread,
                 "sl": entry - side * sl, "tp": entry + side * cfg("CITY_TP_ATR", 2.5) * r0.atr, "best": entry,
                 "ref": ref, "now": entry, "pnl": 0.0}
        else:
            try:
                root, expiry, kind, strike = ss.parse_occ(h["instrument"])
            except Exception:
                h["fixed"] = "skip"
                return False
            p = {"kind": "optsim", "side": side, "entry": entry, "opened": h["opened"], "strike": strike,
                 "expiry": expiry.isoformat(), "qty": max(1, round(h["pnl"] / ((h["exit"] - entry) * 100))),
                 "sigma": cfg("CITY_OPTION_SIGMA", {}).get(root, 0.22), "now": entry, "pnl": 0.0,
                 "u_entry": r0.close, "best_ret": 0.0, "ref": ref}
        # Up to start the robot was working and did not close; from there on, the rules of the version that opened it.
        n, res = self.replay(p, bars, start, h["t"], legacy=True)
        if not res:
            h["fixed"] = "kept"
            return False
        t, px, pnl, why = res
        old = h["pnl"]
        h.update(t=int(t), exit=px, pnl=round(pnl, 2), why=why, kind=p["kind"], fixed=True,
                 ret=(px - entry) / entry if p["kind"] == "optsim" else None,
                 u_entry=p.get("u_entry") or entry, u_exit=p.get("spot_now") if p["kind"] == "optsim" else px)
        self.realized = round(self.realized - old + pnl, 2)
        if (old > 0) != (pnl > 0):
            self.wins += 1 if pnl > 0 else -1
            self.losses += -1 if pnl > 0 else 1
        if self.clocked_out in ("goal", "max_loss", None):
            goal, max_loss = self.goal_and_limit()
            v = ss.day_verdict(self.verdict_pnl(), goal, max_loss)
            self.clocked_out = v if v in ("goal", "max_loss") else (
                "max_trades" if self.day_trades() >= cfg("CITY_MAX_TRADES", 6) else None)
        eng.rewrite_trade_row(self.name, h, row)
        log.info(f"{self.name}: the trade from {datetime.fromtimestamp(h['opened']):%H:%M} was recalculated from "
                 "the bars "
                 f"(the computer was off): {fmt_money(old)} -> {fmt_money(pnl)} ({why}).")
        return True

    # ---------- a finished trade ----------
    def book(self, now, exit_px, pnl, why):
        p = self.pos
        self.pos = None
        pnl = float(pnl or 0.0)
        test = p["kind"] in SIM_KINDS  # 4 Dec: a test (simulation) is separate, it is not in the account
        if test:
            self.test["pnl"] = round(self.test["pnl"] + pnl, 2)
            self.test["trades"] += 1
            self.test["wins" if pnl > 0 else "losses"] += 1
        else:
            self.realized = round(self.realized + pnl, 2)
            self.trades += 1
            if pnl > 0:
                self.wins += 1
            else:
                self.losses += 1
        self.last_exit = now
        key = self.orb_key(p["side"], p.get("sess", "us"))
        if self.strategy == "orb" and key not in self.orb_done:
            self.orb_done.append(key)
        opt = p["kind"] in ("option", "optsim")
        ret = (exit_px - p["entry"]) / p["entry"] if opt and p.get("entry") else None
        row = {"t": int(now), "opened": int(p["opened"]), "side": p["side"], "pnl": round(pnl, 2),
               "why": why, "entry": p.get("entry"), "exit": exit_px, "ret": ret,
               "instrument": p.get("contract") or p.get("symbol"), "kind": p["kind"],
               "qty": p.get("lot") if not opt else p.get("qty"),
               "u_entry": p.get("u_entry") or p.get("spot") or p.get("entry"),
               "u_exit": (p.get("spot_now") or p.get("spot")) if opt else exit_px,
               "desc": self.describe(p, exit_px, pnl, why)}
        if test:
            self.test_history = (self.test_history + [row])[-60:]
        else:
            self.history.append(row)
        self.engine.record_trade(self, p, exit_px, pnl, ret, why, now)
        cur = self.engine.currency(self.broker)
        text, kind = self.exit_thought(pnl, why, cur)
        self.think(("TEST " if test else "") + text, now, kind)
        if test:
            self.engine.event(f"{self.name} TEST {usd(pnl, cur)} · {EXIT_EN.get(why, why)} · simulation, not on the "
                              f"account", "info", self, side=p["side"], pnl=round(pnl, 2), why=why, act="test")
        else:
            self.engine.event(f"{self.name} sold {usd(pnl, cur)} · {EXIT_EN.get(why, why)}",
                              "win" if pnl >= 0 else "loss", self, side=p["side"], pnl=round(pnl, 2), why=why,
                              act="close")
        day_pnl = self.verdict_pnl()
        log.info(f"{self.name}: closed ({why}) {fmt_money(pnl, cur)}"
                 + (f" (test, not in the account); tests today {fmt_money(self.test['pnl'], cur)}" if test else
                    f"; today {fmt_money(self.realized, cur)}"))
        goal, max_loss = self.goal_and_limit()
        verdict = ss.day_verdict(day_pnl, goal, max_loss)
        if verdict == "goal":
            self.clocked_out = "goal"
            self.think(f"daily goal {usd(day_pnl, cur)} · clocking out", now, "goal")
            self.engine.event(f"{self.name} hit the daily goal · clocking out", "goal", self, pnl=day_pnl,
                              act="goal")
        elif verdict == "max_loss":
            self.clocked_out = "max_loss"
            self.think(f"daily loss limit {usd(-max_loss, cur)} · done for today", now, "stop")
            self.engine.event(f"{self.name} stopped: daily loss limit", "stop", self, pnl=day_pnl, act="stop")
        elif self.day_trades() >= cfg("CITY_MAX_TRADES", 6):
            self.clocked_out = "max_trades"
        self.engine.dirty = True
        self.engine.markets_dirty = True

    # ---------- for the phone ----------
    def snapshot(self, now, clock):
        goal, max_loss = self.goal_and_limit()
        pnl = round(self.realized + self.unrealized(), 2)
        risk_pnl = round(self.verdict_pnl() + self.unrealized(), 2)
        r = self.reading
        sess = clock.today
        chart = [b.c for b in getattr(self, "bars_tail", [])]
        levels = [None if v is None else round(v, 5) for v in (r.levels or [])][-len(chart):] if chart else []
        heat = [0.0] * 14
        for h in self.history:
            if sess.trading and h["t"] >= sess.open_ts:
                heat[min(13, max(0, int((h["t"] - sess.open_ts) // 1800)))] += h["pnl"]
        pos = None
        if self.pos:
            p = self.pos
            pos = {k: p.get(k) for k in ("kind", "side", "entry", "now", "pnl", "sl", "tp", "lot", "qty", "contract",
                                         "symbol", "state", "strike", "expiry", "opened", "spot", "spot_now", "lock",
                                         "floor", "best_ret", "u_entry", "why_in")}
            pos["test"] = p["kind"] in SIM_KINDS  # a test (simulation): not in the account
            if p.get("entry") and p["kind"] in ("option", "optsim"):
                pos["ret"] = (p["now"] - p["entry"]) / p["entry"]
        m = self.market
        disabled_options = self.broker == "options" and not cfg("CITY_ALLOW_PAPER_OPTIONS", False)
        disabled = disabled_options or (not self.live and not cfg("CITY_ALLOW_SIMULATION", False))
        symbol_reason = self.engine.symbol_block(self) if self.broker == "mt5" else ""
        live_reason = self.engine.live_reason(self.broker)
        mode_reason = (live_reason if disabled_options else
                       (symbol_reason or live_reason or "simulation is disabled") if disabled else symbol_reason)
        return {
            "id": self.id, "name": self.name, "strategy": self.strategy,
            "strategy_name": ss.STRATEGY_NAMES.get(self.strategy, self.strategy),
            "strategy_short": STRAT_SHORT.get(self.strategy, self.strategy), "broker": self.broker,
            "market": m, "market_label": MARKET_LABEL.get(m, m),
            "mode": "disabled" if disabled else ("live" if self.live else "sim"),
            "status": self.status, "status_text": self.status_text, "mode_reason": mode_reason,
            "color": self.color, "optional": self.optional, "paused": self.paused,
            "pnl": pnl, "risk_pnl": risk_pnl, "realized": self.realized,
            "unrealized": round(self.unrealized(), 2), "trades": self.trades,
            "wins": self.wins, "losses": self.losses, "goal": goal, "max_loss": max_loss,
            "progress": round(risk_pnl / goal, 3) if goal else 0.0, "clocked_out": self.clocked_out,
            "currency": self.engine.currency(self.broker),
            "reading": {"close": r.close, "level": r.level, "level_name": r.level_name, "atr": r.atr,
                        "dist_atr": r.dist_atr, "charge": round(r.charge, 3), "ready_side": r.ready_side,
                        "signal": r.signal, "or_hi": r.or_hi, "or_lo": r.or_lo, "t": r.t, "note": r.note},
            "position": pos, "thoughts": list(self.thoughts), "history": self.history[-20:],
            "test": {"pnl": round(self.test["pnl"] + self.test_unrealized(), 2), "realized": self.test["pnl"],
                     "trades": self.test["trades"], "wins": self.test["wins"], "losses": self.test["losses"],
                     "history": self.test_history[-20:]},
            "chart": {"closes": chart, "levels": levels, "t0": self.bars_tail[0].t if chart else None},
            "heat": [round(x, 2) for x in heat],
        }


# ---------- the 369 robots (24 Dec) ----------
LEVELS_EN = (("last week", "last week's"), ("yesterday", "yesterday's"), ("New York morning", "the New York morning"),
             ("New York afternoon", "the New York afternoon"), ("London", "the London"), ("Asia", "the Asian"))


def level_en(name):
    """The detector's level name as part of a sentence, for the city: "yesterday low" -> "yesterday's low"."""
    for short, words in LEVELS_EN:
        name = name.replace(short, words)
    return name


class Worker369(Worker):
    """369 Time & Price on 1-minute bars. The signal, the stop and the target come from the detector
    (strategy_369_detector.py), the same one that runs in the backtest. It holds the trade to the stop, to the target
    or to the end of the day in New York. While it only simulates, the robot is on its own: that way its result can be
    compared with the backtest. Once real orders are sent, all of the city's limits apply, including the one on
    stacking in related markets."""
    scalper = False
    separate_test = True

    def __init__(self, spec, index, engine):
        super().__init__(spec, index, engine)
        self.compare = list(spec["compare"])
        self.compare_symbol = None  # the broker's name for it; refresh_mt5 looks it up
        self.feed = Feed369(spec["symbols"][0], self.compare[0], self._history, stagger=index % 10 * 30)
        self.signal = None
        self._setups_seen = {}

    def _history(self, count):
        desk = self.engine.mt5
        return desk.history(self.symbol, count), desk.history(self.compare_symbol, count)

    def read(self, bars, sess, now):
        r, eng = ss.Reading(level_name="369"), self.engine
        bars = ss.closed_bars(bars, now)
        if not bars or not eng.mt5:
            return r
        other = ss.closed_bars(eng.mt5_bars.get(self.compare_symbol, []), now)
        signal = self.feed.update(bars, other, now, eng.mt5.server_offset())
        r.t, r.close, det = bars[-1].t, bars[-1].c, self.feed.detector
        if det is None:
            return r
        r.atr, r.note = det.atr, self.feed.reason
        if signal is not None and now - signal.csd_time <= cfg("CITY_369_MAX_DELAY_SECONDS", 90):
            self.signal = signal
            r.signal = r.ready_side = signal.side
            r.level, r.charge = signal.csd_level, 1.0
            log.info(f"{self.name}: {signal.text}")
        else:
            for side, _pool, turned, key in det.watching():
                r.ready_side, r.level, r.charge = side, key, 0.75 if turned else 0.5
        if r.level is not None and r.atr:
            r.dist_atr = (r.close - r.level) / r.atr
        return r

    def replay_read(self, bars, sess, now):
        return ss.Reading(t=bars[-1].t, close=bars[-1].c)  # the detector does not go back

    def may_enter(self, sess, now):
        return sess.trading and sess.open_ts <= now < sess.close_ts - cfg("CITY_FLAT_BEFORE_CLOSE", 5) * 60

    def stop_and_target(self, side, entry, spread):
        return (entry - self.signal.stop) * side, (self.signal.target - entry) * side

    def entry_reason(self, side):
        s = self.signal
        return (f"369 {s.cycle}: {self.market} took {level_en(s.poi_name)} {fmt_px(s.poi_level)}, {self.compare[0]} did "
                f"not; close back {'above' if side > 0 else 'below'} {fmt_px(s.csd_level)}, target "
                f"{level_en(s.dol_name)}")

    def exit_reason(self, now, clock, new_bar, p=None, legacy=False):
        p = p or self.pos
        return "eod" if now >= self.flat_ts(p) else super().exit_reason(now, clock, new_bar, p, legacy)

    def reflect(self, now):
        det = self.feed.detector
        if det is None:
            return
        if self._intro_day != self.day:
            self._intro_day = self.day
            self.think(f"on shift · 369 on {MARKET_LABEL.get(self.market, self.market)}", now, "info")
        current = {(side, pool): key for side, pool, _turned, key in det.watching()}
        for (side, pool), key in current.items():
            if (side, pool) not in self._setups_seen:
                self.think(f"setup forming: {arrow(side)} {self.word(side)}, took {level_en(pool)} and "
                           f"{self.compare[0]} did not", now, "setup")
        if set(self._setups_seen) - set(current) and not self.reading.signal and not self.pos:
            self.think("setup faded, standing down", now, "fade")
        self._setups_seen = current

    def idle_status(self, r):
        det = self.feed.detector
        if det is None or r.atr is None:
            return "warming", "loading two weeks of candles"
        cycle = det.place.cycle if det.place else ""
        for side, pool, turned, key in det.watching():
            wait = "the turn" if not turned or key is None else f"a close {'above' if side > 0 else 'below'} {fmt_px(key)}"
            return ("ready" if turned else "scanning"), (f"{cycle}: {arrow(side)} {self.word(side)} after "
                                                          f"{level_en(pool)}, waiting for {wait}")
        return "scanning", f"{cycle or '369'}: watching the levels"


def make_worker(spec, index, engine):
    return (Worker369 if spec.get("strategy") == "f369" else Worker)(spec, index, engine)


# ---------- the city ----------
class CityEngine:
    def __init__(self, *, now_fn=time.time, specs=None, mt5_spec=None, power_fn=default_power):
        self.now = now_fn
        self.power_fn = power_fn
        self.power, self._power_next, self._power_low = None, 0.0, set()
        self._blocks_noted = set()  # (symbol, day): we already said that the broker does not trade the symbol
        self.alive_ts, self._alive_key, self.asleep = None, None, {}
        self.workers = [make_worker(s, i, self)
                        for i, s in enumerate(specs if specs is not None else default_workers())]
        self.mt5 = Mt5Desk(mt5_spec, now_fn=now_fn) if any(w.broker == "mt5" for w in self.workers) else None
        unders = [w.underlying for w in self.workers if w.broker == "options"]
        self.feed = EquityFeed(unders, self.alpaca_client, now_fn=now_fn) if unders else None
        self.mt5_bars, self.spreads = {}, {}
        self._mt5_next = 0.0
        self.calendar = {}
        self._calendar_day = None
        self.events = deque(maxlen=40)
        self.halted = {}
        self.city_pnl_baseline = {}
        self.session_lock = None   # 4 Dec: ("goal" | "loss", session key): no new trades until the next one
        self.session_info = {}
        self.dirty = True
        self.day = None
        self.day_start = {}
        self._alpaca = None
        self._alpaca_keys = None
        self._alpaca_check = 0.0
        self.alpaca_state, self.alpaca_key = "no_keys", ""
        self.alpaca_reason = "no keys: the options run dry (simulation)"
        self.alpaca_equity = None
        self._alpaca_bad = None  # the keys Alpaca refused (401)
        self._keyfile_sig, self._keyfile_retry, self._keyfile_note = None, 0.0, ""
        self._positions_cache = (0.0, None)
        self._control_mtime = None
        self._resume_mt5_req = 0.0
        self._pending_resume_mt5 = 0.0
        self._resumes = [None, 0]  # [day, how many times the daily limit was restarted]
        self._export_req = 0.0
        self.ctl_session_max_loss = None
        self._trade_buffer = []
        self._errors = {}
        self._days_cache = (None, [])
        self._adopted = False
        self.markets_dirty, self.markets_rev, self._markets_key = True, 0, None
        self._repair_done, self._repair_t0 = False, None
        # 8 Dec: the news (news_guard.py), the emergency brake, the battery
        self.news = news_guard.NewsGuard(now_fn=now_fn, fetch=bool(cfg("NEWS_FETCH", True)), logger=log)
        self.brake = self.load_brake()
        self._brake_saved = 0.0
        self.battery_hold = False
        self.benched = {}  # 8 Dec: the robots paused because they were losing (city_control.json "benched")
        self._unhealthy_since = 0.0
        self.reporter = bot_reports.Reporter(self)  # 8 Dec: the morning, evening and weekly reports
        self.load_state()
        self.apply_fix_file()

    # ---------- state ----------
    def load_state(self):
        try:
            with open(STATE_FILE, encoding="utf-8") as f:
                st = json.load(f)
        except (OSError, ValueError):
            return
        self.day = date.fromisoformat(st["day"]) if st.get("day") else None
        self.day_start = st.get("day_start") or {}
        self.halted = st.get("halted") or {}
        self.city_pnl_baseline = st.get("city_pnl_baseline") or {}
        try:
            self._resume_mt5_req = max(0.0, float(st.get("resume_mt5_req") or 0))
        except (TypeError, ValueError):
            self._resume_mt5_req = 0.0
        done = st.get("resumes")
        if isinstance(done, list) and len(done) == 2 and isinstance(done[1], int):
            self._resumes = done
        lock = st.get("session_lock")
        self.session_lock = tuple(lock) if isinstance(lock, list) and len(lock) == 2 else None
        off = st.get("mt5_offset_v2")  # the old "mt5_offset" is not trusted: it could be from an old tick
        if self.mt5 is not None and isinstance(off, int) and off % 1800 == 0 and -12 * 3600 <= off <= 14 * 3600:
            self.mt5.offset = off
        for e in st.get("events") or []:
            self.events.append(e)
        if isinstance(st.get("alive"), (int, float)):
            self.alive_ts = float(st["alive"])
        if isinstance(st.get("power"), dict):
            self.power = st["power"]
        self.asleep = {k: int(v) for k, v in (st.get("asleep") or {}).items() if isinstance(v, (int, float))}
        workers = st.get("workers") or {}
        for w in self.workers:
            w.load(workers.get(w.id))
            if not w.thoughts and w.day is not None and w.day == self.day:
                w.seed_thoughts()

    def apply_fix_file(self):
        """logs/city_fix.json (comes with an update): returns the listed trades to their recorded values
        (in the history and in city_trades.csv), so they are recalculated from the bars again. Then -> .done."""
        try:
            with open(FIX_FILE, encoding="utf-8") as f:
                fix = json.load(f)
        except (OSError, ValueError):
            return
        for o in fix.get("outages") or []:  # sleep from before the version that detects it by itself
            if isinstance(o.get("from"), (int, float)) and isinstance(o.get("to"), (int, float)):
                self.note_outage(o["from"], o["to"], o.get("reason"), quiet=bool(o.get("quiet")))
        rows, changed = self._read_trades(), 0
        for item in fix.get("trades") or []:
            w = next((x for x in self.workers if x.id == item.get("worker")), None)
            h = w and next((x for x in w.history if x.get("opened") == item.get("opened")), None)
            if not h:
                continue
            old, old_t = float(h.get("pnl") or 0.0), h.get("t")
            for e in self.events:  # and the line in the feed at the bottom
                if e.get("worker") == w.id and e.get("act") == "close" and e.get("t") == old_t:
                    e.update(text=f"{w.name} sold {usd(item['pnl'], self.currency(w.broker))} · "
                                  f"{EXIT_EN.get(item['why'], item['why'])}",
                             pnl=item["pnl"], why=item["why"], kind="win" if item["pnl"] >= 0 else "loss")
            for k in ("fixed", "kind", "u_entry", "u_exit"):
                h.pop(k, None)
            h.update(t=item["t"], exit=item["exit"], pnl=item["pnl"], why=item["why"], ret=item.get("ret"))
            h.update({k: item[k] for k in ("kind", "u_entry", "u_exit") if k in item})  # corrected, not recalculated
            w.realized = round(w.realized - old + item["pnl"], 2)
            if (old > 0) != (item["pnl"] > 0):
                w.wins += 1 if item["pnl"] > 0 else -1
                w.losses += -1 if item["pnl"] > 0 else 1
            w.clocked_out = item.get("clocked_out")
            for r in rows[1:]:
                if len(r) >= 15 and r[1] == w.name and r[8] == self._trade_key(item["opened"]) and item.get("csv"):
                    r[10:15] = [str(x) for x in item["csv"]]
            changed += 1
            log.info(f"{w.name}: the trade from {datetime.fromtimestamp(item['opened']):%H:%M} was put back for a new "
                     f"recalculation ({fmt_money(old)} -> {fmt_money(item['pnl'])}).")
        if changed and len(rows) > 1:
            tmp = TRADES_FILE + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                    csv.writer(f, delimiter=";").writerows(rows)
                os.replace(tmp, TRADES_FILE)
            except OSError as e:
                log.warning(f"city_trades.csv was not restored ({e}).")
        try:
            os.replace(FIX_FILE, FIX_FILE + ".done")
        except OSError:
            pass
        if changed:
            self.dirty = True

    def save_state(self):
        os.makedirs(config.LOG_DIR, exist_ok=True)
        write_json_atomic(STATE_FILE, {
            "version": 1, "day": self.day.isoformat() if self.day else None, "day_start": self.day_start,
            "halted": self.halted, "city_pnl_baseline": self.city_pnl_baseline,
            "resume_mt5_req": self._resume_mt5_req, "resumes": self._resumes,
            "mt5_offset_v2": self.mt5.offset if self.mt5 else None, "events": list(self.events),
            "session_lock": list(self.session_lock) if self.session_lock else None,
            "alive": self.alive_ts, "power": self.power, "asleep": dict(sorted(self.asleep.items())[-10:]),
            "workers": {w.id: w.dump() for w in self.workers}})
        self.dirty = False

    def event(self, text, kind="info", worker=None, **extra):
        e = {"t": int(self.now()), "text": text, "kind": kind, "worker": worker.id if worker else None,
             "color": worker.color if worker else None}
        if worker is not None:
            e.update(name=worker.name, market=MARKET_LABEL.get(worker.market, worker.market), broker=worker.broker)
        e.update(extra)
        self.events.append(e)
        self.dirty = True

    # ---------- the brokers ----------
    def alpaca_client(self):
        """AlpacaClient if .env has keys (checked every minute), otherwise None."""
        now = self.now()
        if now >= self._alpaca_check:
            self._alpaca_check = now + 60
            keys = alpaca_keys()
            if self.import_key_file(now, keys):
                keys = alpaca_keys()
            if keys != self._alpaca_keys:
                self._alpaca_keys = keys
                self._alpaca = AlpacaClient(*keys) if keys else None
                self.alpaca_key = mask_key(keys[0]) if keys else ""
                self.alpaca_state = "checking" if keys else "no_keys"
                self.alpaca_reason = "" if keys else "no keys: the options run dry (simulation)"
                if keys and not keys[2]:
                    self._alpaca, self.alpaca_state = None, "error"
                    self.alpaca_reason = "ALPACA_PAPER=false: the city trades options only in a paper account"
            if keys is None:
                self.alpaca_reason = self._keyfile_note or "no keys: the options run dry (simulation)"
            if self._alpaca is not None:
                try:
                    acc = self._alpaca.account()
                    self.alpaca_equity = float(acc.get("equity") or 0) or None
                    if acc.get("status") not in (None, "ACTIVE"):
                        raise HttpError(0, f"the Alpaca account is {acc.get('status')}")
                    if self.day_start.get("options") is None and acc.get("last_equity"):
                        self.day_start["options"] = float(acc["last_equity"])
                    self.alpaca_state, self.alpaca_reason = "ok", ""
                except HttpError as e:
                    self.alpaca_state = "error"
                    if e.code in (401, 403):
                        self._alpaca_bad = self._alpaca_keys
                    self.alpaca_reason = ("the keys are not accepted (401)" if e.code in (401, 403)
                                          else f"Alpaca is not answering: {e.text}")
                    self._alpaca_check = now + (300 if e.code in (401, 403) else 60)
        return self._alpaca if self.alpaca_state == "ok" else None

    def import_key_file(self, now, keys):
        """The "alpaca" file on the desktop (Key and Secret from Paper Trading, as copied from the site):
        when .env has no keys, when Alpaca refused the ones in .env, or when the file was changed,
        the pairs in it are checked with Alpaca and the right one is saved to .env. The secret never reaches
        the log or the city; the person's file is not touched. Another attempt only when the file changes (or
        after 5 min on a network error)."""
        try:
            files = alpaca_key_files()
        except Exception as e:  # the desktop file is an extra: an error here does not stop the city
            log.warning(f"Alpaca: the file with the keys could not be read ({e}).")
            return False
        if not files:
            self._keyfile_note = ""
            return False
        sig = tuple(files)
        need = keys is None or keys == self._alpaca_bad
        if sig == self._keyfile_sig and not (need and now >= self._keyfile_retry):
            return False
        self._keyfile_sig, self._keyfile_retry = sig, float("inf")
        notes = []
        for path, _, _ in files:
            status, info = import_alpaca_key_file(path, current=keys[:2] if keys and keys != self._alpaca_bad
                                                  else None)
            if status == "same":
                self._keyfile_note = ""
                return False
            if status == "saved":
                self._keyfile_note, self._alpaca_bad = "", None
                log.info(f"Alpaca paper: the keys from {path} are checked and saved to .env ({mask_key(info)}). "
                         "The options now go to Alpaca paper. The file on the desktop is no longer needed.")
                self.event(f"Alpaca paper connected · keys from {os.path.basename(path)} ({mask_key(info)}) · "
                           "the option robots trade on Alpaca now", "info", act="broker")
                return True
            if status == "error":
                self._keyfile_retry = now + 300
            notes.append(info)
        self._keyfile_note = notes[0]
        log.warning(f"Alpaca: {notes[0]}.")
        return False

    def alpaca_positions(self):
        t, cached = self._positions_cache
        if self.now() - t < 3 and cached is not None:
            return cached
        client = self.alpaca_client()
        if client is None:
            return None
        try:
            cached = client.positions()
        except HttpError as e:
            log.warning(f"The positions in Alpaca could not be read ({e}).")
            return None
        self._positions_cache = (self.now(), cached)
        return cached

    def symbol_block(self, w):
        """An empty string = the broker accepts trades; otherwise it holds the reason for the refusal."""
        return self.mt5.trade_block(w.symbol) if self.mt5 and self.mt5.login and w.symbol else ""

    def note_block(self, w, why, now):
        """The broker does not allow trading in the symbol: said once a day per symbol."""
        key = (w.symbol, self.day)
        if key in self._blocks_noted:
            return
        self._blocks_noted.add(key)
        simulate = cfg("CITY_ALLOW_SIMULATION", False)
        action = "simulating, no orders" if simulate else "waiting, no simulation or orders"
        log.warning(f"{w.name}: the broker does not allow trading in {w.symbol} ({why}). {action}.")
        names = " & ".join(x.name for x in self.workers if x.broker == "mt5" and x.symbol == w.symbol)
        self.event(f"{names}: {why} · {action}", "warn", w, act="broker")
        for x in self.workers:
            if x.broker == "mt5" and x.symbol == w.symbol:
                x.think(f"{why} · {action}", now, "warn")

    def live_reason(self, broker):
        if broker == "mt5":
            return self.mt5.live_reason() if self.mt5 and self.mt5.login else "no connection to MT5"
        if not cfg("CITY_ALLOW_PAPER_OPTIONS", False):
            return "Alpaca paper is disabled; only MT5 demo orders are enabled"
        return "" if self.alpaca_state == "ok" else (self.alpaca_reason or "no keys for Alpaca")

    def broker_ok(self, broker):
        if broker == "mt5":
            return bool(self.mt5 and self.mt5.ok)
        return self.feed is not None and (any(self.feed.bars.values()) or not self.feed.error)

    def broker_reason(self, broker):
        if broker == "mt5":
            return self.mt5.reason if self.mt5 else "MT5 is off"
        return self.feed.error if self.feed else ""

    def currency(self, broker):
        return (self.mt5.currency if broker == "mt5" and self.mt5 and self.mt5.currency else "USD")

    def day_equity(self, broker):
        v = self.day_start.get(broker)
        if v:
            return float(v)
        if broker == "mt5" and self.mt5 and self.mt5.balance:
            return float(self.mt5.balance)
        if broker == "options" and self.alpaca_equity:
            return float(self.alpaca_equity)
        return float(cfg("CITY_SIM_EQUITY", 100000.0))

    # ---------- data ----------
    def typical_spread(self, symbol):
        s = self.spreads.get(symbol)
        return statistics.median(s) if s and len(s) >= 30 else None

    def bars_for(self, w):
        return self.mt5_bars.get(w.symbol, []) if w.broker == "mt5" else (self.feed.bars.get(w.underlying, [])
                                                                           if self.feed else [])

    def history_bars(self, w, since):
        """1-min bars at least from since (for an outage): with MT5 it downloads further back if needed."""
        bars = self.bars_for(w)
        if w.broker == "mt5" and (not bars or bars[0].t > since) and self.mt5 and self.mt5.ok and w.symbol:
            need = int((self.now() - since) // 60) + 180
            if need > len(bars):
                try:
                    bars = self.mt5.bars(w.symbol, min(20000, need)) or bars
                except Exception as e:
                    log.warning(f"{w.name}: the older bars could not be read ({e}).")
        return bars

    def alive_marks(self):
        """Moments when the city was certainly running: events, normal trades (opening and
        closing) and the opening of the trades after an outage (but not their closing)."""
        limit = (cfg("CITY_MAX_HOLD_MINUTES", 45) + 5) * 60
        marks = [e["t"] for e in self.events if e.get("t")]
        for w in self.workers:
            for h in w.history:
                normal = h.get("t", 0) - h.get("opened", 0) <= limit and h.get("fixed") is not True
                marks += [x for x in ((h.get("t"), h.get("opened")) if normal else (h.get("opened"),)) if x]
        return marks

    @staticmethod
    def alive_before(t, marks):
        before = [m for m in marks if m < t - 120]
        return max(before) if before else None

    @staticmethod
    def _trade_key(ts):
        return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")

    def _read_trades(self):
        try:
            with open(TRADES_FILE, encoding="utf-8-sig", newline="") as f:
                return list(csv.reader(f, delimiter=";"))
        except OSError:
            return []

    def find_trade_row(self, name, opened):
        key = self._trade_key(opened)
        return next((r for r in self._read_trades()[1:] if len(r) >= 15 and r[1] == name and r[8] == key), None)

    def rewrite_trade_row(self, name, h, old_row):
        """Corrects the trade's row in city_trades.csv (close, price, profit, reason)."""
        self.flush_trades()
        rows = self._read_trades()
        for r in rows[1:]:
            if r == old_row:
                r[10], r[11], r[12] = self._trade_key(h["t"]), str(round(h["exit"], 5)), str(round(h["pnl"], 2))
                r[13] = "" if h.get("ret") is None else f"{h['ret'] * 100:.1f}%"
                r[14] = EXIT_TEXT.get(h["why"], h["why"]) + " (from the bars after an outage)"
                break
        else:
            return
        tmp = TRADES_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f, delimiter=";").writerows(rows)
            os.replace(tmp, TRADES_FILE)
        except OSError as e:  # open in Excel
            log.warning(f"city_trades.csv was not corrected ({e}).")

    def repair_gap_trades(self, now):
        """Once after the update: trades closed by the old version at the price when the
        computer woke up are recalculated from the bars. The sign: held longer than
        allowed (CITY_MAX_HOLD_MINUTES), i.e. the bot was not running during that time."""
        if self._repair_done:
            return
        self._repair_t0 = self._repair_t0 or now
        limit = (cfg("CITY_MAX_HOLD_MINUTES", 45) + 5) * 60
        pending = fixed = False
        marks = self.alive_marks()  # once, before the corrections: a corrected trade is not a sign of life
        for w in self.workers:
            for h in w.history:
                if h.get("kind") or h.get("fixed") or h.get("t", 0) - h.get("opened", 0) <= limit or w.missing:
                    continue
                try:
                    res = w.repair_trade(h, now, marks)
                except Exception as e:
                    log.warning(f"{w.name}: the trade was not recalculated ({e}).")
                    h["fixed"], res = "error", False
                pending |= res is None
                fixed |= bool(res)
        if fixed:
            self.dirty = self.markets_dirty = True
            if self.day:
                self.archive_day(self.day, final=False)
        if not pending or now - self._repair_t0 > 600:
            self._repair_done = True

    def last_price(self, w):
        if w.broker == "mt5":
            bid, ask = self.mt5.quote(w.symbol) if self.mt5 and self.mt5.ok else (None, None)
            return (bid + ask) / 2 if bid else (w.reading.close or None)
        bars = self.bars_for(w)
        return bars[-1].c if bars else (w.reading.close or None)

    def refresh_mt5(self, now, clock):
        if self.mt5 is None:
            return
        sess = clock.today
        near = sess.trading and sess.open_ts - 3600 <= now <= sess.close_ts + 600
        if not near and any(w.asia for w in self.workers):  # the Asian session of gold
            near = self.asia_window(now) is not None
        if not near and any(w.london for w in self.workers):  # 8 Dec: the London session
            near = self.london_window(now) is not None
        if not near and any(w.strategy == "f369" for w in self.workers):  # 24.12
            day = ss.f369_clock(now, self.calendar or None).today
            near = day.trading and day.open_ts - 3600 <= now < day.close_ts + 600
        if now < self._mt5_next and not any(w.pos for w in self.workers if w.broker == "mt5"):
            return
        self._mt5_next = now + (cfg("CITY_LOOP_SECONDS", 5) if near else 60)
        if not self.mt5.refresh():
            return
        for w in self.workers:
            if w.broker != "mt5" or w.symbol is not None or w.missing:
                continue
            names = list(w.spec.get("symbols") or [config.SYMBOL])
            if w.spec.get("gold") and self.mt5.spec.get("symbol"):
                names.insert(0, self.mt5.spec["symbol"])
            w.symbol = self.mt5.find_symbol(names)
            if w.symbol is not None and w.strategy == "f369":
                w.compare_symbol = self.mt5.find_symbol(w.compare)
                if w.compare_symbol is None:  # without the comparison market there is no SMT, so no 369 either
                    w.symbol, names = None, w.compare
            if w.symbol is None:
                w.missing = True
                log.info(f"{w.name}: there is no {'/'.join(names)} at this broker - the robot is not shown.")
            else:
                log.info(f"{w.name}: trades {w.symbol}.")
        if not self._adopted:
            self._adopted = True
            self.adopt_mt5_positions()
        symbols = {w.symbol for w in self.workers if w.broker == "mt5" and w.symbol}
        for sym in symbols | {w.compare_symbol for w in self.workers if w.strategy == "f369" and w.symbol}:
            self.mt5.update_offset(sym)
            self.mt5_bars[sym] = self.mt5.bars(sym, 720)
            bid, ask = self.mt5.quote(sym)
            if bid is not None and near:
                self.spreads.setdefault(sym, deque(maxlen=720)).append(ask - bid)

    def adopt_mt5_positions(self):
        """After a restart: a position with a robot's magic that is not in the state is taken back."""
        import MetaTrader5 as mt5
        for w in self.workers:
            if w.broker != "mt5" or not w.magic or (w.pos and w.pos.get("kind") == "mt5"):
                continue
            rows = self.mt5.positions(w.magic) or []
            if not rows:
                continue
            p = rows[0]
            side = 1 if p.type == mt5.POSITION_TYPE_BUY else -1
            opened = int(p.time) - self.mt5.server_offset()
            a = self.asia_clock(opened).today  # opened in the Asian session: the end of that session applies
            lo = ss.london_session(ss.utc_date(opened))
            sess = ("f369" if w.strategy == "f369" else "london" if w.london and lo.trading and lo.open_ts <= opened < lo.close_ts else
                    "asia" if w.asia and a.trading and a.open_ts <= opened < a.close_ts else "us")
            w.pos = {"kind": "mt5", "ticket": p.ticket, "symbol": p.symbol, "side": side, "lot": float(p.volume),
                     "entry": float(p.price_open), "sl": float(p.sl), "tp": float(p.tp), "now": float(p.price_current),
                     "pnl": float(p.profit), "opened": opened, "sess": sess}
            log.info(f"{w.name}: taking over the open position {p.ticket} ({p.symbol}).")

    def refresh_equities(self, now, clock):
        if self.feed is None:
            return
        sess = clock.today
        hot = sess.trading and sess.open_ts - 1800 <= now <= sess.close_ts + 300
        self.feed.refresh(every=15.0 if hot else 300.0)

    def refresh_calendar(self, now):
        day = ss.ny_date(datetime.fromtimestamp(now, tz=timezone.utc))
        if self._calendar_day == day:
            return
        client = self.alpaca_client()
        if client is None:
            return
        try:
            self.calendar = client.calendar(day - timedelta(days=3), day + timedelta(days=14))
            self._calendar_day = day
        except HttpError as e:
            log.warning(f"The exchange calendar from Alpaca could not be read ({e}); using the NYSE rules.")
            self._calendar_day = day

    # ---------- the Asian session (gold) ----------
    def asia_clock(self, now):
        o, c = cfg("CITY_ASIA_HOURS_UTC", (ss.ASIA_OPEN_UTC, ss.ASIA_CLOSE_UTC))
        return ss.asia_clock(now, tuple(o), tuple(c))

    def asia_window(self, now):
        """The clock of the Asian session from an hour before Tokyo to 30 min after Hong Kong, otherwise None."""
        a = self.asia_clock(now)
        if a.today.trading and a.today.open_ts - 3600 <= now < a.today.close_ts + 1800:
            return a
        nxt = self.asia_clock(now + 3600).today  # Tokyo opens at 00:00 UTC: the hour before that is on the previous day
        if nxt.trading and nxt.open_ts - 3600 <= now < nxt.open_ts:
            return ss.Clock("pre", nxt, nxt.open_ts, int(now))
        return None

    def london_window(self, now):
        """8 Dec: the clock of the London session from 30 min before the open to its end (9:30 in New York), or None."""
        lo = ss.london_clock(now)
        if lo.today.trading and lo.today.open_ts - 1800 <= now < lo.today.close_ts:
            return lo
        return None

    def kind_clock(self, kind, now):
        return ss.london_clock(now) if kind == "london" else self.asia_clock(now)

    def clock_for(self, w, now, clock):
        """The robot's clock: the session of its own that is open right now (Asia, London, New York); outside
        them, the Asian/London one before and after it (for the signs), otherwise the session in New York."""
        if w.strategy == "f369":
            return ss.f369_clock(now, self.calendar or None)
        if not (w.asia or w.london):
            return clock
        cands = []
        if w.asia:
            a = self.asia_window(now)
            if a is not None:
                cands.append(a)
        if w.london:
            lo = self.london_window(now)
            if lo is not None:
                cands.append(lo)
        if "us" in w.sessions:
            cands.append(clock)
        for c in cands:
            if c.today.trading and c.today.open_ts <= now < c.today.close_ts:
                return c
        for c in cands:
            if c is not clock:
                return c
        return clock

    # ---------- a new day ----------
    def roll_day(self, clock):
        day = clock.today.day
        if any(w.asia or w.london for w in self.workers):
            # The day starts with the Asian session of gold (00:00 UTC, 02:00 in Sofia), not at midnight in New
            # York (07:00 in Sofia), otherwise the session in Asia would be split into two days with separate limits.
            day = max(day, ss.utc_date(clock.now_ts))
        if self.day == day:
            return
        if self.day is not None:
            self.archive_day(self.day)
        same = clock.today.day == day  # with the Asian session the day comes before the day in New York
        log.info(f"New day at the exchange: {day}" + (f" ({clock.today.holiday})" if same and clock.today.holiday else
                                                   " (early close 13:00)" if same and clock.today.early else ""))
        self.day = day
        self.halted = {}
        self.city_pnl_baseline = {}
        self.day_start = {}
        if self.mt5 and self.mt5.ok and self.mt5.balance:
            self.day_start["mt5"] = self.mt5.balance
        if self.alpaca_equity:
            self.day_start["options"] = self.alpaca_equity
        for w in self.workers:
            if w.day != day:
                w.reset_day(day)
        self.dirty = True

    def load_days(self):
        try:
            m = os.path.getmtime(DAYS_FILE)
            if self._days_cache[0] == m:
                return self._days_cache[1]
            with open(DAYS_FILE, encoding="utf-8") as f:
                days = json.load(f).get("days") or []
            self._days_cache = (m, days)
            return days
        except (OSError, ValueError, AttributeError):
            return []

    def archive_day(self, day, final=True):
        days = [d for d in self.load_days() if d.get("date") != day.isoformat()]
        ws = {w.id: {"pnl": w.realized, "trades": w.trades, "wins": w.wins, "losses": w.losses,
                     "clocked_out": w.clocked_out} for w in self.workers if w.day == day}
        asleep = int(self.asleep.pop(day.isoformat(), 0) if final else self.asleep.get(day.isoformat(), 0))
        if not any(v["trades"] for v in ws.values()) and final and not asleep:
            return
        rec = {"date": day.isoformat(), "pnl": round(sum(v["pnl"] for v in ws.values()), 2),
               "trades": sum(v["trades"] for v in ws.values()), "wins": sum(v["wins"] for v in ws.values()),
               "losses": sum(v["losses"] for v in ws.values()), "workers": ws, "final": final}
        tests = [w.test for w in self.workers if w.day == day and w.test["trades"]]
        if tests:  # for information only: the tests do not count in the day's result
            rec["test"] = {"pnl": round(sum(x["pnl"] for x in tests), 2), "trades": sum(x["trades"] for x in tests)}
        if asleep:
            rec["asleep_min"] = asleep
        days.append(rec)
        self.write_days(days)

    def write_days(self, days):
        days.sort(key=lambda d: d["date"])
        write_json_atomic(DAYS_FILE, {"version": 1, "days": days[-90:]})
        self._days_cache = (None, [])

    # ---------- the computer sleeps: missed sessions ----------
    def check_outage(self, now):
        """Minutes or days passed between two steps of the city: the computer was asleep or turned off.
        Records how much of the sessions was missed. A step is usually 5 s; a restart takes under a minute."""
        last, self.alive_ts = self.alive_ts, now
        if int(now // 60) != self._alive_key:  # the state (and "alive until") is written at least once a minute
            self._alive_key, self.dirty = int(now // 60), True
        if last and now - last > cfg("CITY_OUTAGE_SECONDS", 300):
            p = self.power or {}
            reason = None
            if p.get("ac") is False:
                reason = ("the battery ran out" if p.get("pct") is not None and p["pct"] <= 15
                          else "it was on battery")
            self.note_outage(last, now, reason)

    def note_outage(self, t0, t1, reason=None, quiet=False):
        """The computer was not running from t0 to t1. Sessions missed completely go to city_days.json as
        missed; partly missed ones as "asleep_min" minutes of the day. An event in the city if trading was missed."""
        d = ss.to_et(datetime.fromtimestamp(t0, tz=timezone.utc)).date()
        end = ss.to_et(datetime.fromtimestamp(t1, tz=timezone.utc)).date()
        missed, lost_total = [], 0
        while d <= end:
            sess = ss.session_for(d, self.calendar or None)
            lost = min(t1, sess.close_ts) - max(t0, sess.open_ts) if sess.trading else 0
            if lost > 60:
                lost_total += lost
                if lost >= sess.close_ts - sess.open_ts - 60:
                    missed.append(d)
                    self.add_day_note(d, missed=True, minutes=round((sess.close_ts - sess.open_ts) / 60), reason=reason)
                else:
                    self.add_day_note(d, minutes=round(lost / 60))
            d += timedelta(days=1)
        log.warning(f"The computer was not running for {span_text(t1 - t0)} ({local_day_hhmm(t0)} -> "
                    f"{local_day_hhmm(t1)})"
                    + (f"; missed sessions: {', '.join(x.isoformat() for x in missed)}" if missed else "")
                    + (f"; missed trading {span_text(lost_total)}" if lost_total and not missed else "")
                    + (f" ({reason})" if reason else "") + ".")
        if t1 - t0 >= 1800 and not quiet:  # 8 Dec: on the phone / Telegram too
            notify(f"The PC was off or asleep for {span_text(t1 - t0)} ({local_day_hhmm(t0)} -> {local_day_hhmm(t1)})"
                   + (f"; missed sessions: {', '.join(x.strftime('%a %d %b') for x in missed)}" if missed else "")
                   + (f" ({reason})" if reason else "") + ". The bot is running again.", dedupe_seconds=60)
        if lost_total and not quiet:
            what = ("missed " + ", ".join(x.strftime("%a %m/%d") for x in missed) if missed
                    else f"lost {span_text(lost_total)} of the session")
            self.event(f"Laptop slept {span_text(t1 - t0)} ({local_day_hhmm(t0)} → {local_day_hhmm(t1)})"
                       + (f" · {reason}" if reason else "") + f" · {what}", "warn", act="outage",
                       asleep_from=int(t0), asleep_to=int(t1))
        return missed, lost_total

    def add_day_note(self, d, *, minutes, missed=False, reason=None):
        """Sleep minutes for a day: the current day in memory (added when archived), a past day straight in the file."""
        key = d.isoformat()
        cur = self.day or ss.to_et(datetime.fromtimestamp(self.now(), tz=timezone.utc)).date()
        if d >= cur:
            if not missed:
                self.asleep[key] = int(self.asleep.get(key, 0)) + int(minutes)
                self.dirty = True
                return
            if d == self.day and any(w.trades for w in self.workers if w.day == d):
                return  # the day has trades: so it was not missed completely
        days = self.load_days()
        rec = next((x for x in days if x.get("date") == key), None)
        if rec is None:
            rec = {"date": key, "pnl": 0.0, "trades": 0, "wins": 0, "losses": 0, "workers": {}, "final": True}
            days = days + [rec]
        if missed and not rec.get("trades"):
            rec.update(missed=True, reason=reason or "", asleep_min=int(minutes))
        elif not missed:
            rec["asleep_min"] = int(rec.get("asleep_min") or 0) + int(minutes)
        self.write_days([dict(x) for x in days])

    # ---------- the power supply (laptop on battery) ----------
    def check_power(self, now):
        """Every 30 s: charger or battery. On battery the city warns: when it runs out, Windows puts
        the laptop to sleep and all robots stop (that is how the 30 Nov session was missed)."""
        if now < self._power_next or not self.power_fn:
            return
        self._power_next = now + cfg("CITY_POWER_SECONDS", 30)
        try:
            p = self.power_fn()
        except Exception:
            p = None
        if not p:
            return
        prev, self.power = self.power or {}, p
        pct = p.get("pct")
        txt = f" {pct}%" if pct is not None else ""
        if p.get("ac") is False:
            if prev.get("ac") is not False:
                self._power_low = {x for x in (30, 15) if pct is not None and pct <= x}
                log.warning(f"The laptop is on battery ({pct}%). Plug in the charger: when the battery runs out, "
                            "Windows puts the computer to sleep and the robots stop.")
                self.event(f"Laptop unplugged · battery{txt} · plug in the charger, or the robots stop "
                           "when the battery runs out", "warn", act="power")
            for lim in (30, 15):
                if pct is not None and pct <= lim and lim not in self._power_low:
                    self._power_low.add(lim)
                    log.warning(f"The battery is at {pct}% - the laptop will soon go to sleep. Plug in the charger.")
                    self.event(f"Battery{txt} · the laptop will sleep soon and the robots will stop · plug in now",
                               "stop", act="power")
            hold = float(cfg("CITY_BATTERY_HOLD_PERCENT", 12) or 0)
            if hold > 0 and pct is not None and pct <= hold and not self.battery_hold:
                # 8 Dec: the options have no stop at the broker: if the laptop sleeps with one open, nobody watches it
                # (that is how SPY expired on 7 Dec). They are closed now; the MT5 trades have SL/TP at the broker.
                self.battery_hold = True
                for w in self.workers:
                    if w.pos and w.broker == "options" and w.pos.get("kind") not in SIM_KINDS:
                        w.pos["flatten"] = "battery"
                log.warning(f"The battery is at {pct}%: the options are closed and there are no new trades until the "
                            "charger is plugged in.")
                self.event(f"Battery{txt}: closing option trades, no new trades until the charger is in", "stop",
                           act="power")
                notify(f"Battery {pct}%: the laptop will sleep soon. Option trades closed, no new trades until the "
                       "charger is plugged in.")
        elif p.get("ac") is True and prev.get("ac") is False:
            log.info(f"The charger is plugged in (battery{txt}).")
            self.event(f"Charger plugged in · battery{txt}", "info", act="power")
            if self.battery_hold:
                self.battery_hold = False
                log.info("The charger is plugged in: the robots open trades again.")

    # ---------- trades ----------
    def record_trade(self, w, p, exit_px, pnl, ret, why, now):
        mode = {"mt5": "demo", "mt5sim": "simulation", "option": "Alpaca paper", "optsim": "simulation"}[p["kind"]]
        if w.broker == "options":
            side = "CALL" if p["side"] > 0 else "PUT"
        else:
            side = "BUY" if p["side"] > 0 else "SELL"
        row = [str(self.day), w.name, ss.STRATEGY_NAMES.get(w.strategy, w.strategy), w.underlying or w.symbol, mode,
               side, p.get("contract") or p.get("symbol"), p.get("lot") or p.get("qty"),
               datetime.fromtimestamp(p["opened"]).strftime("%Y-%m-%d %H:%M:%S"), p.get("entry"),
               datetime.fromtimestamp(now).strftime("%Y-%m-%d %H:%M:%S"), round(exit_px, 5), round(pnl, 2),
               "" if ret is None else f"{ret * 100:.1f}%", EXIT_TEXT.get(why, why)]
        self._trade_buffer.append(row)
        self.flush_trades()
        try:
            self.archive_day(self.day, final=False)
        except OSError as e:
            log.warning(f"city_days.json was not written ({e}).")

    def flush_trades(self):
        if not self._trade_buffer:
            return
        new = not os.path.exists(TRADES_FILE)
        try:
            with open(TRADES_FILE, "a", newline="", encoding="utf-8-sig") as f:
                wr = csv.writer(f, delimiter=";")
                if new:
                    wr.writerow(TRADE_HEADER)
                wr.writerows(self._trade_buffer)
            self._trade_buffer = []
        except PermissionError:
            pass  # open in Excel: written with the next trade

    # ---------- control from the phone ----------
    def read_control(self):
        try:
            m = os.path.getmtime(CONTROL_FILE)
        except OSError:
            return
        if m == self._control_mtime:
            return
        self._control_mtime = m
        try:
            with open(CONTROL_FILE, encoding="utf-8") as f:
                ctl = json.load(f)
        except (OSError, ValueError):
            return
        resume = float(ctl.get("brake_resume") or 0)
        if resume and any(resume > float(v.get("at") or 0) for v in self.brake["tripped"].values()):
            self.brake_resume(resume)
        try:
            resume_mt5 = max(0.0, float(ctl.get("resume_mt5") or 0))
        except (TypeError, ValueError):
            resume_mt5 = 0.0
        if resume_mt5 > max(self._resume_mt5_req, self._pending_resume_mt5):
            self._pending_resume_mt5 = resume_mt5
            self._mt5_next = 0.0  # forced refresh of the identity and the balance before resuming
        paused = set(ctl.get("paused") or [])
        self.benched = dict(ctl.get("benched") or {})
        for w in self.workers:
            if (w.id in paused) != w.paused:
                w.paused = w.id in paused
                why = (self.benched.get(w.id) or {}).get("why") if isinstance(self.benched.get(w.id), dict) else None
                if w.paused and why:
                    w.think(f"paused · {why}", kind="info")
                else:
                    w.think("paused from the phone · no new trades" if w.paused else "back on shift (from the phone)",
                            kind="info")
                log.info(f"{w.name}: {'paused' if w.paused else 'goes on'} (from the phone).")
        self.apply_sessions(ctl.get("sessions"))
        self.maybe_export_fx(ctl)
        try:  # 10 Dec: the session loss limit without a restart ("session_max_loss": 0 = off; no key: config.py)
            v = ctl.get("session_max_loss")
            self.ctl_session_max_loss = None if v is None else max(0.0, float(v))
        except (TypeError, ValueError):
            self.ctl_session_max_loss = None

    def apply_city_resume(self):
        """Resumes City MT5 once after an explicit request, only in the pinned MetaQuotes-Demo account.

        Keeps realized/history/trades, but sets a new starting point for the daily 0.5%/2% limits.
        Robots stopped individually for max_loss, the goals, the pauses and the other guards stay stopped.
        """
        req = self._pending_resume_mt5
        if not req or not self.mt5 or not self.mt5.login or not self.mt5.server:
            return

        expected_login = self.mt5.spec.get("login")
        expected_server = self.mt5.spec.get("server")
        if (self.mt5.kind != "demo" or self.mt5.server != "MetaQuotes-Demo" or
                (expected_server and self.mt5.server != expected_server) or
                (expected_login and int(expected_login) != int(self.mt5.login))):
            self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
            self.event(f"City MT5 resume request refused: active account is not the pinned MetaQuotes-Demo account "
                       f"(server={self.mt5.server}, kind={self.mt5.kind}).", "stop", act="resume_refused",
                       broker="mt5", login=self.mt5.login, server=self.mt5.server)
            log.error("Resuming City MT5 was refused: the active account is not the pinned MetaQuotes-Demo.")
            return
        if not self.mt5.ok or self.mt5.balance <= 0:
            return  # waits for a connection to the right demo account; does not use up the request
        reason = self.mt5.live_reason()
        if reason:
            self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
            self.event(f"City MT5 resume request refused: {reason}", "stop", act="resume_refused",
                       broker="mt5", login=self.mt5.login, server=self.mt5.server)
            log.warning(f"Resuming City MT5 was refused: {reason}.")
            return

        today, cap = str(self.day), int(cfg("CITY_MAX_RESUMES_PER_DAY", 1) or 0)
        used = self._resumes[1] if self._resumes[0] == today else 0
        if cap > 0 and used >= cap:  # 24 Dec: a limit that resets without end is not a limit (14-15 Dec: three times)
            self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
            self.event(f"City MT5 resume request refused: the daily loss limit was already restarted {used}x today "
                       "(CITY_MAX_RESUMES_PER_DAY). It resets by itself tomorrow.", "stop", act="resume_refused",
                       broker="mt5", login=self.mt5.login, server=self.mt5.server)
            log.warning(f"Resuming City MT5 was refused: the limit was already restarted {used} time(s) today "
                        "(CITY_MAX_RESUMES_PER_DAY in config.py).")
            self.dirty = True
            return
        self._resumes = [today, used + 1]

        old_pnl = round(sum(w.realized + w.unrealized() for w in self.workers if w.broker == "mt5"), 2)
        for w in self.workers:
            if w.broker != "mt5":
                continue
            if w.clocked_out in (None, "city"):
                w.risk_baseline = round(float(w.realized), 2)
            if w.clocked_out == "city":
                w.clocked_out = None
                w.think("City re-armed by user · daily risk limits restarted", kind="info")
        self.day_start["mt5"] = float(self.mt5.balance)
        self.city_pnl_baseline["mt5"] = old_pnl
        self.halted["mt5"] = False
        self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
        self.event(f"City MT5 re-armed by user on MetaQuotes-Demo at {usd(self.mt5.balance, self.currency('mt5'))}. "
                   f"Previous realized result {usd(old_pnl, self.currency('mt5'))} stays in totals/history; fresh "
                   f"daily limits are 0.5% per robot and 2.0% for City.", "info", act="user_resume",
                   broker="mt5", login=self.mt5.login, server=self.mt5.server, baseline=round(self.mt5.balance, 2),
                   previous_pnl=old_pnl)
        log.warning(f"City MT5 was resumed on an explicit request on MetaQuotes-Demo at a balance of "
                    f"{self.mt5.balance:.2f}; the previous result {old_pnl:.2f} is kept, "
                    "the new limits 0.5%/robot and 2.0%/City count from this starting point.")

    def apply_sessions(self, over):
        """10 Dec: which sessions each robot trades in, without a restart: city_control.json "sessions":
        {"gbpusd-orb": ["london", "us"]} (from the check on history). Without an entry for the robot, the
        sessions from config.py. An empty list does not stop the robot (the pause is for that)."""
        over = over if isinstance(over, dict) else {}
        for w in self.workers:
            if w.strategy == "f369":
                continue  # the hours are part of the strategy itself
            want = over.get(w.id)
            if isinstance(want, list):
                want = [k for k in ("asia", "london", "us") if k in want]
            else:
                want = list(w.base_sessions)
            if want and tuple(want) != w.sessions:
                w.spec = {**w.spec, "sessions": want}
                w.think(f"sessions now: {w.sessions_text()}", kind="info")
                log.info(f"{w.name}: trades in {w.sessions_text()} (city_control.json).")

    def maybe_export_fx(self, ctl):
        """10 Dec: "export_fx": <time> in city_control.json starts export_fx.py once in a background process: 60 days
        of 1-minute prices of the currencies and metals from MT5 in logs/fx (it only reads prices, it does not trade).
        Not if logs/fx already has an export newer than the request."""
        try:
            req = float(ctl.get("export_fx") or 0)
        except (TypeError, ValueError):
            return
        if req <= self._export_req:
            return
        self._export_req = req
        try:
            done = os.path.getmtime(os.path.join(config.LOG_DIR, "fx", "export_fx.txt"))
        except OSError:
            done = 0.0
        if done >= req:
            return
        if launch_export_fx():
            log.info("Export of the currency and metal prices (export_fx.py) - started in a background process "
                     "(logs/export_fx.log).")

    # ---------- the session goal and limit (4 Dec) ----------
    def current_session(self, now, clock):
        """(key, start) of the session the city is in: the Asian one (gold, silver), the London one or New York."""
        if any(w.london for w in self.workers):
            lo = ss.london_clock(now)
            if lo.today.trading and lo.today.open_ts <= now < lo.today.close_ts:
                return f"london:{lo.today.day}", lo.today.open_ts
        if any(w.asia for w in self.workers):
            a = self.asia_window(now)
            if a is not None and a.today.trading:
                return f"asia:{a.today.day}", a.today.open_ts
        s = clock.today
        return f"us:{s.day}", (s.open_ts if s.trading else int(now))

    def session_pnl(self, start):
        """The real result of the trades opened in this session: closed + the ones open right now."""
        closed = sum(float(h.get("pnl") or 0.0) for w in self.workers for h in w.history
                     if (h.get("opened") or 0) >= start - 1800)
        open_ = sum(w.unrealized() for w in self.workers if w.pos and (w.pos.get("opened") or 0) >= start - 1800)
        return round(closed + open_, 2)

    def session_lock_text(self):
        kind = self.session_lock[0] if self.session_lock else ""
        return ("session goal reached · green locked" if kind == "goal" else
                "session loss limit · done for this session" if kind == "loss" else "")

    def session_guard(self, now, clock):
        """When the session reaches CITY_SESSION_TARGET_USD (e.g. +3000), the profit is taken: the open
        trades are closed and there are no new ones until the next session. At a CITY_SESSION_MAX_LOSS_USD loss
        there are no new trades until the next session (the open ones stay with their SL/TP)."""
        key, start = self.current_session(now, clock)
        if self.session_lock and self.session_lock[1] != key:
            log.info(f"New session ({key}): the robots trade again.")
            self.session_lock = None
        pnl = self.session_pnl(start)
        target = float(cfg("CITY_SESSION_TARGET_USD", 0) or 0)
        max_loss = float(cfg("CITY_SESSION_MAX_LOSS_USD", 0) or 0)
        if self.ctl_session_max_loss is not None:  # 10 Dec: city_control.json "session_max_loss" (0 = off)
            max_loss = self.ctl_session_max_loss
        if self.session_lock and self.session_lock[0] == "loss" and (
                max_loss <= 0 or (self.ctl_session_max_loss is not None and pnl > -max_loss)):
            # 10 Dec: the limit is off, or raised above the loss by city_control.json (after a restart
            # the lock comes from city_state.json)
            log.info(f"The session loss limit is now {'off' if max_loss <= 0 else usd(max_loss)}: "
                     f"the robots trade again.")
            self.session_lock = None
            self.dirty = True
        self.session_info = {"key": key, "pnl": pnl, "target": target, "max_loss": max_loss,
                             "locked": self.session_lock[0] if self.session_lock else None}
        if self.session_lock:
            return
        if target > 0 and pnl >= target:
            self.session_lock = ("goal", key)
            for w in self.workers:
                if w.pos and w.pos.get("kind") not in SIM_KINDS and w.pos.get("state") != "pending":
                    w.pos["flatten"] = "goal"
            self.event(f"Session goal {usd(pnl)} reached · closing and locking the green", "goal", act="goal")
            log.info(f"The session goal is reached ({pnl:.2f} USD): the open trades are being closed, no new "
                     "ones until "
                     f"the next session.")
        elif max_loss > 0 and pnl <= -max_loss:
            self.session_lock = ("loss", key)
            self.event(f"Session loss limit {usd(pnl)} · no new trades this session", "stop", act="halt")
            log.warning(f"The session loss limit ({pnl:.2f} USD): no new trades until the next session.")
        self.session_info["locked"] = self.session_lock[0] if self.session_lock else None
        if self.session_lock:
            self.dirty = True

    # ---------- 8 Dec: health, a notification if the MT5 robots cannot trade ----------
    def mt5_session_open(self, now, clock):
        for w in self.workers:
            if w.broker != "mt5" or w.missing or w.paused:
                continue
            c = self.clock_for(w, now, clock)
            if c.today.kind in w.sessions and c.today.trading and c.today.open_ts <= now < c.today.close_ts:
                return True
        return False

    def health_check(self, now, clock):
        """In an open session MT5 has not traded for over 10 min (Algo Trading is off, no connection): a notification
        once an hour. The bot restarts MT5 with Algo Trading on by itself (mt5_autostart), but if it keeps turning
        off, a person is needed."""
        allowed = set(cfg("CITY_LIVE_ALLOWLIST", []) or [])
        wants_live = (self.mt5 is not None and self.mt5.spec.get("mode") == "live" and not config.DRY_RUN
                      and any(w.broker == "mt5" and w.id in allowed for w in self.workers))
        if not wants_live or not self.mt5_session_open(now, clock):  # 24 Dec: in simulation there is nothing to stop
            self._unhealthy_since = 0.0
            return
        why = self.live_reason("mt5")
        if not why:
            self._unhealthy_since = 0.0
            return
        if not self._unhealthy_since:
            self._unhealthy_since = now
            return
        if now - self._unhealthy_since >= float(cfg("HEALTH_ALERT_MINUTES", 10)) * 60:
            why = ("Algo Trading is off in MT5" if "Algo Trading" in why else
                   "MT5 is not connected" if "connection" in why or "MT5" in why else why)
            notify(f"MT5 robots can't trade for {span_text(now - self._unhealthy_since)} ({why}). The bot keeps "
                   "restarting MT5 with Algo Trading on; if it keeps going off, check MT5 on the laptop.",
                   dedupe_seconds=3600, key="mt5-cannot-trade")

    # ---------- 8 Dec: no stacking of trades in related markets ----------
    def exposure_group(self, market):
        m = str(market or "").upper()
        for g, members in (cfg("CITY_EXPOSURE_GROUPS", {}) or {}).items():
            if any(m == str(x).upper() or m.startswith(str(x).upper()) for x in members):
                return g
        if currency_legs(m, 1):
            return m[:6]  # 10 Dec: a currency pair without a group is its own group (never BUY and SELL in it)
        return None

    def open_bets(self, w, live):
        """10 Dec: the open trades that count against a new trade of w: [(market, direction)]. Those of the
        other robots at the same broker (real against real, test against test) and, for a real trade
        in MT5, those of the other bots there (the AI bot, Telegram). Manual ones (magic 0) do not count."""
        out = []
        for x in self.workers:
            if x is w or not x.pos or x.pos.get("state") == "pending" or x.broker != w.broker:
                continue
            if (x.pos.get("kind") not in SIM_KINDS) != live or (x.separate_test and not live):
                continue
            out.append((x.market, x.pos["side"]))
        if live and w.broker == "mt5" and self.mt5 and self.mt5.ok:
            import MetaTrader5 as mt5
            robots = {x.magic for x in self.workers if x.magic}
            for p in self.mt5.all_positions() or []:
                magic = getattr(p, "magic", 0)
                if magic and magic not in robots:
                    out.append((p.symbol, 1 if p.type == mt5.POSITION_TYPE_BUY else -1))
        return out

    def exposure_block(self, w, side):
        """'' or why the robot does not enter: in the same group (gold and silver, the US indexes) there is already a
        trade in the opposite direction (the robots do not fight each other or the AI bot) or CITY_GROUP_MAX_SAME
        trades in the same one. The trades of the other bots in MT5 count too (the AI bot, Telegram); simulated only
        against simulated.
        8 Dec: trades opened by hand in MT5 (magic 0) do not count: the robots trade independently of them.
        8 Dec evening: only trades at the same broker count: the funds in MT5 (QQQM, IWM) and the options in
        Alpaca (QQQ, IWM) are separate accounts and do not get in each other's way.
        10 Dec: a currency pair without a group is a group by itself, and CITY_CURRENCY_MAX_SAME limits the
        bets in one direction on each currency (see currency_legs)."""
        live = w.live
        bets = self.open_bets(w, live)
        g = self.exposure_group(w.market)
        if g:
            same = sum(1 for m, s in bets if s == side and self.exposure_group(m) == g)
            opp = sum(1 for m, s in bets if s != side and self.exposure_group(m) == g)
            if opp and cfg("CITY_GROUP_BLOCK_OPPOSITE", True):
                return f"an open trade on {g} points the other way"
            cap = int(cfg("CITY_GROUP_MAX_SAME", 2) or 0)
            if cap > 0 and same >= cap:
                return f"{same} trades already open on {g}"
        # 10 Dec: by currency too. BUY EURUSD and BUY GBPUSD are two bets that the dollar will fall: a third one (BUY
        # AUDUSD, SELL USDJPY...) waits until one of them is closed. The metals count in their own group.
        cap = int(cfg("CITY_CURRENCY_MAX_SAME", 0) or 0)
        legs = currency_legs(w.market, side) if cap > 0 else {}
        for cur, sgn in legs.items():
            n = sum(1 for m, s in bets if currency_legs(m, s).get(cur) == sgn)
            if n >= cap:
                return f"{n} trades already bet on {cur} going {'up' if sgn > 0 else 'down'}"
        return ""

    # ---------- 8 Dec: emergency brake on a drop from the peak ----------
    def load_brake(self):
        try:
            with open(brake_path(), encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            d = {}
        return {"version": 1, "peak": dict(d.get("peak") or {}), "tripped": dict(d.get("tripped") or {})}

    def save_brake(self):
        try:
            write_json_atomic(brake_path(), self.brake)
            self._brake_saved = self.now()
        except OSError as e:
            log.warning(f"brake.json was not written ({e}).")

    def brake_tripped(self, broker):
        return bool(self.brake["tripped"].get(broker))

    def brake_equity(self, broker):
        """(account key, equity) or (None, None)."""
        if broker == "mt5":
            if self.mt5 and self.mt5.ok and self.mt5.login and self.mt5.equity:
                return f"mt5:{self.mt5.account_key}", float(self.mt5.equity)
            return None, None
        if self.alpaca_state == "ok" and self.alpaca_equity:
            return "alpaca", float(self.alpaca_equity)
        return None, None

    def brake_guard(self, now):
        """If the equity falls BRAKE_DRAWDOWN_PERCENT below its highest value, all of the bots' trades in this
        account are closed and no new ones open until you press "Continue" on the phone (a stop until reviewed)."""
        pct = float(cfg("BRAKE_DRAWDOWN_PERCENT", 10.0) or 0)
        if pct <= 0:
            return
        dirty = False
        for broker in ("mt5", "options"):
            if not any(w.broker == broker for w in self.workers):
                continue
            key, eq = self.brake_equity(broker)
            if key is None:
                continue
            peak = self.brake["peak"].get(key)
            if peak is None or eq > peak:
                if peak is None or eq > peak * 1.001 or now - self._brake_saved > 300:
                    dirty = True
                self.brake["peak"][key] = eq
                continue
            if self.brake_tripped(broker) or eq > peak * (1 - pct / 100):
                continue
            self.brake["tripped"][broker] = {"at": now, "equity": round(eq, 2), "peak": round(peak, 2), "key": key}
            dirty = True
            for w in self.workers:
                if (w.broker == broker and w.pos and w.pos.get("state") != "pending"
                        and w.pos.get("kind") not in SIM_KINDS):
                    w.pos["flatten"] = "brake"
            closed = self.close_other_bots() if broker == "mt5" else 0
            manual = self.manual_positions() if broker == "mt5" else []
            drop = (peak - eq) / peak * 100
            name = "MT5" if broker == "mt5" else "Alpaca"
            log.warning(f"EMERGENCY BRAKE ({name}): the equity {eq:,.2f} is {drop:.1f}% below the peak {peak:,.2f}. "
                        f"All trades are being closed (and {closed} of the AI bot/Telegram), no new ones until "
                        "'Continue' on the phone."
                        + (f" Opened by hand: {len(manual)} - the bot does NOT close those." if manual else ""))
            self.event(f"Drawdown brake ({name}): equity {drop:.1f}% below its peak · everything closed · "
                       "tap Resume on the phone to trade again", "stop", act="halt")
            notify(f"DRAWDOWN BRAKE ({name}): equity {eq:,.0f} is {drop:.1f}% below the peak {peak:,.0f}. All bot trades "
                   "were closed and trading is paused. "
                   + (f"{len(manual)} position{'s' if len(manual) != 1 else ''} opened by hand "
                      f"({sum(p.profit for p in manual):+,.0f}) stay open: close them yourself in MT5 if you want to. "
                      if manual else "")
                   + "Open the phone page and tap Resume when you have checked it.")
        if dirty:
            self.save_brake()

    def manual_positions(self):
        """Positions that were not opened by a bot: the brake counts them in the equity but does not close them."""
        bots = {int(config.MAGIC_NUMBER), *config.other_bot_magics()} | {int(w.magic) for w in self.workers if w.magic}
        return [p for p in self.mt5.all_positions() or [] if int(getattr(p, "magic", 0) or 0) not in bots]

    def close_other_bots(self):
        """The brake in MT5: closes the AI bot's and Telegram's positions too (they stop themselves by brake.json)."""
        n = 0
        others = {int(config.MAGIC_NUMBER), int(getattr(config, "TELEGRAM_MAGIC", 0) or 0)}
        for p in self.mt5.all_positions() or []:
            if getattr(p, "magic", 0) in others:
                res = self.mt5.close(p, "brake")
                if res.get("status") == "done":
                    n += 1
                else:
                    log.warning(f"Brake: position {p.ticket} was not closed ({res.get('text')}).")
        return n

    def brake_resume(self, ts):
        """'Continue' from the phone: today's equity becomes the peak and trading goes on."""
        for broker in list(self.brake["tripped"]):
            if ts > float(self.brake["tripped"][broker].get("at") or 0):
                key, eq = self.brake_equity(broker)
                if key:
                    self.brake["peak"][key] = eq
                self.brake["tripped"].pop(broker, None)
                log.info(f"The emergency brake ({broker}) was released from the phone: trading goes on.")
                self.event("Drawdown brake released from the phone · trading again", "info", act="halt")
        self.save_brake()

    def brake_info(self):
        pct = float(cfg("BRAKE_DRAWDOWN_PERCENT", 10.0) or 0)
        out = {"percent": pct, "tripped": self.brake["tripped"], "accounts": {}}
        for broker in ("mt5", "options"):
            key, eq = self.brake_equity(broker)
            peak = self.brake["peak"].get(key) if key else None
            if key and peak:
                out["accounts"][broker] = {"equity": round(eq, 2), "peak": round(peak, 2),
                                           "drop": round((peak - eq) / peak * 100, 2),
                                           "floor": round(peak * (1 - pct / 100), 2)}
        return out

    # ---------- a guard for the whole city ----------
    def city_guard(self):
        for broker in ("mt5", "options"):
            ws = [w for w in self.workers if w.broker == broker]
            if not ws or self.halted.get(broker):
                continue
            total = sum(w.realized + w.unrealized() for w in ws)
            total -= float(self.city_pnl_baseline.get(broker) or 0.0)
            limit = self.day_equity(broker) * cfg("CITY_TOTAL_MAX_LOSS_PERCENT", 2.0) / 100
            if total <= -limit:
                self.halted[broker] = True
                for w in ws:
                    w.clocked_out = w.clocked_out or "city"
                self.event(f"City ({'MT5' if broker == 'mt5' else 'options'}) stopped for the day: "
                           f"{usd(total, self.currency(broker))}", "stop", act="halt")
                log.warning(f"The city's loss limit ({broker}): {total:.2f} - all robots stop until tomorrow.")

    # ---------- one cycle ----------
    def step(self):
        now = self.now()
        self.refresh_calendar(now)
        clock = ss.market_clock(now, self.calendar or None)
        self.check_outage(now)  # before check_power: the cause is the power supply from before the sleep
        self.check_power(now)
        self.read_control()
        try:
            self.news.refresh(now)  # 8 Dec: the news calendar (on a background thread)
        except Exception as e:
            log.exception(f"The news calendar: {e}")
        try:
            self.refresh_mt5(now, clock)
        except Exception as e:  # MT5 is secondary for the options: they go on
            log.exception(f"MT5: {e}")
        try:
            self.apply_city_resume()
        except Exception as e:
            log.exception(f"Resuming City MT5: {e}")
        try:
            self.refresh_equities(now, clock)
        except Exception as e:
            log.exception(f"The bars for the stocks: {e}")
        self.repair_gap_trades(now)
        if self._repair_done:  # the day changes after the repair (otherwise the old day's trades disappear)
            self.roll_day(clock)
        for w in self.workers:
            try:
                w.error = ""
                w.step(now, self.clock_for(w, now, clock))
            except Exception as e:
                w.error = f"error: {e}"
                w.status, w.status_text = "error", w.error
                key = (w.id, str(e))
                if now - self._errors.get(key, 0) > 300:  # the same error once every 5 min
                    self._errors[key] = now
                    log.exception(f"{w.name}: {e}")
        self.city_guard()
        self.session_guard(now, clock)
        try:
            self.brake_guard(now)
        except Exception as e:  # the brake must not stop trading with an error
            log.exception(f"The emergency brake: {e}")
        try:
            self.health_check(now, clock)
            self.reporter.tick(now)
        except Exception as e:
            log.exception(f"The reports: {e}")
        if self.dirty:
            self.save_state()
        self.flush_trades()
        if self.markets_dirty or int(now // 60) != self._markets_key:
            try:
                write_json_atomic(MARKETS_FILE, self.markets_snapshot(now, clock))
                self.markets_rev, self._markets_key, self.markets_dirty = int(now), int(now // 60), False
            except Exception as e:  # the charts are decoration: an error in them does not stop trading
                log.exception(f"city_markets.json: {e}")
                self._markets_key = int(now // 60)
        write_json_atomic(CITY_FILE, self.snapshot(now, clock))
        return clock

    # ---------- the market charts (the side screens in the city) ----------
    def market_session(self, now, clock):
        """Today's session if it has started; otherwise the last one (in the evening and at weekends)."""
        s = clock.today
        if s.trading and now >= s.open_ts:
            return s
        d = s.day
        for _ in range(10):
            d -= timedelta(days=1)
            prev = ss.session_for(d, self.calendar or None)
            if prev.trading:
                return prev
        return s

    def markets_snapshot(self, now, clock):
        us = self.market_session(now, clock)
        groups = {}
        for w in self.workers:
            if w.missing or (w.broker == "mt5" and not w.symbol):
                continue
            groups.setdefault(w.market, []).append(w)
        out = []
        for m, ws in groups.items():
            # The chart is of the session in which some robot on this market is trading now (Asia, London, 369).
            clocks = [self.clock_for(w, now, clock) for w in ws]
            own = next((c for c in clocks if c.state == "open"), clocks[0])
            sess = own.today if own.today.kind != "us" and own.today.trading and now >= own.today.open_ts else us
            bars = ss.closed_bars(self.bars_for(ws[0]), now)
            idx = [i for i, b in enumerate(bars) if sess.open_ts <= b.t < sess.close_ts]
            if not idx:
                continue
            i0, i1 = idx[0], idx[-1] + 1
            seg = bars[i0:i1]
            vw = ss.session_vwap(bars, sess.open_ts, sess.close_ts)[i0:i1]
            em = ss.ema([b.c for b in bars], 50)[i0:i1]
            prev = bars[i0 - 1].c if i0 > 0 else seg[0].o
            dp = 2 if seg[-1].c >= 10 else 4

            def rnd(v):
                return None if v is None else round(v, dp)

            def px_at(ts):
                b = next((b for b in reversed(bars) if b.t <= ts), None)
                return b.c if b else None
            trades = []
            for w in ws:
                opt = w.broker == "options"
                for h in w.history:
                    if not (sess.open_ts - 60 <= h["opened"] < sess.close_ts + 3600):
                        continue
                    pe = h.get("u_entry") or (px_at(h["opened"]) if opt else h.get("entry"))
                    px = h.get("u_exit") or (px_at(h["t"]) if opt else h.get("exit"))
                    trades.append({"w": w.id, "o": h["opened"], "t": h["t"], "s": h["side"], "pnl": h["pnl"],
                                   "why": h["why"], "pe": rnd(pe), "px": rnd(px)})
                if w.pos and w.pos.get("state") != "pending" and w.pos.get("kind") not in SIM_KINDS:
                    p = w.pos
                    pe = p.get("u_entry") or p.get("spot") or (None if opt else p.get("entry")) or px_at(p["opened"])
                    trades.append({"w": w.id, "o": p["opened"], "s": p["side"], "pnl": p.get("pnl"), "open": True,
                                   "pe": rnd(pe)})
            last = (self.last_price(ws[0]) if sess is clock.today or sess is own.today else None) or seg[-1].c
            out.append({"id": m, "label": MARKET_LABEL.get(m, m), "price": rnd(last), "prev": rnd(prev),
                        "chg": round((last - prev) / prev * 100, 2) if prev else 0.0, "t0": seg[0].t,
                        "open_ts": sess.open_ts, "close_ts": sess.close_ts, "c": [rnd(b.c) for b in seg],
                        "vwap": [rnd(v) for v in vw], "ema": [rnd(v) for v in em], "trades": trades,
                        "workers": [w.id for w in ws]})
        return {"version": 1, "updated": now, "date": us.day.isoformat(), "markets": out}

    def snapshot(self, now, clock, running=True):
        sess = clock.today
        ws = [w.snapshot(now, self.clock_for(w, now, clock)) for w in self.workers]
        shown = [w for w in ws if not (w["status"] == "missing" and w["optional"])]
        et = ss.to_et(datetime.fromtimestamp(now, tz=timezone.utc))
        mt5 = self.mt5
        return {
            "version": 1, "updated": now, "pid": os.getpid(), "running": running,
            "market": {"state": clock.state, "et": et.strftime("%H:%M:%S"), "date": sess.day.isoformat(),
                       "open_ts": sess.open_ts, "close_ts": sess.close_ts, "next_open_ts": clock.next_open_ts,
                       "early": sess.early, "holiday": sess.holiday, "seconds_to_open": clock.seconds_to_open(),
                       "seconds_to_close": clock.seconds_to_close()},
            "brokers": {
                "mt5": None if mt5 is None else {
                    "ok": mt5.ok, "reason": mt5.reason, "login": mt5.login, "server": mt5.server, "kind": mt5.kind,
                    "mode": ("live" if mt5.login and not mt5.live_reason()
                             and any(w.broker == "mt5" and w.id in set(cfg("CITY_LIVE_ALLOWLIST", []) or [])
                                     for w in self.workers) else
                             "sim" if cfg("CITY_ALLOW_SIMULATION", False) else "disabled"),
                    "mode_reason": ("City shadow simulation; no orders sent" if mt5.login and
                                    not cfg("CITY_LIVE_ALLOWLIST", []) else
                                    mt5.live_reason() if mt5.login else mt5.reason), "currency": mt5.currency,
                    "balance": mt5.balance, "equity": mt5.equity, "algo": mt5.trade_allowed},
                "alpaca": {"state": self.alpaca_state,
                           "reason": (self.alpaca_reason if cfg("CITY_ALLOW_PAPER_OPTIONS", False) else
                                      "Alpaca paper is disabled; only MT5 demo orders are enabled"),
                           "key": self.alpaca_key, "equity": self.alpaca_equity,
                           "mode": ("live" if self.alpaca_state == "ok" else "sim")
                           if cfg("CITY_ALLOW_PAPER_OPTIONS", False) else "disabled"},
                "data": {"source": self.feed.source if self.feed else None,
                         "error": self.feed.error if self.feed else ""}},
            "totals": {"pnl": round(sum(w["pnl"] for w in shown), 2), "trades": sum(w["trades"] for w in shown),
                       "wins": sum(w["wins"] for w in shown), "losses": sum(w["losses"] for w in shown),
                       "goal": round(sum(w["goal"] for w in shown), 2),
                       "open": sum(1 for w in shown if w["position"]),
                       "clocked_out": sum(1 for w in shown if w["clocked_out"] == "goal"), "halted": self.halted},
            # 4 Dec: the test (simulated) trades separately: they do not go into totals or the account
            "session": self.session_info,
            "news": self.news.status(now), "brake": self.brake_info(),  # 08.12
            "battery_hold": self.battery_hold,
            "test_totals": {"pnl": round(sum(w["test"]["pnl"] for w in shown), 2),
                            "trades": sum(w["test"]["trades"] for w in shown),
                            "wins": sum(w["test"]["wins"] for w in shown),
                            "open": sum(1 for w in shown if w["position"] and w["position"].get("test"))},
            "workers": shown, "events": list(self.events)[-25:], "days": self.load_days()[-30:],
            "markets_rev": self.markets_rev, "power": self.power,
            "asleep_min": int(self.asleep.get(sess.day.isoformat(), 0)),
            "on_shift": sum(1 for w in shown if w["status"] in ("scanning", "ready", "in_trade", "warming")),
        }

    # ---------- work ----------
    def run(self, parent_pid=None):
        from trading_core import pid_alive, stop_requested
        log.info(f"The city started: {len(self.workers)} robots "
                 f"({', '.join(w.name for w in self.workers)}). To stop it: a STOP file or closing the AI bot.")
        next_parent = 0.0
        clock = None
        try:
            while True:
                if stop_requested():
                    log.info("Found a STOP file - the city is stopping. The open positions stay with their SL/TP.")
                    break
                if parent_pid and time.monotonic() >= next_parent:
                    next_parent = time.monotonic() + 10
                    if not pid_alive(parent_pid):
                        log.info("The AI bot (sync_bot) is no longer running - the city is stopping.")
                        break
                t0 = time.monotonic()
                clock = self.step()
                time.sleep(max(0.5, cfg("CITY_LOOP_SECONDS", 5) - (time.monotonic() - t0)))
        except KeyboardInterrupt:
            log.info("The city is stopping (Ctrl+C).")
        finally:
            self.save_state()
            self.flush_trades()
            if clock is not None:
                write_json_atomic(CITY_FILE, self.snapshot(self.now(), clock, running=False))


# ---------- start ----------
def setup_logging(console=True):
    os.makedirs(config.LOG_DIR, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", "%Y-%m-%d %H:%M:%S")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = logging.handlers.RotatingFileHandler(LOG_FILE, maxBytes=2_000_000, backupCount=3, encoding="utf-8")
    fh.setFormatter(fmt)
    handlers = [fh]
    if console and sys.stderr is not None:
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        handlers.append(sh)
    root.handlers[:] = handlers


def mt5_account_spec():
    """The account from accounts.toml in which the Telegram copying ('main') trades too."""
    try:
        from accounts import load_accounts
        from signal_copier import copier_account
        acc = copier_account([a for a in load_accounts(config.ACCOUNTS_FILE) if a.enabled])
        if acc is not None:
            return acc.as_dict()
    except Exception as e:
        log.warning(f"accounts.toml could not be read ({e}) - the city uses the open MT5.")
    return {"terminal": os.getenv("MT5_PATH") or None, "mode": "dry_run" if config.DRY_RUN else "live"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="The city: scalper robots in the session of the US stock exchange")
    parser.add_argument("--parent", type=int, default=None, help="PID of sync_bot (the city stops together with it)")
    parser.add_argument("--once", action="store_true", help="one cycle and exit (a check)")
    args = parser.parse_args(argv)
    setup_logging(console=not args.parent)
    if not cfg("CITY_ENABLED", True):
        log.info("The city is off (CITY_ENABLED = False in config.py).")
        return 0
    from trading_core import acquire_instance_lock, release_instance_lock, remove_pid, write_pid
    if not acquire_instance_lock(wait=30.0, name=INSTANCE_LOCK):
        log.info("The city is already running (another city_bot.py) - not starting a second one.")
        return 3
    write_pid("city_bot")
    try:
        engine = CityEngine(mt5_spec=mt5_account_spec())
        if args.once:
            engine.step()
            return 0
        engine.run(parent_pid=args.parent)
        return 0
    finally:
        remove_pid("city_bot")
        release_instance_lock(INSTANCE_LOCK)


if __name__ == "__main__":
    sys.exit(main())
