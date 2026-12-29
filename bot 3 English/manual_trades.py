"""
manual_trades.py
----------------
28 Dec: the trades opened by hand in MT5 (magic 0), for the phone and the 3D city: the closed ones of the last days with
the result of today. It only reads the history of the account. It sends no orders, and these trades never count towards
the results, the limits or the votes of the robots.
"""

import time

DAY = 86400
DAYS = 7               # how far back they are shown (today and the 6 days before it, by the broker's clock)
KEEP = 20              # at most this many rows
REFRESH_SECONDS = 15   # how often the history is read (and right away when a manual trade opens or closes)


def _money(deals):
    return sum(d.profit + d.swap + d.commission + (getattr(d, "fee", 0.0) or 0.0) for d in deals)


def _average(deals):
    volume = sum(d.volume for d in deals)
    return sum(d.price * d.volume for d in deals) / volume if volume else deals[-1].price


def collect(mt5, offset, now=None):
    """The closed manual trades, or None if MT5 did not return the history. offset = the broker's clock minus UTC [s]:
    the day changes at the broker's midnight, the times go out in UTC. A trade belongs to whoever OPENED it: a robot's
    trade that you close yourself in MT5 stays the robot's."""
    server_now = int((time.time() if now is None else now) + offset)
    today = server_now // DAY * DAY
    since = today - (DAYS - 1) * DAY
    deals = mt5.history_deals_get(since - 2 * DAY, server_now + 2 * DAY)  # with days to spare, as in trading_core.py
    if deals is None:
        return None
    trades = {}
    for d in deals:
        if d.type in (0, 1):
            trades.setdefault(d.position_id, []).append(d)
    rows = []
    for position, group in trades.items():
        if not any(d.entry in (1, 3) and d.time >= since for d in group):  # 1 = OUT, 3 = OUT_BY
            continue
        if not any(d.entry == 0 for d in group):  # opened earlier than the history that was read
            group = [d for d in mt5.history_deals_get(position=position) or () if d.type in (0, 1)]
        opened, closed = [d for d in group if d.entry == 0], [d for d in group if d.entry in (1, 3)]
        if not opened or not closed or opened[0].magic:
            continue
        last = max(d.time for d in closed)
        rows.append({"id": int(position), "symbol": opened[0].symbol, "side": "BUY" if opened[0].type == 0 else "SELL",
                     "volume": round(sum(d.volume for d in closed), 2),
                     "price_open": round(_average(opened), 5), "price_close": round(_average(closed), 5),
                     "opened": int(opened[0].time - offset), "closed": int(last - offset),
                     "pnl": round(_money(group), 2), "today": last >= today})
    rows.sort(key=lambda r: r["closed"], reverse=True)

    def total(some):
        return {"trades": len(some), "wins": sum(r["pnl"] > 0 for r in some), "pnl": round(sum(r["pnl"] for r in some), 2)}
    return {"today": total([r for r in rows if r["today"]]), "week": total(rows), "days": DAYS, "rows": rows[:KEEP]}


class ManualTrades:
    """Keeps the last result, so that the history is not read on every snapshot. An error here is written once and
    never stops the bot: the trades by hand are only for the screen."""

    def __init__(self, log):
        self.log, self.data, self.key, self.read_at, self.warned = log, None, None, 0.0, False

    def get(self, mt5, offset, positions=(), account=None, now=None):
        now = time.time() if now is None else now
        key = (account, frozenset(p.ticket for p in positions if not p.magic))
        if key == self.key and now - self.read_at < REFRESH_SECONDS:
            return self.data
        if self.key is None or key[0] != self.key[0]:
            self.data = None  # another account
        self.key, self.read_at = key, now
        try:
            fresh = collect(mt5, offset, now)
        except Exception as e:  # noqa: BLE001
            fresh = None
            if not self.warned:
                self.warned = True
                self.log.warning(f"Cannot read the trades opened by hand ({e}). The bot goes on normally.")
        if fresh is not None:
            self.data = fresh
        return self.data
