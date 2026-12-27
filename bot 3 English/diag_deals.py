"""
diag_deals.py (one-time check, 4 Dec 2026)
The trades in the demo account for the last 2 days (which bot, profit, commission, swap): where the
change in the balance comes from. Only reads from MT5: sends no orders and changes no settings. Result:
logs/diag_deals.txt
"""
import os
import time
from datetime import datetime, timezone

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "diag_deals.txt")
ENTRY = {0: "IN", 1: "OUT", 2: "INOUT", 3: "OUT_BY"}
TYPE = {0: "BUY", 1: "SELL", 2: "BALANCE"}
REASON = {0: "client", 1: "mobile", 2: "web", 3: "expert", 4: "SL", 5: "TP", 6: "stop-out"}

lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
if not mt5.initialize(path=TERMINAL):
    lines.append(f"initialize failed: {mt5.last_error()}")
else:
    try:
        acc = mt5.account_info()
        lines.append(f"balance={acc.balance} equity={acc.equity} profit={acc.profit}")
        deals = mt5.history_deals_get(int(time.time()) - 2 * 86400, int(time.time()) + 86400) or ()
        lines.append(f"deals: {len(deals)} (server time)")
        total = 0.0
        for d in deals[-120:]:
            money = d.profit + d.commission + d.swap + getattr(d, "fee", 0.0)
            total += money
            t = datetime.fromtimestamp(d.time, tz=timezone.utc).strftime("%m-%d %H:%M:%S")
            lines.append(f"{t}\t{d.symbol or '-'}\t{TYPE.get(d.type, d.type)}\t{ENTRY.get(d.entry, d.entry)}\t"
                         f"{d.volume}\t{d.price}\tprofit={d.profit}\tcomm={d.commission}\tswap={d.swap}\t"
                         f"magic={d.magic}\treason={REASON.get(d.reason, d.reason)}\tpos={d.position_id}\t{d.comment}")
        lines.append(f"sum of listed deals (profit+commission+swap+fee): {round(total, 2)}")
        for p in mt5.positions_get() or ():
            lines.append(f"OPEN {p.symbol} {p.type} {p.volume} @ {p.price_open} profit={p.profit} magic={p.magic}")
    finally:
        mt5.shutdown()
os.makedirs(os.path.dirname(OUT), exist_ok=True)
with open(OUT, "w", encoding="utf-8") as f:
    f.write("\n".join(str(x) for x in lines) + "\n")
