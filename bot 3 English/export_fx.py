"""
export_fx.py (one-time, 10 Dec 2026)
A list of the currency pairs and precious metals that the MT5 account offers, and their 1-min bars
for the last 60 days in logs/fx/<symbol>_m1.csv. With them the robots are tried out on real days (Asia,
London, New York) before they trade anything new. Only reads from MT5: sends no orders and changes no
settings. The symbols added to Market Watch just for the download are removed at the end.
The result and the symbol specifications: logs/fx/export_fx.txt
10 Dec evening: the city starts it by itself (city_control.json "export_fx") with --keep: the symbols stay in
Market Watch, because the currency robots use them.
"""
import csv
import os
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone

import MetaTrader5 as mt5

TERMINAL = r"C:\Program Files\MetaTrader 5\terminal64.exe"
OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "logs", "fx")
DAYS = 60  # ~85,000 bars per pair: below MT5's "Max bars in chart" cap (100,000)
MAJORS = ("USD", "EUR", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD")
METALS = ("XAU", "XAG", "XPT", "XPD")
FULL = 4  # SYMBOL_TRADE_MODE_FULL


def wanted(s):
    """A currency pair of the eight major currencies, or a metal against them (XAUUSD, XAGEUR, ...)."""
    name = s.name.upper()
    if not re.fullmatch(r"[A-Z]{6}", name):
        return None
    base, quote = name[:3], name[3:]
    if base in METALS and quote in MAJORS:
        return "metal"
    path = (getattr(s, "path", "") or "").lower()
    if base in MAJORS and quote in MAJORS and base != quote and ("forex" in path or s.trade_calc_mode in (0, 5)):
        return "fx"
    return None


def spec_line(info, tick, rates, margin):
    spreads = [int(r["spread"]) for r in rates[-20000:]] if rates is not None and len(rates) else []
    return (f"trade_mode={info.trade_mode} exemode={info.trade_exemode} calc={info.trade_calc_mode} "
            f"digits={info.digits} point={info.point} contract={info.trade_contract_size} "
            f"vol={info.volume_min}/{info.volume_step}/{info.volume_max} "
            f"tick={info.trade_tick_size}/{info.trade_tick_value} stops={info.trade_stops_level} "
            f"freeze={info.trade_freeze_level} swap={info.swap_long}/{info.swap_short} margin_1={margin} "
            f"spread_now={info.spread} spread_median={statistics.median(spreads) if spreads else None} "
            f"bid/ask={getattr(tick, 'bid', None)}/{getattr(tick, 'ask', None)} path={info.path}")


def main(keep=False):
    os.makedirs(OUT, exist_ok=True)
    lines = [time.strftime("%Y-%m-%d %H:%M:%S")]
    if not mt5.initialize(path=TERMINAL):
        lines.append(f"initialize failed: {mt5.last_error()}")
        print(lines[-1])
        return lines
    added = []
    try:
        acc = mt5.account_info()
        lines.append(f"account {acc.login} {acc.server} leverage=1:{acc.leverage} margin_mode={acc.margin_mode} "
                     f"currency={acc.currency}")
        found = [(s, wanted(s)) for s in (mt5.symbols_get() or [])]
        found = sorted([(s, k) for s, k in found if k], key=lambda x: (x[1] != "metal", x[0].name))
        lines.append(f"found {len(found)}: " + " ".join(s.name for s, _ in found))
        print(lines[-1])
        now = datetime.now(timezone.utc) + timedelta(days=1)
        start = now - timedelta(days=DAYS)
        for n, (s, kind) in enumerate(found, 1):
            sym = s.name
            print(f"[{n}/{len(found)}] {sym} ...", flush=True)
            if s.trade_mode != FULL:
                lines.append(f"{sym} ({kind}): skipped, trade_mode={s.trade_mode} (not fully tradable)")
                continue
            if not s.visible:
                mt5.symbol_select(sym, True)
                if not keep:
                    added.append(sym)
                time.sleep(1)
            rates = None
            for _ in range(5):  # the first time MT5 downloads the history from the server
                rates = mt5.copy_rates_range(sym, mt5.TIMEFRAME_M1, start, now)
                if rates is not None and len(rates) > 5000:
                    break
                time.sleep(3)
            info, tick = mt5.symbol_info(sym), mt5.symbol_info_tick(sym)
            margin = None
            if tick is not None and tick.ask:
                try:
                    margin = mt5.order_calc_margin(mt5.ORDER_TYPE_BUY, sym, 1.0, tick.ask)
                except Exception as e:  # noqa: BLE001
                    margin = f"err {e}"
            if rates is None or len(rates) == 0:
                lines.append(f"{sym} ({kind}): no data ({mt5.last_error()}) | {spec_line(info, tick, rates, margin)}")
                continue
            with open(os.path.join(OUT, f"{sym}_m1.csv"), "w", newline="", encoding="utf-8") as f:
                w = csv.writer(f)
                w.writerow(["time", "open", "high", "low", "close", "tick_volume", "spread"])
                for r in rates:
                    w.writerow([int(r["time"]), r["open"], r["high"], r["low"], r["close"], int(r["tick_volume"]),
                                int(r["spread"])])
            first = datetime.fromtimestamp(int(rates[0]["time"]), timezone.utc)
            last = datetime.fromtimestamp(int(rates[-1]["time"]), timezone.utc)
            lines.append(f"{sym} ({kind}): {len(rates)} bars {first:%Y-%m-%d %H:%M} .. {last:%Y-%m-%d %H:%M} "
                         f"(server time) | {spec_line(info, tick, rates, margin)}")
    finally:
        for sym in added:  # Market Watch stays as it was
            mt5.symbol_select(sym, False)
        mt5.shutdown()
    return lines


if __name__ == "__main__":
    out = main(keep="--keep" in sys.argv)
    with open(os.path.join(OUT, "export_fx.txt"), "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    n = sum(1 for x in os.listdir(OUT) if x.endswith("_m1.csv"))
    print(f"\nDone: {n} price files in {OUT}")
