"""
scalp_strategies.py
-------------------
Стратегиите на "града" (city_bot.py). Работят върху 1-минутни свещи в сесията на
американската борса (9:30-16:00 по Ню Йорк):
  vwap   затваряне над VWAP на сесията = BUY (call), под него = SELL (put)
  ema50  затваряне над/под 50 EMA
  orb    пробив на диапазона от първите 15 минути (9:30-9:45)
Тук няма MT5 и мрежа: само календар, индикатори и сигнали, затова се тестват лесно.
Времената са UTC секунди (epoch), свещта се води по времето на отварянето си.
"""
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from execution_costs import new_york_offset_hours

BAR_SECONDS = 60
STRATEGY_NAMES = {"vwap": "VWAP", "ema50": "50 EMA", "orb": "15-мин диапазон", "f369": "369 Time & Price"}


# ---------- календар на NYSE (без външни данни) ----------
def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year):
    """Великден по григорианския календар (Gauss/Meeus)."""
    a, b, c = year % 19, year // 100, year % 100
    d, e = b // 4, b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = c // 4, c % 4
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month = (h + l_ - 7 * m + 114) // 31
    return date(year, month, (h + l_ - 7 * m + 114) % 31 + 1)


def _observed(d):
    """Празник в събота се почива в петък, в неделя - в понеделник."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_holidays(year) -> dict:
    """{дата: име} - дните, в които NYSE е затворена."""
    out = {}
    ny = date(year, 1, 1)
    if ny.weekday() != 5:  # Нова година в събота не се почива в петък 31 декември
        out[_observed(ny)] = "Нова година"
    out[_nth_weekday(year, 1, 0, 3)] = "Ден на Мартин Лутър Кинг"
    out[_nth_weekday(year, 2, 0, 3)] = "Ден на президентите"
    out[_easter(year) - timedelta(days=2)] = "Разпети петък"
    out[_last_weekday(year, 5, 0)] = "Ден на паметта"
    if year >= 2022:
        out[_observed(date(year, 6, 19))] = "Juneteenth"
    out[_observed(date(year, 7, 4))] = "Ден на независимостта"
    out[_nth_weekday(year, 9, 0, 1)] = "Ден на труда"
    out[_nth_weekday(year, 11, 3, 4)] = "Денят на благодарността"
    out[_observed(date(year, 12, 25))] = "Коледа"
    return out


def nyse_early_closes(year) -> set:
    """Дните със затваряне в 13:00 (ден преди 4 юли, ден след Благодарността, Бъдни вечер)."""
    out = set()
    jul3 = date(year, 7, 3)
    if jul3.weekday() <= 3:  # 4 юли е вторник-петък
        out.add(jul3)
    out.add(_nth_weekday(year, 11, 3, 4) + timedelta(days=1))
    dec24 = date(year, 12, 24)
    if dec24.weekday() <= 3:
        out.add(dec24)
    return out


def et_to_utc(day, hh, mm) -> datetime:
    """Часовник в Ню Йорк (ден, час, минута) -> UTC."""
    wall = datetime(day.year, day.month, day.day, hh, mm, tzinfo=timezone.utc)
    return wall - timedelta(hours=new_york_offset_hours(wall + timedelta(hours=5)))


def to_et(now_utc) -> datetime:
    """UTC -> часът в Ню Йорк (без часова зона в обекта)."""
    return (now_utc + timedelta(hours=new_york_offset_hours(now_utc))).replace(tzinfo=None)


def ny_date(now_utc) -> date:
    return to_et(now_utc).date()


@dataclass(frozen=True)
class Session:
    day: date
    trading: bool
    open_ts: int = 0
    close_ts: int = 0
    early: bool = False
    holiday: str = ""
    kind: str = "us"  # "us" = NYSE; "asia" = златото от Токио 09:00 до Хонконг 16:00 (asia_session);
    #                   "london" = 08:00 UTC (Лондон) до 9:30 в Ню Йорк (london_session, 08.12)

    def minutes_open(self, now_ts) -> float:
        return (now_ts - self.open_ts) / 60.0


def session_for(day, calendar=None) -> Session:
    """Сесията на NYSE за тази дата. calendar = {дата: ("09:30", "13:00")} от брокера (Alpaca),
    ако го има: той знае и извънредните затваряния; иначе правилата по-горе."""
    if calendar and day in calendar:
        o, c = calendar[day]
        oh, om = (int(x) for x in o.split(":"))
        ch, cm = (int(x) for x in c.split(":"))
        return Session(day, True, int(et_to_utc(day, oh, om).timestamp()), int(et_to_utc(day, ch, cm).timestamp()),
                       early=(ch, cm) < (16, 0))
    if day.weekday() >= 5:
        return Session(day, False, holiday="почивен ден")
    name = nyse_holidays(day.year).get(day)
    if name:
        return Session(day, False, holiday=name)
    early = day in nyse_early_closes(day.year)
    return Session(day, True, int(et_to_utc(day, 9, 30).timestamp()),
                   int(et_to_utc(day, 13 if early else 16, 0).timestamp()), early=early)


def next_trading_day(day, n=1, calendar=None) -> date:
    d = day
    while n > 0:
        d += timedelta(days=1)
        if session_for(d, calendar).trading:
            n -= 1
    return d


@dataclass(frozen=True)
class Clock:
    """Къде е пазарът сега: state = pre | open | after | closed (почивен ден или празник)."""
    state: str
    today: Session
    next_open_ts: int
    now_ts: int

    @property
    def is_open(self):
        return self.state == "open"

    def seconds_to_open(self):
        return max(0, self.next_open_ts - self.now_ts)

    def seconds_to_close(self):
        return max(0, self.today.close_ts - self.now_ts) if self.state == "open" else None


def market_clock(now_ts, calendar=None) -> Clock:
    now_utc = datetime.fromtimestamp(now_ts, tz=timezone.utc)
    today = session_for(ny_date(now_utc), calendar)
    if today.trading and now_ts < today.open_ts:
        return Clock("pre", today, today.open_ts, int(now_ts))
    if today.trading and now_ts < today.close_ts:
        return Clock("open", today, today.open_ts, int(now_ts))
    nxt = session_for(next_trading_day(today.day, 1, calendar), calendar)
    return Clock("after" if today.trading else "closed", today, nxt.open_ts, int(now_ts))


# ---------- азиатската сесия (злато) ----------
ASIA_OPEN_UTC = (0, 0)   # 09:00 в Токио (Япония няма лятно часово време)
ASIA_CLOSE_UTC = (8, 0)  # 16:00 в Хонконг
ASIA_GOLD_CLOSED = {(12, 25): "Коледа", (1, 1): "Нова година"}


def utc_date(ts) -> date:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date()


def asia_session(day, open_utc=ASIA_OPEN_UTC, close_utc=ASIA_CLOSE_UTC) -> Session:
    """Азиатската сесия на златото за дата day (UTC): от отварянето в Токио до затварянето в
    Хонконг. Само делнични дни; празниците там не спират златото (то се търгува по целия свят)."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="почивен ден", kind="asia")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:  # тогава пазарът на злато е затворен навсякъде
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="asia")
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    o = base + timedelta(hours=open_utc[0], minutes=open_utc[1])
    c = base + timedelta(hours=close_utc[0], minutes=close_utc[1])
    return Session(day, True, int(o.timestamp()), int(c.timestamp()), kind="asia")


def asia_clock(now_ts, open_utc=ASIA_OPEN_UTC, close_utc=ASIA_CLOSE_UTC) -> Clock:
    """Като market_clock, но за азиатската сесия на златото."""
    today = asia_session(utc_date(now_ts), open_utc, close_utc)
    if today.trading and now_ts < today.open_ts:
        return Clock("pre", today, today.open_ts, int(now_ts))
    if today.trading and now_ts < today.close_ts:
        return Clock("open", today, today.open_ts, int(now_ts))
    d = today.day + timedelta(days=1)
    while not asia_session(d, open_utc, close_utc).trading:
        d += timedelta(days=1)
    nxt = asia_session(d, open_utc, close_utc)
    return Clock("after" if today.trading else "closed", today, nxt.open_ts, int(now_ts))


# ---------- лондонската сесия (08.12: роботите в MT5 търгуват 24/5) ----------
LONDON_OPEN_UTC = (8, 0)  # 08:00 UTC = 10:00 в София: Лондон отваря, Азия свършва


def london_session(day, open_utc=LONDON_OPEN_UTC) -> Session:
    """Лондонската сесия за дата day (UTC): от 08:00 UTC до отварянето на борсата в Ню Йорк (9:30 ET,
    лятното време се смята само), без празниците, в които златото не се търгува никъде."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="почивен ден", kind="london")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="london")
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    o = base + timedelta(hours=open_utc[0], minutes=open_utc[1])
    c = et_to_utc(day, 9, 30)
    return Session(day, True, int(o.timestamp()), int(c.timestamp()), kind="london")


def london_clock(now_ts, open_utc=LONDON_OPEN_UTC) -> Clock:
    """Като asia_clock, но за лондонската сесия."""
    today = london_session(utc_date(now_ts), open_utc)
    if today.trading and now_ts < today.open_ts:
        return Clock("pre", today, today.open_ts, int(now_ts))
    if today.trading and now_ts < today.close_ts:
        return Clock("open", today, today.open_ts, int(now_ts))
    d = today.day + timedelta(days=1)
    while not london_session(d, open_utc).trading:
        d += timedelta(days=1)
    return Clock("after" if today.trading else "closed", today, london_session(d, open_utc).open_ts, int(now_ts))


# ---------- сесията на 369 (24.12): трите 90-минутни тройки на Лондон, Ню Йорк сутрин и следобед ----------
def f369_session(day, calendar=None) -> Session:
    """02:30 - 16:00 в Ню Йорк (09:30 - 23:00 в София). В американски празник и при ранно затваряне на борсата
    пазарът на метали спира по-рано, затова краят е в 13:00."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="почивен ден", kind="f369")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="f369")
    us = session_for(day, calendar)
    short = us.early or not us.trading
    return Session(day, True, int(et_to_utc(day, 2, 30).timestamp()),
                   int(et_to_utc(day, 13 if short else 16, 0).timestamp()), early=short, kind="f369")


def f369_clock(now_ts, calendar=None) -> Clock:
    """Като market_clock, но за сесията на 369."""
    today = f369_session(ny_date(datetime.fromtimestamp(now_ts, tz=timezone.utc)), calendar)
    if today.trading and now_ts < today.open_ts:
        return Clock("pre", today, today.open_ts, int(now_ts))
    if today.trading and now_ts < today.close_ts:
        return Clock("open", today, today.open_ts, int(now_ts))
    d = today.day + timedelta(days=1)
    while not f369_session(d, calendar).trading:
        d += timedelta(days=1)
    return Clock("after" if today.trading else "closed", today, f369_session(d, calendar).open_ts, int(now_ts))


def session_day(ts, kind="us") -> date:
    """Денят на сесията, в която е ts: датата в Ню Йорк (US) или по UTC (азиатската и лондонската)."""
    return utc_date(ts) if kind in ("asia", "london") else ny_date(datetime.fromtimestamp(ts, tz=timezone.utc))


# ---------- свещи и индикатори ----------
@dataclass(frozen=True)
class Bar:
    t: int        # отваряне, UTC секунди
    o: float
    h: float
    l: float      # noqa: E741 (low)
    c: float
    v: float = 0.0


def closed_bars(bars, now_ts, lag=1):
    """Само затворените свещи: последната в данните често още се формира."""
    return [b for b in bars if b.t + BAR_SECONDS <= now_ts - lag]


def merge_bars(old, new, keep=2400):
    """Слива нови свещи в старите по време (новите печелят) и пази последните keep."""
    by_t = {b.t: b for b in old}
    for b in new:
        by_t[b.t] = b
    return [by_t[t] for t in sorted(by_t)][-keep:]


def ema(values, period):
    """EMA; първите period-1 стойности са None (затопляне със SMA)."""
    out, k, prev = [], 2.0 / (period + 1), None
    for i, v in enumerate(values):
        if i + 1 < period:
            out.append(None)
            continue
        prev = sum(values[i + 1 - period:i + 1]) / period if prev is None else prev + k * (v - prev)
        out.append(prev)
    return out


def atr(bars, period=14):
    """ATR на Wilder; None, докато няма period свещи."""
    out, prev_c, trs, cur = [], None, [], None
    for b in bars:
        tr = b.h - b.l if prev_c is None else max(b.h - b.l, abs(b.h - prev_c), abs(b.l - prev_c))
        prev_c = b.c
        trs.append(tr)
        if len(trs) < period:
            out.append(None)
            continue
        cur = sum(trs[-period:]) / period if cur is None else (cur * (period - 1) + tr) / period
        out.append(cur)
    return out


def session_vwap(bars, start_ts, end_ts=None):
    """VWAP от началото на сесията; None за свещите преди нея. Без обем (някои данни
    нямат) всички свещи тежат еднакво."""
    out, pv, vol, n, plain = [], 0.0, 0.0, 0, 0.0
    for b in bars:
        if b.t < start_ts or (end_ts is not None and b.t >= end_ts):
            out.append(None)
            continue
        tp = (b.h + b.l + b.c) / 3.0
        pv += tp * b.v
        vol += b.v
        n += 1
        plain += tp
        out.append(pv / vol if vol > 0 else plain / n)
    return out


def opening_range(bars, start_ts, minutes=15):
    """(high, low, готов ли е) на първите minutes минути от сесията."""
    end = start_ts + minutes * 60
    inside = [b for b in bars if start_ts <= b.t < end]
    if not inside:
        return None, None, False
    done = any(b.t >= end for b in bars) or inside[-1].t + BAR_SECONDS >= end
    return max(b.h for b in inside), min(b.l for b in inside), done


# ---------- какво "вижда" роботът ----------
@dataclass
class Reading:
    t: int = 0                 # последната затворена свещ
    close: float = 0.0
    level: float = None        # VWAP / EMA / граница на диапазона
    level_name: str = ""
    atr: float = None
    dist_atr: float = None     # (цена - ниво) / ATR
    signal: int = 0            # 1 = BUY (call), -1 = SELL (put), 0 = няма
    ready_side: int = 0        # накъде е следващият сигнал
    charge: float = 0.0        # 0..1: колко близо е до сигнал (за скенера)
    note: str = ""
    or_hi: float = None
    or_lo: float = None
    levels: list = field(default_factory=list)  # нивото по свещи (за графиката)
    closes: list = field(default_factory=list)  # затварянията на същите свещи


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _fmt(x):
    return f"{x:,.2f}".replace(",", " ")


def read_market(strategy, bars, session, now_ts, *, break_atr=0.05, or_minutes=15, ema_period=50, atr_period=14,
                charge_span=0.9):
    """Чете последната затворена свещ за стратегията. bars = Bar-ове (и преди сесията: за
    затопляне на EMA и ATR). Сигнал има само при току-що затворена свещ, която пресича нивото
    с поне break_atr ATR, а предишната още не го е пресякла."""
    r = Reading(level_name={"vwap": "VWAP", "ema50": "EMA50", "orb": "OR"}.get(strategy, strategy))
    bars = closed_bars(bars, now_ts)
    if not session.trading:
        r.note = "Борсата днес е затворена."
        return r
    if len(bars) < 2:
        r.note = "Чакам свещи..."
        return r
    atrs = atr(bars, atr_period)
    last, prev = bars[-1], bars[-2]
    r.closes = [b.c for b in bars[-120:]]
    r.t, r.close, r.atr = last.t, last.c, atrs[-1]
    in_session = session.open_ts <= last.t < session.close_ts
    if strategy == "vwap":
        lv = session_vwap(bars, session.open_ts, session.close_ts)
    elif strategy == "ema50":
        lv = ema([b.c for b in bars], ema_period)
    elif strategy == "orb":
        hi, lo, done = opening_range(bars, session.open_ts, or_minutes)
        r.or_hi, r.or_lo = hi, lo
        lv = [None] * len(bars)
    else:
        raise ValueError(f"непозната стратегия {strategy}")
    r.levels = lv[-120:]
    if r.atr is None or r.atr <= 0:
        r.note = "Затоплям индикаторите (ATR)..."
        return r
    a = r.atr
    if not in_session:
        r.note = ("Сесията още не е започнала." if last.t < session.open_ts else "Сесията приключи.")
        if strategy != "orb" and lv[-1] is not None:
            r.level, r.dist_atr = lv[-1], (last.c - lv[-1]) / a
        return r

    if strategy == "orb":
        if hi is None or not done or last.t < session.open_ts + or_minutes * 60:
            built = max(0, min(or_minutes, int((last.t + BAR_SECONDS - session.open_ts) // 60)))
            r.note = f"Диапазонът 9:30-9:45 се формира ({built}/{or_minutes} мин)."
            return r
        up, dn = hi + break_atr * a, lo - break_atr * a
        if last.c >= up and prev.c < up:
            r.signal, r.level = 1, hi
        elif last.c <= dn and prev.c > dn:
            r.signal, r.level = -1, lo
        if r.signal:
            r.dist_atr = (last.c - r.level) / a
            r.note = (f"Пробив {'НАГОРЕ' if r.signal > 0 else 'НАДОЛУ'}: затваряне "
                      f"{_fmt(last.c)} {'над' if r.signal > 0 else 'под'} диапазона ({_fmt(lo)}-{_fmt(hi)}).")
            r.charge, r.ready_side = 1.0, r.signal
            return r
        d_up, d_dn = (up - last.c) / a, (last.c - dn) / a
        if last.c > hi:  # вече е над диапазона (пробивът е минал): следим за връщане
            r.level, r.ready_side, dist = hi, 0, None
            r.note = f"Над диапазона ({_fmt(hi)}); пробивът вече е бил. Чакам ново затваряне вътре."
        elif last.c < lo:
            r.level, r.ready_side, dist = lo, 0, None
            r.note = f"Под диапазона ({_fmt(lo)}); пробивът вече е бил. Чакам ново затваряне вътре."
        elif d_up <= d_dn:
            r.level, r.ready_side, dist = hi, 1, d_up
            r.note = f"В диапазона {_fmt(lo)}-{_fmt(hi)}. По-близо до горната граница: BUY при затваряне над {_fmt(up)}."
        else:
            r.level, r.ready_side, dist = lo, -1, d_dn
            r.note = f"В диапазона {_fmt(lo)}-{_fmt(hi)}. По-близо до долната граница: SELL при затваряне под {_fmt(dn)}."
        r.dist_atr = (last.c - r.level) / a
        r.charge = _clamp(1 - dist / charge_span) if dist is not None else 0.0
        return r

    lvl, lvl_prev = lv[-1], lv[-2]
    if lvl is None or lvl_prev is None:
        r.note = f"Затоплям {r.level_name}..."
        return r
    r.level, r.dist_atr = lvl, (last.c - lvl) / a
    up, dn = lvl + break_atr * a, lvl - break_atr * a
    if last.c >= up and prev.c < lvl_prev + break_atr * a:
        r.signal = 1
    elif last.c <= dn and prev.c > lvl_prev - break_atr * a:
        r.signal = -1
    if r.signal:
        r.charge, r.ready_side = 1.0, r.signal
        r.note = (f"Затваряне {_fmt(last.c)} {'над' if r.signal > 0 else 'под'} {r.level_name} ({_fmt(lvl)}) с "
                  f"{abs(r.dist_atr):.2f} ATR: сигнал {'BUY' if r.signal > 0 else 'SELL'}.")
        return r
    if last.c < lvl:
        r.ready_side, dist = 1, (up - last.c) / a
        r.note = f"Цената е {abs(r.dist_atr):.2f} ATR под {r.level_name}. BUY при затваряне над {_fmt(up)}."
    else:
        r.ready_side, dist = -1, (last.c - dn) / a
        r.note = f"Цената е {abs(r.dist_atr):.2f} ATR над {r.level_name}. SELL при затваряне под {_fmt(dn)}."
    r.charge = _clamp(1 - dist / charge_span)
    return r


def invalidated(reading, side, buffer_atr=0.1) -> bool:
    """Сделката вече няма основание: затворена свещ отново от другата страна на нивото."""
    if reading.level is None or not reading.atr or not side:
        return False
    if side > 0:
        return reading.close < reading.level - buffer_atr * reading.atr
    return reading.close > reading.level + buffer_atr * reading.atr


def setup_faded(reading, side, *, buffer_atr=0.25, bars_needed=3, ref=None) -> bool:
    """Сетъпът изчезна: последните bars_needed затворени свещи са от другата страна на нивото
    с поне buffer_atr ATR (една свещ не стига: това е шумът, който режеше сделките за минута).
    ref = фиксирано ниво (ORB: границата на пробива), иначе нивото на всяка свещ (VWAP/EMA)."""
    a = reading.atr
    closes = (reading.closes or [])[-bars_needed:]
    if not side or not a or bars_needed < 1 or len(closes) < bars_needed:
        return False
    levels = [ref] * bars_needed if ref is not None else (reading.levels or [])[-bars_needed:]
    if len(levels) < bars_needed or any(v is None for v in levels):
        return False
    buf = buffer_atr * a
    if side > 0:
        return all(c < lv - buf for c, lv in zip(closes, levels))
    return all(c > lv + buf for c, lv in zip(closes, levels))


def entry_window(strategy, session, now_ts, *, start_after_min=5, or_minutes=15, stop_before_close_min=30):
    """(може ли да влиза сега, причина). VWAP/EMA след 9:35, ORB след 9:45, до 30 мин преди края."""
    if not session.trading:
        return False, f"борсата е затворена ({session.holiday})" if session.holiday else "борсата е затворена"
    start = session.open_ts + 60 * (or_minutes if strategy == "orb" else start_after_min)
    end = session.close_ts - 60 * stop_before_close_min
    if now_ts < session.open_ts:
        return False, "преди отварянето"
    if now_ts < start:
        return False, f"влизам след {datetime.fromtimestamp(start, tz=timezone.utc).astimezone().strftime('%H:%M')}"
    if now_ts >= end:
        return False, "без нови сделки в последните 30 мин"
    return True, ""


# ---------- опции ----------
def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(kind, spot, strike, years, sigma, rate=0.0):
    """Цена по Black-Scholes (kind 'C' или 'P'). При изтекло време: вътрешната стойност."""
    if years <= 0 or sigma <= 0:
        return max(0.0, spot - strike) if kind == "C" else max(0.0, strike - spot)
    sq = sigma * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * years) / sq
    d2 = d1 - sq
    if kind == "C":
        return spot * norm_cdf(d1) - strike * math.exp(-rate * years) * norm_cdf(d2)
    return strike * math.exp(-rate * years) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def years_to_expiry(now_ts, expiry, calendar=None):
    """Години до 16:00 (или по-ранното затваряне) по Ню Йорк в деня на изтичане."""
    sess = session_for(expiry, calendar)
    end = sess.close_ts if sess.trading else int(et_to_utc(expiry, 16, 0).timestamp())
    return max(0.0, (end - now_ts) / (365.0 * 86400))


def occ_symbol(root, expiry, kind, strike) -> str:
    """OCC символ: QQQ251003C00752000 = QQQ, 3 окт 2025, call, страйк 752."""
    return f"{root}{expiry:%y%m%d}{kind}{int(round(strike * 1000)):08d}"


def parse_occ(sym):
    """(root, expiry, kind, strike) или None."""
    if len(sym) < 16:
        return None
    try:
        tail = sym[-15:]
        exp = datetime.strptime(tail[:6], "%y%m%d").date()
        kind = tail[6]
        strike = int(tail[7:]) / 1000.0
    except (ValueError, IndexError):
        return None
    if kind not in "CP":
        return None
    return sym[:-15], exp, kind, strike


def pick_contract(contracts, spot, kind, min_expiry):
    """Най-близкото изтичане от min_expiry нататък и страйкът най-близо до цената (ATM).
    contracts: [{"symbol", "expiration_date", "strike_price", "type", "tradable"}] от Alpaca."""
    want = "call" if kind == "C" else "put"
    ok = []
    for c in contracts:
        if c.get("tradable") is False or str(c.get("type", want)).lower() != want:
            continue
        try:
            exp = date.fromisoformat(str(c["expiration_date"]))
            strike = float(c["strike_price"])
        except (KeyError, ValueError, TypeError):
            continue
        if exp >= min_expiry:
            ok.append((exp, abs(strike - spot), strike if kind == "P" else -strike, c))
    if not ok:
        return None
    ok.sort(key=lambda x: (x[0], x[1], x[2]))
    return ok[0][3]


def option_qty(budget, ask, multiplier=100, max_qty=50) -> int:
    """Колко договора за бюджета (цената е за 1 акция, договорът е 100 акции)."""
    if not ask or ask <= 0 or budget <= 0:
        return 0
    return int(min(max_qty, math.floor(budget / (ask * multiplier) + 1e-9)))


# ---------- дневна цел и лимит ----------
def day_verdict(pnl, goal, max_loss):
    """'goal' (целта е изпълнена: роботът приключва за деня), 'max_loss' или None."""
    if goal and pnl >= goal:
        return "goal"
    if max_loss and pnl <= -abs(max_loss):
        return "max_loss"
    return None
