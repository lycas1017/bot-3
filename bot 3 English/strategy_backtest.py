"""
strategy_backtest.py
--------------------
A backtest of all strategies of the AI bot and of 369 on 1-minute prices from MT5, with the real spread and
the bot's guards (risk, daily limit, rollover, weekend, news, cost against the target).

  * The decisions come from signal_engine.py and strategy_369_detector.py: the same code that runs live.
  * The entry is in the first minute after the signal: BUY at the ask, SELL at the bid. The exit of a BUY is
    at the bid, of a SELL at the ask.
  * If the price passes both the stop and the target within one minute, the stop is assumed. A gap through the
    stop closes at the gap.
  * No look into the future: the strategies see only the bars closed up to that moment.

The prices are in logs/fx (export_fx.py downloads them). It sends no orders and does not connect to MT5.

    python strategy_backtest.py                       all strategies
    python strategy_backtest.py --only 369 bollinger  only the chosen ones
    python strategy_backtest.py --slippage 2 --commission 7 --delay 1    harsher conditions
    python strategy_backtest.py --only 369 --sensitivity                 369 with other parameters too
    python strategy_backtest.py --history             the AI bot on gold's hourly history (since 2009)
The result: a table on the screen and logs/reports/backtest_<date>.json
"""
import argparse
import csv
import json
import math
import multiprocessing
import os
import random
import re
import statistics
from collections import Counter
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import numpy as np
import pandas as pd

import config
import execution_costs as ec
import news_guard
import signal_engine
from execution_costs import broker_offset
from features import FEATURE_COLUMNS, add_features
from risk_manager import compute_lot_size
from scalp_strategies import Bar, f369_session
from strategy_369_detector import Detector369, F369Settings, locate

DATA_DIR = os.path.join(config.LOG_DIR, "fx")
H1 = 3600
MIN_SPREAD_POINTS = 15        # gold's usual spread today: in the old history MT5 often recorded 0
WINDOW = 300                  # how many closed hourly bars the bot sees (sync_bot.N_BARS)
COMPARATOR = {"XAUUSD": "XAGUSD", "EURUSD": "GBPUSD", "GBPUSD": "EURUSD"}  # the comparison market for 369
LEVERAGE = 100                # of the demo account; for the city's margin rule
FLAT_BEFORE_CLOSE_MINUTES = 5  # 369 holds no trade after the end of the New York afternoon session (16:00)


# ---------- the prices ----------
@dataclass
class Market:
    """Bars (bid) with their opening time in UTC and the symbol's conditions at the broker."""
    symbol: str
    t: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray
    spread: np.ndarray            # in price, not in points
    point: float = 0.01
    money: float = 100.0          # money for a 1.0 price move at 1 lot
    lot_min: float = 0.01
    lot_step: float = 0.01
    lot_max: float = 100.0
    swap_long: float = 0.0        # money per lot per night
    swap_short: float = 0.0

    def __len__(self):
        return len(self.t)

    @property
    def step(self):
        return int(np.median(np.diff(self.t[:2000]))) if len(self.t) > 1 else 60


def read_specs(folder=DATA_DIR) -> dict:
    """The symbols' conditions from export_fx.txt: point, money per move, lots, swap."""
    out = {}
    try:
        with open(os.path.join(folder, "export_fx.txt"), encoding="utf-8") as f:
            lines = f.read().splitlines()
    except OSError:
        return out
    for line in lines:
        m = re.match(r"([A-Z]{6}) \(", line)
        kv = dict(re.findall(r"(\w+)=(\S+)", line))
        if not m or "tick" not in kv or "vol" not in kv:
            continue
        tick, value = (float(x) for x in kv["tick"].split("/"))
        lot = [float(x) for x in kv["vol"].split("/")]
        swap = [float(x) for x in kv.get("swap", "0/0").split("/")]
        point, money = float(kv["point"]), value / tick
        out[m.group(1)] = dict(point=point, money=money, lot_min=lot[0], lot_step=lot[1], lot_max=lot[2],
                               swap_long=swap[0] * point * money, swap_short=swap[1] * point * money)
    return out


def load_market(symbol, folder=DATA_DIR, specs=None, timeframe="m1", min_spread_points=0) -> Market:
    """logs/fx/<symbol>_<m1|h1>.csv -> Market. The time in the file is the broker's clock and is converted to UTC."""
    path = os.path.join(folder, f"{symbol}_{timeframe}.csv")
    if not os.path.exists(path):
        raise SystemExit(f"There is no {path}. Download the prices with: python export_fx.py --keep")
    df = pd.read_csv(path).drop_duplicates("time").sort_values("time")
    spec = (read_specs(folder) if specs is None else specs).get(symbol)
    if spec is None:
        raise SystemExit(f"export_fx.txt does not have the conditions of {symbol}. Download the prices again: python "
                         "export_fx.py --keep")
    broker = df["time"].to_numpy(np.int64)
    offsets = {}
    t = np.empty(len(broker), np.int64)
    for i, ts in enumerate(broker):
        hour = ts // 3600
        if hour not in offsets:  # a first guess of +2 h is enough: the clock changes on Sunday, with the market closed
            offsets[hour] = broker_offset(int(ts) - 7200)
        t[i] = ts - offsets[hour]
    cols = {k: df[n].to_numpy(float) for k, n in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"),
                                                  ("v", "tick_volume"))}
    spread = np.maximum(df["spread"].to_numpy(float), min_spread_points) * spec["point"]
    return Market(symbol, t, spread=spread, **cols, **spec)


def clock_check(gold) -> float:
    """Is the clock right: on what share of the days gold opens at 18:00 in New York (it should be almost 1)."""
    gaps = np.diff(gold.t)
    opens = [int(gold.t[i + 1]) for i in np.nonzero((gaps >= 45 * 60) & (gaps <= 6 * 3600))[0]]
    if not opens:
        return 0.0
    good = sum(1 for ts in opens if locate(ts).day != locate(ts - 3600 * 2).day and
               (ts + ec.new_york_offset_hours(datetime.fromtimestamp(ts, tz=timezone.utc)) * 3600) % 86400
               in range(18 * 3600, 18 * 3600 + 600))
    return good / len(opens)


def hourly(market) -> pd.DataFrame:
    """The hourly bars as MT5 gives them: from the 1-minute ones."""
    df = pd.DataFrame({"open": market.o, "high": market.h, "low": market.l, "close": market.c,
                       "tick_volume": market.v, "hour": market.t // H1 * H1})
    out = df.groupby("hour").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                 close=("close", "last"), tick_volume=("tick_volume", "sum"))
    out.index = pd.to_datetime(out.index, unit="s")
    out.index.name = "time"
    return out


# ---------- the signals ----------
@dataclass(frozen=True)
class Entry:
    """A decision to enter. The stop and the target are either distances (the AI bot) or prices (369)."""
    time: int                     # UTC: when the signal's bar is closed
    side: int
    risk: float = 0.0
    reward: float = 0.0
    stop: float = None
    target: float = None
    anchor: float = None          # the price from the signal; no entry further than max_deviation from it
    max_deviation: float = None
    flat_at: int = None           # the trade is closed at this time at the latest
    tag: str = ""


class _KnownProbabilities:
    """The model's probabilities calculated at once for the whole history (instead of bar by bar). It stands in for
    both the model and the scaler: signal_engine asks about the last bar, and here it is already calculated."""

    def __init__(self, model, scaler, features):
        self.classes_ = model.classes_
        p = model.predict_proba(scaler.transform(features[FEATURE_COLUMNS]))
        self.rows = dict(zip(features.index, p))

    @staticmethod
    def transform(latest):
        return latest.index[0]

    def predict_proba(self, when):
        return self.rows[when][None, :]


def _scan(args):
    """A part of the history in a separate process: [(name, Entry), ...]."""
    bars, features, times, lo, hi, variants, known, window = args
    out = []
    for i in range(lo, hi):
        opened = int(times[i - 1])                       # the last closed bar
        if times[i] - opened > 2 * H1:                   # after a weekend or a holiday the signal is old (is_stale)
            continue
        df = add_features(bars.iloc[i - window:i]) if features is None else features.iloc[i - window:i]
        for name, settings in variants.items():
            d = signal_engine.decide(df, settings, *known)
            if d.side is None:
                continue
            atr, opt = d.signal.atr, d.options
            deviation = opt.get("max_entry_deviation_atr")
            out.append((name, Entry(opened + H1, d.side, risk=atr * opt.get("sl_mult", config.SL_ATR_MULT),
                                    reward=atr * opt.get("tp_mult", config.TP_ATR_MULT), anchor=d.signal.close,
                                    max_deviation=None if deviation is None else deviation * atr, tag=name)))
    return out


def h1_entries(market, variants, model=None, scaler=None, window=WINDOW, fast=False, jobs=1):
    """{name: [Entry]} for every set of settings from signal_engine. Each bar sees only the window bars before it.
    fast: the indicators and the model are calculated once for the whole history (for the long history); the result
    is the same, because they too look only back, and after 300 bars the beginning no longer affects them."""
    bars = hourly(market)
    times = bars.index.astype("datetime64[s]").astype("int64").to_numpy()
    features, known, first = None, (model, scaler), window
    if fast:
        features = add_features(bars)
        dropped = len(bars) - len(features)              # the first bars, in which the indicators are still warming up
        bars, times, first = bars.iloc[dropped:], times[dropped:], window - dropped
        window = first                                   # how many bars with indicators the bot sees out of 300
        if model is not None:
            table = _KnownProbabilities(model, scaler, features)
            known = (table, table)
    edges = np.linspace(first, len(bars), max(1, jobs) * 4 + 1 if jobs > 1 else 2).astype(int)
    tasks = [(bars, features, times, lo, hi, variants, known, window) for lo, hi in zip(edges, edges[1:])]
    if jobs > 1:
        with multiprocessing.get_context("spawn").Pool(jobs) as pool:
            parts = pool.map(_scan, tasks)
    else:
        parts = [_scan(t) for t in tasks]
    out = {name: [] for name in variants}
    for part in parts:
        for name, entry in part:
            out[name].append(entry)
    return out


def f369_entries(primary, comparator, settings=None):
    """The 369 detector's signals over the whole history, bar by bar."""
    det = Detector369(primary.symbol, [comparator.symbol], settings or F369Settings())
    other = {int(t): i for i, t in enumerate(comparator.t)}
    out = []
    for i in range(len(primary)):
        t = int(primary.t[i])
        j = other.get(t)
        comp = None if j is None else Bar(t, comparator.o[j], comparator.h[j], comparator.l[j], comparator.c[j])
        s = det.update(Bar(t, primary.o[i], primary.h[i], primary.l[i], primary.c[i]), {comparator.symbol: comp})
        if s is not None:
            close = f369_session(locate(t).day).close_ts - FLAT_BEFORE_CLOSE_MINUTES * 60
            out.append(Entry(s.csd_time, s.side, stop=s.stop, target=s.target, anchor=s.entry, flat_at=close,
                             tag=s.cycle))
    return out


# ---------- execution ----------
@dataclass(frozen=True)
class Rules:
    """The account's rules from config.py, as the bot applies them."""
    balance: float = 100_000.0
    risk_percent: float = config.RISK_PERCENT
    daily_loss_percent: float = config.MAX_DAILY_LOSS_PERCENT
    max_trades_per_day: int = config.MAX_TRADES_PER_DAY
    max_cost_share: float = config.MAX_COST_SHARE_OF_TARGET
    max_spread_multiple: float = config.MAX_SPREAD_MULTIPLE
    min_gap_seconds: int = 0          # the AI bot: 45 min between two orders
    cooldown_seconds: int = 0         # the city: 3 min after the exit from the previous trade
    min_stop_spreads: float = 0.0     # the city: the stop is at least 4 times the spread
    target_money: float = 0.0         # the city: the lot is sized so that the target brings at most this much money
    margin_percent: float = 0.0       # the city: margin per trade at most this % of the balance (leverage 1:100)
    daily_goal_percent: float = 0.0   # the city: once the day's profit reaches this %, the robot is done
    slippage_points: float = 0.0      # this many points worse at entry and at a market exit
    commission: float = 0.0           # per lot for entry and exit
    delay_bars: int = 0               # the entry is executed this many bars later
    weekend: bool = True
    rollover: bool = config.ROLLOVER_GUARD
    news: bool = config.NEWS_GUARD


AI_RULES = Rules(min_gap_seconds=int(0.75 * H1))
CITY_RULES = Rules(risk_percent=config.CITY_RISK_PERCENT, daily_loss_percent=config.CITY_MAX_LOSS_PERCENT,
                   max_trades_per_day=config.CITY_MAX_TRADES, max_cost_share=config.CITY_MAX_COST_SHARE,
                   max_spread_multiple=config.CITY_MAX_SPREAD_MULTIPLE, min_stop_spreads=4.0,
                   target_money=config.CITY_TRADE_TARGET_USD, margin_percent=config.CITY_MAX_MARGIN_PERCENT,
                   daily_goal_percent=config.CITY_GOAL_PERCENT,
                   weekend=False,  # the Friday rule is only for the AI bot; 369 closes by 15:55 in New York anyway
                   cooldown_seconds=int(config.CITY_COOLDOWN_MINUTES * 60))


@dataclass(frozen=True)
class Trade:
    symbol: str
    tag: str
    side: int
    opened: int
    closed: int
    entry: float
    exit: float
    stop: float
    target: float
    lot: float
    pnl: float
    r: float                      # the profit in units of risk: -1 = the stop
    why: str                      # SL | TP | time | end


@dataclass
class Result:
    trades: list = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    balance: float = 0.0


def _broker_day(ts):
    return (ts + broker_offset(ts)) // 86400


def _friday_minutes(ts):
    """The minutes since midnight on Friday by the broker's clock; None on another day."""
    b = ts + broker_offset(ts)
    return (b % 86400) // 60 if (b // 86400 + 3) % 7 == 4 else None


def _hhmm(text):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def weekend_close_ts(ts):
    """The next time after ts (UTC) when the AI bot closes its trades before the weekend, or None."""
    at = _hhmm(config.WEEKEND_CLOSE_AT)
    if at is None:
        return None
    b = ts + broker_offset(ts)
    day = b // 86400
    friday = day + (4 - (day + 3) % 7) % 7
    close = friday * 86400 + at * 60 - broker_offset(ts)
    return close if close > ts else close + 7 * 86400


def _lot(market, rules, balance, price, risk, reward):
    """The lot by risk, and in the city also by the target in money and by the margin."""
    size = (market.lot_min, market.lot_max, market.lot_step)
    lot = compute_lot_size(balance, rules.risk_percent, risk, market.money, *size)
    caps = []
    if rules.target_money > 0:
        caps.append(max(market.lot_min, rules.target_money / (reward * market.money)))
    if rules.margin_percent > 0:
        caps.append(balance * rules.margin_percent / 100 / (market.money * price / LEVERAGE))
    if lot > 0 and caps:
        steps = math.floor(min(lot, *caps) / market.lot_step + 1e-9)
        lot = round(steps * market.lot_step, 8) if steps * market.lot_step >= market.lot_min - 1e-9 else 0.0
    return lot


def walk(market, i, side, stop, target, limit):
    """From bar i onwards: (exit index, price, reason). BUY exits at the bid, SELL at the ask."""
    n, start, lag = len(market), i, market.step - 60  # with hourly bars the final hour falls inside the bar
    while i < n:
        j = min(n, i + 2000)
        extra = 0.0 if side > 0 else market.spread[i:j]
        lo, hi, op = market.l[i:j] + extra, market.h[i:j] + extra, market.o[i:j] + extra
        sl = lo <= stop if side > 0 else hi >= stop
        tp = hi >= target if side > 0 else lo <= target
        late = market.t[i:j] + lag >= limit if limit is not None else np.zeros(j - i, bool)
        hits = np.nonzero(sl | tp | late)[0]
        if len(hits):
            k = int(hits[0])
            if late[k]:
                return i + k, float(op[k]), "time"
            if sl[k]:
                gap = (op[k] - stop) * side < 0 and i + k > start
                return i + k, float(op[k]) if gap else stop, "SL"
            return i + k, target, "TP"
        i = j
    ask = market.spread[n - 1] if side < 0 else 0.0
    return n - 1, float(market.c[n - 1] + ask), "end"


def _nights(opened, closed):
    """How many nights (17:00 in New York) the trade was held over; on Wednesday the swap is triple."""
    n, day = 0, datetime.fromtimestamp(opened, tz=timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(closed, tz=timezone.utc).date() + timedelta(days=1)
    while day <= last:
        if day.weekday() < 5 and opened < ec.rollover_utc(day).timestamp() <= closed:
            n += 3 if day.weekday() == 2 else 1
        day += timedelta(days=1)
    return n


class _Guards:
    """The guards before an entry that do not depend on the trade."""

    def __init__(self, market, rules):
        self.market, self.rules = market, rules
        g = ec.guard_settings(config)
        self.before, self.after = g["rollover_before"], g["rollover_after"]
        first, last = int(market.t[0]), int(market.t[-1])
        cur = news_guard.currencies_for(market.symbol)
        before, after = config.NEWS_PAUSE_BEFORE_MINUTES * 60, config.NEWS_PAUSE_AFTER_MINUTES * 60
        # For past weeks there is no recorded calendar: the built-in rules apply (the Fed and US employment).
        self.news = [(e["ts"] - before, e["ts"] + after) for e in news_guard.rule_events(first, last)
                     if e["country"] in cur] if rules.news else []
        per_day = max(1, 86400 // market.step)
        self.typical = pd.Series(market.spread).rolling(per_day, min_periods=min(60, per_day // 2)).median().to_numpy()

    def blocked(self, i):
        ts, r = int(self.market.t[i]), self.rules
        if r.rollover:
            now = datetime.fromtimestamp(ts, tz=timezone.utc)
            start, end = ec.rollover_window(now, self.before, self.after)
            if start <= now < end:
                return "rollover"
        if r.weekend:
            minutes, at = _friday_minutes(ts), _hhmm(config.WEEKEND_NO_NEW_FROM)
            if minutes is not None and at is not None and minutes >= at:
                return "weekend"
        if any(a <= ts <= b for a, b in self.news):
            return "news"
        typical = self.typical[i - 1] if i else math.nan
        if r.max_spread_multiple > 0 and typical > 0 and self.market.spread[i] > r.max_spread_multiple * typical:
            return "wide spread"
        return ""


def simulate(market, entries, rules=AI_RULES, max_delay=config.MAX_SIGNAL_DELAY_SECONDS, guards=None) -> Result:
    """One position at a time, with a lot by risk and the account's limits."""
    out = Result(balance=rules.balance)
    guards = guards or _Guards(market, rules)
    slip = rules.slippage_points * market.point
    busy_until = last_open = -10 ** 12
    day_start, trades_on = {}, Counter()
    for e in sorted(entries, key=lambda x: x.time):
        i = int(np.searchsorted(market.t, e.time)) + rules.delay_bars
        if i >= len(market) or market.t[i] - e.time > max(max_delay, (rules.delay_bars + 1) * market.step):
            out.skipped["late signal"] += 1
            continue
        ts = int(market.t[i])
        utc_day = ts // 86400
        day_start.setdefault(utc_day, out.balance)
        if ts <= busy_until:
            out.skipped["open position"] += 1
            continue
        if ts - last_open < rules.min_gap_seconds or ts - busy_until < rules.cooldown_seconds:
            out.skipped["soon after another trade"] += 1
            continue
        if e.flat_at is not None and ts >= e.flat_at:
            out.skipped["the day is ending"] += 1
            continue
        why = guards.blocked(i)
        if why:
            out.skipped[why] += 1
            continue
        if trades_on[_broker_day(ts)] >= rules.max_trades_per_day > 0:
            out.skipped["limit of trades for the day"] += 1
            continue
        change = (out.balance - day_start[utc_day]) / day_start[utc_day] * 100
        if 0 < rules.daily_loss_percent <= -change:
            out.skipped["daily loss limit"] += 1
            continue
        if change >= rules.daily_goal_percent > 0:
            out.skipped["the daily goal is reached"] += 1
            continue
        spread = float(market.spread[i])
        quote = float(market.o[i]) + (spread if e.side > 0 else 0.0)
        if e.max_deviation is not None and abs(quote - e.anchor) > e.max_deviation:
            out.skipped["the price has moved away"] += 1
            continue
        price = quote + e.side * slip
        stop = e.stop if e.stop is not None else price - e.side * e.risk
        target = e.target if e.target is not None else price + e.side * e.reward
        risk, reward = (price - stop) * e.side, (target - price) * e.side
        if risk <= 0 or reward <= 0 or risk < rules.min_stop_spreads * spread:
            out.skipped["the stop is too close"] += 1
            continue
        if rules.max_cost_share > 0 and (spread + rules.commission / market.money) / reward > rules.max_cost_share:
            out.skipped["the cost is large against the target"] += 1
            continue
        lot = _lot(market, rules, out.balance, price, risk, reward)
        if lot <= 0:
            out.skipped["lot below the minimum"] += 1
            continue
        limits = [x for x in (e.flat_at, weekend_close_ts(ts) if rules.weekend else None) if x is not None]
        j, exit_price, how = walk(market, i, e.side, stop, target, min(limits) if limits else None)
        if how != "TP":  # the target is a limit order; the stop and the market close slip
            exit_price -= e.side * slip
        closed = int(market.t[j])
        swap = _nights(ts, closed) * (market.swap_long if e.side > 0 else market.swap_short)
        pnl = ((exit_price - price) * e.side * market.money - rules.commission + swap) * lot
        out.balance += pnl
        out.trades.append(Trade(market.symbol, e.tag, e.side, ts, closed, price, exit_price, stop, target, lot, pnl,
                                pnl / (risk * market.money * lot), how))
        busy_until, last_open = closed, ts
        trades_on[_broker_day(ts)] += 1
    return out


# ---------- the statistics ----------
def bootstrap_ci(values, rounds=4000, seed=369):
    """95% confidence interval for the mean (resampling with replacement)."""
    if len(values) < 2:
        return None
    rng = np.random.default_rng(seed)
    x = np.asarray(values, float)
    means = x[rng.integers(0, len(x), (rounds, len(x)))].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summary(trades, start_balance=None) -> dict:
    """The numbers for one strategy. R = the profit in units of risk: a mean R above 0 means an edge."""
    rs = [t.r for t in trades]
    if not rs:
        return {"trades": 0}
    wins, losses = sum(r for r in rs if r > 0), -sum(r for r in rs if r < 0)
    curve = np.cumsum([0.0] + rs)
    out = {"trades": len(rs), "win_percent": round(100 * sum(r > 0 for r in rs) / len(rs), 1),
           "avg_r": round(statistics.fmean(rs), 3), "total_r": round(sum(rs), 2),
           "profit_factor": round(wins / losses, 2) if losses else None,
           "max_drawdown_r": round(float((np.maximum.accumulate(curve) - curve).max()), 2),
           "ci95": [round(x, 3) for x in bootstrap_ci(rs)] if len(rs) > 1 else None,
           "buy": {"trades": sum(t.side > 0 for t in trades), "total_r": round(sum(t.r for t in trades if t.side > 0), 2)},
           "sell": {"trades": sum(t.side < 0 for t in trades), "total_r": round(sum(t.r for t in trades if t.side < 0), 2)},
           "exits": dict(Counter(t.why for t in trades)),
           "avg_hours": round(statistics.fmean((t.closed - t.opened) / 3600 for t in trades), 1)}
    if start_balance:
        out["return_percent"] = round(sum(t.pnl for t in trades) / start_balance * 100, 2)
    return out


def random_benchmark(market, trades, rules, rounds=300, seed=369) -> float:
    """How often random entries (the same number, times of day, stops and targets, a random direction and day)
    give at least as good a mean R. Below 0.05 = the result is hard to explain by luck."""
    if not trades:
        return math.nan
    rng = random.Random(seed)
    slot = {}
    for i, ts in enumerate(market.t):
        slot.setdefault(int(ts) % 86400 // 1800, []).append(i)
    real, better = statistics.fmean(t.r for t in trades), 0
    for _ in range(rounds):
        rs = []
        for t in trades:
            i = rng.choice(slot[t.opened % 86400 // 1800])
            side, spread = rng.choice((1, -1)), float(market.spread[i])
            price = float(market.o[i]) + (spread if side > 0 else 0.0)
            risk, reward = abs(t.entry - t.stop), abs(t.target - t.entry)
            limit = int(market.t[i]) + max(3600, t.closed - t.opened) if t.why == "time" else None
            _j, px, _why = walk(market, i, side, price - side * risk, price + side * reward, limit)
            rs.append((px - price) * side / risk - rules.commission / (risk * market.money))
        better += statistics.fmean(rs) >= real
    return (better + 1) / (rounds + 1)


def by_year(trades) -> dict:
    """{year: [trades, mean R]}: the edge should be there in most years, not in one."""
    years = {}
    for t in trades:
        years.setdefault(datetime.fromtimestamp(t.opened, tz=timezone.utc).year, []).append(t.r)
    return {y: [len(rs), round(statistics.fmean(rs), 3)] for y, rs in sorted(years.items())}


def halves(trades) -> list:
    """The mean R in the first and in the second half of the period: the edge should be there in both."""
    if len(trades) < 4:
        return []
    mid = (trades[0].opened + trades[-1].opened) / 2
    return [round(statistics.fmean(rs), 3) if (rs := [t.r for t in trades if (t.opened <= mid) == first]) else None
            for first in (True, False)]


def verdict(s, p) -> str:
    """The verdict is strict: there is an edge only if the lower end of the interval is above zero too."""
    if s["trades"] < 30:
        return "too few trades for a conclusion"
    if s["ci95"][0] > 0 and p < 0.05:
        return "has an edge in this period"
    return "loses" if s["ci95"][1] < 0 else "no proven edge"


# ---------- running ----------
def variants_from_config():
    """The AI bot's strategies: the current settings and their sensible variants."""
    base = {k: getattr(config, k) for k in dir(config) if k.isupper()}

    def make(**over):
        return signal_engine.signal_settings(SimpleNamespace(**{**base, **over}))
    b = dict(BOT_STRATEGY="bollinger")
    return {
        "bollinger": make(**b, BOLLINGER_CONFIRMATION_STRATEGIES=(), BOLLINGER_MIN_CONFIRMERS=0),
        "bollinger+ml": make(**b, BOLLINGER_CONFIRMATION_STRATEGIES=("ml", "fibonacci"), BOLLINGER_MIN_CONFIRMERS=1),
        "bollinger+ml_lean": make(**b, BOLLINGER_CONFIRMATION_STRATEGIES=("ml_lean",), BOLLINGER_MIN_CONFIRMERS=1),
        "fibonacci": make(BOT_STRATEGY="fibonacci"),
        "structure_breakout": make(BOT_STRATEGY="structure_breakout"),
        "ml": make(BOT_STRATEGY="ml"),
    }


def run(only=None, folder=DATA_DIR, slippage=0.0, commission=0.0, delay=0, benchmark=300, history=False, jobs=1,
        free=False, log=print):
    """All strategies -> {name: {result, trades}}. history: the AI bot on gold's hourly history (there the exit
    is followed on hourly, not 1-minute bars; 369 needs 1-minute ones and does not take part). free: no spread
    or swap, which shows the signal itself, before the costs."""
    only = {x.lower() for x in only or ()}
    specs = read_specs(folder)
    stress = dict(slippage_points=slippage, commission=commission, delay_bars=delay)

    def load(symbol, timeframe="m1", min_spread=0):
        m = load_market(symbol, folder, specs, timeframe, min_spread)
        return replace(m, spread=np.zeros(len(m)), swap_long=0.0, swap_short=0.0) if free else m
    if history:
        gold = load("XAUUSD", "h1", MIN_SPREAD_POINTS)
    else:
        gold = load("XAUUSD")
        share = clock_check(gold)
        if share < 0.9:
            raise SystemExit("The clock of the prices is not right (gold opens at 18:00 in New York on only "
                             f"{share:.0%} of the days).")
    report = {}

    def add(name, market, entries, rules):
        res = simulate(market, entries, rules)
        s = summary(res.trades, rules.balance)
        s.update(signals=len(entries), skipped=dict(res.skipped), halves=halves(res.trades))
        if history:
            s["by_year"] = by_year(res.trades)
        rounds = benchmark if len(res.trades) < 1000 else benchmark // 3
        s["p_random"] = round(random_benchmark(market, res.trades, rules, rounds), 3) if res.trades and rounds else None
        s["verdict"] = verdict(s, s["p_random"] if s["p_random"] is not None else 1.0) if res.trades else "no trades"
        report[name] = {"symbol": market.symbol, "summary": s, "trades": [asdict(t) for t in res.trades]}
        log(table_row(name, market.symbol, s))

    log(TABLE_HEAD)
    variants = {k: v for k, v in variants_from_config().items() if not only or k in only}
    if variants:
        model = scaler = None
        if any(signal_engine.needs_model(v) for v in variants.values()):
            from model_io import load_model_bundle
            bundle = load_model_bundle()
            model, scaler = bundle["model"], bundle["scaler"]
        rules = replace(AI_RULES, **stress)
        for name, entries in h1_entries(gold, variants, model, scaler, fast=history, jobs=jobs).items():
            add(name, gold, entries, rules)
    if not history and (not only or "369" in only):
        rules = replace(CITY_RULES, **stress)
        for symbol, comp in COMPARATOR.items():
            market = gold if symbol == "XAUUSD" else load(symbol)
            other = load(comp)
            add(f"369 {symbol}", market, f369_entries(market, other), rules)
    pooled = [Trade(**t) for name, item in report.items() if name.startswith("369 ") for t in item["trades"]]
    if len(pooled) > 1:  # the three markets together: more trades, a narrower interval
        pooled.sort(key=lambda t: t.opened)
        s = summary(pooled)
        s.update(signals=sum(i["summary"]["signals"] for n, i in report.items() if n.startswith("369 ")), skipped={},
                 halves=halves(pooled), p_random=None)
        s["verdict"] = verdict(s, 0.0)
        report["369 total"] = {"symbol": "all 3", "summary": s, "trades": []}
        log(table_row("369 total", "all 3", s))
    period = [datetime.fromtimestamp(int(x), tz=timezone.utc).strftime("%Y-%m-%d") for x in (gold.t[0], gold.t[-1])]
    return {"period": period, "history": history, "stress": {**stress, "free": free}, "strategies": report}


TABLE_HEAD = (f"{'strategy':<20}{'market':<8}{'signals':>8}{'trades':>8}{'won':>8}{'avg. R':>8}{'total R':>8}"
              f"{'PF':>6}{'drop R':>8}  {'95% interval':<17}{'random':>9}  conclusion")


SENSITIVITY = (("as it is", {}),
               ("2 -> 1 bar for the reversal", {"pivot_bars": 1}),
               ("2 -> 4 bars for the reversal", {"pivot_bars": 4}),
               ("a weaker return", {"displacement_atr": 0.5}),
               ("a stronger return", {"displacement_atr": 2.0}),
               ("stop exactly at the low", {"stop_buffer_atr": 0.0}),
               ("stop + 0.5 ATR room", {"stop_buffer_atr": 0.5}),
               ("target min 2x the stop", {"min_reward_risk": 2.0}),
               ("target min 3x the stop", {"min_reward_risk": 3.0}))


def sensitivity(folder=DATA_DIR, slippage=0.0, commission=0.0, delay=0, log=print):
    """369 with other numbers instead of the ones chosen in advance. Not for picking the best ones (that is fitting to
    the past), but to check whether the conclusion depends on them. -> {variant: the numbers for the three markets
    together}."""
    specs = read_specs(folder)
    markets = {s: load_market(s, folder, specs) for s in {*COMPARATOR, *COMPARATOR.values()}}
    rules = replace(CITY_RULES, slippage_points=slippage, commission=commission, delay_bars=delay)
    out = {}
    log(TABLE_HEAD)
    for name, over in SENSITIVITY:
        trades, signals = [], 0
        for symbol, comp in COMPARATOR.items():
            entries = f369_entries(markets[symbol], markets[comp], F369Settings(**over))
            signals += len(entries)
            trades += simulate(markets[symbol], entries, rules).trades
        s = summary(sorted(trades, key=lambda t: t.opened))
        s.update(signals=signals, skipped={}, p_random=None, halves=halves(sorted(trades, key=lambda t: t.opened)))
        s["verdict"] = verdict(s, 0.0) if trades else "no trades"
        out[name] = s
        log(table_row(name[:19], "all 3", s))
    return out


def table_row(name, symbol, s) -> str:
    if not s["trades"]:
        return f"{name:<20}{symbol:<8}{s['signals']:>8}{0:>8}{'':>54}  no trades {dict(s['skipped'])}"
    ci = f"{s['ci95'][0]:+.2f} .. {s['ci95'][1]:+.2f}" if s["ci95"] else "-"
    return (f"{name:<20}{symbol:<8}{s['signals']:>8}{s['trades']:>8}{s['win_percent']:>7.0f}%{s['avg_r']:>+8.2f}"
            f"{s['total_r']:>+8.1f}{s['profit_factor'] or 0:>6.2f}{s['max_drawdown_r']:>8.1f}  {ci:<17}"
            f"{format(s['p_random'], '.2f') if s['p_random'] is not None else '-':>9}  {s['verdict']}")


def save(report, folder=None):
    folder = folder or config.REPORTS_DIR
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, f"backtest{'_history' if report.get('history') else ''}_{datetime.now():%Y-%m-%d}")
    with open(path + ".json", "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=1)
    with open(path + ".csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["strategy", "market", "direction", "opened (UTC)", "closed (UTC)", "entry", "exit", "stop",
                    "target", "lot", "profit", "R", "exit by"])
        for name, item in report["strategies"].items():
            for t in item["trades"]:
                when = [datetime.fromtimestamp(t[k], tz=timezone.utc).strftime("%Y-%m-%d %H:%M") for k in ("opened", "closed")]
                w.writerow([name, t["symbol"], "BUY" if t["side"] > 0 else "SELL", *when, round(t["entry"], 5),
                            round(t["exit"], 5), round(t["stop"], 5), round(t["target"], 5), t["lot"], round(t["pnl"], 2),
                            round(t["r"], 3), t["why"]])
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Backtest of the strategies on 1-minute prices (without MT5 and "
                                             "without orders)")
    ap.add_argument("--only", nargs="*", help="only these: bollinger, bollinger+ml, fibonacci, "
                                              "structure_breakout, ml, 369")
    ap.add_argument("--data", default=DATA_DIR, help="the folder with <symbol>_m1.csv and export_fx.txt")
    ap.add_argument("--slippage", type=float, default=0.0, help="slippage in points for every market fill")
    ap.add_argument("--commission", type=float, default=0.0, help="commission per lot for entry and exit")
    ap.add_argument("--delay", type=int, default=0, help="with an entry this many minutes later")
    ap.add_argument("--free", action="store_true", help="without spread and swap: what the signal itself is worth")
    ap.add_argument("--history", action="store_true", help="the AI bot on XAUUSD_h1.csv (hourly bars since 2009)")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1), help="processes for --history")
    ap.add_argument("--sensitivity", action="store_true", help="also 369 with other parameters (does the conclusion "
                                                               "depend on them)")
    ap.add_argument("--no-benchmark", action="store_true", help="without the comparison with random entries (faster)")
    a = ap.parse_args(argv)
    report = run(a.only, a.data, a.slippage, a.commission, a.delay, 0 if a.no_benchmark else 300, a.history,
                 a.jobs if a.history else 1, a.free)
    for name, item in report["strategies"].items():
        if item["summary"].get("by_year"):
            print(f"{name}: " + "  ".join(f"{y} {r:+.2f}R/{n}" for y, (n, r) in item["summary"]["by_year"].items()))
    print(f"\nPeriod: {report['period'][0]} to {report['period'][1]}. R = the profit in units of risk (-1 = the stop "
          "was hit).")
    if a.sensitivity:
        print("\n369 with other parameters (the three markets together):")
        report["sensitivity_369"] = sensitivity(a.data, a.slippage, a.commission, a.delay)
    print("Written:", save(report) + ".json / .csv")


if __name__ == "__main__":
    main()
