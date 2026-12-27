"""
diag_export.py (one-time, 4 Dec 2026)
Exports 1-min bars (XAUUSD, XAGUSD, EURUSD) for the last month to logs/export_<symbol>_m1.csv, to try
out the robots' rules on real days. Only reads from MT5: sends no orders and changes no settings.
"""
import csv
import os
import time
from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
LOGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
SYMBOLS = ["XAUUSD", "XAGUSD", "EURUSD"]
DAYS = 40

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        now = datetime.now(timezone.utc) + timedelta(days=1)
        start = now - timedelta(days=DAYS)
        for sym in SYMBOLS:
            mt5.symbol_select(sym, True)
            rates = None
            for _ in range(3):  # the first time MT5 may still be downloading the history from the server
                rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, start, now)
                if rates is not None and len(rates) > 1000:
                    break
                time.sleep(3)
            if rates is None:
                lines.append(f"{sym}: no data ({mt5.last_error()})")
                continue
            out = os.path.join(LOGS, f"export_{sym}_m1.csv")
            with open(out, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
                for r in rates:
                    w.writerow([int(r["time"]), r["open"], r["high"], r["low"], r["close"], int(r["tick_volume"]),
                                int(r["spread"])])
            info = mt5.symbol_info(sym)
            lines.append(f"{sym}: {len(rates)} bars {datetime.fromtimestamp(int(rates[0]['time']), timezone.utc)} .. "
                         f"{datetime.fromtimestamp(int(rates[-1]['time']), timezone.utc)} (server time) point={info.point} "
                         f"tick={info.trade_tick_size}/{info.trade_tick_value} contract={info.trade_contract_size}")
    finally:
        mt5.shutdown()
os.makedirs(LOGS, exist_ok=True)
with open(os.path.join(LOGS, "diag_export.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
