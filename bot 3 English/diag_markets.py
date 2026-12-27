"""
diag_markets.py (one-time check, 4 Dec 2026)
Which markets the demo account (MetaQuotes-Demo) really trades, for the robots NAS100 VWAP and US500 ORB
(USTEC and US500 are closed for trading): ETFs for the Nasdaq-100 and S&P 500, silver, currencies. Only reads
from MT5: sends no orders and changes no settings. Result: logs/diag_markets.txt
"""
import os
import re
import time

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "diag_markets.txt")
MODES = {0: "DISABLED", 1: "LONGONLY", 2: "SHORTONLY", 3: "CLOSEONLY", 4: "FULL"}
CANDIDATES = ["QQQM", "QQQ", "ONEQ", "VOO", "IVV", "SPLG", "SPYM", "SPY", "RSP", "IWM", "DIA", "XAGUSD", "XPTUSD",
              "XAUUSD", "EURUSD", "USDJPY", "GBPUSD", "US500", "USTEC", "US30"]
SP500 = re.compile(r"S&P ?500|SP500|S&P500", re.I)
NDX = re.compile(r"nasdaq[- ]?100", re.I)

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]


def info_line(s):
    if s is None:
        return "missing"
    tick = mt5.symbol_info_tick(s.name)
    m_buy = m_sell = None
    try:
        price = (tick.ask if tick and tick.ask else s.ask) or s.last or 0
        if price:
            m_buy = mt5.order_calc_margin(mt5.ORDER_TYPE_BUY, s.name, s.volume_min, price)
            m_sell = mt5.order_calc_margin(mt5.ORDER_TYPE_SELL, s.name, s.volume_min, (tick.bid if tick else s.bid) or price)
    except Exception as e:  # noqa: BLE001
        m_buy = f"err {e}"
    age = round(time.time() - tick.time) if tick and tick.time else None
    return (f"{s.name}\t{MODES.get(s.trade_mode, s.trade_mode)}\t{s.path}\t{s.description}\t"
            f"exemode={s.trade_exemode}\tcalc={s.trade_calc_mode}\tfilling={s.filling_mode}\t"
            f"contract={s.trade_contract_size}\tvol={s.volume_min}/{s.volume_step}/{s.volume_max}\t"
            f"tick={s.trade_tick_size}/{s.trade_tick_value}\tdigits={s.digits}\tspread={s.spread}\t"
            f"stops={s.trade_stops_level}\tmargin_min_lot={m_buy}/{m_sell}\t"
            f"bid/ask={getattr(tick, 'bid', None)}/{getattr(tick, 'ask', None)}\ttick_age_s={age}\tvisible={s.visible}")


if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        acc = mt5.account_info()
        lines.append(f"account leverage=1:{getattr(acc, 'leverage', '?')} margin_mode={getattr(acc, 'margin_mode', '?')}")
        for name in CANDIDATES:
            lines.append(info_line(mt5.symbol_info(name)))
        lines.append("--- S&P 500 / Nasdaq-100 funds that can be traded ---")
        n = 0
        for s in mt5.symbols_get() or ():
            text = f"{s.description} {s.path}"
            if s.trade_mode == 4 and (SP500.search(text) or NDX.search(text)) and "\\ETF\\" in (s.path or ""):
                lines.append(info_line(s))
                n += 1
                if n >= 40:
                    break
    finally:
        mt5.shutdown()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(str(x) for x in lines) + "\n")
