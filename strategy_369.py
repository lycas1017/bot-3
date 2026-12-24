"""Instrument profiles and validation gate for the F369 Time & Price method.

This module validates event evidence supplied by an upstream detector. It does
not infer the five events from candles or place orders. The profile registry is
configured per canonical symbol and keeps comparison relationships explicit.
"""

from dataclasses import dataclass
from typing import Optional, Tuple


F369_RULESET_ID = "F369_TIME_PRICE_2026"
F369_CYCLE_DEFINITION_ID = "F369_NY_90M_2026"


@dataclass(frozen=True)
class Strategy369Comparator:
    symbol: str
    relationship: str  # "same_direction" or "inverse"
    required: bool = True


@dataclass(frozen=True)
class Strategy369MarketProfile:
    symbol: str
    comparators: Tuple[Strategy369Comparator, ...]
    allowed_sides: Tuple[str, ...] = ("BUY", "SELL")
    ruleset_id: str = F369_RULESET_ID
    cycle_definition_id: str = F369_CYCLE_DEFINITION_ID
    timezone: str = "America/New_York"
    poi_timeframes: Tuple[str, ...] = ("90m", "session", "previous_day", "previous_week", "previous_month")
    smr_timeframe: str = "M1"
    max_comparator_skew_seconds: int = 60
    calibration_status: str = "needs_per_symbol_validation"


# Explicit profiles for the requested instruments. DXY is optional because it
# is absent from the local exported M1 dataset; the required comparator is
# available there. Both directions use the same event sequence, with the sweep
# side and SMT direction reversed by the candidate context.
DEFAULT_369_PROFILES = {
    "EURUSD": Strategy369MarketProfile(
        symbol="EURUSD",
        comparators=(
            Strategy369Comparator("GBPUSD", "same_direction", required=True),
            Strategy369Comparator("DXY", "inverse", required=False),
        ),
    ),
    "GBPUSD": Strategy369MarketProfile(
        symbol="GBPUSD",
        comparators=(
            Strategy369Comparator("EURUSD", "same_direction", required=True),
            Strategy369Comparator("DXY", "inverse", required=False),
        ),
    ),
    "XAUUSD": Strategy369MarketProfile(
        symbol="XAUUSD",
        comparators=(
            Strategy369Comparator("XAGUSD", "same_direction", required=True),
            Strategy369Comparator("DXY", "inverse", required=False),
        ),
    ),
}


def get_369_profile(symbol: str) -> Optional[Strategy369MarketProfile]:
    """Return a configured profile for a canonical symbol or short broker suffix."""
    key = (symbol or "").strip().upper()
    if key == "GOLD" or key.startswith(("GOLD.", "GOLD#")):
        key = "XAUUSD"
    for canonical in DEFAULT_369_PROFILES:
        if key == canonical:
            return DEFAULT_369_PROFILES[canonical]
        suffix = key[len(canonical):] if key.startswith(canonical) else ""
        if suffix and len(suffix) <= 4 and suffix[0] in ".#_M":
            return DEFAULT_369_PROFILES[canonical]
    return None


def _canonical_symbol(symbol: str) -> str:
    profile = get_369_profile(symbol)
    return profile.symbol if profile is not None else (symbol or "").strip().upper()


@dataclass(frozen=True)
class Strategy369Context:
    primary_symbol: str = ""
    comparison_symbols: Tuple[str, ...] = ()
    # Kept for older callers; new callers should supply comparison_symbols.
    comparison_symbol: str = ""
    ruleset_id: str = ""
    cycle_definition_id: str = ""
    active_window_id: str = ""
    window_active: bool = False
    poi_reached: bool = False
    bias: str = ""  # "BUY" or "SELL", determined by a future, explicit higher-timeframe rule
    liquidity_sweep: str = ""  # "LOW" for BUY, "HIGH" for SELL
    smt_divergence: str = ""  # "BULLISH" for BUY, "BEARISH" for SELL
    smt_confirming_symbols: Tuple[str, ...] = ()
    smr_confirmed: bool = False
    poi_time: Optional[float] = None
    smt_time: Optional[float] = None
    smr_time: Optional[float] = None
    csd_time: Optional[float] = None
    displacement_confirmed: bool = False
    csd_confirmed: bool = False
    csd_key_level: Optional[float] = None
    csd_close_price: Optional[float] = None
    # Only for a separately versioned video/ICT adapter, never required by the
    # canonical five-event F369 ruleset.
    imbalance_retest_confirmed: bool = False
    entry: Optional[float] = None
    stop: Optional[float] = None
    targets: Tuple[float, ...] = ()
    dol_price: Optional[float] = None


@dataclass(frozen=True)
class Strategy369Candidate:
    side: str
    entry: float
    stop: float
    targets: Tuple[float, ...]
    primary_symbol: str
    comparison_symbol: str
    ruleset_id: str
    cycle_definition_id: str
    active_window_id: str
    explanation: str
    comparison_symbols: Tuple[str, ...] = ()
    dol_price: Optional[float] = None


@dataclass(frozen=True)
class Strategy369Decision:
    candidate: Optional[Strategy369Candidate]
    reason: str


def evaluate_369_context(context: Strategy369Context) -> Strategy369Decision:
    """Accept only a complete, externally computed 369 event context.

    F369_TIME_PRICE_2026 validates the POI -> SMT -> SMR -> CSD -> DOL order.
    Other explicitly named rulesets retain the legacy displacement plus
    imbalance-retest gate. Neither path generates events or sends orders.
    """
    comparators = tuple(dict.fromkeys(
        value.strip().upper()
        for value in (context.comparison_symbols or ((context.comparison_symbol,) if context.comparison_symbol else ()))
        if value and value.strip()
    ))
    required = {
        "primary symbol": context.primary_symbol,
        "ruleset id": context.ruleset_id,
        "cycle definition id": context.cycle_definition_id,
        "active window id": context.active_window_id,
    }
    missing = [label for label, value in required.items() if not value.strip()]
    if missing:
        return Strategy369Decision(None, "Missing 369 definitions: " + ", ".join(missing))
    if not comparators:
        return Strategy369Decision(None, "At least one comparison instrument is required for SMT")
    primary = context.primary_symbol.strip().upper()
    canonical_primary = _canonical_symbol(primary)
    canonical_comparators = tuple(_canonical_symbol(value) for value in comparators)
    if canonical_primary in canonical_comparators or len(canonical_comparators) != len(set(canonical_comparators)):
        return Strategy369Decision(None, "SMT comparison instruments must be unique and differ from the primary symbol")

    profile = get_369_profile(primary)
    if profile is not None:
        if context.ruleset_id != profile.ruleset_id:
            return Strategy369Decision(None, f"{primary} requires ruleset {profile.ruleset_id}")
        if context.cycle_definition_id != profile.cycle_definition_id:
            return Strategy369Decision(None, f"{primary} requires cycle definition {profile.cycle_definition_id}")
        configured = {item.symbol for item in profile.comparators}
        required_comparators = {item.symbol for item in profile.comparators if item.required}
        if not required_comparators.issubset(set(canonical_comparators)):
            return Strategy369Decision(None, "Missing required comparator(s): " + ", ".join(sorted(required_comparators - set(canonical_comparators))))
        unsupported = set(canonical_comparators) - configured
        if unsupported:
            return Strategy369Decision(None, "Unconfigured comparator(s) for " + primary + ": " + ", ".join(sorted(unsupported)))
        if context.bias not in profile.allowed_sides:
            return Strategy369Decision(None, f"{primary} profile does not allow side {context.bias!r}")

    if not context.window_active:
        return Strategy369Decision(None, "The configured 369 time window is not active")
    if context.bias not in ("BUY", "SELL"):
        return Strategy369Decision(None, "Higher-timeframe bias must be BUY or SELL")

    expected_sweep = "LOW" if context.bias == "BUY" else "HIGH"
    expected_smt = "BULLISH" if context.bias == "BUY" else "BEARISH"
    if context.liquidity_sweep != expected_sweep:
        return Strategy369Decision(None, f"Expected a {expected_sweep.lower()}-side liquidity sweep")
    if context.smt_divergence != expected_smt:
        return Strategy369Decision(None, f"Expected {expected_smt.lower()} SMT divergence")
    if context.ruleset_id == F369_RULESET_ID:
        if not context.poi_reached:
            return Strategy369Decision(None, "No time-based POI was reached")
        if not context.smt_confirming_symbols:
            return Strategy369Decision(None, "SMT evidence must identify the comparator market(s) that failed to confirm")
        evidence = {_canonical_symbol(value) for value in context.smt_confirming_symbols if value and value.strip()}
        if not evidence or not evidence.issubset(set(canonical_comparators)):
            return Strategy369Decision(None, "SMT evidence must reference configured comparison instruments")
        if not context.smr_confirmed:
            return Strategy369Decision(None, "No 1-minute SMR reversal swing confirmed")
        if not context.displacement_confirmed:
            return Strategy369Decision(None, "No confirmed displacement")
        if not context.csd_confirmed:
            return Strategy369Decision(None, "No candle-body CSD confirmation")
        event_times = (context.poi_time, context.smt_time, context.smr_time, context.csd_time)
        if any(value is None for value in event_times):
            return Strategy369Decision(None, "POI, SMT, SMR, and CSD timestamps are required")
        if any(float(left) > float(right) for left, right in zip(event_times, event_times[1:])):
            return Strategy369Decision(None, "F369 events must occur in POI -> SMT -> SMR -> CSD order")
        if context.csd_key_level is None or context.csd_close_price is None:
            return Strategy369Decision(None, "CSD key level and confirming candle close are required")
        key_level, csd_close = float(context.csd_key_level), float(context.csd_close_price)
        if ((context.bias == "BUY" and csd_close <= key_level)
                or (context.bias == "SELL" and csd_close >= key_level)):
            return Strategy369Decision(None, "CSD candle body did not close through the key level in the setup direction")
        if context.dol_price is None:
            return Strategy369Decision(None, "A time-based DOL level is required")
    else:
        if not context.displacement_confirmed:
            return Strategy369Decision(None, "No confirmed displacement")
        if not context.imbalance_retest_confirmed:
            return Strategy369Decision(None, "No confirmed imbalance/inversion retest")
    if context.entry is None or context.stop is None or not context.targets:
        return Strategy369Decision(None, "Entry, invalidation stop and at least one target are required")

    entry, stop = float(context.entry), float(context.stop)
    targets = tuple(float(value) for value in context.targets)
    if context.bias == "BUY" and not (stop < entry and all(value > entry for value in targets)):
        return Strategy369Decision(None, "BUY prices must satisfy stop < entry < every target")
    if context.bias == "SELL" and not (stop > entry and all(value < entry for value in targets)):
        return Strategy369Decision(None, "SELL prices must satisfy every target < entry < stop")
    if context.ruleset_id == F369_RULESET_ID:
        dol = float(context.dol_price)
        if (context.bias == "BUY" and dol <= entry) or (context.bias == "SELL" and dol >= entry):
            return Strategy369Decision(None, "DOL must be beyond entry in the direction of the setup")
    else:
        dol = None

    candidate = Strategy369Candidate(
        side=context.bias,
        entry=entry,
        stop=stop,
        targets=targets,
        primary_symbol=context.primary_symbol,
        comparison_symbol=comparators[0],
        ruleset_id=context.ruleset_id,
        cycle_definition_id=context.cycle_definition_id,
        active_window_id=context.active_window_id,
        explanation=("All five F369 Time & Price events passed; candidate only, not an order."
                     if context.ruleset_id == F369_RULESET_ID
                     else "All supplied legacy 369 gates passed; candidate only, not an order."),
        comparison_symbols=comparators,
        dol_price=dol,
    )
    return Strategy369Decision(candidate, "Candidate only; execution is not handled by this module")

