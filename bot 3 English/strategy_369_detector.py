"""
strategy_369_detector.py
------------------------
Finds the five events of 369 Time & Price (the F369_TIME_PRICE_2026 rules) in 1-minute bars:

  POI  the price takes the high or low of a finished period: 90-minute cycle, session, previous day or week
  SMT  the comparison market (gold: silver, EURUSD: GBPUSD and vice versa) does NOT take its level of that period
  SMR  the reversal: the extreme of the move is confirmed by the next bars
  CSD  a bar closes with its body beyond the start of the move that took the level, and the return is strong enough
  DOL  the nearest level not touched yet in the direction of the trade: it is the target

The events must happen in this order and in one and the same 90-minute cycle of London, New York morning or
New York afternoon (the hours are New York time, with summer time). The stop is beyond the extreme.

The detector reads the bars one by one and remembers only the past, so live and in the backtest it gives the
same result and cannot "peek" ahead. The finished context goes through the check in strategy_369.py.
There is no MetaTrader and no orders here: only "is there a setup, and where are the entry, stop and target".

The numbers in F369Settings are engineering choices made BEFORE the backtest: the public 369 material has none.
"""
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from execution_costs import new_york_offset_hours
from strategy_369 import (Strategy369Context, _canonical_symbol, evaluate_369_context, get_369_profile)

BAR_SECONDS = 60
CYCLE_MINUTES = 90
DAY_OPEN_MINUTE = 18 * 60  # the trading day starts at 18:00 in New York
# (session, start and end in minutes after 18:00 in New York, its 90-minute cycles). Asia (18:00-02:30) only
# sets up the levels for the day: in it, and after 16:00, 369 does not look for a reversal.
SESSIONS = (("asia", 0, 510, ()),
            ("london", 510, 780, ("LO1", "LO2", "LO3")),
            ("ny_am", 780, 1050, ("AM1", "AM2", "AM3")),
            ("ny_pm", 1050, 1320, ("PM1", "PM2", "PM3")))
SESSION_NAMES = {"asia": "Asia", "london": "London", "ny_am": "New York morning", "ny_pm": "New York afternoon"}
SESSION_MINUTES = {name: hi - lo for name, lo, hi, _cycles in SESSIONS}
EXPECTED_MINUTES = {"90m": CYCLE_MINUTES, "previous_day": 1320, "previous_week": 5 * 1320}
RANK = {"previous_week": 4, "previous_day": 3, "session": 2, "90m": 1}  # several taken: the highest one counts


@dataclass(frozen=True)
class F369Settings:
    pivot_bars: int = 2             # SMR: this many bars without a new low/high after the extreme
    atr_period: int = 14            # ATR on the 1-minute bars
    displacement_atr: float = 1.0   # CSD: the return from the extreme is at least this many ATR
    stop_buffer_atr: float = 0.10   # the stop is this many ATR beyond the extreme
    min_reward_risk: float = 1.0    # no trade if the target (DOL) is closer than the stop
    max_skew_seconds: int = 60      # the most the comparison market may lag behind
    min_coverage: float = 0.6       # a period with less than this share of bars (holiday, outage) gives no levels
    run_lookback: int = 45          # the furthest back we look for the start of the move (bars)


@dataclass(frozen=True)
class Place:
    """Where in the 369 time a given minute is."""
    day: date           # the trading day (18:00 in New York opens the next one)
    session: str        # asia | london | ny_am | ny_pm | "" (16:00-18:00)
    cycle: str          # LO1..LO3, AM1..AM3, PM1..PM3 | ""


@dataclass
class Pool:
    """A liquidity level: the high or low of a finished period, for the main and the comparison markets."""
    kind: str
    name: str
    top: bool
    level: float
    levels: dict                                   # comparison market -> its matching level
    taken: Optional[int] = None                    # when the main market took it
    comp_taken: dict = field(default_factory=dict)  # comparison market -> when it took it


@dataclass
class _Setup:
    side: int
    pool: Pool
    day: date
    cycle: str
    poi_time: int
    failed: tuple          # the comparison markets that did not take their level (SMT)
    extreme: float
    extreme_time: int
    extreme_index: int
    key: Optional[float]   # the start of the move that took the level: a close beyond it is the CSD


@dataclass(frozen=True)
class F369Signal:
    symbol: str
    side: int              # 1 = BUY, -1 = SELL
    cycle: str
    entry: float           # the close of the confirming bar
    stop: float
    target: float
    poi_name: str
    poi_level: float
    dol_name: str
    smr_level: float
    csd_level: float
    poi_time: int
    smt_time: int
    smr_time: int
    csd_time: int          # the end of the confirming bar: the signal does not exist before that
    atr: float
    context: Strategy369Context

    @property
    def reward_risk(self):
        return abs(self.target - self.entry) / abs(self.entry - self.stop)

    @property
    def text(self):
        word = "BUY" if self.side > 0 else "SELL"
        return (f"369 {self.cycle}: {word}, took the level {self.poi_name} ({self.poi_level:g}), "
                f"{'/'.join(self.context.smt_confirming_symbols)} did not confirm it, reversal from "
                f"{self.smr_level:g}, "
                f"a close beyond {self.csd_level:g}; target {self.dol_name} ({self.target:g}), "
                f"reward to risk {self.reward_risk:.1f}")


_places = {}


def locate(ts) -> Place:
    """The trading day, the session and the 90-minute cycle of a given minute (UTC seconds)."""
    slot = int(ts) // 1800  # all boundaries are on the hour or half hour
    hit = _places.get(slot)
    if hit is not None:
        return hit
    start = slot * 1800
    ny = start + new_york_offset_hours(datetime.fromtimestamp(start, tz=timezone.utc)) * 3600
    day = datetime.fromtimestamp(ny + 6 * 3600, tz=timezone.utc).date()
    minute = (ny // 60 - DAY_OPEN_MINUTE) % 1440
    place = Place(day, "", "")
    for name, lo, hi, cycles in SESSIONS:
        if lo <= minute < hi:
            place = Place(day, name, cycles[(minute - lo) // CYCLE_MINUTES] if cycles else "")
    if len(_places) > 20_000:
        _places.clear()
    _places[slot] = place
    return place


class Detector369:
    """One pair of markets (main + comparison). update() is called with every closed 1-min bar, in order."""

    def __init__(self, symbol, comparators, settings=None):
        profile = get_369_profile(symbol)
        if profile is None:
            raise ValueError(f"369 has no profile for {symbol}: the comparison market is not defined")
        relations = {c.symbol: c.relationship for c in profile.comparators}
        self.symbol, self.comparators = symbol, tuple(comparators)
        canon = {name: _canonical_symbol(name) for name in self.comparators}
        unknown = [name for name in self.comparators if canon[name] not in relations]
        missing = {c.symbol for c in profile.comparators if c.required} - set(canon.values())
        if unknown or missing:
            raise ValueError(f"369 for {symbol}: unknown comparison market {unknown}" if unknown else
                             f"369 for {symbol}: the comparison market {sorted(missing)} is missing")
        self.profile = profile
        self.settings = settings or F369Settings()
        self.inverse = {name: relations[canon[name]] == "inverse" for name in self.comparators}
        self.pools = []
        self.setups = {}         # direction -> _Setup
        self.last_t = None
        self.last_reason = ""    # why the last setup did not become a trade (for the log and the phone)
        self.place = None
        self._periods = {}       # kind of period -> [key, {market: [high, low, number of bars]}]
        self._seen = {}          # comparison market -> the time of its last bar
        self._bars = deque(maxlen=max(self.settings.run_lookback, self.settings.atr_period) + 2)
        self._index = -1
        self._atr, self._true_ranges, self._prev_close = None, [], None
        self._chop = None        # (day, cycle) in which there was SMT in both directions

    # ---------- input: one closed bar ----------
    def update(self, bar, comparators) -> Optional[F369Signal]:
        """bar: a closed bar of the main market; comparators: {market: its bar for the same minute or None}.
        Returns a signal only when the fifth condition has just been met. An old or repeated bar is skipped."""
        if self.last_t is not None and bar.t <= self.last_t:
            return None
        self.last_t = bar.t
        self.place = place = locate(bar.t)
        self._roll_periods(place)
        self._index += 1
        self._bars.append(bar)
        self._update_atr(bar)
        for name in self.comparators:
            other = comparators.get(name)
            if other is not None and other.t == bar.t:
                self._seen[name] = other.t
                self._mark_comparator(name, other)
                self._add(name, other)
        swept = self._sweep(bar)
        self._add(self.symbol, bar)
        if place.cycle:
            for side in (1, -1):
                if swept[side]:
                    self._on_poi(side, swept[side], bar, place)
        for side in (1, -1):
            signal = self._advance(side, bar, place)
            if signal is not None:
                return signal
        return None

    @property
    def atr(self):
        return self._atr

    def watching(self):
        """The setups now: [(direction, the level taken, has the price turned, the CSD level)]. For display only."""
        return [(side, s.pool.name, self._index - s.extreme_index >= self.settings.pivot_bars, s.key)
                for side, s in self.setups.items()]

    # ---------- the levels ----------
    @staticmethod
    def _keys(place):
        week = place.day - timedelta(days=place.day.weekday())
        return {"90m": (place.day, place.cycle) if place.cycle else None,
                "session": (place.day, place.session) if place.session else None,
                "previous_day": (place.day,), "previous_week": (week,)}

    def _roll_periods(self, place):
        """Finished periods become levels; the levels from the old day are dropped."""
        for kind, key in self._keys(place).items():
            current = self._periods.get(kind)
            if current is not None and current[0] == key:
                continue
            if current is not None and current[0] is not None:
                self._finish(kind, *current)
            self._periods[kind] = [key, {}]
            if kind == "previous_day" and current is not None:
                self.pools = [p for p in self.pools if p.kind not in ("90m", "session")]

    def _finish(self, kind, key, ranges):
        expected = SESSION_MINUTES[key[1]] if kind == "session" else EXPECTED_MINUTES[kind]
        own = ranges.get(self.symbol)
        need = expected * self.settings.min_coverage
        if kind in ("previous_day", "previous_week"):
            self.pools = [p for p in self.pools if p.kind != kind]
        if own is None or own[2] < need:
            return
        others = {name: r for name, r in ranges.items() if name != self.symbol and r[2] >= need}
        label = {"90m": key[-1], "session": SESSION_NAMES.get(key[-1]), "previous_day": "yesterday",
                 "previous_week": "last week"}[kind]
        for top in (True, False):
            levels = {name: r[0 if top != self.inverse[name] else 1] for name, r in others.items()}
            self.pools.append(Pool(kind, f"{label} {'high' if top else 'low'}", top, own[0 if top else 1], levels))

    def _add(self, name, bar):
        for key, ranges in self._periods.values():
            if key is None:
                continue
            r = ranges.get(name)
            if r is None:
                ranges[name] = [bar.h, bar.l, 1]
            else:
                r[0], r[1], r[2] = max(r[0], bar.h), min(r[1], bar.l), r[2] + 1

    def _mark_comparator(self, name, bar):
        for p in self.pools:
            level = p.levels.get(name)
            if level is None or name in p.comp_taken:
                continue
            up = p.top != self.inverse[name]
            if (bar.h > level) if up else (bar.l < level):
                p.comp_taken[name] = bar.t

    def _sweep(self, bar):
        """{1: the lows taken (bullish setup), -1: the highs taken (bearish setup)}: only the ones just taken."""
        out = {1: [], -1: []}
        for p in self.pools:
            if p.taken is None and ((bar.h > p.level) if p.top else (bar.l < p.level)):
                p.taken = bar.t
                out[-1 if p.top else 1].append(p)
        return out

    def _update_atr(self, bar):
        prev = self._prev_close
        tr = bar.h - bar.l if prev is None else max(bar.h - bar.l, abs(bar.h - prev), abs(bar.l - prev))
        self._prev_close, n = bar.c, self.settings.atr_period
        if self._atr is not None:
            self._atr = (self._atr * (n - 1) + tr) / n
            return
        self._true_ranges.append(tr)
        if len(self._true_ranges) == n:
            self._atr = sum(self._true_ranges) / n

    # ---------- the events ----------
    def _on_poi(self, side, swept, bar, place):
        """POI + SMT: the main market took the level, and at least one comparison market did not take its own."""
        if self._chop == (place.day, place.cycle):
            return
        for name in self.comparators:
            if bar.t - self._seen.get(name, -10**12) > self.settings.max_skew_seconds:
                self.last_reason = f"SMT: there are no fresh bars of {name}"
                return
        for pool in sorted(swept, key=lambda p: RANK[p.kind], reverse=True):
            if any(name not in pool.levels for name in self.comparators):
                self.last_reason = f"SMT: there is no matching level ({pool.name}) for {'/'.join(self.comparators)}"
                continue
            failed = tuple(name for name in self.comparators if name not in pool.comp_taken)
            if not failed:
                self.last_reason = f"SMT: the comparison market took {pool.name} too"
                continue
            self.setups[side] = _Setup(side, pool, place.day, place.cycle, bar.t, failed,
                                       bar.l if side > 0 else bar.h, bar.t, self._index, self._run_start(side))
            break
        if len(self.setups) == 2:  # divergence at both the highs and the lows: no direction until the end of the cycle
            self.setups.clear()
            self._chop = (place.day, place.cycle)
            self.last_reason = f"SMT in both directions in {place.cycle}: no direction until the end of the cycle"

    def _run_start(self, side):
        """The open of the first of the consecutive bars in the direction of the move that reached the extreme."""
        bars = list(self._bars)
        if bars and (bars[-1].c - bars[-1].o) * side > 0:
            bars.pop()  # the extreme bar itself has already turned
        key = None
        for b in reversed(bars[-self.settings.run_lookback:]):
            if (b.c - b.o) * side >= 0:
                break
            key = b.o
        return key

    def _advance(self, side, bar, place):
        """SMR -> CSD -> DOL for the setup in this direction, if there is one."""
        s, cfg = self.setups.get(side), self.settings
        if s is None:
            return None
        if (place.day, place.cycle) != (s.day, s.cycle):
            return self._cancel(side, f"CSD: the cycle {s.cycle} ended without a confirmation")
        if all(name in s.pool.comp_taken for name in s.failed):
            return self._cancel(side, f"SMT is gone: {'/'.join(s.failed)} took {s.pool.name} too")
        edge = bar.l if side > 0 else bar.h
        if (s.extreme - edge) * side > 0:  # a new low (high): the reversal moves
            s.extreme, s.extreme_time, s.extreme_index, s.key = edge, bar.t, self._index, self._run_start(side)
        if self._index - s.extreme_index < cfg.pivot_bars or self._atr is None:
            return None
        if s.key is None:
            self.last_reason = "CSD: the move has no clear beginning"
            return None
        if (bar.c - s.key) * side <= 0:
            self.last_reason = f"CSD: waiting for a close beyond {s.key:g}"
            return None
        if (bar.c - s.extreme) * side < cfg.displacement_atr * self._atr:
            self.last_reason = "CSD: the return is weak"
            return None
        del self.setups[side]
        return self._signal(s, bar)

    def _cancel(self, side, reason):
        del self.setups[side]
        self.last_reason = reason

    def _signal(self, s, bar):
        side, cfg, entry = s.side, self.settings, bar.c
        stop = s.extreme - side * cfg.stop_buffer_atr * self._atr
        ahead = [p for p in self.pools if p.taken is None and p.top == (side > 0) and (p.level - entry) * side > 0]
        if not ahead:
            self.last_reason = "DOL: there is no untouched level in the direction of the trade"
            return None
        dol = min(ahead, key=lambda p: abs(p.level - entry))
        ratio = abs(dol.level - entry) / abs(entry - stop)
        if ratio < cfg.min_reward_risk:
            self.last_reason = f"DOL: {dol.name} is too close (reward to risk {ratio:.2f})"
            return None
        failed = tuple(name for name in s.failed if name not in s.pool.comp_taken)
        csd_time = bar.t + BAR_SECONDS
        context = Strategy369Context(
            primary_symbol=self.symbol, comparison_symbols=self.comparators,
            ruleset_id=self.profile.ruleset_id, cycle_definition_id=self.profile.cycle_definition_id,
            active_window_id=f"{s.day.isoformat()}/{s.cycle}", window_active=True, poi_reached=True,
            bias="BUY" if side > 0 else "SELL", liquidity_sweep="LOW" if side > 0 else "HIGH",
            smt_divergence="BULLISH" if side > 0 else "BEARISH", smt_confirming_symbols=failed,
            smr_confirmed=True, displacement_confirmed=True, csd_confirmed=True,
            poi_time=s.poi_time, smt_time=s.poi_time, smr_time=s.extreme_time, csd_time=csd_time,
            csd_key_level=s.key, csd_close_price=bar.c, entry=entry, stop=stop, targets=(dol.level,),
            dol_price=dol.level)
        decision = evaluate_369_context(context)
        if decision.candidate is None:
            self.last_reason = decision.reason
            return None
        self.last_reason = ""
        return F369Signal(self.symbol, side, s.cycle, entry, stop, dol.level, s.pool.name, s.pool.level, dol.name,
                          s.extreme, s.key, s.poi_time, s.poi_time, s.extreme_time, csd_time, self._atr, context)


class Feed369:
    """Feeds the detector the broker's closed bars: in order and each exactly once, as in the backtest.

    At start, after a long outage, when the broker's clock changes and every hour the detector is rebuilt from the
    long history: MT5 sometimes fills in missing minutes with a delay. The detector depends only on the bars, so it
    arrives at the same state and nothing is kept on disk."""

    HISTORY_BARS = 15_000     # about 11 trading days: so that the previous week is complete
    REBUILD_SECONDS = 3600
    WAIT_SECONDS = 60         # how long to wait for the comparison market if it lags more than LAG_SECONDS:
    LAG_SECONDS = 180         # without its bars a false divergence (SMT) would appear
    RETRY_SECONDS = 30        # MT5 downloads the old history on the first request: ask again
    PATIENCE = 6              # after this many attempts it works with a shorter history too

    def __init__(self, symbol, comparator, history, settings=None, stagger=0):
        """symbol, comparator: the canonical names (XAUUSD, XAGUSD). history(count) -> (bars, the comparator's bars).
        stagger: rebuilds this many seconds less often, so that not all robots do it at the same moment."""
        self.symbol, self.comparator, self.history, self.settings = symbol, comparator, history, settings
        self.rebuild_seconds = self.REBUILD_SECONDS + stagger
        self.detector = None
        self._clock = None
        self._built = 0.0
        self._next_try = 0.0
        self._tries = 0
        self._behind_since = None

    @property
    def ready(self):
        return self.detector is not None

    @property
    def reason(self):
        return self.detector.last_reason if self.detector else "warming up: waiting for the history from MT5"

    def update(self, bars, other, now, clock_offset=0) -> Optional[F369Signal]:
        """bars, other: the last closed bars of the two markets. Returns the signal from the new bars, if any."""
        if not bars or not other:
            return None
        if other[-1].t < bars[-1].t - self.LAG_SECONDS:
            self._behind_since = self._behind_since or now
            if now - self._behind_since < self.WAIT_SECONDS:
                return None
        else:
            self._behind_since = None
        det = self.detector
        if det is None or clock_offset != self._clock or bars[0].t > det.last_t + BAR_SECONDS:
            self.detector = None  # the state no longer applies: no signals until the new one is built
            return self._rebuild(now, clock_offset, bars[-1].t - BAR_SECONDS)
        if now - self._built >= self.rebuild_seconds and bars[-1].t > det.last_t:
            signal = self._rebuild(now, clock_offset, det.last_t)
            if self.detector is not det:
                return signal
        return self._feed([b for b in bars if b.t > det.last_t], other)

    def _rebuild(self, now, clock_offset, after):
        """From the history again. The signals up to the bar after are old and are not returned."""
        if now < self._next_try:
            return None
        self._next_try, self._tries = now + self.RETRY_SECONDS, self._tries + 1
        own, other = (closed(rows, now) for rows in self.history(self.HISTORY_BARS))
        full = min(len(own), len(other)) >= 0.8 * self.HISTORY_BARS
        if not own or not other or (not full and self._tries < self.PATIENCE):
            return None
        self.detector = Detector369(self.symbol, [self.comparator], self.settings)
        self._clock, self._built, self._tries, self._next_try = clock_offset, now, 0, 0.0
        signal = self._feed(own, other)
        return signal if signal is not None and signal.csd_time > after + BAR_SECONDS else None

    def _feed(self, bars, other):
        signal, pairs = None, {}
        if bars:
            for b in reversed(other):
                if b.t < bars[0].t:
                    break
                pairs[b.t] = b
        for b in bars:
            signal = self.detector.update(b, {self.comparator: pairs.get(b.t)}) or signal
        return signal


def closed(bars, now):
    """Without the bar that is still forming."""
    return [b for b in bars if b.t + BAR_SECONDS < now]
