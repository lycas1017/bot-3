"""
city_bot.py
-----------
"Градът": роботи-скалпери в сесията на американската борса (9:30-16:00 по Ню Йорк).
Всеки робот гледа 1-минутни свещи и чака затваряне над/под ниво (VWAP, 50 EMA или
диапазона от първите 15 минути). Над нивото = BUY (call), под него = SELL (put).
  - MT5 демо: злато (и индекси, ако брокерът ги има) като CFD, SL/TP по ATR.
  - Alpaca paper: истински опции на QQQ/SPY/IWM (ATM, 1 ден до изтичане), ако в .env
    има ключове. Без ключове роботите-опции работят на сухо: симулация с оценка на цената.
  - 369 Time & Price (24.12, Worker369): злато, EUR/USD и GBP/USD, 02:30-16:00 по Ню Йорк. Сигналът, стопът и
    целта са от strategy_369_detector.py; сделката се държи до стопа, целта или края на деня.
Всеки робот има дневна цел: стигне ли я, "приключва смяната" до утре. Има и лимит на
загуба (за робота и за целия град). Пред затварянето на борсата всичко се затваря.

Пуска се сам от sync_bot.py (заедно с AI бота) или ръчно: python city_bot.py
Пише logs/city.json (3D градът в телефона го чете), logs/city_trades.csv (всяка сделка),
logs/city_days.json (резултатите по дни) и logs/city_bot.log.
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
FIX_FILE = os.path.join(config.LOG_DIR, "city_fix.json")  # еднократна поправка, донесена с обновяване
LOG_FILE = os.path.join(config.LOG_DIR, "city_bot.log")
BRAKE_FILE = None  # 08.12: аварийната спирачка, logs/brake.json (чете я и AI ботът); None = в config.LOG_DIR


def brake_path():
    return BRAKE_FILE or os.path.join(config.LOG_DIR, "brake.json")


INSTANCE_LOCK = "city_instance.lck"
COLORS = ["#22d3ee", "#e879f9", "#a3e635", "#fbbf24", "#a78bfa", "#f472b6", "#2dd4bf", "#fb923c", "#38bdf8",
          "#fb7185", "#facc15", "#4ade80"]
TRADE_HEADER = ["Дата (Ню Йорк)", "Робот", "Стратегия", "Пазар", "Режим", "Посока", "Инструмент", "Количество",
                "Отворена", "Цена вход", "Затворена", "Цена изход", "Печалба", "Печалба %", "Причина"]
EXIT_TEXT = {"tp": "цел (TP)", "sl": "стоп (SL)", "invalid": "сетъпът изчезна", "time": "твърде дълго в сделка",
             "eod": "краят на сесията", "stop": "градът спря", "server": "SL/TP при брокера", "gone": "затворена извън бота",
             "user": "от телефона", "lock": "заключена печалба", "goal": "целта на сесията (заключена)",
             "brake": "аварийна спирачка (спад от върха)", "battery": "батерията свършва"}
# Мислите и надписите в града са като в клипа (английски); логът и CSV остават на български.
EXIT_EN = {"tp": "target hit", "sl": "stop hit", "invalid": "setup faded", "time": "too long in trade",
           "eod": "closing bell", "stop": "city stopped", "server": "closed at the broker", "gone": "closed outside the bot",
           "user": "closed from the phone", "lock": "profit locked", "goal": "session goal locked",
           "brake": "drawdown brake", "battery": "battery running out"}
SIM_KINDS = ("mt5sim", "optsim")
LEGACY_EXIT_BUFFER_ATR = 0.10  # изходът на версията от 27.11 (една свещ обратно): само за старите сделки
STRAT_SHORT = {"vwap": "VWAP", "ema50": "TREND", "orb": "ORB", "f369": "369"}
MARKET_LABEL = {"XAUUSD": "GOLD", "XAGUSD": "SILVER", "EURUSD": "EUR/USD"}


def cfg(name, default):
    return getattr(config, name, default)


CURRENCIES = ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD")


def launch_export_fx():
    """10.12: export_fx.py във фонов процес, без прозорец; какво пише - в logs/export_fx.log."""
    script = os.path.join(config.BASE_DIR, "export_fx.py")
    if not os.path.exists(script):
        log.warning("export_fx.py го няма в папката на бота.")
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
        log.warning(f"export_fx.py не тръгна: {e}")
        return False


def currency_legs(market, side):
    """10.12: на кои валути залага сделката. BUY EURUSD -> {"EUR": 1, "USD": -1} (еврото нагоре, доларът
    надолу); SELL USDJPY -> {"USD": -1, "JPY": 1}. Металите (XAUUSD) и всичко друго -> {}: те си имат
    групите в CITY_EXPOSURE_GROUPS."""
    m = str(market or "").upper()
    base, quote = m[:3], m[3:6]
    if not side or base not in CURRENCIES or quote not in CURRENCIES or base == quote:
        return {}
    s = 1 if side > 0 else -1
    return {base: s, quote: -s}


def fmt_money(x, cur="USD"):
    return f"{'+' if x > 0 else ''}{x:,.2f} {cur}".replace(",", " ")


def usd(x, cur="USD"):
    """+$1,016 / -$263 (цели долари, като в клипа)."""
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
    """Sat 15:18 (часът на компютъра)"""
    return datetime.fromtimestamp(ts).strftime("%a %H:%M")


def default_power():
    from trading_core import power_status
    return power_status()


def local_hhmm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def fmt_px(x):
    """Цена за описанията: 2 знака (злато, акции), 5 за валути."""
    if x is None:
        return "-"
    x = float(x)
    return f"{x:.2f}" if abs(x) >= 20 else f"{x:.3f}" if abs(x) >= 5 else f"{x:.5f}"


def et_hhmm(ts):
    """Час по Ню Йорк като в клипа (9:35 ET); Windows няма %-H, затова на ръка."""
    d = ss.to_et(datetime.fromtimestamp(ts, tz=timezone.utc))
    return f"{d.hour}:{d.minute:02d} ET"


def default_workers():
    return list(cfg("CITY_WORKERS", []))


# ---------- един робот ----------
class Worker:
    scalper = True          # до 45 мин в сделка, влачещ се стоп, изход при изчезнал сетъп (369 е без тях)
    separate_test = False   # симулираните му сделки не спират тези на другите роботи и обратно (369)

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
        self.base_sessions = tuple(spec.get("sessions") or ("asia", "us"))  # 10.12: от config.py
        self.symbol = None
        self.missing = False
        self.reading = ss.Reading()
        self.thoughts = deque(maxlen=14)
        self.status, self.status_text = "init", ""
        self.error = ""
        self.paused = False
        self.retry_at = 0.0  # след отказана поръчка: следващ опит не по-рано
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
        """Златните роботи търгуват и в азиатската сесия (Токио 09:00 - Хонконг 16:00), 04.12."""
        return (self.broker == "mt5" and bool(self.spec.get("gold") or self.spec.get("asia"))
                and "asia" in self.sessions and bool(cfg("CITY_GOLD_ASIA", True)))

    @property
    def london(self):
        """08.12 (24/5): роботите в MT5 търгуват и в лондонската сесия (10:00 - 16:30 в София)."""
        return self.broker == "mt5" and "london" in self.sessions and bool(cfg("CITY_LONDON", True))

    @property
    def sessions(self):
        """04.12: в кои сесии търгува роботът ("asia", "london", "us"); по подразбиране "asia" и "us"."""
        return tuple(self.spec.get("sessions") or ("asia", "us"))

    def sessions_text(self):
        names = {"asia": "Asia", "london": "London", "us": "New York", "f369": "London + New York"}
        return " + ".join(names.get(k, k) for k in self.sessions)

    @staticmethod
    def orb_key(side, kind):
        """Пробивът за деня: отделно за всяка сесия (азиатската, лондонската, американската; старите записи са side)."""
        return f"{kind}{side}" if kind in ("asia", "london") else side

    # ---------- ден ----------
    def reset_day(self, day):
        self.day = day
        self.realized, self.trades, self.wins, self.losses = 0.0, 0, 0, 0  # само истинските сделки
        self.risk_baseline = 0.0  # сменя се само при изрично възобновяване на дневния City стоп
        self.history = []
        # 04.12: тестовите (симулирани) сделки са отделно: не влизат в резултата, сметката и лимитите.
        self.test = {"pnl": 0.0, "trades": 0, "wins": 0, "losses": 0}
        self.test_history = []
        self.clocked_out = None
        self.orb_done = []
        self.last_bar = 0
        self.last_exit = 0.0
        self.pos = getattr(self, "pos", None)
        self.thoughts.clear()  # мислите от вчера не важат: часовете им биха изглеждали като днешни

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
        # По-стар файл: симулираните сделки бяха смесени с истинските. (Старите, поправени по свещите
        # сделки от версиите до 01.12 - "fixed" - остават, където са.)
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
        """Мисълта при затваряне (и при възстановяването ѝ след рестарт): текст и вид."""
        if why in ("tp", "lock") and pnl >= 0:
            return f"profit locked {usd(pnl, cur)}", "win"
        if why == "sl":
            return f"stopped out {usd(pnl, cur)}", "loss"
        return f"{EXIT_EN.get(why, why)}, closed {usd(pnl, cur)}", "win" if pnl >= 0 else "loss"

    def seed_thoughts(self):
        """Рестарт без запазени мисли (по-стар файл): мислите се събират от днешните сделки на робота,
        за да не стои стаята празна. Само от историята: тя е поправената, старите събития може да не са."""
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

    # ---------- пари ----------
    def goal_and_limit(self):
        eq = self.engine.day_equity(self.broker)
        if self.broker == "options":
            g, m = cfg("CITY_OPTION_GOAL_PERCENT", 0.5), cfg("CITY_OPTION_MAX_LOSS_PERCENT", 0.8)
        else:
            g, m = cfg("CITY_GOAL_PERCENT", 0.3), cfg("CITY_MAX_LOSS_PERCENT", 0.5)
        return round(eq * g / 100, 2), round(eq * m / 100, 2)

    def verdict_pnl(self):
        """Резултатът, по който роботът приключва за деня (цел / лимит загуба). Ако днес е търгувал на
        живо (или сега може), броят се само истинските сделки: симулираните, докато Algo Trading е бил
        изключен, не го спират (03.12 в 19:57 GOLD TREND приключи заради симулирана печалба +1443 USD).
        Робот само на симулация (USTEC / US500 в MetaQuotes-Demo) - всички, както досега."""
        if self.history or self.live:
            return round(self.realized - self.risk_baseline, 2)
        return self.test["pnl"]  # робот само на тест: тестовите сделки го спират, както досега

    def day_trades(self):
        """Броят сделки за лимита CITY_MAX_TRADES: истинските (тестовите само при робот само на тест)."""
        return self.trades if (self.history or self.live) else self.test["trades"]

    def recheck_clock_out(self, now):
        """Роботът е приключил за деня (цел, лимит загуба или брой сделки), а лимитите в config.py са
        вдигнати след това (03.12 вечерта, със същия ден в състоянието): ако днешният резултат вече не
        ги стига, роботът се връща на работа. Със същите лимити нищо не се променя."""
        goal, max_loss = self.goal_and_limit()
        verdict = ss.day_verdict(self.verdict_pnl(), goal, max_loss) or (
            "max_trades" if self.day_trades() >= cfg("CITY_MAX_TRADES", 6) else None)
        if verdict is not None:
            return False
        old, self.clocked_out = self.clocked_out, None
        self.think("new daily limits · back to work", now, "info")
        log.info(f"{self.name}: с новите дневни лимити роботът се връща на работа (беше приключил: {old}).")
        self.engine.dirty = True
        return True

    def unrealized(self):
        """Отворената печалба на ИСТИНСКАТА позиция (тестовата не е в сметката)."""
        p = self.pos or {}
        return 0.0 if p.get("kind") in SIM_KINDS else float(p.get("pnl") or 0.0)

    def test_unrealized(self):
        p = self.pos or {}
        return float(p.get("pnl") or 0.0) if p.get("kind") in SIM_KINDS else 0.0

    def entry_reason(self, side):
        """Защо роботът влиза (за описанието на сделката)."""
        r = self.reading
        if self.strategy == "orb":
            edge = r.or_hi if side > 0 else r.or_lo
            return (f"breakout {'up' if side > 0 else 'down'}: 1-min close {fmt_px(r.close)} "
                    f"{'above' if side > 0 else 'below'} the opening range {fmt_px(edge)}")
        return (f"1-min close {fmt_px(r.close)} crossed {'above' if side > 0 else 'below'} "
                f"{r.level_name or STRAT_SHORT.get(self.strategy, self.strategy)} {fmt_px(r.level)}")

    def describe(self, p, exit_px, pnl, why):
        """Описанието на затворената сделка: какво, защо влезе, как излезе, колко, къде."""
        opt = p["kind"] in ("option", "optsim")
        if opt:
            what = f"{'CALL' if p['side'] > 0 else 'PUT'} x{p.get('qty')} {p.get('contract') or self.underlying}"
        else:
            what = f"{'BUY' if p['side'] > 0 else 'SELL'} {p.get('lot')} lot {p.get('symbol') or self.symbol}"
        where = ("TEST: simulation, not sent to the broker" if p["kind"] in SIM_KINDS else
                 "Alpaca paper" if opt else "MT5 demo")
        why_in = p.get("why_in") or f"{STRAT_SHORT.get(self.strategy, self.strategy)} signal"
        fp = (lambda v: "-" if v is None else f"{float(v):.2f}") if opt else fmt_px  # опциите: цена на договора
        return (f"{what} @ {fp(p.get('entry'))} -> {fp(exit_px)} · {EXIT_EN.get(why, why)} · "
                f"{usd(pnl, self.engine.currency(self.broker))} · in: {why_in} · {where}")

    @property
    def live(self):
        # Непроверените City сигнали остават в shadow симулация. Празният allowlist е fail-closed.
        if self.broker == "mt5" and self.id not in set(cfg("CITY_LIVE_ALLOWLIST", []) or []):
            return False
        if self.engine.live_reason(self.broker):
            return False
        return not (self.broker == "mt5" and self.engine.symbol_block(self))

    def options_market_open(self, now):
        """10.12: Alpaca приема поръчки за опции само в редовните часове (9:30-16:00 в Ню Йорк, с
        празниците и съкратените дни от календара). Без календар не спираме нищо: брокерът сам ще откаже."""
        try:
            return ss.market_clock(now, self.engine.calendar or None).state == "open"
        except Exception:  # noqa: BLE001
            return True

    def think(self, text, now=None, kind="info"):
        if text and (not self.thoughts or self.thoughts[-1]["text"] != text):
            self.thoughts.append({"t": int(now or self.engine.now()), "text": text, "kind": kind})

    # ---------- какво вижда ----------
    def read(self, bars, sess, now):
        """Последната затворена свещ през очите на стратегията."""
        return ss.read_market(self.strategy, bars, sess, now, break_atr=cfg("CITY_BREAK_ATR", 0.05),
                              or_minutes=cfg("CITY_OR_MINUTES", 15))

    replay_read = read  # при преминаване през пропуснати свещи (replay)

    # ---------- главният цикъл ----------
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
            # Колко време позицията не е гледана (компютърът е спал/бил изключен)?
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
                return  # свещите за пропуснатото време още ги няма: не затваряме по днешната цена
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
        """Мислите като в клипа: 'setup forming' когато сигналът се зарежда, 'setup faded,
        standing down' когато зарядът падне без изстрел. Без поток от бележки всяка минута."""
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
        """В сесия, без сделка: какво чака."""
        if r.atr is None or (r.level is None and self.strategy != "orb"):
            return "warming", "warming up indicators"
        if r.charge >= 0.5 and r.ready_side:
            return ("ready" if r.charge >= 0.75 else "scanning",
                    f"charging {arrow(r.ready_side)} {self.word(r.ready_side)} {r.charge * 100:.0f}%")
        return "scanning", "watching"

    # ---------- вход ----------
    def may_enter(self, sess, now):
        """Времето за вход: след първите минути и не точно преди края на сесията."""
        return ss.entry_window(self.strategy, sess, now, start_after_min=cfg("CITY_START_AFTER_MINUTES", 5),
                               or_minutes=cfg("CITY_OR_MINUTES", 15),
                               stop_before_close_min=cfg("CITY_STOP_ENTRIES_BEFORE_CLOSE", 30))[0]

    def stop_and_target(self, side, entry, spread):
        """Разстоянията от входа до стопа и до целта."""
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
        elif self.live and self.engine.brake_tripped(self.broker):  # 24.12: симулацията не пипа сметката
            reason = "drawdown brake: paused until you tap Resume on the phone"
        elif self.engine.battery_hold:
            reason = "battery almost empty: no new trades until the charger is in"
        elif not self.engine.broker_ok(self.broker):
            reason = "broker offline"
        elif (news := self.engine.news.reason(now, self.market)):
            reason = news  # 08.12: пауза около важна новина
        elif (self.live or not self.separate_test) and (crowd := self.engine.exposure_block(self, side)):
            reason = crowd  # 08.12: без натрупване в свързани пазари
        self._peak = 0.0
        if reason:
            if reason not in ("done for today", "paused from the phone", "trade limit for today",
                              "this robot trades only in Asia", "not in this session"):
                self.think(f"{word} signal skipped: {reason}", now, "skip")  # приключилите мълчат
            return
        try:
            if self.broker == "mt5":
                self.enter_mt5(now, side, word, sess.kind)
            else:
                self.enter_option(now, side, word, clock)
        except HttpError as e:
            self.think(f"order rejected: {e.text}", now, "warn")
            log.warning(f"{self.name}: поръчката не мина ({e}).")

    def _ref(self, side):
        """ORB: границата, през която е пробивът (за 'setup faded'); VWAP/EMA следят нивото си."""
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
        if lot > 0 and target > 0:  # 04.12: малки сделки, целта носи около target (не повече от риска)
            lot = min(lot, desk.lot_for_target(self.symbol, tp, target))
        # 08.12: фондовете в MT5 (QQQM, VOO, IWM) са без ливъридж (марджин = цялата стойност), затова роботът
        # може да има собствен таван "max_margin_percent" (иначе 5% от баланса = 19 дяла и сделки от по $2).
        cap_pct = self.spec.get("max_margin_percent", cfg("CITY_MAX_MARGIN_PERCENT", 0))
        cap = desk.lot_for_margin(self.symbol, side, cap_pct) if lot > 0 else None
        if cap is not None:  # 04.12: малък ливъридж, марджинът на сделката е до този % от баланса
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
            if self.engine.brake_tripped(self.broker):  # втора проверка, точно преди поръчката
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
                    # 08.12: брокерът не дава само тази посока (напр. къси във фонд): без тест-сделка,
                    # другата посока остава истинска
                    self.think(f"{word} signal skipped: {why} · {'BUY' if side < 0 else 'SELL'} trades stay real",
                               now, "skip")
                    return
                if not why:  # друг отказ (стопове, пари, затворен пазар): нов опит след няколко минути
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
                 f"({'демо' if pos['kind'] == 'mt5' else 'симулация'})")

    def enter_option(self, now, side, word, clock):
        eng = self.engine
        kind = "C" if side > 0 else "P"
        spot = eng.last_price(self)
        dte = int(cfg("CITY_OPTION_DTE", 1))
        expiry = ss.next_trading_day(clock.today.day, dte, eng.calendar) if dte > 0 else clock.today.day
        budget = eng.day_equity("options") * cfg("CITY_OPTION_BUDGET_PERCENT", 2.0) / 100
        client = eng.alpaca_client()
        if self.live and client is not None:
            if not self.options_market_open(now):  # 10.12: извън часовете на борсата Alpaca отказва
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
            log.info(f"{self.name}: поръчка {qty} x {c['symbol']} @ {ask} (Alpaca paper)")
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
        log.info(f"{self.name}: {word} {qty} x {self.pos['contract']} @ {ask} (симулация)")

    # ---------- управление на сделката ----------
    def lock_mt5(self, p, fav):
        """Заключва печалбата (MT5): след +CITY_LOCK_ATR ATR стопът минава над входа и после се
        влачи на CITY_TRAIL_ATR ATR зад най-добрата цена. Мести се само в полза на сделката."""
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
        """Опции: след +CITY_OPTION_LOCK печалба долната граница става +CITY_OPTION_LOCK_KEEP и после
        се влачи на CITY_OPTION_TRAIL под най-добрия резултат."""
        best = max(p.get("best_ret") or 0.0, ret)
        p["best_ret"] = best
        if best >= cfg("CITY_OPTION_LOCK", 0.12):
            floor = max(cfg("CITY_OPTION_LOCK_KEEP", 0.02), best - cfg("CITY_OPTION_TRAIL", 0.10))
            p["floor"] = max(p["floor"] if p.get("floor") is not None else -1.0, floor)

    def exit_reason(self, now, clock, new_bar, p=None, legacy=False):
        """legacy=True: правилата на версията от 27.11 (без заключване, изход при една свещ обратно
        с 0.10 ATR) - за преизчисляване на сделки, отворени от нея."""
        p, sess = p or self.pos, clock.today
        if p.get("sess") in ("asia", "london") and sess.kind != p.get("sess"):
            sess = self.engine.kind_clock(p["sess"], now).today  # сделка от азиатската/лондонската сесия: важи нейният край
        opened_day = ss.session_day(p["opened"], sess.kind)
        if sess.trading and now >= sess.open_ts:
            # Пред затварянето всичко се затваря; позиция от предишен ден - веднага при отварянето.
            if opened_day != sess.day or now >= sess.close_ts - cfg("CITY_FLAT_BEFORE_CLOSE", 5) * 60:
                return "eod"
        if self.engine.halted.get(self.broker):
            return "stop"
        if p.get("flatten") == "goal":
            return "goal"  # 04.12: сесията стигна целта - печалбата се прибира
        if p.get("flatten") in ("brake", "battery"):
            return p["flatten"]  # 08.12: аварийната спирачка / батерията свършва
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
        # "Setup faded": няколко поредни затваряния от грешната страна и поне няколко минути в сделката
        # (една 1-мин свещ обратно е шум: така се губеха сделки за минута).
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
        """SL / заключена печалба / TP за симулирана MT5 позиция при движение op -> adverse -> fav.
        Ако в една свещ са и стопът, и целта, стопът се приема за пръв (по-строгото).
        -> (причина, цена на изхода) или (None, None)."""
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
        if live is None:  # затворена при брокера (SL/TP) или от нас преди малко
            closed = desk.closed_trades(self.magic, p["opened"] - 120) or []
            mine = [d for d in closed if d["position"] == p["ticket"]]
            if not mine and now - p.get("closing_at", p["opened"]) < 60:
                return  # историята в MT5 понякога идва след секунди
            pnl = sum(d["profit"] for d in mine) + desk.entry_cost(p["ticket"]) if mine else p.get("pnl", 0.0)
            px = mine[-1]["price"] if mine else p.get("now", p["entry"])
            why = p.get("closing") or ({4: "sl", 5: "tp"}.get(mine[-1]["reason"], "server") if mine else "gone")
            self.book(now, px, round(pnl, 2), why)
            return
        p["now"], p["pnl"] = float(live.price_current), round(float(live.profit) + float(live.swap), 2)
        p["seen"] = now
        if p.get("closing"):
            return
        self.lock_mt5(p, p["now"])  # заключването е "меко": затваряме ние, SL/TP при брокера остават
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
        """Оценка на опцията (bid) по Black-Scholes: за симулацията без брокер."""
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
                p["state"] = "open"  # опитваме пак на следващия цикъл
            return
        if live is None:
            self.book(now, p["now"], p["pnl"], "gone")
            return
        # Позицията в Alpaca е общата за договора: ако и друг робот държи същия договор, количеството
        # и печалбата ѝ са на двамата. Затова печалбата е само за нашите договори и продаваме само тях.
        p["now"] = float(live.get("current_price") or p["now"])
        p["pnl"] = round((p["now"] - p["entry"]) * 100 * p["qty"], 2)
        p["spot_now"] = self._spot()
        p["seen"] = now
        why = self.exit_reason(now, clock, new_bar)
        if why and not self.options_market_open(now):
            # 10.12: извън часовете на борсата Alpaca отказва (HTTP 422). На 05.12 (събота) SPY опита да
            # продаде 32 пъти за 16 мин. Сега чака отварянето и гледа отново на 5 минути, без поръчки.
            p["retry_at"] = now + cfg("CITY_CLOSED_RETRY_SECONDS", 300)
            if p.get("wait_open") != why:
                p["wait_open"] = why
                self.think(f"want to sell ({EXIT_EN.get(why, why)}), but the options market is closed · "
                           "selling at the next open", now, "warn")
                log.warning(f"{self.name}: пазарът на опции е затворен - продажбата ({why}) чака отварянето.")
            return
        if why:
            p.pop("wait_open", None)
            held = int(float(live.get("qty") or p["qty"]))
            o = client.close_position(p["contract"], qty=max(1, min(p["qty"], held))) or {}
            p["state"], p["closing"], p["exit_order"] = "closing", why, o.get("id")
            self.think(f"selling: {EXIT_EN.get(why, why)}", now, "info")

    # ---------- след прекъсване (спал / изключен компютър) ----------
    def flat_ts(self, p):
        """Кога най-късно позицията се затваря: 5 мин преди края на сесията в деня на входа."""
        if p.get("sess") == "asia":
            s = self.engine.asia_clock(p["opened"]).today
        elif p.get("sess") == "london":
            s = ss.london_session(ss.utc_date(p["opened"]))
        else:
            day = ss.ny_date(datetime.fromtimestamp(p["opened"], tz=timezone.utc))
            s = (ss.f369_session if p.get("sess") == "f369" else ss.session_for)(day, self.engine.calendar or None)
        return s.close_ts - cfg("CITY_FLAT_BEFORE_CLOSE", 5) * 60 if s.trading else p["opened"] + 86400

    def replay(self, p, bars, since, until, legacy=False):
        """Минава 1-мин свещите между since и until с правилата за изход (SL/TP, заключена печалба,
        време, края на сесията, изчезнал сетъп). -> (брой свещи, (време, цена, печалба, причина) или None).
        Позицията p се обновява (seen, now, pnl, заключване), но нищо не се записва."""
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
                    return n, (max(res[0], since),) + tuple(res[1:])  # не преди последния знак на живот
        finally:
            self.reading = saved
        return n, None

    def _replay_mt5(self, p, b, clock, legacy=False):
        s = p["side"]
        add = (p.get("spread") or 0.0) if s < 0 else 0.0  # свещите са bid; SELL излиза на ask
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
        """Позиция на симулация след прекъсване: минава пропуснатите свещи и затваря там, където
        роботът щеше да затвори, вместо по цената при събуждането. False = свещите още ги няма."""
        p = self.pos
        first = p.setdefault("gap_t", now)
        bars = ss.closed_bars(self.engine.history_bars(self, since), now)
        need = min(now - 90, self.flat_ts(p))
        if (not bars or bars[-1].t + ss.BAR_SECONDS < need - 60) and now - first < cfg("CITY_GAP_WAIT_SECONDS", 180):
            return False
        last = next((b for b in reversed(bars) if b.t + ss.BAR_SECONDS <= since), None)
        ref_px, a = p.get("now") or p.get("entry"), p.get("atr") or 0.0
        if p["kind"] == "mt5sim" and last and ref_px and abs(last.c - ref_px) > 4 * a + (p.get("spread") or 0) + 0.002 * ref_px:
            log.warning(f"{self.name}: свещите не съвпадат с последната цена ({last.c:.2f} / {ref_px:.2f}) - "
                        f"без преизчисляване след прекъсването.")
            bars = []  # не пипаме: продължава нормално по текущата цена
        n, res = self.replay(p, bars, since, now)
        p.pop("gap_t", None)
        if res:
            t, px, pnl, why = res
            log.info(f"{self.name}: след прекъсване ({n} мин без бота) сделката се затваря по свещите: "
                     f"{datetime.fromtimestamp(t):%H:%M} @ {px:.2f} ({why}).")
            self.book(t, px, pnl, why)
        else:
            p["seen"] = now
            if n:
                self.think(f"back online · caught up {n} missed minutes", now, "info")
        return True

    def repair_trade(self, h, now, marks):
        """Стара сделка, затворена след прекъсване по цената при събуждането (преди тази версия):
        преизчислява се по свещите. -> True (поправена), False (не трябва/не може), None (няма свещи)."""
        eng = self.engine
        row = eng.find_trade_row(self.name, h["opened"])
        if row is None or len(row) < 15 or row[4] != "симулация" or h.get("exit") in (None, h.get("entry")):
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
                # Свещите не съвпадат с цената на входа (напр. грешна часова зона): нищо не се пише.
                log.warning(f"{self.name}: свещите около {datetime.fromtimestamp(h['opened']):%H:%M} ({r0.close:.2f}) не "
                            f"съвпадат с входа ({entry:.2f}) - сделката не се преизчислява.")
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
        # До start роботът е работил и не е затворил; оттам нататък - правилата на версията, която я е отворила.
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
        log.info(f"{self.name}: сделката от {datetime.fromtimestamp(h['opened']):%H:%M} е преизчислена по свещите "
                 f"(компютърът е бил изключен): {fmt_money(old)} -> {fmt_money(pnl)} ({why}).")
        return True

    # ---------- приключена сделка ----------
    def book(self, now, exit_px, pnl, why):
        p = self.pos
        self.pos = None
        pnl = float(pnl or 0.0)
        test = p["kind"] in SIM_KINDS  # 04.12: тест (симулация) - отделно, не е в сметката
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
        log.info(f"{self.name}: затворена ({why}) {fmt_money(pnl, cur)}"
                 + (f" (тест, не е в сметката); тестове днес {fmt_money(self.test['pnl'], cur)}" if test else
                    f"; днес {fmt_money(self.realized, cur)}"))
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

    # ---------- за телефона ----------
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
            pos["test"] = p["kind"] in SIM_KINDS  # тест (симулация): не е в сметката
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


# ---------- роботите с 369 (24.12) ----------
LEVELS_EN = (("миналата седмица", "last week's"), ("вчера", "yesterday's"), ("Ню Йорк сутрин", "the New York morning"),
             ("Ню Йорк следобед", "the New York afternoon"), ("Лондон", "the London"), ("Азия", "the Asian"),
             ("връх", "high"), ("дъно", "low"))


def level_en(name):
    """Името на нивото от детектора, за града: "вчера дъно" -> "yesterday's low"."""
    for bg, en in LEVELS_EN:
        name = name.replace(bg, en)
    return name


class Worker369(Worker):
    """369 Time & Price на 1-минутни свещи. Сигналът, стопът и целта идват от детектора (strategy_369_detector.py),
    същият, който минава през бектеста. Държи сделката до стопа, до целта или до края на деня в Ню Йорк.
    Докато само симулира, роботът е сам за себе си: така резултатът му може да се сравни с бектеста. Пратят ли се
    истински поръчки, важат всички лимити на града, и за натрупването в свързани пазари."""
    scalper = False
    separate_test = True

    def __init__(self, spec, index, engine):
        super().__init__(spec, index, engine)
        self.compare = list(spec["compare"])
        self.compare_symbol = None  # името при брокера; търси го refresh_mt5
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
        return ss.Reading(t=bars[-1].t, close=bars[-1].c)  # детекторът не се връща назад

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


# ---------- градът ----------
class CityEngine:
    def __init__(self, *, now_fn=time.time, specs=None, mt5_spec=None, power_fn=default_power):
        self.now = now_fn
        self.power_fn = power_fn
        self.power, self._power_next, self._power_low = None, 0.0, set()
        self._blocks_noted = set()  # (символ, ден): вече казахме, че брокерът не търгува символа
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
        self.session_lock = None   # 04.12: ("goal" | "loss", ключ на сесията): без нови сделки до следващата
        self.session_info = {}
        self.dirty = True
        self.day = None
        self.day_start = {}
        self._alpaca = None
        self._alpaca_keys = None
        self._alpaca_check = 0.0
        self.alpaca_state, self.alpaca_key = "no_keys", ""
        self.alpaca_reason = "няма ключове: опциите работят на сухо (симулация)"
        self.alpaca_equity = None
        self._alpaca_bad = None  # ключовете, които Alpaca отказа (401)
        self._keyfile_sig, self._keyfile_retry, self._keyfile_note = None, 0.0, ""
        self._positions_cache = (0.0, None)
        self._control_mtime = None
        self._resume_mt5_req = 0.0
        self._pending_resume_mt5 = 0.0
        self._resumes = [None, 0]  # [ден, колко пъти дневният лимит е пуснат наново]
        self._export_req = 0.0
        self.ctl_session_max_loss = None
        self._trade_buffer = []
        self._errors = {}
        self._days_cache = (None, [])
        self._adopted = False
        self.markets_dirty, self.markets_rev, self._markets_key = True, 0, None
        self._repair_done, self._repair_t0 = False, None
        # 08.12: новините (news_guard.py), аварийната спирачка, батерията
        self.news = news_guard.NewsGuard(now_fn=now_fn, fetch=bool(cfg("NEWS_FETCH", True)), logger=log)
        self.brake = self.load_brake()
        self._brake_saved = 0.0
        self.battery_hold = False
        self.benched = {}  # 08.12: роботите на пауза, защото губеха (city_control.json "benched")
        self._unhealthy_since = 0.0
        self.reporter = bot_reports.Reporter(self)  # 08.12: сутрешният, вечерният и седмичният отчет
        self.load_state()
        self.apply_fix_file()

    # ---------- състояние ----------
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
        off = st.get("mt5_offset_v2")  # старото "mt5_offset" не се вярва: можеше да е от стар тик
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
        """logs/city_fix.json (идва с обновяване): връща посочените сделки към записаните им стойности
        (в историята и в city_trades.csv), за да се преизчислят отново по свещите. После -> .done."""
        try:
            with open(FIX_FILE, encoding="utf-8") as f:
                fix = json.load(f)
        except (OSError, ValueError):
            return
        for o in fix.get("outages") or []:  # сън от преди версията, която го засича сама
            if isinstance(o.get("from"), (int, float)) and isinstance(o.get("to"), (int, float)):
                self.note_outage(o["from"], o["to"], o.get("reason"), quiet=bool(o.get("quiet")))
        rows, changed = self._read_trades(), 0
        for item in fix.get("trades") or []:
            w = next((x for x in self.workers if x.id == item.get("worker")), None)
            h = w and next((x for x in w.history if x.get("opened") == item.get("opened")), None)
            if not h:
                continue
            old, old_t = float(h.get("pnl") or 0.0), h.get("t")
            for e in self.events:  # и редът в лентата долу
                if e.get("worker") == w.id and e.get("act") == "close" and e.get("t") == old_t:
                    e.update(text=f"{w.name} sold {usd(item['pnl'], self.currency(w.broker))} · "
                                  f"{EXIT_EN.get(item['why'], item['why'])}",
                             pnl=item["pnl"], why=item["why"], kind="win" if item["pnl"] >= 0 else "loss")
            for k in ("fixed", "kind", "u_entry", "u_exit"):
                h.pop(k, None)
            h.update(t=item["t"], exit=item["exit"], pnl=item["pnl"], why=item["why"], ret=item.get("ret"))
            h.update({k: item[k] for k in ("kind", "u_entry", "u_exit") if k in item})  # поправка, не преизчисляване
            w.realized = round(w.realized - old + item["pnl"], 2)
            if (old > 0) != (item["pnl"] > 0):
                w.wins += 1 if item["pnl"] > 0 else -1
                w.losses += -1 if item["pnl"] > 0 else 1
            w.clocked_out = item.get("clocked_out")
            for r in rows[1:]:
                if len(r) >= 15 and r[1] == w.name and r[8] == self._trade_key(item["opened"]) and item.get("csv"):
                    r[10:15] = [str(x) for x in item["csv"]]
            changed += 1
            log.info(f"{w.name}: сделката от {datetime.fromtimestamp(item['opened']):%H:%M} е върната за ново "
                     f"преизчисляване ({fmt_money(old)} -> {fmt_money(item['pnl'])}).")
        if changed and len(rows) > 1:
            tmp = TRADES_FILE + ".tmp"
            try:
                with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                    csv.writer(f, delimiter=";").writerows(rows)
                os.replace(tmp, TRADES_FILE)
            except OSError as e:
                log.warning(f"city_trades.csv не се върна ({e}).")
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

    # ---------- брокерите ----------
    def alpaca_client(self):
        """AlpacaClient, ако в .env има ключове (проверява се всяка минута), иначе None."""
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
                self.alpaca_reason = "" if keys else "няма ключове: опциите работят на сухо (симулация)"
                if keys and not keys[2]:
                    self._alpaca, self.alpaca_state = None, "error"
                    self.alpaca_reason = "ALPACA_PAPER=false: градът търгува опции само в paper сметка"
            if keys is None:
                self.alpaca_reason = self._keyfile_note or "няма ключове: опциите работят на сухо (симулация)"
            if self._alpaca is not None:
                try:
                    acc = self._alpaca.account()
                    self.alpaca_equity = float(acc.get("equity") or 0) or None
                    if acc.get("status") not in (None, "ACTIVE"):
                        raise HttpError(0, f"сметката в Alpaca е {acc.get('status')}")
                    if self.day_start.get("options") is None and acc.get("last_equity"):
                        self.day_start["options"] = float(acc["last_equity"])
                    self.alpaca_state, self.alpaca_reason = "ok", ""
                except HttpError as e:
                    self.alpaca_state = "error"
                    if e.code in (401, 403):
                        self._alpaca_bad = self._alpaca_keys
                    self.alpaca_reason = ("ключовете не се приемат (401)" if e.code in (401, 403)
                                          else f"Alpaca не отговаря: {e.text}")
                    self._alpaca_check = now + (300 if e.code in (401, 403) else 60)
        return self._alpaca if self.alpaca_state == "ok" else None

    def import_key_file(self, now, keys):
        """Файлът "alpaca" на работния плот (Key и Secret от Paper Trading, както са копирани от сайта):
        когато в .env няма ключове, когато Alpaca е отказала тези в .env, или когато файлът е сменен,
        двойките от него се проверяват в Alpaca и вярната се записва в .env. Тайната не стига до лога
        и до града; файлът на човека не се пипа. Повторен опит само при промяна на файла (или след 5 мин
        при грешка в мрежата)."""
        try:
            files = alpaca_key_files()
        except Exception as e:  # работният плот е украса: грешка тук не спира града
            log.warning(f"Alpaca: файлът с ключове не се прочете ({e}).")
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
                log.info(f"Alpaca paper: ключовете от {path} са проверени и записани в .env ({mask_key(info)}). "
                         "Опциите минават на Alpaca paper. Файлът на работния плот вече не е нужен.")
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
            log.warning(f"Позициите в Alpaca не се прочетоха ({e}).")
            return None
        self._positions_cache = (self.now(), cached)
        return cached

    def symbol_block(self, w):
        """Празен низ = брокерът приема сделки; иначе съдържа причината за отказа."""
        return self.mt5.trade_block(w.symbol) if self.mt5 and self.mt5.login and w.symbol else ""

    def note_block(self, w, why, now):
        """Брокерът не позволява търговия в символа: казва се веднъж на ден за символа."""
        key = (w.symbol, self.day)
        if key in self._blocks_noted:
            return
        self._blocks_noted.add(key)
        simulate = cfg("CITY_ALLOW_SIMULATION", False)
        action = "simulating, no orders" if simulate else "waiting, no simulation or orders"
        log.warning(f"{w.name}: брокерът не позволява търговия в {w.symbol} ({why}). {action}.")
        names = " & ".join(x.name for x in self.workers if x.broker == "mt5" and x.symbol == w.symbol)
        self.event(f"{names}: {why} · {action}", "warn", w, act="broker")
        for x in self.workers:
            if x.broker == "mt5" and x.symbol == w.symbol:
                x.think(f"{why} · {action}", now, "warn")

    def live_reason(self, broker):
        if broker == "mt5":
            return self.mt5.live_reason() if self.mt5 and self.mt5.login else "няма връзка с MT5"
        if not cfg("CITY_ALLOW_PAPER_OPTIONS", False):
            return "Alpaca paper is disabled; only MT5 demo orders are enabled"
        return "" if self.alpaca_state == "ok" else (self.alpaca_reason or "няма ключове за Alpaca")

    def broker_ok(self, broker):
        if broker == "mt5":
            return bool(self.mt5 and self.mt5.ok)
        return self.feed is not None and (any(self.feed.bars.values()) or not self.feed.error)

    def broker_reason(self, broker):
        if broker == "mt5":
            return self.mt5.reason if self.mt5 else "MT5 е изключен"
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

    # ---------- данни ----------
    def typical_spread(self, symbol):
        s = self.spreads.get(symbol)
        return statistics.median(s) if s and len(s) >= 30 else None

    def bars_for(self, w):
        return self.mt5_bars.get(w.symbol, []) if w.broker == "mt5" else (self.feed.bars.get(w.underlying, [])
                                                                           if self.feed else [])

    def history_bars(self, w, since):
        """1-мин свещи поне от since (за прекъсване): при MT5 тегли повече назад, ако трябва."""
        bars = self.bars_for(w)
        if w.broker == "mt5" and (not bars or bars[0].t > since) and self.mt5 and self.mt5.ok and w.symbol:
            need = int((self.now() - since) // 60) + 180
            if need > len(bars):
                try:
                    bars = self.mt5.bars(w.symbol, min(20000, need)) or bars
                except Exception as e:
                    log.warning(f"{w.name}: старите свещи не се прочетоха ({e}).")
        return bars

    def alive_marks(self):
        """Моменти, в които градът със сигурност е работил: събития, нормални сделки (отваряне и
        затваряне) и отварянето на сделките след прекъсване (но не тяхното затваряне)."""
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
        """Поправя реда на сделката в city_trades.csv (затваряне, цена, печалба, причина)."""
        self.flush_trades()
        rows = self._read_trades()
        for r in rows[1:]:
            if r == old_row:
                r[10], r[11], r[12] = self._trade_key(h["t"]), str(round(h["exit"], 5)), str(round(h["pnl"], 2))
                r[13] = "" if h.get("ret") is None else f"{h['ret'] * 100:.1f}%"
                r[14] = EXIT_TEXT.get(h["why"], h["why"]) + " (по свещите след прекъсване)"
                break
        else:
            return
        tmp = TRADES_FILE + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8-sig", newline="") as f:
                csv.writer(f, delimiter=";").writerows(rows)
            os.replace(tmp, TRADES_FILE)
        except OSError as e:  # отворен в Excel
            log.warning(f"city_trades.csv не се поправи ({e}).")

    def repair_gap_trades(self, now):
        """Еднократно след обновяването: сделки, затворени от старата версия по цената при
        събуждането на компютъра, се преизчисляват по свещите. Признак: държана по-дълго от
        позволеното (CITY_MAX_HOLD_MINUTES), т.е. ботът не е работил през това време."""
        if self._repair_done:
            return
        self._repair_t0 = self._repair_t0 or now
        limit = (cfg("CITY_MAX_HOLD_MINUTES", 45) + 5) * 60
        pending = fixed = False
        marks = self.alive_marks()  # веднъж, преди поправките: поправеното не е признак на живот
        for w in self.workers:
            for h in w.history:
                if h.get("kind") or h.get("fixed") or h.get("t", 0) - h.get("opened", 0) <= limit or w.missing:
                    continue
                try:
                    res = w.repair_trade(h, now, marks)
                except Exception as e:
                    log.warning(f"{w.name}: сделката не се преизчисли ({e}).")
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
        if not near and any(w.asia for w in self.workers):  # азиатската сесия на златото
            near = self.asia_window(now) is not None
        if not near and any(w.london for w in self.workers):  # 08.12: лондонската сесия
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
                if w.compare_symbol is None:  # без сравнителния пазар няма SMT, т.е. няма и 369
                    w.symbol, names = None, w.compare
            if w.symbol is None:
                w.missing = True
                log.info(f"{w.name}: няма {'/'.join(names)} при този брокер - роботът не се показва.")
            else:
                log.info(f"{w.name}: търгува {w.symbol}.")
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
        """След рестарт: позиция с magic на робот, която не е в състоянието, се поема обратно."""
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
            a = self.asia_clock(opened).today  # отворена в азиатската сесия: важи нейният край
            lo = ss.london_session(ss.utc_date(opened))
            sess = ("f369" if w.strategy == "f369" else "london" if w.london and lo.trading and lo.open_ts <= opened < lo.close_ts else
                    "asia" if w.asia and a.trading and a.open_ts <= opened < a.close_ts else "us")
            w.pos = {"kind": "mt5", "ticket": p.ticket, "symbol": p.symbol, "side": side, "lot": float(p.volume),
                     "entry": float(p.price_open), "sl": float(p.sl), "tp": float(p.tp), "now": float(p.price_current),
                     "pnl": float(p.profit), "opened": opened, "sess": sess}
            log.info(f"{w.name}: поемам отворената позиция {p.ticket} ({p.symbol}).")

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
            log.warning(f"Календарът на борсата от Alpaca не се прочете ({e}); ползвам правилата на NYSE.")
            self._calendar_day = day

    # ---------- азиатската сесия (злато) ----------
    def asia_clock(self, now):
        o, c = cfg("CITY_ASIA_HOURS_UTC", (ss.ASIA_OPEN_UTC, ss.ASIA_CLOSE_UTC))
        return ss.asia_clock(now, tuple(o), tuple(c))

    def asia_window(self, now):
        """Часовникът на азиатската сесия от час преди Токио до 30 мин след Хонконг, иначе None."""
        a = self.asia_clock(now)
        if a.today.trading and a.today.open_ts - 3600 <= now < a.today.close_ts + 1800:
            return a
        nxt = self.asia_clock(now + 3600).today  # Токио отваря в 00:00 UTC: часът преди това е предния ден
        if nxt.trading and nxt.open_ts - 3600 <= now < nxt.open_ts:
            return ss.Clock("pre", nxt, nxt.open_ts, int(now))
        return None

    def london_window(self, now):
        """08.12: часовникът на лондонската сесия от 30 мин преди отварянето до края ѝ (9:30 в Ню Йорк), иначе None."""
        lo = ss.london_clock(now)
        if lo.today.trading and lo.today.open_ts - 1800 <= now < lo.today.close_ts:
            return lo
        return None

    def kind_clock(self, kind, now):
        return ss.london_clock(now) if kind == "london" else self.asia_clock(now)

    def clock_for(self, w, now, clock):
        """Часовникът на робота: отворената в момента негова сесия (Азия, Лондон, Ню Йорк); извън тях -
        азиатската/лондонската преди и след нея (за надписите), иначе сесията в Ню Йорк."""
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

    # ---------- нов ден ----------
    def roll_day(self, clock):
        day = clock.today.day
        if any(w.asia or w.london for w in self.workers):
            # Денят започва с азиатската сесия на златото (00:00 UTC, 02:00 в София), а не в полунощ в Ню
            # Йорк (07:00 в София), иначе сесията в Азия би се разделила на два дни с отделни лимити.
            day = max(day, ss.utc_date(clock.now_ts))
        if self.day == day:
            return
        if self.day is not None:
            self.archive_day(self.day)
        same = clock.today.day == day  # с азиатската сесия денят идва преди денят в Ню Йорк
        log.info(f"Нов ден на борсата: {day}" + (f" ({clock.today.holiday})" if same and clock.today.holiday else
                                                   " (ранно затваряне 13:00)" if same and clock.today.early else ""))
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
        if tests:  # само за сведение: тестовете не влизат в резултата на деня
            rec["test"] = {"pnl": round(sum(x["pnl"] for x in tests), 2), "trades": sum(x["trades"] for x in tests)}
        if asleep:
            rec["asleep_min"] = asleep
        days.append(rec)
        self.write_days(days)

    def write_days(self, days):
        days.sort(key=lambda d: d["date"])
        write_json_atomic(DAYS_FILE, {"version": 1, "days": days[-90:]})
        self._days_cache = (None, [])

    # ---------- компютърът спи: изпуснати сесии ----------
    def check_outage(self, now):
        """Между две стъпки на града са минали минути или дни: компютърът е спал или е бил изключен.
        Записва колко от сесиите е изпуснато. Стъпката обикновено е 5 s; рестарт отнема под минута."""
        last, self.alive_ts = self.alive_ts, now
        if int(now // 60) != self._alive_key:  # състоянието (и "жив до") се записва поне веднъж в минута
            self._alive_key, self.dirty = int(now // 60), True
        if last and now - last > cfg("CITY_OUTAGE_SECONDS", 300):
            p = self.power or {}
            reason = None
            if p.get("ac") is False:
                reason = ("the battery ran out" if p.get("pct") is not None and p["pct"] <= 15
                          else "it was on battery")
            self.note_outage(last, now, reason)

    def note_outage(self, t0, t1, reason=None, quiet=False):
        """Компютърът не е работил от t0 до t1. Изцяло изпуснатите сесии влизат в city_days.json като
        missed; частично изпуснатите - като минути "asleep_min" на деня. Събитие в града, ако е изпусната търговия."""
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
        log.warning(f"Компютърът не е работил {span_text(t1 - t0)} ({local_day_hhmm(t0)} -> {local_day_hhmm(t1)})"
                    + (f"; изпуснати сесии: {', '.join(x.isoformat() for x in missed)}" if missed else "")
                    + (f"; изпусната търговия {span_text(lost_total)}" if lost_total and not missed else "")
                    + (f" ({reason})" if reason else "") + ".")
        if t1 - t0 >= 1800 and not quiet:  # 08.12: и в телефона / Telegram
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
        """Минутите сън към деня: текущият ден - в паметта (влизат при архива); минал ден - направо във файла."""
        key = d.isoformat()
        cur = self.day or ss.to_et(datetime.fromtimestamp(self.now(), tz=timezone.utc)).date()
        if d >= cur:
            if not missed:
                self.asleep[key] = int(self.asleep.get(key, 0)) + int(minutes)
                self.dirty = True
                return
            if d == self.day and any(w.trades for w in self.workers if w.day == d):
                return  # денят има сделки: значи не е изцяло изпуснат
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

    # ---------- захранването (лаптоп на батерия) ----------
    def check_power(self, now):
        """На всеки 30 s: зарядно или батерия. На батерия градът предупреждава: когато свърши, Windows
        приспива лаптопа и всички роботи спират (така беше изпусната сесията на 30.11)."""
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
                log.warning(f"Лаптопът е на батерия ({pct}%). Включи зарядното: когато батерията свърши, "
                            "Windows приспива компютъра и роботите спират.")
                self.event(f"Laptop unplugged · battery{txt} · plug in the charger, or the robots stop "
                           "when the battery runs out", "warn", act="power")
            for lim in (30, 15):
                if pct is not None and pct <= lim and lim not in self._power_low:
                    self._power_low.add(lim)
                    log.warning(f"Батерията е {pct}% - лаптопът скоро ще заспи. Включи зарядното.")
                    self.event(f"Battery{txt} · the laptop will sleep soon and the robots will stop · plug in now",
                               "stop", act="power")
            hold = float(cfg("CITY_BATTERY_HOLD_PERCENT", 12) or 0)
            if hold > 0 and pct is not None and pct <= hold and not self.battery_hold:
                # 08.12: опциите нямат стоп при брокера - ако лаптопът заспи с отворена опция, тя остава без надзор
                # (така SPY изтече на 07.12). Затварят се сега; MT5 сделките си имат SL/TP при брокера.
                self.battery_hold = True
                for w in self.workers:
                    if w.pos and w.broker == "options" and w.pos.get("kind") not in SIM_KINDS:
                        w.pos["flatten"] = "battery"
                log.warning(f"Батерията е {pct}%: опциите се затварят и нови сделки няма до включване на зарядното.")
                self.event(f"Battery{txt}: closing option trades, no new trades until the charger is in", "stop",
                           act="power")
                notify(f"Battery {pct}%: the laptop will sleep soon. Option trades closed, no new trades until the "
                       "charger is plugged in.")
        elif p.get("ac") is True and prev.get("ac") is False:
            log.info(f"Зарядното е включено (батерия{txt}).")
            self.event(f"Charger plugged in · battery{txt}", "info", act="power")
            if self.battery_hold:
                self.battery_hold = False
                log.info("Зарядното е включено: роботите отново отварят сделки.")

    # ---------- сделки ----------
    def record_trade(self, w, p, exit_px, pnl, ret, why, now):
        mode = {"mt5": "демо", "mt5sim": "симулация", "option": "Alpaca paper", "optsim": "симулация"}[p["kind"]]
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
            log.warning(f"city_days.json не се записа ({e}).")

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
            pass  # отворен в Excel: записва се при следващата сделка

    # ---------- контрол от телефона ----------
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
            self._mt5_next = 0.0  # принудително опресняване на идентичността и баланса преди възобновяване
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
                log.info(f"{w.name}: {'на пауза' if w.paused else 'продължава'} (от телефона).")
        self.apply_sessions(ctl.get("sessions"))
        self.maybe_export_fx(ctl)
        try:  # 10.12: лимитът загуба на сесията без рестарт ("session_max_loss": 0 = изключен; без ключ - config.py)
            v = ctl.get("session_max_loss")
            self.ctl_session_max_loss = None if v is None else max(0.0, float(v))
        except (TypeError, ValueError):
            self.ctl_session_max_loss = None

    def apply_city_resume(self):
        """Еднократно възобновява City MT5 след изрично искане, само в закачената MetaQuotes-Demo сметка.

        Запазва realized/history/trades, но задава нова отправна точка за дневните 0.5%/2% лимити.
        Индивидуално спрени за max_loss роботи, целите, паузите и другите предпазители остават спрени.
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
            log.error("Възобновяването на City MT5 е отказано: активната сметка не е закачената MetaQuotes-Demo.")
            return
        if not self.mt5.ok or self.mt5.balance <= 0:
            return  # изчаква връзка с правилната демо сметка; не изразходва заявката
        reason = self.mt5.live_reason()
        if reason:
            self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
            self.event(f"City MT5 resume request refused: {reason}", "stop", act="resume_refused",
                       broker="mt5", login=self.mt5.login, server=self.mt5.server)
            log.warning(f"Възобновяването на City MT5 е отказано: {reason}.")
            return

        today, cap = str(self.day), int(cfg("CITY_MAX_RESUMES_PER_DAY", 1) or 0)
        used = self._resumes[1] if self._resumes[0] == today else 0
        if cap > 0 and used >= cap:  # 24.12: лимит, който се нулира без край, не е лимит (14-15.12: три пъти)
            self._resume_mt5_req, self._pending_resume_mt5 = req, 0.0
            self.event(f"City MT5 resume request refused: the daily loss limit was already restarted {used}x today "
                       "(CITY_MAX_RESUMES_PER_DAY). It resets by itself tomorrow.", "stop", act="resume_refused",
                       broker="mt5", login=self.mt5.login, server=self.mt5.server)
            log.warning(f"Възобновяването на City MT5 е отказано: днес лимитът вече е пускан наново {used} път(и) "
                        "(CITY_MAX_RESUMES_PER_DAY в config.py).")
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
        log.warning(f"City MT5 е възобновен по изрично искане на MetaQuotes-Demo при баланс "
                    f"{self.mt5.balance:.2f}; предишният резултат {old_pnl:.2f} е запазен, "
                    "новите лимити 0.5%/робот и 2.0%/City важат от тази отправна точка.")

    def apply_sessions(self, over):
        """10.12: в кои сесии търгува всеки робот, без рестарт: city_control.json "sessions":
        {"gbpusd-orb": ["london", "us"]} (от проверката върху историята). Без запис за робота - сесиите
        от config.py. Празен списък не спира робота (за това е паузата)."""
        over = over if isinstance(over, dict) else {}
        for w in self.workers:
            if w.strategy == "f369":
                continue  # часовете са част от самата стратегия
            want = over.get(w.id)
            if isinstance(want, list):
                want = [k for k in ("asia", "london", "us") if k in want]
            else:
                want = list(w.base_sessions)
            if want and tuple(want) != w.sessions:
                w.spec = {**w.spec, "sessions": want}
                w.think(f"sessions now: {w.sessions_text()}", kind="info")
                log.info(f"{w.name}: търгува в {w.sessions_text()} (city_control.json).")

    def maybe_export_fx(self, ctl):
        """10.12: "export_fx": <време> в city_control.json пуска веднъж export_fx.py във фонов процес: 60 дни
        минутни цени на валутите и металите от MT5 в logs/fx (само чете цени, не търгува). Не и ако в logs/fx
        вече има износ, по-нов от заявката."""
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
            log.info("Износ на цените на валутите и металите (export_fx.py) - пуснат във фонов процес "
                     "(logs/export_fx.log).")

    # ---------- целта и лимитът на сесията (04.12) ----------
    def current_session(self, now, clock):
        """(ключ, начало) на сесията, в която е градът: азиатската (злато, сребро), лондонската или в Ню Йорк."""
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
        """Истинският резултат на сделките, отворени в тази сесия: затворени + отворените в момента."""
        closed = sum(float(h.get("pnl") or 0.0) for w in self.workers for h in w.history
                     if (h.get("opened") or 0) >= start - 1800)
        open_ = sum(w.unrealized() for w in self.workers if w.pos and (w.pos.get("opened") or 0) >= start - 1800)
        return round(closed + open_, 2)

    def session_lock_text(self):
        kind = self.session_lock[0] if self.session_lock else ""
        return ("session goal reached · green locked" if kind == "goal" else
                "session loss limit · done for this session" if kind == "loss" else "")

    def session_guard(self, now, clock):
        """Сесията стигне ли CITY_SESSION_TARGET_USD (напр. +3000), печалбата се прибира: отворените
        сделки се затварят и нови няма до следващата сесия. При CITY_SESSION_MAX_LOSS_USD загуба - нови
        сделки няма до следващата сесия (отворените си остават със SL/TP)."""
        key, start = self.current_session(now, clock)
        if self.session_lock and self.session_lock[1] != key:
            log.info(f"Нова сесия ({key}): роботите отново търгуват.")
            self.session_lock = None
        pnl = self.session_pnl(start)
        target = float(cfg("CITY_SESSION_TARGET_USD", 0) or 0)
        max_loss = float(cfg("CITY_SESSION_MAX_LOSS_USD", 0) or 0)
        if self.ctl_session_max_loss is not None:  # 10.12: city_control.json "session_max_loss" (0 = изключен)
            max_loss = self.ctl_session_max_loss
        if self.session_lock and self.session_lock[0] == "loss" and (
                max_loss <= 0 or (self.ctl_session_max_loss is not None and pnl > -max_loss)):
            # 10.12: лимитът е изключен, или вдигнат от city_control.json над загубата (след рестарт
            # заключването идва от city_state.json)
            log.info(f"Лимитът загуба на сесията вече е {'изключен' if max_loss <= 0 else usd(max_loss)}: "
                     f"роботите отново търгуват.")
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
            log.info(f"Целта на сесията е стигната ({pnl:.2f} USD): отворените сделки се затварят, нови няма до "
                     f"следващата сесия.")
        elif max_loss > 0 and pnl <= -max_loss:
            self.session_lock = ("loss", key)
            self.event(f"Session loss limit {usd(pnl)} · no new trades this session", "stop", act="halt")
            log.warning(f"Лимитът загуба на сесията ({pnl:.2f} USD): нови сделки няма до следващата сесия.")
        self.session_info["locked"] = self.session_lock[0] if self.session_lock else None
        if self.session_lock:
            self.dirty = True

    # ---------- 08.12: здраве - известие, ако роботите в MT5 не могат да търгуват ----------
    def mt5_session_open(self, now, clock):
        for w in self.workers:
            if w.broker != "mt5" or w.missing or w.paused:
                continue
            c = self.clock_for(w, now, clock)
            if c.today.kind in w.sessions and c.today.trading and c.today.open_ts <= now < c.today.close_ts:
                return True
        return False

    def health_check(self, now, clock):
        """В отворена сесия MT5 не търгува над 10 мин (Algo Trading е изключен, няма връзка): известие веднъж на час.
        Ботът сам рестартира MT5 с включен Algo Trading (mt5_autostart), но ако се изключва пак, трябва човек."""
        allowed = set(cfg("CITY_LIVE_ALLOWLIST", []) or [])
        wants_live = (self.mt5 is not None and self.mt5.spec.get("mode") == "live" and not config.DRY_RUN
                      and any(w.broker == "mt5" and w.id in allowed for w in self.workers))
        if not wants_live or not self.mt5_session_open(now, clock):  # 24.12: в симулация няма какво да спре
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
                   "MT5 is not connected" if "връзка" in why or "MT5" in why else why)
            notify(f"MT5 robots can't trade for {span_text(now - self._unhealthy_since)} ({why}). The bot keeps "
                   "restarting MT5 with Algo Trading on; if it keeps going off, check MT5 on the laptop.",
                   dedupe_seconds=3600, key="mt5-cannot-trade")

    # ---------- 08.12: без натрупване на сделки в свързани пазари ----------
    def exposure_group(self, market):
        m = str(market or "").upper()
        for g, members in (cfg("CITY_EXPOSURE_GROUPS", {}) or {}).items():
            if any(m == str(x).upper() or m.startswith(str(x).upper()) for x in members):
                return g
        if currency_legs(m, 1):
            return m[:6]  # 10.12: валутна двойка без своя група: групата е самата двойка (BUY и SELL в нея - не)
        return None

    def open_bets(self, w, live):
        """10.12: отворените сделки, които се броят срещу нова сделка на w: [(пазар, посока)]. На другите
        роботи при същия брокер (истинските срещу истинските, тестовите срещу тестовите) и, при истинска
        сделка в MT5, на другите ботове там (AI ботът, Telegram). Ръчните (magic 0) не се броят."""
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
        """'' или защо роботът не влиза: в същата група (злато и сребро, индексите в САЩ) вече има сделка в
        обратната посока (роботите не се бият помежду си и с AI бота) или CITY_GROUP_MAX_SAME сделки в същата.
        Броят се и сделките на другите ботове в MT5 (AI ботът, Telegram); симулираните - само срещу симулирани.
        08.12: сделките, отворени на ръка в MT5 (magic 0), не се броят - роботите търгуват независимо от тях.
        08.12 вечер: броят се сделките при същия брокер - фондовете в MT5 (QQQM, IWM) и опциите в Alpaca
        (QQQ, IWM) са отделни сметки и не си пречат.
        10.12: валутна двойка без своя група е група сама за себе си, а CITY_CURRENCY_MAX_SAME ограничава
        залозите в една посока на всяка валута (вижте currency_legs)."""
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
        # 10.12: и по валути. BUY EURUSD и BUY GBPUSD са два залога, че доларът ще падне: трети такъв (BUY
        # AUDUSD, SELL USDJPY...) чака, докато някой от тях се затвори. Металите се броят в своята група.
        cap = int(cfg("CITY_CURRENCY_MAX_SAME", 0) or 0)
        legs = currency_legs(w.market, side) if cap > 0 else {}
        for cur, sgn in legs.items():
            n = sum(1 for m, s in bets if currency_legs(m, s).get(cur) == sgn)
            if n >= cap:
                return f"{n} trades already bet on {cur} going {'up' if sgn > 0 else 'down'}"
        return ""

    # ---------- 08.12: аварийна спирачка при спад от върха ----------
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
            log.warning(f"brake.json не се записа ({e}).")

    def brake_tripped(self, broker):
        return bool(self.brake["tripped"].get(broker))

    def brake_equity(self, broker):
        """(ключ на сметката, капитал) или (None, None)."""
        if broker == "mt5":
            if self.mt5 and self.mt5.ok and self.mt5.login and self.mt5.equity:
                return f"mt5:{self.mt5.account_key}", float(self.mt5.equity)
            return None, None
        if self.alpaca_state == "ok" and self.alpaca_equity:
            return "alpaca", float(self.alpaca_equity)
        return None, None

    def brake_guard(self, now):
        """Капиталът падне ли с BRAKE_DRAWDOWN_PERCENT под най-високата си стойност, всички сделки на ботовете в
        тази сметка се затварят и нови няма, докато не натиснеш "Продължи" в телефона (стоп до преглед)."""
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
            log.warning(f"АВАРИЙНА СПИРАЧКА ({name}): капиталът {eq:,.2f} е {drop:.1f}% под върха {peak:,.2f}. "
                        f"Всички сделки се затварят (и {closed} на AI бота/Telegram), нови няма до 'Продължи' в телефона."
                        + (f" Отворени на ръка: {len(manual)} - тях ботът НЕ ги затваря." if manual else ""))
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
        """Позициите, които не са отворени от бот: спирачката ги брои в капитала, но не ги затваря."""
        bots = {int(config.MAGIC_NUMBER), *config.other_bot_magics()} | {int(w.magic) for w in self.workers if w.magic}
        return [p for p in self.mt5.all_positions() or [] if int(getattr(p, "magic", 0) or 0) not in bots]

    def close_other_bots(self):
        """Спирачката в MT5: затваря и позициите на AI бота и на Telegram (те спират сами по brake.json)."""
        n = 0
        others = {int(config.MAGIC_NUMBER), int(getattr(config, "TELEGRAM_MAGIC", 0) or 0)}
        for p in self.mt5.all_positions() or []:
            if getattr(p, "magic", 0) in others:
                res = self.mt5.close(p, "brake")
                if res.get("status") == "done":
                    n += 1
                else:
                    log.warning(f"Спирачка: позиция {p.ticket} не се затвори ({res.get('text')}).")
        return n

    def brake_resume(self, ts):
        """'Продължи' от телефона: върхът става днешният капитал и търговията продължава."""
        for broker in list(self.brake["tripped"]):
            if ts > float(self.brake["tripped"][broker].get("at") or 0):
                key, eq = self.brake_equity(broker)
                if key:
                    self.brake["peak"][key] = eq
                self.brake["tripped"].pop(broker, None)
                log.info(f"Аварийната спирачка ({broker}) е освободена от телефона: търговията продължава.")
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

    # ---------- предпазител за целия град ----------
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
                log.warning(f"Лимит загуба на града ({broker}): {total:.2f} - всички роботи спират до утре.")

    # ---------- един цикъл ----------
    def step(self):
        now = self.now()
        self.refresh_calendar(now)
        clock = ss.market_clock(now, self.calendar or None)
        self.check_outage(now)  # преди check_power: причината е захранването отпреди съня
        self.check_power(now)
        self.read_control()
        try:
            self.news.refresh(now)  # 08.12: календарът с новините (на фонова нишка)
        except Exception as e:
            log.exception(f"Календарът с новините: {e}")
        try:
            self.refresh_mt5(now, clock)
        except Exception as e:  # MT5 е второстепенен за опциите: те продължават
            log.exception(f"MT5: {e}")
        try:
            self.apply_city_resume()
        except Exception as e:
            log.exception(f"Възобновяването на City MT5: {e}")
        try:
            self.refresh_equities(now, clock)
        except Exception as e:
            log.exception(f"Свещите за акциите: {e}")
        self.repair_gap_trades(now)
        if self._repair_done:  # денят се сменя след поправката (иначе сделките на стария ден изчезват)
            self.roll_day(clock)
        for w in self.workers:
            try:
                w.error = ""
                w.step(now, self.clock_for(w, now, clock))
            except Exception as e:
                w.error = f"error: {e}"
                w.status, w.status_text = "error", w.error
                key = (w.id, str(e))
                if now - self._errors.get(key, 0) > 300:  # една и съща грешка - веднъж на 5 мин
                    self._errors[key] = now
                    log.exception(f"{w.name}: {e}")
        self.city_guard()
        self.session_guard(now, clock)
        try:
            self.brake_guard(now)
        except Exception as e:  # спирачката не бива да спира търговията с грешка
            log.exception(f"Аварийната спирачка: {e}")
        try:
            self.health_check(now, clock)
            self.reporter.tick(now)
        except Exception as e:
            log.exception(f"Отчетите: {e}")
        if self.dirty:
            self.save_state()
        self.flush_trades()
        if self.markets_dirty or int(now // 60) != self._markets_key:
            try:
                write_json_atomic(MARKETS_FILE, self.markets_snapshot(now, clock))
                self.markets_rev, self._markets_key, self.markets_dirty = int(now), int(now // 60), False
            except Exception as e:  # графиките са украса: грешка в тях не спира търговията
                log.exception(f"city_markets.json: {e}")
                self._markets_key = int(now // 60)
        write_json_atomic(CITY_FILE, self.snapshot(now, clock))
        return clock

    # ---------- графиките на пазарите (страничните екрани в града) ----------
    def market_session(self, now, clock):
        """Днешната сесия, ако е започнала; иначе последната (вечер и през уикенда)."""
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
            # Графиката е на сесията, в която някой робот на този пазар търгува сега (Азия, Лондон, 369).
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
            # 04.12: тестовите (симулирани) сделки отделно: не влизат в totals и в сметката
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

    # ---------- работа ----------
    def run(self, parent_pid=None):
        from trading_core import pid_alive, stop_requested
        log.info(f"Градът тръгна: {len(self.workers)} робота "
                 f"({', '.join(w.name for w in self.workers)}). Спиране: файл STOP или затваряне на AI бота.")
        next_parent = 0.0
        clock = None
        try:
            while True:
                if stop_requested():
                    log.info("Намерен файл STOP - градът спира. Отворените позиции остават със своите SL/TP.")
                    break
                if parent_pid and time.monotonic() >= next_parent:
                    next_parent = time.monotonic() + 10
                    if not pid_alive(parent_pid):
                        log.info("AI ботът (sync_bot) вече не работи - градът спира.")
                        break
                t0 = time.monotonic()
                clock = self.step()
                time.sleep(max(0.5, cfg("CITY_LOOP_SECONDS", 5) - (time.monotonic() - t0)))
        except KeyboardInterrupt:
            log.info("Градът спира (Ctrl+C).")
        finally:
            self.save_state()
            self.flush_trades()
            if clock is not None:
                write_json_atomic(CITY_FILE, self.snapshot(self.now(), clock, running=False))


# ---------- старт ----------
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
    """Сметката от accounts.toml, в която търгува и Telegram копирането ('main')."""
    try:
        from accounts import load_accounts
        from signal_copier import copier_account
        acc = copier_account([a for a in load_accounts(config.ACCOUNTS_FILE) if a.enabled])
        if acc is not None:
            return acc.as_dict()
    except Exception as e:
        log.warning(f"accounts.toml не се прочете ({e}) - градът ползва отворения MT5.")
    return {"terminal": os.getenv("MT5_PATH") or None, "mode": "dry_run" if config.DRY_RUN else "live"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Градът: роботи-скалпери в сесията на американската борса")
    parser.add_argument("--parent", type=int, default=None, help="PID на sync_bot (градът спира с него)")
    parser.add_argument("--once", action="store_true", help="един цикъл и край (проверка)")
    args = parser.parse_args(argv)
    setup_logging(console=not args.parent)
    if not cfg("CITY_ENABLED", True):
        log.info("Градът е изключен (CITY_ENABLED = False в config.py).")
        return 0
    from trading_core import acquire_instance_lock, release_instance_lock, remove_pid, write_pid
    if not acquire_instance_lock(wait=30.0, name=INSTANCE_LOCK):
        log.info("Градът вече работи (друг city_bot.py) - втори не пускам.")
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
