"""
risk_manager.py
----------------
Calculates a safe position size (based on a % risk of the balance,
not on a fixed lot) and watches the daily loss limit ("circuit breaker").

It deliberately does NOT do martingale/grid (increasing the lot after a loss):
if you want that, add it explicitly and knowing the risk (see README).
"""

import json
import logging
import math
import os
from decimal import Decimal, ROUND_FLOOR
from datetime import date, datetime, timezone

import MetaTrader5 as mt5

import config

log = logging.getLogger("ai_bot")


def volume_floor(value, step):
    """The largest valid lot step that does not exceed value."""
    try:
        value = float(value)
        step = float(step)
    except (TypeError, ValueError, OverflowError):
        return 0.0
    if not math.isfinite(value) or value <= 0:
        return 0.0
    if not math.isfinite(step) or step <= 0:
        step = 0.01

    step_decimal = Decimal(str(step))
    value_decimal = Decimal(str(value))
    units = (value_decimal / step_decimal).to_integral_value(rounding=ROUND_FLOOR)
    decimals = max(0, -step_decimal.normalize().as_tuple().exponent)
    return round(float(units * step_decimal), decimals)


def compute_lot_size(balance, risk_percent, sl_distance_price, money_per_price_per_lot,
                     volume_min, volume_max, volume_step):
    """
    The lot at which a hit SL loses at most risk_percent of the balance.
    There is no MT5 inside, so backtest.py uses it too.

    money_per_price_per_lot: how much money a 1.0 price move brings at 1 lot
    (for gold: 100 ounces per lot -> 100 USD).

    Rounds DOWN to the lot step, so as not to exceed the risk. If even the
    minimum lot would risk more, returns 0.0 (the trade is skipped)
    instead of quietly risking 2-4 times more than requested.
    """
    if balance <= 0 or sl_distance_price <= 0 or money_per_price_per_lot <= 0:
        return 0.0

    risk_amount = balance * risk_percent / 100
    risk_per_lot = sl_distance_price * money_per_price_per_lot
    step = float(volume_step or 0.01)
    if not math.isfinite(step) or step <= 0:
        step = 0.01

    lot = math.floor(risk_amount / risk_per_lot / step + 1e-9) * step
    lot = min(lot, volume_max)
    lot = volume_floor(lot, step)
    if lot < volume_min - 1e-9:
        return 0.0
    return lot


class RiskManager:
    def __init__(self, risk_percent: float, max_daily_loss_percent: float, max_positions: int,
                 state_file: str = None):
        self.risk_percent = risk_percent
        self.max_daily_loss_percent = max_daily_loss_percent
        self.max_positions = max_positions
        self.state_file = state_file
        self._day = None
        self._day_start_equity = None
        self._invalid_state_day = None
        self._load_state()

    # --- the start of the day is kept in a file, so that it survives a restart ---
    def _load_state(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
            day = date.fromisoformat(data["day"])
            equity = float(data["day_start_equity"])
            if not (math.isfinite(equity) and equity >= 0):
                raise ValueError(f"invalid equity {equity}")
        except (OSError, ValueError, KeyError, TypeError) as e:  # TypeError: the file is not {"day": ...}
            self._invalid_state_day = datetime.now(timezone.utc).date()
            log.error(f"Cannot read {self.state_file} ({e}) - no new trades until the next UTC day.")
            return
        # Only the two together: a day without a starting equity turned the daily limit off until the end of the day.
        self._day, self._day_start_equity = day, equity

    def _save_state(self):
        if not self.state_file:
            return
        tmp = f"{self.state_file}.{os.getpid()}.tmp"
        try:
            os.makedirs(os.path.dirname(self.state_file) or ".", exist_ok=True)
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"day": self._day.isoformat(), "day_start_equity": self._day_start_equity}, f)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.state_file)
        except OSError as e:
            try:
                os.remove(tmp)
            except OSError:
                pass
            log.warning(f"Cannot write {self.state_file}: {e}")

    def _refresh_day(self, equity: float):
        today = datetime.now(timezone.utc).date()
        if self._invalid_state_day is not None:
            if today <= self._invalid_state_day:
                return
            self._invalid_state_day = None
            self._day = None
        if self._day != today:
            self._day = today
            self._day_start_equity = equity
            self._save_state()

    @property
    def day_start_equity(self):
        """The equity at the start of the day (UTC); the daily limit is calculated from it."""
        return self._day_start_equity

    def track_day(self):
        """Notices the start of the new day (UTC) right away, not only at the first signal, so that
        the morning's losses also count towards the daily limit."""
        account = mt5.account_info()
        if account is not None:
            self._refresh_day(account.equity)

    def daily_loss_limit_hit(self) -> bool:
        account = mt5.account_info()
        if account is None:
            return True  # no connection -> it is safer not to trade
        self._refresh_day(account.equity)
        if self.max_daily_loss_percent <= 0:  # 27 Dec: 0 = no daily limit
            return False
        if self._invalid_state_day is not None:
            return True
        if not self._day_start_equity or self._day_start_equity <= 0:
            return False
        loss_percent = (self._day_start_equity - account.equity) / self._day_start_equity * 100
        return loss_percent >= self.max_daily_loss_percent

    def can_open_position(self, symbol: str) -> bool:
        positions = mt5.positions_get(symbol=symbol)
        if positions is None:
            # Error in the check: we do not know how many positions there are -> we do not open a new one.
            log.error(f"positions_get() returned an error {mt5.last_error()} - not opening a new position.")
            return False
        # The trades copied from Telegram (signal_copier.py) and the city's robots (city_bot.py)
        # have their own limits and do not stop the AI signals.
        if hasattr(config, "other_bot_magics"):
            others = config.other_bot_magics()
        else:
            others = {config.TELEGRAM_MAGIC} if getattr(config, "TELEGRAM_MAGIC", None) else set()
        # 8 Dec: trades opened by hand in MT5 (magic 0) do not stop the AI bot either.
        own = [p for p in positions if getattr(p, "magic", None) not in others and getattr(p, "magic", 0)]
        return len(own) < self.max_positions

    def calculate_lot_size(self, symbol: str, sl_distance_price: float) -> float:
        """
        Broker-agnostic lot calculation: uses tick_value/tick_size
        from the symbol itself (works for forex, gold, indexes etc.) instead of
        assuming a fixed "pip" value. Returns 0.0 if the trade should be skipped.
        """
        account = mt5.account_info()
        info = mt5.symbol_info(symbol)
        if account is None or info is None or sl_distance_price <= 0 or not info.trade_tick_size:
            return 0.0
        if account.balance <= 0:  # a new/empty account: otherwise the message below divides by zero
            log.warning(f"The account balance is {account.balance} {account.currency} - skipping the trade.")
            return 0.0

        tick_value = info.trade_tick_value_loss or info.trade_tick_value
        money_per_price = tick_value / info.trade_tick_size
        if money_per_price <= 0:
            log.error(f"Invalid tick value for {symbol} - skipping the trade.")
            return 0.0

        lot = compute_lot_size(account.balance, self.risk_percent, sl_distance_price, money_per_price,
                               info.volume_min, info.volume_max, info.volume_step)
        if lot == 0.0:
            min_lot_risk = info.volume_min * sl_distance_price * money_per_price
            log.warning(
                f"Even the minimum lot {info.volume_min} would risk {min_lot_risk:.2f} {account.currency} "
                f"({min_lot_risk / account.balance * 100:.1f}% of the balance), and the limit is {self.risk_percent}%. "
                f"Skipping the trade. A balance of at least ~{min_lot_risk / self.risk_percent * 100:.0f} "
                f"{account.currency} is needed (or a larger RISK_PERCENT, if you accept more risk)."
            )
        return lot
