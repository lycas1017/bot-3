"""
diag_export_us.py (еднократно, 08.12.2026)
Изнася 1-мин свещи на американските фондове, които демото в MT5 позволява (QQQM, VOO, IWM, IVV, SPYM),
в logs/export_<символ>_m1.csv, за да се изпробват роботите върху истински дни, преди да търгуват.
Само чете от MT5: не праща поръчки и не пипа настройки.
"""
import csv
import os
import time
from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
LOGS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs")
SYMBOLS = ["QQQM", "VOO", "IWM", "IVV", "SPYM"]
DAYS = 60

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        acc = mt5.account_info()
        lines.append(f"account leverage=1:{getattr(acc, 'leverage', '?')} margin_mode={getattr(acc, 'margin_mode', '?')}")
        now = datetime.now(timezone.utc) + timedelta(days=1)
        start = now - timedelta(days=DAYS)
        for sym in SYMBOLS:
            mt5.symbol_select(sym, True)
            time.sleep(1)
            rates = None
            for _ in range(4):  # първия път MT5 може да дотегля историята от сървъра
                rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, start, now)
                if rates is not None and len(rates) > 1000:
                    break
                time.sleep(3)
            info, tick = mt5.symbol_info(sym), mt5.symbol_info_tick(sym)
            margin = None
            if tick is not None and tick.ask:
                try:
                    margin = mt5.order_calc_margin(mt5.ORDER_TYPE_BUY, sym, 1.0, tick.ask)
                except Exception as e:  # noqa: BLE001
                    margin = f"err {e}"
            spec = (f"trade_mode={getattr(info, 'trade_mode', None)} exemode={getattr(info, 'trade_exemode', None)} "
                    f"filling={getattr(info, 'filling_mode', None)} calc={getattr(info, 'trade_calc_mode', None)} "
                    f"contract={getattr(info, 'trade_contract_size', None)} "
                    f"vol={getattr(info, 'volume_min', None)}/{getattr(info, 'volume_step', None)}/{getattr(info, 'volume_max', None)} "
                    f"tick={getattr(info, 'trade_tick_size', None)}/{getattr(info, 'trade_tick_value', None)} "
                    f"digits={getattr(info, 'digits', None)} stops={getattr(info, 'trade_stops_level', None)} "
                    f"margin_initial={getattr(info, 'margin_initial', None)} margin_1={margin} "
                    f"bid/ask={getattr(tick, 'bid', None)}/{getattr(tick, 'ask', None)}")
            if rates is None or len(rates) == 0:
                lines.append(f"{sym}: no data ({mt5.last_error()}) | {spec}")
                continue
            out = os.path.join(LOGS, f"export_{sym}_m1.csv")
            with open(out, "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
                for r in rates:
                    w.writerow([int(r["time"]), r["open"], r["high"], r["low"], r["close"], int(r["tick_volume"]),
                                int(r["spread"])])
            lines.append(f"{sym}: {len(rates)} bars {datetime.fromtimestamp(int(rates[0]['time']), timezone.utc)} .. "
                         f"{datetime.fromtimestamp(int(rates[-1]['time']), timezone.utc)} (server time) | {spec}")
    finally:
        mt5.shutdown()
os.makedirs(LOGS, exist_ok=True)
with open(os.path.join(LOGS, "diag_export_us.txt"), "w", encoding="utf-8") as f:
    f.write("\n".join(lines) + "\n")
