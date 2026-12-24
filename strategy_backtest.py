"""
strategy_backtest.py
--------------------
Бектест на всички стратегии на AI бота и на 369 върху 1-минутни цени от MT5, с истинския спред и с
предпазителите на бота (риск, дневен лимит, rollover, уикенд, новини, разход спрямо целта).

  * Решенията идват от signal_engine.py и strategy_369_detector.py - същият код, който работи на живо.
  * Входът е на първата минута след сигнала: BUY по ask, SELL по bid. Изходът на BUY е по bid, на SELL по ask.
  * Ако в една минута цената минава и стопа, и целта, приема се стопът. Гап през стопа се затваря на гапа.
  * Без лост в бъдещето: стратегиите виждат само затворени свещи до момента.

Цените са в logs/fx (сваля ги export_fx.py). Не праща поръчки и не се свързва с MT5.

    python strategy_backtest.py                       всички стратегии
    python strategy_backtest.py --only 369 bollinger  само избраните
    python strategy_backtest.py --slippage 2 --commission 7 --delay 1    по-тежки условия
    python strategy_backtest.py --only 369 --sensitivity                 369 и с други параметри
    python strategy_backtest.py --history             AI ботът върху часовата история на златото (от 2009 г.)
Резултатът: таблица на екрана и logs/reports/backtest_<дата>.json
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
MIN_SPREAD_POINTS = 15        # сегашният обичаен спред на златото: в старата история MT5 често е записал 0
WINDOW = 300                  # толкова затворени часови свещи вижда ботът (sync_bot.N_BARS)
COMPARATOR = {"XAUUSD": "XAGUSD", "EURUSD": "GBPUSD", "GBPUSD": "EURUSD"}  # сравнителният пазар за 369
LEVERAGE = 100                # на демо сметката; за правилото на града за маржина
FLAT_BEFORE_CLOSE_MINUTES = 5  # 369 не държи сделка след края на следобедната сесия в Ню Йорк (16:00)


# ---------- цените ----------
@dataclass
class Market:
    """Свещи (bid) с времето на отварянето им в UTC и условията на символа при брокера."""
    symbol: str
    t: np.ndarray
    o: np.ndarray
    h: np.ndarray
    l: np.ndarray  # noqa: E741
    c: np.ndarray
    v: np.ndarray
    spread: np.ndarray            # в цена, не в точки
    point: float = 0.01
    money: float = 100.0          # пари за движение 1.0 в цената при 1 лот
    lot_min: float = 0.01
    lot_step: float = 0.01
    lot_max: float = 100.0
    swap_long: float = 0.0        # пари на лот на нощ
    swap_short: float = 0.0

    def __len__(self):
        return len(self.t)

    @property
    def step(self):
        return int(np.median(np.diff(self.t[:2000]))) if len(self.t) > 1 else 60


def read_specs(folder=DATA_DIR) -> dict:
    """Условията на символите от export_fx.txt: точка, пари за движение, лотове, суап."""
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
    """logs/fx/<символ>_<m1|h1>.csv -> Market. Времето в файла е по часовника на брокера и се превръща в UTC."""
    path = os.path.join(folder, f"{symbol}_{timeframe}.csv")
    if not os.path.exists(path):
        raise SystemExit(f"Няма {path}. Свали цените с: python export_fx.py --keep")
    df = pd.read_csv(path).drop_duplicates("time").sort_values("time")
    spec = (read_specs(folder) if specs is None else specs).get(symbol)
    if spec is None:
        raise SystemExit(f"В export_fx.txt няма условията на {symbol}. Свали цените наново: python export_fx.py --keep")
    broker = df["time"].to_numpy(np.int64)
    offsets = {}
    t = np.empty(len(broker), np.int64)
    for i, ts in enumerate(broker):
        hour = ts // 3600
        if hour not in offsets:  # първо приближение +2 ч стига: смяната на часа е в неделя, когато пазарът не работи
            offsets[hour] = broker_offset(int(ts) - 7200)
        t[i] = ts - offsets[hour]
    cols = {k: df[n].to_numpy(float) for k, n in (("o", "open"), ("h", "high"), ("l", "low"), ("c", "close"),
                                                  ("v", "tick_volume"))}
    spread = np.maximum(df["spread"].to_numpy(float), min_spread_points) * spec["point"]
    return Market(symbol, t, spread=spread, **cols, **spec)


def clock_check(gold) -> float:
    """Верен ли е часовникът: какъв дял от дните златото отваря в 18:00 в Ню Йорк (трябва да е почти 1)."""
    gaps = np.diff(gold.t)
    opens = [int(gold.t[i + 1]) for i in np.nonzero((gaps >= 45 * 60) & (gaps <= 6 * 3600))[0]]
    if not opens:
        return 0.0
    good = sum(1 for ts in opens if locate(ts).day != locate(ts - 3600 * 2).day and
               (ts + ec.new_york_offset_hours(datetime.fromtimestamp(ts, tz=timezone.utc)) * 3600) % 86400
               in range(18 * 3600, 18 * 3600 + 600))
    return good / len(opens)


def hourly(market) -> pd.DataFrame:
    """Часовите свещи, както ги дава MT5: от 1-минутните."""
    df = pd.DataFrame({"open": market.o, "high": market.h, "low": market.l, "close": market.c,
                       "tick_volume": market.v, "hour": market.t // H1 * H1})
    out = df.groupby("hour").agg(open=("open", "first"), high=("high", "max"), low=("low", "min"),
                                 close=("close", "last"), tick_volume=("tick_volume", "sum"))
    out.index = pd.to_datetime(out.index, unit="s")
    out.index.name = "time"
    return out


# ---------- сигналите ----------
@dataclass(frozen=True)
class Entry:
    """Решение за вход. Стопът и целта са или разстояния (AI ботът), или цени (369)."""
    time: int                     # UTC: когато свещта на сигнала е затворена
    side: int
    risk: float = 0.0
    reward: float = 0.0
    stop: float = None
    target: float = None
    anchor: float = None          # цената от сигнала; по-далеч от max_deviation от нея не се влиза
    max_deviation: float = None
    flat_at: int = None           # най-късно тогава сделката се затваря
    tag: str = ""


class _KnownProbabilities:
    """Вероятностите на модела, сметнати наведнъж за цялата история (вместо свещ по свещ). Стои на мястото и на
    модела, и на скалера: signal_engine пита за последната свещ, а тук тя вече е пресметната."""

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
    """Част от историята в отделен процес: [(име, Entry), ...]."""
    bars, features, times, lo, hi, variants, known, window = args
    out = []
    for i in range(lo, hi):
        opened = int(times[i - 1])                       # последната затворена свещ
        if times[i] - opened > 2 * H1:                   # след уикенд или празник сигналът е стар (is_stale)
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
    """{име: [Entry]} за всеки набор настройки от signal_engine. Всяка свещ вижда само window-те преди нея.
    fast: индикаторите и моделът се смятат веднъж за цялата история (за дългата история); резултатът е същият,
    защото и те гледат само назад, а след 300 свещи началото вече не им влияе."""
    bars = hourly(market)
    times = bars.index.astype("datetime64[s]").astype("int64").to_numpy()
    features, known, first = None, (model, scaler), window
    if fast:
        features = add_features(bars)
        dropped = len(bars) - len(features)              # първите свещи, в които индикаторите още се затоплят
        bars, times, first = bars.iloc[dropped:], times[dropped:], window - dropped
        window = first                                   # толкова свещи с индикатори вижда ботът от 300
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
    """Сигналите на детектора за 369 върху цялата история, свещ по свещ."""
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


# ---------- изпълнението ----------
@dataclass(frozen=True)
class Rules:
    """Правилата на сметката - от config.py, както ги прилага ботът."""
    balance: float = 100_000.0
    risk_percent: float = config.RISK_PERCENT
    daily_loss_percent: float = config.MAX_DAILY_LOSS_PERCENT
    max_trades_per_day: int = config.MAX_TRADES_PER_DAY
    max_cost_share: float = config.MAX_COST_SHARE_OF_TARGET
    max_spread_multiple: float = config.MAX_SPREAD_MULTIPLE
    min_gap_seconds: int = 0          # AI ботът: 45 мин между две поръчки
    cooldown_seconds: int = 0         # градът: 3 мин след изхода от предишната сделка
    min_stop_spreads: float = 0.0     # градът: стопът е поне 4 пъти спреда
    target_money: float = 0.0         # градът: лотът е такъв, че целта носи най-много толкова пари
    margin_percent: float = 0.0       # градът: маржин на сделка най-много толкова % от баланса (ливъридж 1:100)
    daily_goal_percent: float = 0.0   # градът: стигне ли печалбата за деня толкова %, роботът приключва
    slippage_points: float = 0.0      # толкова точки по-лошо при вход и при изход на пазарна цена
    commission: float = 0.0           # на лот за вход и изход
    delay_bars: int = 0               # с толкова свещи по-късно се изпълнява входът
    weekend: bool = True
    rollover: bool = True
    news: bool = True


AI_RULES = Rules(min_gap_seconds=int(0.75 * H1))
CITY_RULES = Rules(risk_percent=config.CITY_RISK_PERCENT, daily_loss_percent=config.CITY_MAX_LOSS_PERCENT,
                   max_trades_per_day=config.CITY_MAX_TRADES, max_cost_share=config.CITY_MAX_COST_SHARE,
                   max_spread_multiple=config.CITY_MAX_SPREAD_MULTIPLE, min_stop_spreads=4.0,
                   target_money=config.CITY_TRADE_TARGET_USD, margin_percent=config.CITY_MAX_MARGIN_PERCENT,
                   daily_goal_percent=config.CITY_GOAL_PERCENT,
                   weekend=False,  # петъчното правило е само за AI бота; 369 и без това затваря до 15:55 в Ню Йорк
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
    r: float                      # печалбата в единици риск: -1 = стопът
    why: str                      # SL | TP | time | end


@dataclass
class Result:
    trades: list = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    balance: float = 0.0


def _broker_day(ts):
    return (ts + broker_offset(ts)) // 86400


def _friday_minutes(ts):
    """Минутите от полунощ в петък по часовника на брокера; None в друг ден."""
    b = ts + broker_offset(ts)
    return (b % 86400) // 60 if (b // 86400 + 3) % 7 == 4 else None


def _hhmm(text):
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    return int(m.group(1)) * 60 + int(m.group(2)) if m else None


def weekend_close_ts(ts):
    """Кога AI ботът затваря сделките си преди уикенда, следващ след ts (UTC), или None."""
    at = _hhmm(config.WEEKEND_CLOSE_AT)
    if at is None:
        return None
    b = ts + broker_offset(ts)
    day = b // 86400
    friday = day + (4 - (day + 3) % 7) % 7
    close = friday * 86400 + at * 60 - broker_offset(ts)
    return close if close > ts else close + 7 * 86400


def _lot(market, rules, balance, price, risk, reward):
    """Лотът по риска, а в града - и по целта в пари, и по маржина."""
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
    """От свещ i напред: (индекс на изхода, цена, причина). BUY излиза по bid, SELL по ask."""
    n, start, lag = len(market), i, market.step - 60  # при часови свещи крайният час пада вътре в свещта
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
    """Колко нощувки (17:00 в Ню Йорк) е прехвърлила сделката; в сряда суапът е троен."""
    n, day = 0, datetime.fromtimestamp(opened, tz=timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(closed, tz=timezone.utc).date() + timedelta(days=1)
    while day <= last:
        if day.weekday() < 5 and opened < ec.rollover_utc(day).timestamp() <= closed:
            n += 3 if day.weekday() == 2 else 1
        day += timedelta(days=1)
    return n


class _Guards:
    """Предпазителите преди вход, които не зависят от сделката."""

    def __init__(self, market, rules):
        self.market, self.rules = market, rules
        g = ec.guard_settings(config)
        self.before, self.after = g["rollover_before"], g["rollover_after"]
        first, last = int(market.t[0]), int(market.t[-1])
        cur = news_guard.currencies_for(market.symbol)
        before, after = config.NEWS_PAUSE_BEFORE_MINUTES * 60, config.NEWS_PAUSE_AFTER_MINUTES * 60
        # За минали седмици няма записан календар: важат вградените правила (Фед и заетостта в САЩ).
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
                return "уикенд"
        if any(a <= ts <= b for a, b in self.news):
            return "новина"
        typical = self.typical[i - 1] if i else math.nan
        if r.max_spread_multiple > 0 and typical > 0 and self.market.spread[i] > r.max_spread_multiple * typical:
            return "широк спред"
        return ""


def simulate(market, entries, rules=AI_RULES, max_delay=config.MAX_SIGNAL_DELAY_SECONDS, guards=None) -> Result:
    """Една позиция наведнъж, с лот по риска и лимитите на сметката."""
    out = Result(balance=rules.balance)
    guards = guards or _Guards(market, rules)
    slip = rules.slippage_points * market.point
    busy_until = last_open = -10 ** 12
    day_start, trades_on = {}, Counter()
    for e in sorted(entries, key=lambda x: x.time):
        i = int(np.searchsorted(market.t, e.time)) + rules.delay_bars
        if i >= len(market) or market.t[i] - e.time > max(max_delay, (rules.delay_bars + 1) * market.step):
            out.skipped["закъснял сигнал"] += 1
            continue
        ts = int(market.t[i])
        utc_day = ts // 86400
        day_start.setdefault(utc_day, out.balance)
        if ts <= busy_until:
            out.skipped["отворена позиция"] += 1
            continue
        if ts - last_open < rules.min_gap_seconds or ts - busy_until < rules.cooldown_seconds:
            out.skipped["скоро след друга сделка"] += 1
            continue
        if e.flat_at is not None and ts >= e.flat_at:
            out.skipped["денят свършва"] += 1
            continue
        why = guards.blocked(i)
        if why:
            out.skipped[why] += 1
            continue
        if trades_on[_broker_day(ts)] >= rules.max_trades_per_day > 0:
            out.skipped["лимит сделки за деня"] += 1
            continue
        change = (out.balance - day_start[utc_day]) / day_start[utc_day] * 100
        if change <= -rules.daily_loss_percent:
            out.skipped["дневен лимит загуба"] += 1
            continue
        if change >= rules.daily_goal_percent > 0:
            out.skipped["дневната цел е стигната"] += 1
            continue
        spread = float(market.spread[i])
        quote = float(market.o[i]) + (spread if e.side > 0 else 0.0)
        if e.max_deviation is not None and abs(quote - e.anchor) > e.max_deviation:
            out.skipped["цената се е отдалечила"] += 1
            continue
        price = quote + e.side * slip
        stop = e.stop if e.stop is not None else price - e.side * e.risk
        target = e.target if e.target is not None else price + e.side * e.reward
        risk, reward = (price - stop) * e.side, (target - price) * e.side
        if risk <= 0 or reward <= 0 or risk < rules.min_stop_spreads * spread:
            out.skipped["стопът е твърде близо"] += 1
            continue
        if rules.max_cost_share > 0 and (spread + rules.commission / market.money) / reward > rules.max_cost_share:
            out.skipped["разходът е голям спрямо целта"] += 1
            continue
        lot = _lot(market, rules, out.balance, price, risk, reward)
        if lot <= 0:
            out.skipped["лот под минималния"] += 1
            continue
        limits = [x for x in (e.flat_at, weekend_close_ts(ts) if rules.weekend else None) if x is not None]
        j, exit_price, how = walk(market, i, e.side, stop, target, min(limits) if limits else None)
        if how != "TP":  # целта е лимитна поръчка; стопът и пазарното затваряне се плъзгат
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


# ---------- статистиката ----------
def bootstrap_ci(values, rounds=4000, seed=369):
    """95% доверителен интервал за средното (повторно теглене със замяна)."""
    if len(values) < 2:
        return None
    rng = np.random.default_rng(seed)
    x = np.asarray(values, float)
    means = x[rng.integers(0, len(x), (rounds, len(x)))].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summary(trades, start_balance=None) -> dict:
    """Числата за една стратегия. R = печалбата в единици риск: средното R над 0 значи предимство."""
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
    """Колко често случайни входове (същият брой, същите часове от деня, стопове и цели, случайна посока и ден)
    дават поне толкова добро средно R. Под 0.05 = резултатът трудно се обяснява с късмет."""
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
    """{година: [сделки, средно R]}: предимството трябва да го има в повечето години, не в една."""
    years = {}
    for t in trades:
        years.setdefault(datetime.fromtimestamp(t.opened, tz=timezone.utc).year, []).append(t.r)
    return {y: [len(rs), round(statistics.fmean(rs), 3)] for y, rs in sorted(years.items())}


def halves(trades) -> list:
    """Средното R в първата и във втората половина на периода: предимството трябва да го има и в двете."""
    if len(trades) < 4:
        return []
    mid = (trades[0].opened + trades[-1].opened) / 2
    return [round(statistics.fmean(rs), 3) if (rs := [t.r for t in trades if (t.opened <= mid) == first]) else None
            for first in (True, False)]


def verdict(s, p) -> str:
    """Присъдата е строга: предимство има само ако и долната граница на интервала е над нулата."""
    if s["trades"] < 30:
        return "твърде малко сделки за извод"
    if s["ci95"][0] > 0 and p < 0.05:
        return "има предимство в този период"
    return "губи" if s["ci95"][1] < 0 else "няма доказано предимство"


# ---------- пускане ----------
def variants_from_config():
    """Стратегиите на AI бота: сегашните настройки и смислените им варианти."""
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
    """Всички стратегии -> {име: {резултат, сделки}}. history: AI ботът върху часовата история на златото (там
    изходът се следи по часови, а не по минутни свещи; 369 иска минутни и не участва). free: без спред и суап - така
    се вижда самият сигнал, преди разходите."""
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
            raise SystemExit("Часовникът на цените не излиза (златото отваря в 18:00 в Ню Йорк само в "
                             f"{share:.0%} от дните).")
    report = {}

    def add(name, market, entries, rules):
        res = simulate(market, entries, rules)
        s = summary(res.trades, rules.balance)
        s.update(signals=len(entries), skipped=dict(res.skipped), halves=halves(res.trades))
        if history:
            s["by_year"] = by_year(res.trades)
        rounds = benchmark if len(res.trades) < 1000 else benchmark // 3
        s["p_random"] = round(random_benchmark(market, res.trades, rules, rounds), 3) if res.trades and rounds else None
        s["verdict"] = verdict(s, s["p_random"] if s["p_random"] is not None else 1.0) if res.trades else "без сделки"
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
    if len(pooled) > 1:  # трите пазара заедно: повече сделки, по-тесен интервал
        pooled.sort(key=lambda t: t.opened)
        s = summary(pooled)
        s.update(signals=sum(i["summary"]["signals"] for n, i in report.items() if n.startswith("369 ")), skipped={},
                 halves=halves(pooled), p_random=None)
        s["verdict"] = verdict(s, 0.0)
        report["369 общо"] = {"symbol": "трите", "summary": s, "trades": []}
        log(table_row("369 общо", "трите", s))
    period = [datetime.fromtimestamp(int(x), tz=timezone.utc).strftime("%Y-%m-%d") for x in (gold.t[0], gold.t[-1])]
    return {"period": period, "history": history, "stress": {**stress, "free": free}, "strategies": report}


TABLE_HEAD = (f"{'стратегия':<20}{'пазар':<8}{'сигнали':>8}{'сделки':>8}{'печел.':>8}{'ср. R':>8}{'общо R':>8}"
              f"{'PF':>6}{'спад R':>8}  {'95% интервал':<17}{'случайно':>9}  извод")


SENSITIVITY = (("както е", {}), ("2 -> 1 свещ за обръщането", {"pivot_bars": 1}), ("2 -> 4 свещи за обръщането", {"pivot_bars": 4}),
               ("по-слабо връщане", {"displacement_atr": 0.5}), ("по-силно връщане", {"displacement_atr": 2.0}),
               ("стоп точно на дъното", {"stop_buffer_atr": 0.0}), ("стоп с 0.5 ATR резерва", {"stop_buffer_atr": 0.5}),
               ("цел поне 2 пъти стопа", {"min_reward_risk": 2.0}), ("цел поне 3 пъти стопа", {"min_reward_risk": 3.0}))


def sensitivity(folder=DATA_DIR, slippage=0.0, commission=0.0, delay=0, log=print):
    """369 с други числа вместо избраните предварително. Не е за избор на най-добрите (това е нагаждане по миналото), а
    за проверка дали изводът зависи от тях. -> {вариант: числата за трите пазара заедно}."""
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
        s["verdict"] = verdict(s, 0.0) if trades else "без сделки"
        out[name] = s
        log(table_row(name[:19], "трите", s))
    return out


def table_row(name, symbol, s) -> str:
    if not s["trades"]:
        return f"{name:<20}{symbol:<8}{s['signals']:>8}{0:>8}{'':>54}  без сделки {dict(s['skipped'])}"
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
        w.writerow(["стратегия", "пазар", "посока", "отворена (UTC)", "затворена (UTC)", "вход", "изход", "стоп", "цел",
                    "лот", "печалба", "R", "изход по"])
        for name, item in report["strategies"].items():
            for t in item["trades"]:
                when = [datetime.fromtimestamp(t[k], tz=timezone.utc).strftime("%Y-%m-%d %H:%M") for k in ("opened", "closed")]
                w.writerow([name, t["symbol"], "BUY" if t["side"] > 0 else "SELL", *when, round(t["entry"], 5),
                            round(t["exit"], 5), round(t["stop"], 5), round(t["target"], 5), t["lot"], round(t["pnl"], 2),
                            round(t["r"], 3), t["why"]])
    return path


def main(argv=None):
    ap = argparse.ArgumentParser(description="Бектест на стратегиите върху 1-минутни цени (без MT5 и без поръчки)")
    ap.add_argument("--only", nargs="*", help="само тези: bollinger, bollinger+ml, fibonacci, structure_breakout, ml, 369")
    ap.add_argument("--data", default=DATA_DIR, help="папката с <символ>_m1.csv и export_fx.txt")
    ap.add_argument("--slippage", type=float, default=0.0, help="приплъзване в точки при всяко пазарно изпълнение")
    ap.add_argument("--commission", type=float, default=0.0, help="комисиона на лот за вход и изход")
    ap.add_argument("--delay", type=int, default=0, help="с толкова минути по-късен вход")
    ap.add_argument("--free", action="store_true", help="без спред и суап: колко струва самият сигнал")
    ap.add_argument("--history", action="store_true", help="AI ботът върху XAUUSD_h1.csv (часови свещи от 2009 г.)")
    ap.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1), help="процеси за --history")
    ap.add_argument("--sensitivity", action="store_true", help="и 369 с други параметри (дали изводът зависи от тях)")
    ap.add_argument("--no-benchmark", action="store_true", help="без сравнението със случайни входове (по-бързо)")
    a = ap.parse_args(argv)
    report = run(a.only, a.data, a.slippage, a.commission, a.delay, 0 if a.no_benchmark else 300, a.history,
                 a.jobs if a.history else 1, a.free)
    for name, item in report["strategies"].items():
        if item["summary"].get("by_year"):
            print(f"{name}: " + "  ".join(f"{y} {r:+.2f}R/{n}" for y, (n, r) in item["summary"]["by_year"].items()))
    print(f"\nПериод: {report['period'][0]} до {report['period'][1]}. R = печалбата в единици риск (-1 = ударен стоп).")
    if a.sensitivity:
        print("\n369 с други параметри (трите пазара заедно):")
        report["sensitivity_369"] = sensitivity(a.data, a.slippage, a.commission, a.delay)
    print("Записано:", save(report) + ".json / .csv")


if __name__ == "__main__":
    main()
