"""
signal_engine.py
----------------
From the last closed hourly bars to the AI bot's decision: BUY, SELL or no trade.

It is shared by sync_bot.py, live_bot.py and the backtest (strategy_backtest.py): what is tried out
on history is exactly what is traded. There is no MT5 connection, no orders and no files here.

The strategy is BOT_STRATEGY in config.py. With "bollinger" the band gives the direction, and at least
BOLLINGER_MIN_CONFIRMERS of BOLLINGER_CONFIRMATION_STRATEGIES must point the same way:
  ml         the model gives the same direction above PROB_THRESHOLD
  ml_lean    the model finds this direction more likely than the opposite one (no threshold)
  fibonacci  Fibonacci pullback in the same direction on the same bar
The breakout (structure_breakout) cannot be a confirmation: it buys at a new high and Bollinger at a low,
so the two always point opposite ways (see CONTRADICTS).
"""
import time
from dataclasses import dataclass, field

from strategy_bollinger import BollingerSettings, evaluate_bollinger
from strategy_fibonacci import FibonacciSettings, evaluate_fibonacci
from strategy_structure_breakout import StructureBreakoutSettings, evaluate_structure_breakout
from trading_core import Signal, compute_signal, format_signal, trade_side

STRATEGIES = ("ml", "fibonacci", "bollinger", "structure_breakout")
CONFIRMERS = ("ml", "ml_lean", "fibonacci")
CONTRADICTS = {"structure_breakout": "the breakout buys at a new high, and Bollinger at a low: the two never point "
                                     "in the same direction at the same time"}
RULE_THRESHOLD = 0.5  # the rules have no probability: the signal is 1.0 for its direction


@dataclass(frozen=True)
class Decision:
    signal: Signal                               # HOLD if there is no trade
    threshold: float
    reason: str = ""                             # why yes or no (for the phone)
    text: str = ""                               # the line for the log
    options: dict = field(default_factory=dict)  # SL/TP and the checks for AccountSession.execute

    @property
    def side(self):
        """1 (BUY), -1 (SELL) or None."""
        return trade_side(self.signal, self.threshold)


@dataclass(frozen=True)
class _Levels:
    side: str
    entry: float
    stop: float
    target: float
    explanation: str
    detail: str
    comment: str
    max_deviation: float


def signal_settings(cfg) -> dict:
    """The strategy settings from config.py. Raises ValueError on an invalid combination."""
    strategy = str(getattr(cfg, "BOT_STRATEGY", "ml")).strip().lower()
    if strategy not in STRATEGIES:
        raise ValueError(f"Unknown BOT_STRATEGY={strategy!r}; use one of {', '.join(STRATEGIES)}.")
    confirmers = tuple(getattr(cfg, "BOLLINGER_CONFIRMATION_STRATEGIES", ()))
    minimum = int(getattr(cfg, "BOLLINGER_MIN_CONFIRMERS", 1))
    if strategy == "bollinger":
        for name in confirmers:
            if name in CONTRADICTS:
                raise ValueError(f"BOLLINGER_CONFIRMATION_STRATEGIES: {name} cannot confirm Bollinger - "
                                 f"{CONTRADICTS[name]}.")
            if name not in CONFIRMERS:
                raise ValueError(f"BOLLINGER_CONFIRMATION_STRATEGIES: unknown {name!r}; "
                                 f"use {', '.join(CONFIRMERS)}.")
        if not 0 <= minimum <= len(confirmers):
            raise ValueError(f"BOLLINGER_MIN_CONFIRMERS={minimum}, but there are {len(confirmers)} confirmers.")
    return {
        "strategy": strategy, "threshold": cfg.PROB_THRESHOLD,
        "fibonacci_settings": FibonacciSettings(entry_zone=cfg.FIBONACCI_ENTRY_ZONE, stop_mode=cfg.FIBONACCI_STOP_MODE),
        "bollinger_settings": BollingerSettings(period=cfg.BOLLINGER_PERIOD, deviations=cfg.BOLLINGER_DEVIATIONS,
                                                stop_atr_multiple=cfg.SL_ATR_MULT, target_atr_multiple=cfg.TP_ATR_MULT),
        "structure_breakout_settings": StructureBreakoutSettings(
            lookback_bars=cfg.STRUCTURE_BREAKOUT_LOOKBACK_BARS, pivot_strength=cfg.STRUCTURE_BREAKOUT_PIVOT_STRENGTH,
            atr_period=cfg.STRUCTURE_BREAKOUT_ATR_PERIOD, entry_buffer_atr=cfg.STRUCTURE_BREAKOUT_ENTRY_BUFFER_ATR,
            stop_atr_multiple=cfg.SL_ATR_MULT, target_atr_multiple=cfg.TP_ATR_MULT),
        "bollinger_confirmers": confirmers, "bollinger_min_confirmers": minimum,
        "max_deviation": {"fibonacci": cfg.FIBONACCI_MAX_ENTRY_DEVIATION_ATR,
                          "bollinger": cfg.BOLLINGER_MAX_ENTRY_DEVIATION_ATR,
                          "structure_breakout": cfg.STRUCTURE_BREAKOUT_MAX_ENTRY_DEVIATION_ATR},
    }


def needs_model(settings) -> bool:
    """Whether this strategy needs model.pkl."""
    return settings["strategy"] == "ml" or (settings["strategy"] == "bollinger" and
                                            bool({"ml", "ml_lean"} & set(settings["bollinger_confirmers"])))


def describe(settings) -> str:
    """The active strategy in words (for the log at start)."""
    s = settings["strategy"]
    if s == "bollinger":
        n, names = settings["bollinger_min_confirmers"], settings["bollinger_confirmers"]
        return ("Bollinger gives the direction" + (f", at least {n} of {', '.join(names)} "
                                                   "confirm it" if n else ", without confirmation"))
    return {"ml": f"ML model with threshold {settings['threshold']}", "fibonacci": "Fibonacci pullback",
            "structure_breakout": "breakout of an H1 high or low (market entry after a closed bar)"}[s]


def _levels(strategy, df, settings):
    """(_Levels, "") or (None, reason) for the rule-based strategies."""
    deviation = settings["max_deviation"][strategy]
    if strategy == "fibonacci":
        decision = evaluate_fibonacci(df, settings=settings["fibonacci_settings"])
        c = decision.candidate
        if c is None:
            return None, decision.reason
        t = c.targets[0]
        detail = (f"zone={c.entry_zone} | SL={c.stop:.5f} | TP={t.name} {t.price:.5f} | "
                  f"confirmation={c.confirmation}, confluence={c.confluence_pivots}")
        return _Levels(c.side, c.entry, c.stop, t.price, c.explanation, detail, "fib-skill", deviation), ""
    if strategy == "bollinger":
        decision = evaluate_bollinger(df, settings=settings["bollinger_settings"])
        c = decision.candidate
        if c is None:
            return None, decision.reason
        detail = f"lower/upper={c.lower_band:.5f}/{c.upper_band:.5f} | SL={c.stop:.5f} | TP={c.target:.5f}"
        return _Levels(c.side, c.entry, c.stop, c.target, c.explanation, detail, "bollinger-skill", deviation), ""
    decision = evaluate_structure_breakout(df, settings=settings["structure_breakout_settings"])
    c = decision.candidate
    if c is None:
        return None, decision.reason
    detail = f"level={c.level:.5f} | SL={c.stop:.5f} | TP={c.target:.5f}"
    return _Levels(c.side, c.entry, c.stop, c.target, c.explanation, detail, "af-structure-breakout", deviation), ""


def confirmations(df, settings, model=None, scaler=None):
    """({confirmation: "BUY"/"SELL"}, {confirmation: what it said}). None of them can open a trade alone."""
    sides, notes = {}, {}
    names = settings["bollinger_confirmers"]
    sig = None
    if {"ml", "ml_lean"} & set(names):
        if model is None or scaler is None:
            notes.update({n: "the model is not loaded" for n in names if n in ("ml", "ml_lean")})
        else:
            try:
                sig = compute_signal(model, scaler, df)
            except Exception as e:  # noqa: BLE001  (without the model the other confirmations go on)
                notes.update({n: f"error in the evaluation: {e}" for n in names if n in ("ml", "ml_lean")})
    for name in names:
        side = None
        if name == "ml" and sig is not None:
            side = {1: "BUY", -1: "SELL"}.get(trade_side(sig, settings["threshold"]))
            notes[name] = side or f"HOLD (at most {max(sig.probs.get(1, 0.0), sig.probs.get(-1, 0.0)):.2f})"
        elif name == "ml_lean" and sig is not None:
            up, down = sig.probs.get(1, 0.0), sig.probs.get(-1, 0.0)
            side = "BUY" if up > down else "SELL" if down > up else None
            notes[name] = f"{side or 'HOLD'} ({up:.2f} against {down:.2f})"
        elif name == "fibonacci":
            try:
                decision = evaluate_fibonacci(df, settings=settings["fibonacci_settings"])
                side = decision.candidate.side if decision.candidate is not None else None
                notes[name] = side or decision.reason
            except Exception as e:  # noqa: BLE001
                notes[name] = f"error in the evaluation: {e}"
        if side is not None:
            sides[name] = side
    return sides, notes


def _hold(df, threshold, reason, text) -> Decision:
    signal = Signal(df.index[-1], 0, 1.0, float(df["atr"].iloc[-1]), {1: 0.0, 0: 1.0, -1: 0.0}, time.time(),
                    float(df["close"].iloc[-1]))
    return Decision(signal, threshold, reason, text)


def decide(df, settings, model=None, scaler=None) -> Decision:
    """df: the result of add_features() on CLOSED bars. The decision is on the last one."""
    strategy = settings["strategy"]
    if strategy == "ml":
        sig = compute_signal(model, scaler, df)
        if trade_side(sig, settings["threshold"]) is None:
            return Decision(sig, settings["threshold"], "",
                            f"{format_signal(sig)} | No signal that is confident enough (threshold "
                            f"{settings['threshold']}) - "
                            "no trade this bar.")
        return Decision(sig, settings["threshold"], "", format_signal(sig))

    name = {"fibonacci": "Fibonacci", "bollinger": "Bollinger", "structure_breakout": "Structure breakout"}[strategy]
    levels, reason = _levels(strategy, df, settings)
    if levels is None:
        return _hold(df, RULE_THRESHOLD, reason, f"{name}: no trade for this bar ({reason}).")
    atr = float(df["atr"].iloc[-1])
    risk, reward = abs(levels.entry - levels.stop), abs(levels.target - levels.entry)
    if not (atr > 0 and risk > 0 and reward > 0):
        reason = "invalid distance to SL/TP or ATR is zero"
        return _hold(df, RULE_THRESHOLD, reason, f"the {name} candidate was skipped: {reason}.")
    confirmed = ""
    if strategy == "bollinger" and settings["bollinger_min_confirmers"] > 0:
        sides, notes = confirmations(df, settings, model, scaler)
        matching = [n for n, side in sides.items() if side == levels.side]
        if len(matching) < settings["bollinger_min_confirmers"]:
            reason = (f"Bollinger {levels.side} has {len(matching)} matching confirmations, needed: "
                      f"{settings['bollinger_min_confirmers']}. Evaluations: {notes}")
            return _hold(df, RULE_THRESHOLD, reason, reason + " - no trade.")
        confirmed = f" | confirmed by={matching} | evaluations={notes}"
    side = 1 if levels.side == "BUY" else -1
    sig = Signal(df.index[-1], side, 1.0, atr, {1: float(side == 1), 0: 0.0, -1: float(side == -1)}, time.time(),
                 levels.entry)
    options = {"threshold": RULE_THRESHOLD, "sl_mult": risk / atr, "tp_mult": reward / atr, "comment": levels.comment,
               "max_entry_deviation_atr": levels.max_deviation}
    return Decision(sig, RULE_THRESHOLD, levels.explanation,
                    f"{format_signal(sig)} | {name} {levels.side} | {levels.detail}{confirmed}", options)
