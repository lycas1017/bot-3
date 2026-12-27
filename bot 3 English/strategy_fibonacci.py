"""Deterministic Fibonacci pullback candidate generator.

This module is deliberately side-effect free: it reads completed OHLC candles
and returns a candidate (or a reason for abstaining). It never connects to MT5
and never places, modifies, or closes an order.

The video sources describe discretionary chart reading. The pivot, tolerance,
and confirmation rules below are explicit engineering interpretations, not
claims that the videos prove a profitable edge. Validate them for each symbol
and timeframe before connecting this module to order execution.
"""

from dataclasses import dataclass
from typing import Any, Iterable, Optional, Sequence, Tuple


@dataclass(frozen=True)
class FibonacciSettings:
    pivot_bars: int = 3
    lookback_bars: int = 160
    atr_period: int = 14
    entry_zone: Tuple[float, float] = (0.50, 0.618)
    confluence_tolerance_atr: float = 0.20
    stop_buffer_atr: float = 0.10
    stop_mode: str = "pattern"  # "pattern" or "deep" (beyond the 0.786 level)
    require_support_resistance_confluence: bool = True


@dataclass(frozen=True)
class FibonacciTarget:
    name: str
    price: float


@dataclass(frozen=True)
class FibonacciCandidate:
    side: str  # "BUY" or "SELL"
    entry: float
    stop: float
    targets: Tuple[FibonacciTarget, ...]
    swing_start: float
    swing_end: float
    entry_zone: Tuple[float, float]
    confirmation: str
    confluence_pivots: int
    bar_index: int
    explanation: str


@dataclass(frozen=True)
class FibonacciDecision:
    candidate: Optional[FibonacciCandidate]
    reason: str


@dataclass(frozen=True)
class _Bar:
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class _Pivot:
    index: int
    price: float


def _read_number(row: Any, name: str) -> float:
    aliases = (name, name.capitalize(), name.upper())
    value = None
    if hasattr(row, "get"):
        for alias in aliases:
            value = row.get(alias)
            if value is not None:
                break
    else:
        for alias in aliases:
            try:
                value = row[alias]
                break
            except (KeyError, TypeError, IndexError):
                continue
    number = float(value)
    if number != number or number in (float("inf"), float("-inf")):
        raise ValueError(f"Invalid OHLC value for {name}: {value!r}")
    return number


def _bars(candles: Any) -> Sequence[_Bar]:
    if hasattr(candles, "to_dict"):
        try:
            rows = candles.to_dict("records")
        except TypeError:
            rows = candles.to_dict(orient="records")
    else:
        rows = list(candles) if isinstance(candles, Iterable) else []

    output = []
    for row in rows:
        bar = _Bar(
            open=_read_number(row, "open"),
            high=_read_number(row, "high"),
            low=_read_number(row, "low"),
            close=_read_number(row, "close"),
        )
        if bar.high < max(bar.open, bar.close, bar.low) or bar.low > min(bar.open, bar.close, bar.high):
            raise ValueError("Malformed OHLC candle")
        output.append(bar)
    return output


def _atr(bars: Sequence[_Bar], period: int) -> float:
    start = max(1, len(bars) - max(1, period))
    true_ranges = []
    for i in range(start, len(bars)):
        previous_close = bars[i - 1].close
        current = bars[i]
        true_ranges.append(max(current.high - current.low,
                               abs(current.high - previous_close),
                               abs(current.low - previous_close)))
    return sum(true_ranges) / len(true_ranges) if true_ranges else bars[-1].high - bars[-1].low


def _find_pivots(bars: Sequence[_Bar], strength: int, lookback: int):
    first = max(strength, len(bars) - lookback)
    last = len(bars) - strength
    highs, lows = [], []
    for i in range(first, last):
        left = bars[i - strength:i]
        right = bars[i + 1:i + strength + 1]
        bar = bars[i]
        if all(bar.high > x.high for x in left + right):
            highs.append(_Pivot(i, bar.high))
        if all(bar.low < x.low for x in left + right):
            lows.append(_Pivot(i, bar.low))
    return highs, lows


def _engulfing_or_rejection(previous: _Bar, current: _Bar, side: str):
    body = abs(current.close - current.open)
    body_floor = max(body, 1e-12)
    lower_wick = min(current.open, current.close) - current.low
    upper_wick = current.high - max(current.open, current.close)
    if side == "BUY":
        engulfing = (previous.close < previous.open and current.close > current.open
                     and current.open <= previous.close and current.close >= previous.open)
        rejection = current.close > current.open and lower_wick >= 1.5 * body_floor
    else:
        engulfing = (previous.close > previous.open and current.close < current.open
                     and current.open >= previous.close and current.close <= previous.open)
        rejection = current.close < current.open and upper_wick >= 1.5 * body_floor
    if engulfing:
        return "engulfing"
    if rejection:
        return "wick_rejection"
    return ""


def _trend_and_impulse(highs, lows):
    """Return (side, origin pivot, end pivot) only for a confirmed HH/HL or LL/LH structure."""
    if len(highs) < 2 or len(lows) < 2:
        return None

    last_high = highs[-1]
    earlier_lows = [pivot for pivot in lows if pivot.index < last_high.index]
    earlier_highs = [pivot for pivot in highs if pivot.index <= last_high.index]
    if len(earlier_lows) >= 2 and len(earlier_highs) >= 2:
        if (earlier_highs[-1].price > earlier_highs[-2].price
                and earlier_lows[-1].price > earlier_lows[-2].price):
            origin = earlier_lows[-1]
            if origin.index < last_high.index:
                return "BUY", origin, last_high

    last_low = lows[-1]
    earlier_highs = [pivot for pivot in highs if pivot.index < last_low.index]
    earlier_lows = [pivot for pivot in lows if pivot.index <= last_low.index]
    if len(earlier_lows) >= 2 and len(earlier_highs) >= 2:
        if (earlier_lows[-1].price < earlier_lows[-2].price
                and earlier_highs[-1].price < earlier_highs[-2].price):
            origin = earlier_highs[-1]
            if origin.index < last_low.index:
                return "SELL", origin, last_low
    return None


def evaluate_fibonacci(candles: Any, settings: Optional[FibonacciSettings] = None) -> FibonacciDecision:
    """Evaluate the latest completed candle and return a non-executable candidate.

    Expected input is chronological OHLC data (oldest first), as a pandas
    DataFrame or a sequence of mappings/rows. The caller must pass completed
    candles only. The function intentionally abstains unless it sees a clear
    pivot trend, a 50%-61.8% pullback, a reversal candle, and (by default) a
    prior pivot in the same support/resistance area.
    """
    cfg = settings or FibonacciSettings()
    if cfg.pivot_bars < 1 or cfg.atr_period < 1 or cfg.lookback_bars < 10:
        raise ValueError("Invalid FibonacciSettings")
    if cfg.confluence_tolerance_atr < 0 or cfg.stop_buffer_atr < 0:
        raise ValueError("ATR tolerances and buffers cannot be negative")
    if cfg.stop_mode not in ("pattern", "deep"):
        raise ValueError("stop_mode must be 'pattern' or 'deep'")
    zone_a, zone_b = sorted(cfg.entry_zone)
    if not (0 < zone_a < zone_b < 1):
        raise ValueError("entry_zone must be two Fibonacci ratios between 0 and 1")

    bars = _bars(candles)
    minimum = max(2 * cfg.pivot_bars + 5, cfg.atr_period + 2)
    if len(bars) < minimum:
        return FibonacciDecision(None, f"Need at least {minimum} completed candles")

    atr = _atr(bars, cfg.atr_period)
    if atr <= 0:
        return FibonacciDecision(None, "ATR is zero")
    highs, lows = _find_pivots(bars, cfg.pivot_bars, cfg.lookback_bars)
    structure = _trend_and_impulse(highs, lows)
    if structure is None:
        return FibonacciDecision(None, "No confirmed higher-high/higher-low or lower-low/lower-high trend")

    side, origin, end = structure
    latest = bars[-1]
    previous = bars[-2]
    if end.index >= len(bars) - 1:
        return FibonacciDecision(None, "The impulse swing is not followed by a completed pullback candle")
    confirmation = _engulfing_or_rejection(previous, latest, side)
    if not confirmation:
        return FibonacciDecision(None, "Latest candle has no bullish/bearish engulfing or rejection confirmation")

    tolerance = atr * cfg.confluence_tolerance_atr
    swing_range = abs(end.price - origin.price)
    if swing_range <= 0:
        return FibonacciDecision(None, "Swing range is zero")

    if side == "BUY":
        if origin.price >= end.price:
            return FibonacciDecision(None, "Invalid upward impulse anchors")
        zone_low = end.price - zone_b * swing_range
        zone_high = end.price - zone_a * swing_range
        invalidation = origin.price
        touched = latest.low <= zone_high + tolerance and latest.high >= zone_low - tolerance
        if min(bar.low for bar in bars[end.index + 1:]) < invalidation - tolerance:
            return FibonacciDecision(None, "Price broke the impulse swing low; Fibonacci retracement is invalid")
        aligned = [p for p in lows if origin.index < p.index < len(bars) - 1
                   and zone_low - tolerance <= p.price <= zone_high + tolerance]
        stop_anchor = latest.low if cfg.stop_mode == "pattern" else min(latest.low, end.price - 0.786 * swing_range)
        stop = stop_anchor - cfg.stop_buffer_atr * atr
        pullback_extreme = min(bar.low for bar in bars[end.index + 1:])
        target_specs = (
            FibonacciTarget("prior_swing_front_run", end.price - 0.05 * atr),
            FibonacciTarget("measured_move_1.0", pullback_extreme + 1.0 * swing_range),
            FibonacciTarget("extension_1.272", pullback_extreme + 1.272 * swing_range),
            FibonacciTarget("extension_1.618", pullback_extreme + 1.618 * swing_range),
        )
        targets = tuple(t for t in target_specs if t.price > latest.close)
        zone = (zone_low, zone_high)
        start_price, end_price = origin.price, end.price
        confluence_label = "support"
    else:
        if origin.price <= end.price:
            return FibonacciDecision(None, "Invalid downward impulse anchors")
        zone_low = end.price + zone_a * swing_range
        zone_high = end.price + zone_b * swing_range
        invalidation = origin.price
        touched = latest.high >= zone_low - tolerance and latest.low <= zone_high + tolerance
        if max(bar.high for bar in bars[end.index + 1:]) > invalidation + tolerance:
            return FibonacciDecision(None, "Price broke the impulse swing high; Fibonacci retracement is invalid")
        aligned = [p for p in highs if origin.index < p.index < len(bars) - 1
                   and zone_low - tolerance <= p.price <= zone_high + tolerance]
        stop_anchor = latest.high if cfg.stop_mode == "pattern" else max(latest.high, end.price + 0.786 * swing_range)
        stop = stop_anchor + cfg.stop_buffer_atr * atr
        pullback_extreme = max(bar.high for bar in bars[end.index + 1:])
        target_specs = (
            FibonacciTarget("prior_swing_front_run", end.price + 0.05 * atr),
            FibonacciTarget("measured_move_1.0", pullback_extreme - 1.0 * swing_range),
            FibonacciTarget("extension_1.272", pullback_extreme - 1.272 * swing_range),
            FibonacciTarget("extension_1.618", pullback_extreme - 1.618 * swing_range),
        )
        targets = tuple(t for t in target_specs if t.price < latest.close)
        zone = (zone_low, zone_high)
        start_price, end_price = origin.price, end.price
        confluence_label = "resistance"

    if not touched:
        return FibonacciDecision(None, "Latest candle did not test the configured Fibonacci entry zone")
    if cfg.require_support_resistance_confluence and not aligned:
        return FibonacciDecision(None, f"No earlier pivot aligns with the Fibonacci {confluence_label} zone")
    if side == "BUY" and not stop < latest.close:
        return FibonacciDecision(None, "Stop is not below the proposed long entry")
    if side == "SELL" and not stop > latest.close:
        return FibonacciDecision(None, "Stop is not above the proposed short entry")
    if not targets:
        return FibonacciDecision(None, "No Fibonacci target remains beyond the proposed entry")

    candidate = FibonacciCandidate(
        side=side,
        entry=latest.close,
        stop=stop,
        targets=targets,
        swing_start=start_price,
        swing_end=end_price,
        entry_zone=zone,
        confirmation=confirmation,
        confluence_pivots=len(aligned),
        bar_index=len(bars) - 1,
        explanation=(f"Confirmed {side.lower()} trend; wick-tested {zone_a:.3f}-{zone_b:.3f} retracement zone; "
                     f"{confirmation} candle and {len(aligned)} prior {confluence_label} pivot(s)."),
    )
    return FibonacciDecision(candidate, "Candidate only; execution is not handled by this module")

