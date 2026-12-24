"""
risk_manager.py
----------------
Изчислява безопасен размер на позицията (базиран на % риск от баланса,
а не на фиксиран лот) и следи за дневен лимит на загуба ("circuit breaker").

Съзнателно НЕ прави martingale/grid (увеличаване на лот при загуба) -
ако искаш това, добави го изрично и знаейки риска (виж README).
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
    """Най-голямата валидна стъпка на лота, която не надхвърля value."""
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
    Лот, при който ударен SL губи най-много risk_percent от баланса.
    Без MT5 вътре, затова го ползва и backtest.py.

    money_per_price_per_lot: колко пари носи движение от 1.0 в цената при 1 лот
    (за злато: 100 унции в лот -> 100 USD).

    Закръгля НАДОЛУ до стъпката на лота, за да не надхвърли риска. Ако дори
    минималният лот би рискувал повече, връща 0.0 (сделката се пропуска),
    вместо тихо да рискува 2-4 пъти повече от зададеното.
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

    # --- началото на деня се пази във файл, за да оцелее при рестарт ---
    def _load_state(self):
        if not self.state_file or not os.path.exists(self.state_file):
            return
        try:
            with open(self.state_file, encoding="utf-8") as f:
                data = json.load(f)
            day = date.fromisoformat(data["day"])
            equity = float(data["day_start_equity"])
            if not (math.isfinite(equity) and equity >= 0):
                raise ValueError(f"невалидна наличност {equity}")
        except (OSError, ValueError, KeyError, TypeError) as e:  # TypeError: файлът не е {"day": ...}
            self._invalid_state_day = datetime.now(timezone.utc).date()
            log.error(f"Не мога да прочета {self.state_file} ({e}) - спирам новите сделки до следващия UTC ден.")
            return
        # Само двете заедно: ден без начална наличност изключваше дневния лимит до края на деня.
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
            log.warning(f"Не мога да запиша {self.state_file}: {e}")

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
        """Наличността в началото на деня (UTC), от нея се смята дневният лимит."""
        return self._day_start_equity

    def track_day(self):
        """Засича началото на новия ден (UTC) веднага, а не чак при първия сигнал, за да
        влязат в дневния лимит и загубите от сутринта."""
        account = mt5.account_info()
        if account is not None:
            self._refresh_day(account.equity)

    def daily_loss_limit_hit(self) -> bool:
        account = mt5.account_info()
        if account is None:
            return True  # нямаме връзка -> по-безопасно е да не търгуваме
        self._refresh_day(account.equity)
        if self._invalid_state_day is not None:
            return True
        if not self._day_start_equity or self._day_start_equity <= 0:
            return False
        loss_percent = (self._day_start_equity - account.equity) / self._day_start_equity * 100
        return loss_percent >= self.max_daily_loss_percent

    def can_open_position(self, symbol: str) -> bool:
        positions = mt5.positions_get(symbol=symbol)
        if positions is None:
            # Грешка при проверката: не знаем колко позиции има -> не отваряме нова.
            log.error(f"positions_get() върна грешка {mt5.last_error()} - не отварям нова позиция.")
            return False
        # Сделките, копирани от Telegram (signal_copier.py), и роботите от града (city_bot.py) имат
        # собствени лимити и не спират AI сигналите.
        if hasattr(config, "other_bot_magics"):
            others = config.other_bot_magics()
        else:
            others = {config.TELEGRAM_MAGIC} if getattr(config, "TELEGRAM_MAGIC", None) else set()
        # 08.12: сделките, отворени на ръка в MT5 (magic 0), също не спират AI бота.
        own = [p for p in positions if getattr(p, "magic", None) not in others and getattr(p, "magic", 0)]
        return len(own) < self.max_positions

    def calculate_lot_size(self, symbol: str, sl_distance_price: float) -> float:
        """
        Брокерно-агностично изчисление на лота: използва tick_value/tick_size
        от самия символ (работи за форекс, злато, индекси и т.н.), вместо да
        предполага фиксирана "pip" стойност. Връща 0.0, ако сделката трябва да се пропусне.
        """
        account = mt5.account_info()
        info = mt5.symbol_info(symbol)
        if account is None or info is None or sl_distance_price <= 0 or not info.trade_tick_size:
            return 0.0
        if account.balance <= 0:  # нова/празна сметка: иначе съобщението по-долу дели на нула
            log.warning(f"Балансът на сметката е {account.balance} {account.currency} - пропускам сделката.")
            return 0.0

        tick_value = info.trade_tick_value_loss or info.trade_tick_value
        money_per_price = tick_value / info.trade_tick_size
        if money_per_price <= 0:
            log.error(f"Невалидна стойност на тик за {symbol} - пропускам сделката.")
            return 0.0

        lot = compute_lot_size(account.balance, self.risk_percent, sl_distance_price, money_per_price,
                               info.volume_min, info.volume_max, info.volume_step)
        if lot == 0.0:
            min_lot_risk = info.volume_min * sl_distance_price * money_per_price
            log.warning(
                f"Дори минималният лот {info.volume_min} би рискувал {min_lot_risk:.2f} {account.currency} "
                f"({min_lot_risk / account.balance * 100:.1f}% от баланса), а лимитът е {self.risk_percent}%. "
                f"Пропускам сделката. Нужен е баланс поне ~{min_lot_risk / self.risk_percent * 100:.0f} "
                f"{account.currency} (или по-голям RISK_PERCENT, ако приемаш по-голям риск)."
            )
        return lot
