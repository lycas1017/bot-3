"""
scalp_strategies.py
-------------------
The strategies of "the city" (city_bot.py). They work on 1-minute bars in the session of the
US stock exchange (9:30-16:00 New York):
  vwap   a close above the session's VWAP = BUY (call), below it = SELL (put)
  ema50  a close above/below the 50 EMA
  orb    a breakout of the range of the first 15 minutes (9:30-9:45)
There is no MT5 and no network here: only a calendar, indicators and signals, so they are easy to test.
The times are UTC seconds (epoch); a bar is identified by its opening time.
"""
import math
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

from execution_costs import new_york_offset_hours

BAR_SECONDS = 60
STRATEGY_NAMES = {"vwap": "VWAP", "ema50": "50 EMA", "orb": "15-min range", "f369": "369 Time & Price"}


# ---------- NYSE calendar (without external data) ----------
def _nth_weekday(year, month, weekday, n):
    d = date(year, month, 1)
    d += timedelta(days=(weekday - d.weekday()) % 7)
    return d + timedelta(weeks=n - 1)


def _last_weekday(year, month, weekday):
    d = date(year + (month == 12), month % 12 + 1, 1) - timedelta(days=1)
    return d - timedelta(days=(d.weekday() - weekday) % 7)


def _easter(year):
    """Easter by the Gregorian calendar (Gauss/Meeus)."""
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
    """A holiday on a Saturday is observed on Friday, on a Sunday on Monday."""
    if d.weekday() == 5:
        return d - timedelta(days=1)
    if d.weekday() == 6:
        return d + timedelta(days=1)
    return d


def nyse_holidays(year) -> dict:
    """{date: name}: the days when the NYSE is closed."""
    out = {}
    ny = date(year, 1, 1)
    if ny.weekday() != 5:  # New Year's Day on a Saturday is not observed on Friday 31 December
        out[_observed(ny)] = "New Year's Day"
    out[_nth_weekday(year, 1, 0, 3)] = "Martin Luther King Jr. Day"
    out[_nth_weekday(year, 2, 0, 3)] = "Presidents' Day"
    out[_easter(year) - timedelta(days=2)] = "Good Friday"
    out[_last_weekday(year, 5, 0)] = "Memorial Day"
    if year >= 2022:
        out[_observed(date(year, 6, 19))] = "Juneteenth"
    out[_observed(date(year, 7, 4))] = "Independence Day"
    out[_nth_weekday(year, 9, 0, 1)] = "Labor Day"
    out[_nth_weekday(year, 11, 3, 4)] = "Thanksgiving Day"
    out[_observed(date(year, 12, 25))] = "Christmas"
    return out


def nyse_early_closes(year) -> set:
    """The days that close at 13:00 (the day before 4 July, the day after Thanksgiving, Christmas Eve)."""
    out = set()
    jul3 = date(year, 7, 3)
    if jul3.weekday() <= 3:  # 4 July is Tuesday-Friday
        out.add(jul3)
    out.add(_nth_weekday(year, 11, 3, 4) + timedelta(days=1))
    dec24 = date(year, 12, 24)
    if dec24.weekday() <= 3:
        out.add(dec24)
    return out


def et_to_utc(day, hh, mm) -> datetime:
    """A clock time in New York (day, hour, minute) -> UTC."""
    wall = datetime(day.year, day.month, day.day, hh, mm, tzinfo=timezone.utc)
    return wall - timedelta(hours=new_york_offset_hours(wall + timedelta(hours=5)))


def to_et(now_utc) -> datetime:
    """UTC -> the time in New York (no time zone in the object)."""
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
    kind: str = "us"  # "us" = NYSE; "asia" = gold from Tokyo 09:00 to Hong Kong 16:00 (asia_session);
    #                   "london" = 08:00 UTC (London) to 9:30 in New York (london_session, 8 Dec)

    def minutes_open(self, now_ts) -> float:
        return (now_ts - self.open_ts) / 60.0


def session_for(day, calendar=None) -> Session:
    """The NYSE session for this date. calendar = {date: ("09:30", "13:00")} from the broker (Alpaca),
    if available: it also knows the unscheduled closes; otherwise the rules above."""
    if calendar and day in calendar:
        o, c = calendar[day]
        oh, om = (int(x) for x in o.split(":"))
        ch, cm = (int(x) for x in c.split(":"))
        return Session(day, True, int(et_to_utc(day, oh, om).timestamp()), int(et_to_utc(day, ch, cm).timestamp()),
                       early=(ch, cm) < (16, 0))
    if day.weekday() >= 5:
        return Session(day, False, holiday="holiday")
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
    """Where the market is now: state = pre | open | after | closed (weekend or holiday)."""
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


# ---------- the Asian session (gold) ----------
ASIA_OPEN_UTC = (0, 0)   # 09:00 in Tokyo (Japan has no summer time)
ASIA_CLOSE_UTC = (8, 0)  # 16:00 in Hong Kong
ASIA_GOLD_CLOSED = {(12, 25): "Christmas", (1, 1): "New Year's Day"}


def utc_date(ts) -> date:
    return datetime.fromtimestamp(ts, tz=timezone.utc).date()


def asia_session(day, open_utc=ASIA_OPEN_UTC, close_utc=ASIA_CLOSE_UTC) -> Session:
    """The Asian session of gold for the date day (UTC): from the Tokyo open to the Hong Kong close.
    Weekdays only; the holidays there do not stop gold (it trades all over the world)."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="holiday", kind="asia")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:  # the gold market is closed everywhere then
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="asia")
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    o = base + timedelta(hours=open_utc[0], minutes=open_utc[1])
    c = base + timedelta(hours=close_utc[0], minutes=close_utc[1])
    return Session(day, True, int(o.timestamp()), int(c.timestamp()), kind="asia")


def asia_clock(now_ts, open_utc=ASIA_OPEN_UTC, close_utc=ASIA_CLOSE_UTC) -> Clock:
    """Like market_clock, but for the Asian session of gold."""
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


# ---------- the London session (8 Dec: the MT5 robots trade 24/5) ----------
LONDON_OPEN_UTC = (8, 0)  # 08:00 UTC = 10:00 in Sofia: London opens, Asia ends


def london_session(day, open_utc=LONDON_OPEN_UTC) -> Session:
    """The London session for the date day (UTC): from 08:00 UTC to the New York stock exchange open (9:30 ET,
    summer time is worked out automatically), without the holidays when gold does not trade anywhere."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="holiday", kind="london")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="london")
    base = datetime(day.year, day.month, day.day, tzinfo=timezone.utc)
    o = base + timedelta(hours=open_utc[0], minutes=open_utc[1])
    c = et_to_utc(day, 9, 30)
    return Session(day, True, int(o.timestamp()), int(c.timestamp()), kind="london")


def london_clock(now_ts, open_utc=LONDON_OPEN_UTC) -> Clock:
    """Like asia_clock, but for the London session."""
    today = london_session(utc_date(now_ts), open_utc)
    if today.trading and now_ts < today.open_ts:
        return Clock("pre", today, today.open_ts, int(now_ts))
    if today.trading and now_ts < today.close_ts:
        return Clock("open", today, today.open_ts, int(now_ts))
    d = today.day + timedelta(days=1)
    while not london_session(d, open_utc).trading:
        d += timedelta(days=1)
    return Clock("after" if today.trading else "closed", today, london_session(d, open_utc).open_ts, int(now_ts))


# ---------- the night session (30 Dec): from the New York close to Tokyo ----------
def night_session(day, now_ts, metal=False, calendar=None) -> Session:
    """From the close in New York (16:00 there, 23:00 in Sofia) to 00:00 UTC (02:00 in Sofia) on the date day.
    Monday to Thursday: on Friday the market closes for the weekend. Not on US holidays, early closes and the evening
    before Christmas and New Year. Metals do not trade from 17:00 to 18:00 in New York, so theirs has two parts, and
    everything is closed before the pause; now_ts says which part."""
    us, nxt = session_for(day, calendar), day + timedelta(days=1)
    if day.weekday() > 3 or not us.trading or us.early or (nxt.month, nxt.day) in ASIA_GOLD_CLOSED:
        return Session(day, False, holiday=us.holiday or "no night session", kind="night")
    o, c = us.close_ts, int(datetime(nxt.year, nxt.month, nxt.day, tzinfo=timezone.utc).timestamp())
    if metal:
        stop, again = (int(et_to_utc(day, h, 0).timestamp()) for h in (17, 18))
        o, c = (o, stop) if now_ts < again else (again, c)
    return Session(day, True, o, c, kind="night")


def night_clock(now_ts, metal=False, calendar=None) -> Clock:
    """Like asia_clock, but for the night session. After it Tokyo opens."""
    today = night_session(utc_date(now_ts), now_ts, metal, calendar)
    state = ("closed" if not today.trading else "pre" if now_ts < today.open_ts else
             "open" if now_ts < today.close_ts else "after")
    return Clock(state, today, today.open_ts if state == "pre" else asia_clock(now_ts).next_open_ts, int(now_ts))


# ---------- the 369 session (24 Dec): the three 90-minute triples of London, New York morning and afternoon ----------
def f369_session(day, calendar=None) -> Session:
    """02:30 - 16:00 in New York (09:30 - 23:00 in Sofia). On a US holiday and when the stock exchange closes
    early, the metals market stops earlier, so the end is at 13:00."""
    if day.weekday() >= 5:
        return Session(day, False, holiday="holiday", kind="f369")
    if (day.month, day.day) in ASIA_GOLD_CLOSED:
        return Session(day, False, holiday=ASIA_GOLD_CLOSED[(day.month, day.day)], kind="f369")
    us = session_for(day, calendar)
    short = us.early or not us.trading
    return Session(day, True, int(et_to_utc(day, 2, 30).timestamp()),
                   int(et_to_utc(day, 13 if short else 16, 0).timestamp()), early=short, kind="f369")


def f369_clock(now_ts, calendar=None) -> Clock:
    """Like market_clock, but for the 369 session."""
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
    """The day of the session that ts is in: the date in New York (US) or in UTC (the Asian and London ones)."""
    return utc_date(ts) if kind in ("asia", "london", "night") else ny_date(datetime.fromtimestamp(ts, tz=timezone.utc))


# ---------- bars and indicators ----------
@dataclass(frozen=True)
class Bar:
    t: int        # opening time, UTC seconds
    o: float
    h: float
    l: float      # noqa: E741 (low)
    c: float
    v: float = 0.0


def closed_bars(bars, now_ts, lag=1):
    """Only the closed bars: the last one in the data is often still forming."""
    return [b for b in bars if b.t + BAR_SECONDS <= now_ts - lag]


def merge_bars(old, new, keep=2400):
    """Merges new bars into the old ones by time (the new ones win) and keeps the last keep."""
    by_t = {b.t: b for b in old}
    for b in new:
        by_t[b.t] = b
    return [by_t[t] for t in sorted(by_t)][-keep:]


def ema(values, period):
    """EMA; the first period-1 values are None (warm-up with an SMA)."""
    out, k, prev = [], 2.0 / (period + 1), None
    for i, v in enumerate(values):
        if i + 1 < period:
            out.append(None)
            continue
        prev = sum(values[i + 1 - period:i + 1]) / period if prev is None else prev + k * (v - prev)
        out.append(prev)
    return out


def atr(bars, period=14):
    """Wilder's ATR; None until there are period bars."""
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
    """VWAP from the start of the session; None for the bars before it. Without volume (some data
    has none) all bars weigh the same."""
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
    """(high, low, is it ready) of the first minutes minutes of the session."""
    end = start_ts + minutes * 60
    inside = [b for b in bars if start_ts <= b.t < end]
    if not inside:
        return None, None, False
    done = any(b.t >= end for b in bars) or inside[-1].t + BAR_SECONDS >= end
    return max(b.h for b in inside), min(b.l for b in inside), done


# ---------- what the robot "sees" ----------
@dataclass
class Reading:
    t: int = 0                 # the last closed bar
    close: float = 0.0
    level: float = None        # VWAP / EMA / boundary of the range
    level_name: str = ""
    atr: float = None
    dist_atr: float = None     # (price - level) / ATR
    signal: int = 0            # 1 = BUY (call), -1 = SELL (put), 0 = none
    ready_side: int = 0        # which way the next signal points
    charge: float = 0.0        # 0..1: how close a signal is (for the scanner)
    note: str = ""
    or_hi: float = None
    or_lo: float = None
    levels: list = field(default_factory=list)  # the level by bar (for the chart)
    closes: list = field(default_factory=list)  # the closes of the same bars


def _clamp(x, lo=0.0, hi=1.0):
    return max(lo, min(hi, x))


def _fmt(x):
    return f"{x:,.2f}".replace(",", " ")


def read_market(strategy, bars, session, now_ts, *, break_atr=0.05, or_minutes=15, ema_period=50, atr_period=14,
                charge_span=0.9):
    """Reads the last closed bar for the strategy. bars = Bars (also from before the session: to
    warm up the EMA and ATR). There is a signal only on a just closed bar that crosses the level
    by at least break_atr ATR, while the previous one had not crossed it yet."""
    r = Reading(level_name={"vwap": "VWAP", "ema50": "EMA50", "orb": "OR"}.get(strategy, strategy))
    bars = closed_bars(bars, now_ts)
    if not session.trading:
        r.note = "The exchange is closed today."
        return r
    if len(bars) < 2:
        r.note = "Waiting for bars..."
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
        raise ValueError(f"unknown strategy {strategy}")
    r.levels = lv[-120:]
    if r.atr is None or r.atr <= 0:
        r.note = "Warming up the indicators (ATR)..."
        return r
    a = r.atr
    if not in_session:
        r.note = ("The session has not started yet." if last.t < session.open_ts else "The session is over.")
        if strategy != "orb" and lv[-1] is not None:
            r.level, r.dist_atr = lv[-1], (last.c - lv[-1]) / a
        return r

    if strategy == "orb":
        if hi is None or not done or last.t < session.open_ts + or_minutes * 60:
            built = max(0, min(or_minutes, int((last.t + BAR_SECONDS - session.open_ts) // 60)))
            r.note = f"The 9:30-9:45 range is forming ({built}/{or_minutes} min)."
            return r
        up, dn = hi + break_atr * a, lo - break_atr * a
        if last.c >= up and prev.c < up:
            r.signal, r.level = 1, hi
        elif last.c <= dn and prev.c > dn:
            r.signal, r.level = -1, lo
        if r.signal:
            r.dist_atr = (last.c - r.level) / a
            r.note = (f"Breakout {'UP' if r.signal > 0 else 'DOWN'}: a close "
                      f"{_fmt(last.c)} {'above' if r.signal > 0 else 'below'} the range ({_fmt(lo)}-{_fmt(hi)}).")
            r.charge, r.ready_side = 1.0, r.signal
            return r
        d_up, d_dn = (up - last.c) / a, (last.c - dn) / a
        if last.c > hi:  # already above the range (the breakout has passed): watch for a return
            r.level, r.ready_side, dist = hi, 0, None
            r.note = f"Above the range ({_fmt(hi)}); the breakout has already happened. Waiting for a new close inside."
        elif last.c < lo:
            r.level, r.ready_side, dist = lo, 0, None
            r.note = f"Below the range ({_fmt(lo)}); the breakout has already happened. Waiting for a new close inside."
        elif d_up <= d_dn:
            r.level, r.ready_side, dist = hi, 1, d_up
            r.note = f"In the range {_fmt(lo)}-{_fmt(hi)}. Closer to the upper border: BUY on a close above {_fmt(up)}."
        else:
            r.level, r.ready_side, dist = lo, -1, d_dn
            r.note = (f"In the range {_fmt(lo)}-{_fmt(hi)}. Closer to the lower border: "
                      f"SELL on a close below {_fmt(dn)}.")
        r.dist_atr = (last.c - r.level) / a
        r.charge = _clamp(1 - dist / charge_span) if dist is not None else 0.0
        return r

    lvl, lvl_prev = lv[-1], lv[-2]
    if lvl is None or lvl_prev is None:
        r.note = f"Warming up {r.level_name}..."
        return r
    r.level, r.dist_atr = lvl, (last.c - lvl) / a
    up, dn = lvl + break_atr * a, lvl - break_atr * a
    if last.c >= up and prev.c < lvl_prev + break_atr * a:
        r.signal = 1
    elif last.c <= dn and prev.c > lvl_prev - break_atr * a:
        r.signal = -1
    if r.signal:
        r.charge, r.ready_side = 1.0, r.signal
        r.note = (f"A close {_fmt(last.c)} {'above' if r.signal > 0 else 'below'} {r.level_name} ({_fmt(lvl)}) by "
                  f"{abs(r.dist_atr):.2f} ATR: signal {'BUY' if r.signal > 0 else 'SELL'}.")
        return r
    if last.c < lvl:
        r.ready_side, dist = 1, (up - last.c) / a
        r.note = f"The price is {abs(r.dist_atr):.2f} ATR below {r.level_name}. BUY on a close above {_fmt(up)}."
    else:
        r.ready_side, dist = -1, (last.c - dn) / a
        r.note = f"The price is {abs(r.dist_atr):.2f} ATR above {r.level_name}. SELL on a close below {_fmt(dn)}."
    r.charge = _clamp(1 - dist / charge_span)
    return r


def invalidated(reading, side, buffer_atr=0.1) -> bool:
    """The trade no longer has a reason: a closed bar is on the other side of the level again."""
    if reading.level is None or not reading.atr or not side:
        return False
    if side > 0:
        return reading.close < reading.level - buffer_atr * reading.atr
    return reading.close > reading.level + buffer_atr * reading.atr


def setup_faded(reading, side, *, buffer_atr=0.25, bars_needed=3, ref=None) -> bool:
    """The setup is gone: the last bars_needed closed bars are on the other side of the level
    by at least buffer_atr ATR (one bar is not enough: that is the noise that cut trades within a minute).
    ref = a fixed level (ORB: the boundary of the breakout), otherwise the level at each bar (VWAP/EMA)."""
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
    """(can it enter now, reason). VWAP/EMA after 9:35, ORB after 9:45, until 30 min before the end."""
    if not session.trading:
        return False, f"the exchange is closed ({session.holiday})" if session.holiday else "the exchange is closed"
    start = session.open_ts + 60 * (or_minutes if strategy == "orb" else start_after_min)
    end = session.close_ts - 60 * stop_before_close_min
    if now_ts < session.open_ts:
        return False, "before the opening"
    if now_ts < start:
        return False, f"entering after {datetime.fromtimestamp(start, tz=timezone.utc).astimezone().strftime('%H:%M')}"
    if now_ts >= end:
        return False, "no new trades in the last 30 min"
    return True, ""


# ---------- options ----------
def norm_cdf(x):
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_price(kind, spot, strike, years, sigma, rate=0.0):
    """Black-Scholes price (kind 'C' or 'P'). When the time is up: the intrinsic value."""
    if years <= 0 or sigma <= 0:
        return max(0.0, spot - strike) if kind == "C" else max(0.0, strike - spot)
    sq = sigma * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + 0.5 * sigma * sigma) * years) / sq
    d2 = d1 - sq
    if kind == "C":
        return spot * norm_cdf(d1) - strike * math.exp(-rate * years) * norm_cdf(d2)
    return strike * math.exp(-rate * years) * norm_cdf(-d2) - spot * norm_cdf(-d1)


def years_to_expiry(now_ts, expiry, calendar=None):
    """Years until 16:00 (or the earlier close) New York time on the expiry day."""
    sess = session_for(expiry, calendar)
    end = sess.close_ts if sess.trading else int(et_to_utc(expiry, 16, 0).timestamp())
    return max(0.0, (end - now_ts) / (365.0 * 86400))


def occ_symbol(root, expiry, kind, strike) -> str:
    """OCC symbol: QQQ251003C00752000 = QQQ, 3 Oct 2025, call, strike 752."""
    return f"{root}{expiry:%y%m%d}{kind}{int(round(strike * 1000)):08d}"


def parse_occ(sym):
    """(root, expiry, kind, strike) or None."""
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
    """The nearest expiry from min_expiry onwards and the strike closest to the price (ATM).
    contracts: [{"symbol", "expiration_date", "strike_price", "type", "tradable"}] from Alpaca."""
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
    """How many contracts fit the budget (the price is for 1 share, a contract is 100 shares)."""
    if not ask or ask <= 0 or budget <= 0:
        return 0
    return int(min(max_qty, math.floor(budget / (ask * multiplier) + 1e-9)))


# ---------- daily goal and limit ----------
def day_verdict(pnl, goal, max_loss):
    """'goal' (the goal is reached: the robot is done for the day), 'max_loss' or None."""
    if goal and pnl >= goal:
        return "goal"
    if max_loss and pnl <= -abs(max_loss):
        return "max_loss"
    return None
