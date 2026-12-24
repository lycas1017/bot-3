"""Bollinger-band touch candidates for AI Forest Bot.

The source video only describes buying at the lower band and selling at the
upper band. It does not specify band parameters, candle confirmation, exits,
or risk. Those operational details are supplied by settings and must be
validated; this module never connects to MT5 or places orders.
"""

from dataclasses import dataclass
from math import fsum, isfinite, sqrt
from typing import Any, Iterable, Optional, Sequence


@dataclass(frozen=True)
class BollingerSettings:
    period: int = 20
    deviations: float = 2.0
    atr_period: int = 14
    stop_atr_multiple: float = 1.5
    target_atr_multiple: float = 3.0


@dataclass(frozen=True)
class BollingerCandidate:
    side: str
    entry: float
    stop: float
    target: float
    atr: float
    lower_band: float
    upper_band: float
    explanation: str


@dataclass(frozen=True)
class BollingerDecision:
    candidate: Optional[BollingerCandidate]
    reason: str


@dataclass(frozen=True)
class _Bar:
    high: float
    low: float
    close: float


def _read_number(row: Any, name: str) -> float:
    value = None
    if hasattr(row, "get"):
        value = row.get(name)
        if value is None:
            value = row.get(name.upper())
    else:
        for key in (name, name.upper()):
            try:
                value = row[key]
                break
            except (KeyError, TypeError, IndexError):
                continue
    number = float(value)
    if not isfinite(number):
        raise ValueError(f"Invalid candle value for {name}: {value!r}")
    return number


def _bars(candles: Any) -> Sequence[_Bar]:
    if hasattr(candles, "to_dict"):
        rows = candles.to_dict("records")
    else:
        rows = list(candles) if isinstance(candles, Iterable) else []
    result = []
    for row in rows:
        bar = _Bar(_read_number(row, "high"), _read_number(row, "low"), _read_number(row, "close"))
        if bar.high < max(bar.low, bar.close) or bar.low > min(bar.high, bar.close):
            raise ValueError("Malformed OHLC candle")
        result.append(bar)
    return result


def _atr(bars: Sequence[_Bar], period: int) -> float:
    first = max(1, len(bars) - period)
    ranges = []
    for index in range(first, len(bars)):
        bar = bars[index]
        previous_close = bars[index - 1].close
        ranges.append(max(bar.high - bar.low,
                          abs(bar.high - previous_close),
                          abs(bar.low - previous_close)))
    return fsum(ranges) / len(ranges) if ranges else 0.0


def evaluate_bollinger(candles: Any, settings: Optional[BollingerSettings] = None) -> BollingerDecision:
    """Return a candidate when the latest completed candle touches one band.

    Candles must be chronological, oldest first. A lower-band touch yields a
    BUY candidate and an upper-band touch yields a SELL candidate. If the same
    candle touches both bands, the function abstains because direction is
    ambiguous. Entry is anchored at the touched band; the caller applies the
    existing price-deviation and execution guards.
    """
    cfg = settings or BollingerSettings()
    if cfg.period < 2 or cfg.atr_period < 1 or cfg.deviations <= 0:
        raise ValueError("Invalid BollingerSettings")
    if cfg.stop_atr_multiple <= 0 or cfg.target_atr_multiple <= 0:
        raise ValueError("Stop and target ATR multiples must be positive")

    bars = _bars(candles)
    if len(bars) < max(cfg.period, cfg.atr_period + 1):
        return BollingerDecision(None, "Not enough completed candles for Bollinger Bands and ATR")

    window = bars[-cfg.period:]
    closes = [bar.close for bar in window]
    middle = fsum(closes) / cfg.period
    variance = fsum((close - middle) ** 2 for close in closes) / cfg.period
    width = cfg.deviations * sqrt(variance)
    lower, upper = middle - width, middle + width
    latest = bars[-1]
    atr = _atr(bars, cfg.atr_period)
    if atr <= 0:
        return BollingerDecision(None, "ATR is zero")

    lower_touched = latest.low <= lower
    upper_touched = latest.high >= upper
    if lower_touched and upper_touched:
        return BollingerDecision(None, "Both bands were touched in one candle; direction is ambiguous")
    if not lower_touched and not upper_touched:
        return BollingerDecision(None, "Latest completed candle did not touch either Bollinger Band")

    side = "BUY" if lower_touched else "SELL"
    entry = lower if lower_touched else upper
    sign = 1.0 if side == "BUY" else -1.0
    candidate = BollingerCandidate(
        side=side,
        entry=entry,
        stop=entry - sign * cfg.stop_atr_multiple * atr,
        target=entry + sign * cfg.target_atr_multiple * atr,
        atr=atr,
        lower_band=lower,
        upper_band=upper,
        explanation=f"{side} after completed-candle touch of {'lower' if lower_touched else 'upper'} band",
    )
    return BollingerDecision(candidate, candidate.explanation)
