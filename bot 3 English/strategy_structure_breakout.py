"""Original, closed-bar structure-breakout hypothesis for AI Forest Bot.

This module is inspired only by the public description of an XAUUSD swing
breakout EA. It is not a copy of that product's source or a claim of strategy
parity. The exact pivot, buffer, SL/TP, and execution rules below are explicit
research assumptions. It emits a market-entry candidate after a confirmed
close through a previously unbroken swing; it does not place pending orders.
"""

from dataclasses import dataclass
from math import fsum, isfinite
from typing import Any, Iterable, Optional, Sequence


@dataclass(frozen=True)
class StructureBreakoutSettings:
    lookback_bars: int = 200
    pivot_strength: int = 2
    atr_period: int = 14
    entry_buffer_atr: float = 0.05
    stop_atr_multiple: float = 1.5
    target_atr_multiple: float = 3.0


@dataclass(frozen=True)
class StructureBreakoutCandidate:
    side: str
    entry: float
    stop: float
    target: float
    atr: float
    level: float
    explanation: str


@dataclass(frozen=True)
class StructureBreakoutDecision:
    candidate: Optional[StructureBreakoutCandidate]
    reason: str


@dataclass(frozen=True)
class _Bar:
    high: float
    low: float
    close: float


def _number(row: Any, name: str) -> float:
    value = row.get(name) if hasattr(row, "get") else row[name]
    number = float(value)
    if not isfinite(number):
        raise ValueError(f"Invalid candle value for {name}: {value!r}")
    return number


def _bars(candles: Any) -> Sequence[_Bar]:
    rows = candles.to_dict("records") if hasattr(candles, "to_dict") else list(candles) if isinstance(candles, Iterable) else []
    result = []
    for row in rows:
        bar = _Bar(_number(row, "high"), _number(row, "low"), _number(row, "close"))
        if bar.high < max(bar.low, bar.close) or bar.low > min(bar.high, bar.close):
            raise ValueError("Malformed OHLC candle")
        result.append(bar)
    return result


def _atr(bars: Sequence[_Bar], period: int) -> float:
    start = max(1, len(bars) - period)
    ranges = []
    for index in range(start, len(bars)):
        bar, previous_close = bars[index], bars[index - 1].close
        ranges.append(max(bar.high - bar.low, abs(bar.high - previous_close), abs(bar.low - previous_close)))
    return fsum(ranges) / len(ranges) if ranges else 0.0


def _unbroken_levels(history: Sequence[_Bar], strength: int, lookback: int):
    """Return swing highs/lows with no later wick through the level in history."""
    first = max(strength, len(history) - lookback)
    last = len(history) - strength
    highs, lows = [], []
    for index in range(first, last):
        bar = history[index]
        before = history[index - strength:index]
        after = history[index + 1:index + strength + 1]
        if all(bar.high > x.high for x in before + after):
            later = history[index + 1:]
            if not any(x.high >= bar.high for x in later):
                highs.append(bar.high)
        if all(bar.low < x.low for x in before + after):
            later = history[index + 1:]
            if not any(x.low <= bar.low for x in later):
                lows.append(bar.low)
    return highs, lows


def evaluate_structure_breakout(
    candles: Any, settings: Optional[StructureBreakoutSettings] = None
) -> StructureBreakoutDecision:
    """Detect a completed-candle close through an unbroken confirmed swing.

    Input is chronological OHLC data, oldest first; the last row is the newly
    completed candle. A signal is emitted only on the first close through a
    level. The caller remains responsible for spread, session, risk, account,
    and execution checks.
    """
    cfg = settings or StructureBreakoutSettings()
    if cfg.lookback_bars < 10 or cfg.pivot_strength < 1 or cfg.atr_period < 2:
        raise ValueError("Invalid structure breakout lookback, pivot, or ATR period")
    if cfg.entry_buffer_atr < 0 or cfg.stop_atr_multiple <= 0 or cfg.target_atr_multiple <= 0:
        raise ValueError("Invalid structure breakout buffer or exit multipliers")

    bars = _bars(candles)
    minimum = max(2 * cfg.pivot_strength + 3, cfg.atr_period + 2)
    if len(bars) < minimum:
        return StructureBreakoutDecision(None, f"Need at least {minimum} completed candles")

    previous, current = bars[-2], bars[-1]
    atr = _atr(bars, cfg.atr_period)
    if atr <= 0:
        return StructureBreakoutDecision(None, "ATR is zero")
    history = bars[:-1]
    highs, lows = _unbroken_levels(history, cfg.pivot_strength, cfg.lookback_bars)
    buffer = cfg.entry_buffer_atr * atr

    # A previous bar's wick through a level invalidates it; require a fresh
    # close-through now. This conservative rule is an explicit assumption.
    buy_levels = [level for level in highs if previous.close <= level + buffer < current.close]
    sell_levels = [level for level in lows if previous.close >= level - buffer > current.close]
    if buy_levels and sell_levels:
        return StructureBreakoutDecision(None, "One candle closed through swing levels in both directions; ambiguous")
    if not buy_levels and not sell_levels:
        return StructureBreakoutDecision(None, "No confirmed unbroken swing level was closed through")

    if buy_levels:
        level = min(buy_levels, key=lambda value: abs(current.close - value))
        side, entry = "BUY", current.close
        stop, target = entry - cfg.stop_atr_multiple * atr, entry + cfg.target_atr_multiple * atr
    else:
        level = min(sell_levels, key=lambda value: abs(current.close - value))
        side, entry = "SELL", current.close
        stop, target = entry + cfg.stop_atr_multiple * atr, entry - cfg.target_atr_multiple * atr

    candidate = StructureBreakoutCandidate(
        side=side,
        entry=entry,
        stop=stop,
        target=target,
        atr=atr,
        level=level,
        explanation=(f"{side} after a completed candle closed through confirmed, previously unbroken "
                     f"H1 swing level {level:.5f}; ATR exits are configured research assumptions."),
    )
    return StructureBreakoutDecision(candidate, candidate.explanation)
