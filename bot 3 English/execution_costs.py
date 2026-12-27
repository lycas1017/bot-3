"""
execution_costs.py
------------------
What execution costs: everything lost between the signal and the trade. The backtest
does not have it, the account pays it: spread, slippage, delay, commission,
swap and too many trades.

  SpreadTracker     the spread every minute (logs/spread_<account>_<symbol>_<month>.csv):
                    the usual spread (the median over 24 h) and the spread by hour
  check_entry()     the checks before a trade: around rollover (midnight in Sofia), an unusually
                    wide spread, the cost against the target (TP), the most trades per day
  ExecutionJournal  every order and every skipped signal (logs/executions_<account>.csv):
                    the price the bot saw against the price it got, spread, delay
  summarize()       the report from the MT5 trade history and the journal: the costs by kind,
                    the biggest leak, the skipped signals, the last trades
  write_week_archive()  the weekly archive in logs/reports/ (CSV for Excel + JSON)

There is no MetaTrader here: the data comes from outside (trading_core.py), so everything is easy to test.
"""

import csv
import json
import os
import re
import statistics
import time
from collections import deque, namedtuple
from datetime import date, datetime, timedelta, timezone
from datetime import time as dt_time

COST_KINDS = ("spread", "slippage", "commission", "swap")
SKIP_REASONS = ("rollover", "spread", "cost", "daily_cap", "lot", "news", "brake",  # 8 Dec: + news, brake
                "weekend", "stops")  # 10 Dec: + Friday evening (the AI bot), stop too close to the price
EXIT_NAMES = {4: "SL", 5: "TP", 6: "stop out", 0: "by hand", 1: "by hand", 2: "by hand", 3: "bot"}


def _f(v):
    """A number from CSV/MT5 or None."""
    if v is None or v == "":
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if x == x and abs(x) != float("inf") else None


def _i(v):
    x = _f(v)
    return int(x) if x is not None else None


def _median(values):
    vals = [v for v in values if v is not None]
    return statistics.median(vals) if vals else None


def server_dt(ts):
    """The broker's seconds (MT5 gives them as "UTC", but they are the server's clock) -> date and time."""
    return datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(tzinfo=None)


def parse_server_dt(text):
    """'2026-11-27 10:00:05' (the broker's clock) -> the broker's seconds, or None."""
    try:
        return int(datetime.strptime(text[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
    except (TypeError, ValueError):
        return None


# ---------- hours: New York and rollover ----------
def _sunday(year, month, n):
    """The n-th Sunday of the month."""
    first = date(year, month, 1)
    return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))


def new_york_offset_hours(now_utc) -> int:
    """-4 (summer time) or -5 relative to UTC. The US rule since 2007: from the second Sunday of March
    2:00 to the first Sunday of November 2:00 local time. Without tzdata (Windows does not have it)."""
    y = now_utc.year
    start = datetime.combine(_sunday(y, 3, 2), dt_time(7, 0), tzinfo=timezone.utc)
    end = datetime.combine(_sunday(y, 11, 1), dt_time(6, 0), tzinfo=timezone.utc)
    return -4 if start <= now_utc < end else -5


def broker_offset(ts, rule="eu") -> int:
    """The broker's clock minus UTC [s] at the moment ts (UTC). "eu" = Eastern European time, as on
    MetaQuotes-Demo: +2 h, and from the last Sunday of March to the last one of October (01:00 UTC) +3 h.
    "ny" = New York + 7 h (many other brokers): summer time changes by the US calendar."""
    now = datetime.fromtimestamp(ts, tz=timezone.utc)
    if rule == "ny":
        return (new_york_offset_hours(now) + 7) * 3600

    def last_sunday(month):
        d = datetime(now.year, month, 31, 1, tzinfo=timezone.utc)
        return d - timedelta(days=(d.weekday() + 1) % 7)
    return (3 if last_sunday(3) <= now < last_sunday(10) else 2) * 3600


def rollover_utc(ny_day) -> datetime:
    """17:00 in New York on this date, in UTC (that is when brokers change the day and charge the swap)."""
    guess = datetime(ny_day.year, ny_day.month, ny_day.day, 21, tzinfo=timezone.utc)
    return (datetime(ny_day.year, ny_day.month, ny_day.day, 17, tzinfo=timezone.utc)
            - timedelta(hours=new_york_offset_hours(guess)))


def rollover_window(now_utc, before_min, after_min):
    """(start, end) in UTC of the rollover window that is now or comes next."""
    ny_today = (now_utc + timedelta(hours=new_york_offset_hours(now_utc))).date()
    for shift in (-1, 0, 1):
        center = rollover_utc(ny_today + timedelta(days=shift))
        start, end = center - timedelta(minutes=before_min), center + timedelta(minutes=after_min)
        if now_utc < end:
            return start, end
    center = rollover_utc(ny_today + timedelta(days=2))
    return center - timedelta(minutes=before_min), center + timedelta(minutes=after_min)


def local_hhmm(dt_utc, tz=None):
    """The time by the computer's clock (local), e.g. '23:45'."""
    return dt_utc.astimezone(tz).strftime("%H:%M")


# ---------- the checks before a trade ----------
GuardResult = namedtuple("GuardResult", "ok reason text")
GUARD_DEFAULTS = {
    "rollover": True, "rollover_before": 15, "rollover_after": 75,
    "max_spread_multiple": 3.0, "max_spread_points": 0.0,
    "max_cost_share": 0.10, "max_trades_per_day": 6,
}


def guard_settings(cfg):
    """The settings from config.py (a missing setting = the default value)."""
    g = dict(GUARD_DEFAULTS)
    names = {"rollover": "ROLLOVER_GUARD", "rollover_before": "ROLLOVER_SKIP_BEFORE_MINUTES",
             "rollover_after": "ROLLOVER_SKIP_AFTER_MINUTES", "max_spread_multiple": "MAX_SPREAD_MULTIPLE",
             "max_spread_points": "MAX_SPREAD_POINTS", "max_cost_share": "MAX_COST_SHARE_OF_TARGET",
             "max_trades_per_day": "MAX_TRADES_PER_DAY"}
    for key, name in names.items():
        if hasattr(cfg, name):
            g[key] = getattr(cfg, name)
    g["rollover_before"] = min(max(int(g["rollover_before"] or 0), 0), 180)
    g["rollover_after"] = min(max(int(g["rollover_after"] or 0), 0), 360)
    return g


def check_entry(*, now_utc, spread_points, typical_points, cost_price, tp_dist, trades_today, settings, tz=None):
    """Whether to enter a trade now. Returns GuardResult(ok, reason, text).
    spread_points: the current spread (points); typical_points: the usual one (None = not known yet);
    cost_price: spread + commission per lot, in price units; tp_dist: the distance to TP (price)."""
    s = settings
    if s["rollover"]:
        start, end = rollover_window(now_utc, s["rollover_before"], s["rollover_after"])
        if start <= now_utc < end:
            return GuardResult(False, "rollover",
                               f"around rollover (17:00 in New York, {local_hhmm(start, tz)}-{local_hhmm(end, tz)} "
                               "local time) "
                               "the spread is wide, and gold stops for about an hour - no new trade until "
                               f"{local_hhmm(end, tz)}")
    if spread_points is not None:
        cap = float(s["max_spread_points"] or 0)
        if cap > 0 and spread_points > cap:
            return GuardResult(False, "spread", f"the spread is {spread_points:.0f} pts (limit {cap:.0f} pts) - "
                                                "skipping the trade")
        mult = float(s["max_spread_multiple"] or 0)
        if mult > 0 and typical_points and spread_points > mult * typical_points:
            return GuardResult(False, "spread",
                               f"the spread is {spread_points:.0f} pts and the usual one is {typical_points:.0f} pts "
                               f"(more than {mult:g} times) - skipping the trade")
    share_cap = float(s["max_cost_share"] or 0)
    if share_cap > 0 and cost_price is not None and tp_dist and tp_dist > 0:
        share = cost_price / tp_dist
        if share > share_cap:
            return GuardResult(False, "cost", f"the spread and the commission are {share:.0%} of the target (TP), the "
                                              "limit is "
                                              f"{share_cap:.0%} - skipping the trade")
    cap_trades = int(s["max_trades_per_day"] or 0)
    if cap_trades > 0 and trades_today >= cap_trades:
        return GuardResult(False, "daily_cap", f"there are already {_deals(trades_today)} today (limit {cap_trades} "
                                               "a day) - "
                                               "no new trades until tomorrow")
    return GuardResult(True, "", "")


def _deals(n) -> str:
    return f"{n} trade" if n == 1 else f"{n} trades"


def guards_text(settings, now_utc, tz=None) -> str:
    """A short description of the checks for the log and the phone."""
    s, parts = settings, []
    if s["rollover"]:
        start, end = rollover_window(now_utc, s["rollover_before"], s["rollover_after"])
        parts.append(f"no new trades {local_hhmm(start, tz)}-{local_hhmm(end, tz)} (rollover)")
    if float(s["max_spread_multiple"] or 0) > 0:
        parts.append(f"spread above {float(s['max_spread_multiple']):g}x the usual one")
    if float(s["max_spread_points"] or 0) > 0:
        parts.append(f"spread above {float(s['max_spread_points']):.0f} pts")
    if float(s["max_cost_share"] or 0) > 0:
        parts.append(f"cost above {float(s['max_cost_share']):.0%} of the target")
    if int(s["max_trades_per_day"] or 0) > 0:
        parts.append(f"up to {_deals(int(s['max_trades_per_day']))} a day")
    return ", ".join(parts) if parts else "off"


def csv_rows(f, columns):
    """The rows of our CSV file as dicts. A file started by the older Bulgarian version has the same columns in the
    same order and only its header is different, so the columns go by position, not by the names in the file."""
    rows = csv.reader(f)
    header = next(rows, None) or []
    names = columns if len(header) == len(columns) else header
    for row in rows:
        if row:
            yield dict(zip(names, row))


# ---------- the spread every minute ----------
SPREAD_COLUMNS = ["broker_minute", "utc_minute", "bid", "ask", "spread_points", "max_spread_points"]


class SpreadTracker:
    """The symbol's spread: one line per minute (the last and the largest within the minute), only
    when there are new prices (it writes nothing at weekends). Keeps the last keep_days days in memory
    and reads them back from the file at start, so that it knows the usual spread right away."""

    def __init__(self, path_fmt, point, keep_days=8, log=None, now=None):
        self.path_fmt = path_fmt      # a path with {month} (YYYY-MM by the broker's clock)
        self.point = float(point or 0) or 0.01
        self.keep = int(keep_days * 86400)
        self.log = log
        self.samples = deque()        # (minute by the broker [s], spread in the last tick [pts], the largest [pts])
        self.offset = None            # the broker's clock minus UTC [s]
        self._lags = deque(maxlen=25)
        self._minute = self._cur = self._last_msc = None
        self._write_errors = 0
        self._load(time.time() if now is None else now)

    # ---------- recording ----------
    def sample(self, tick, now=None):
        """A new tick from MT5 (symbol_info_tick)."""
        if tick is None:
            return
        bid, ask = _f(getattr(tick, "bid", None)), _f(getattr(tick, "ask", None))
        if not bid or not ask or ask < bid:
            return
        msc = int(getattr(tick, "time_msc", 0) or int(tick.time) * 1000)
        if msc == self._last_msc:
            return  # no new price since the previous check
        self._last_msc = msc
        now = time.time() if now is None else now
        self._lags.append(int(tick.time) - now)
        if len(self._lags) >= 5:
            self.offset = int(round(statistics.median(self._lags) / 900.0)) * 900  # time zone, to within 15 min
        minute = int(tick.time) // 60 * 60
        if self._minute is not None and minute < self._minute:
            return  # an old price after a lost connection
        pts = round((ask - bid) / self.point, 1)
        if minute != self._minute:
            self._flush()
            self._minute, self._cur = minute, [bid, ask, pts, pts]
        else:
            self._cur[:3] = [bid, ask, pts]
            self._cur[3] = max(self._cur[3], pts)

    def _flush(self):
        if self._minute is None or self._cur is None:
            return
        bid, ask, last, top = self._cur
        self.samples.append((self._minute, last, top))
        while self.samples and self.samples[0][0] < self._minute - self.keep:
            self.samples.popleft()
        self._write_row(self._minute, bid, ask, last, top)
        self._minute = self._cur = None

    def _path(self, month):
        folder, name = os.path.split(self.path_fmt)
        return os.path.join(folder, name.replace("{month}", month))

    def _write_row(self, minute, bid, ask, last, top):
        srv = server_dt(minute)
        path = self._path(srv.strftime("%Y-%m"))
        utc = "" if self.offset is None else server_dt(minute - self.offset).strftime("%Y-%m-%d %H:%M")
        try:
            os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
            new = not os.path.exists(path)
            with open(path, "a", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(SPREAD_COLUMNS)
                w.writerow([srv.strftime("%Y-%m-%d %H:%M"), utc, f"{bid:g}", f"{ask:g}", f"{last:.1f}", f"{top:.1f}"])
        except OSError as e:
            self._write_errors += 1
            if self._write_errors == 1 and self.log is not None:
                self.log.warning(f"Cannot write the spread to {path}: {e}. The bot goes on normally.")

    def _load(self, now):
        """The last days from the files (this month's and last month's), to have a usual spread right away."""
        rows = []
        months = {(datetime.fromtimestamp(now, tz=timezone.utc) + timedelta(days=d)).strftime("%Y-%m")
                  for d in (-35, -1, 0, 1)}
        for month in sorted(months):
            path = self._path(month)
            try:
                with open(path, newline="", encoding="utf-8-sig") as f:
                    for r in csv_rows(f, SPREAD_COLUMNS):
                        srv = parse_server_dt((r.get("broker_minute") or "") + ":00")
                        last, top = _f(r.get("spread_points")), _f(r.get("max_spread_points"))
                        if srv is None or last is None:
                            continue
                        rows.append((srv, last, top if top is not None else last))
                        utc = parse_server_dt((r.get("utc_minute") or "") + ":00")
                        if utc is not None:
                            self.offset = srv - utc
            except OSError:
                continue
        if not rows:
            return
        rows.sort()
        newest = rows[-1][0]
        self.samples.extend(r for r in rows if r[0] >= newest - self.keep)

    # ---------- what we know ----------
    def current(self):
        """The spread in the last tick (points) or None."""
        if self._cur is not None:
            return self._cur[2]
        return self.samples[-1][1] if self.samples else None

    def typical(self, hours=24, min_samples=60):
        """The usual spread: the median of the last `hours` hours (points). None until there are at least
        min_samples minutes of data (for gold: about an hour after the first start)."""
        if not self.samples:
            return None
        newest = self.samples[-1][0]
        vals = [s[1] for s in self.samples if s[0] > newest - hours * 3600]
        return statistics.median(vals) if len(vals) >= min_samples else None

    def by_hour(self, days=7, tz=None):
        """The median spread for every hour of the day (0-23) over the last `days` days.
        By the computer's clock (local) if the broker's time zone is already known, otherwise by the
        broker's clock. Returns (24 values or None, "local" | "broker", number of minutes)."""
        buckets = [[] for _ in range(24)]
        if not self.samples:
            return [None] * 24, "broker", 0
        newest, n = self.samples[-1][0], 0
        for minute, last, _top in self.samples:
            if minute <= newest - days * 86400:
                continue
            if self.offset is not None:
                hour = datetime.fromtimestamp(minute - self.offset, tz=timezone.utc).astimezone(tz).hour
            else:
                hour = server_dt(minute).hour
            buckets[hour].append(last)
            n += 1
        return ([round(statistics.median(b), 1) if b else None for b in buckets],
                "local" if self.offset is not None else "broker", n)


# ---------- the order journal ----------
JOURNAL_FIELDS = [
    ("time", "time"),                          # the computer's clock
    ("server_time", "broker_time"),
    ("login", "account"), ("server", "server"), ("symbol", "symbol"),
    ("source", "source"),                     # ai | telegram
    ("side", "direction"), ("volume", "lots"),
    ("status", "status"),                       # done | rejected | error | dry_run | skipped
    ("reason", "reason"),                      # when skipped: rollover | spread | cost | daily_cap | lot
    ("retcode", "code"),
    ("signal", "signal"),                       # the bar (AI) or the post (Telegram)
    ("signal_price", "price_at_signal"),       # AI: the bar's close; Telegram: the entry in the post
    ("bid", "bid"), ("ask", "ask"),
    ("spread_points", "spread_points"),
    ("typical_spread_points", "usual_spread_points"),
    ("requested", "requested_price"), ("filled", "filled_price"),
    ("slippage_points", "slippage_points"),   # + = worse for us
    ("sl", "SL"), ("tp", "TP"),
    ("close_to_send_s", "close_to_order_s"),
    ("signal_to_send_ms", "signal_to_order_ms"),
    ("send_to_fill_ms", "order_to_fill_ms"),
    ("order", "order"), ("deal", "deal"),
    ("text", "details"),
]
_HEADER = [title for _k, title in JOURNAL_FIELDS]
_KEY_BY_HEADER = {title: k for k, title in JOURNAL_FIELDS}


class ExecutionJournal:
    """Every order and every skipped signal of the account, one per line in a file (CSV, opens in Excel).
    Written under the account's lock (trading_core.account_lock), so both processes of one
    account (the bot and the Telegram copying) write to one file without overlapping."""

    MAX_PENDING = 500

    def __init__(self, path, log=None):
        self.path = path
        self.log = log
        self._errors = 0
        self._pending = []   # rows that are not written yet (the file was busy, e.g. open in Excel)

    def write(self, row):
        self._pending.append(row)
        return self.flush()

    def flush(self):
        """Writes the waiting rows. If the file is busy (Windows does not allow writing to a file open in
        Excel), the rows stay in memory and are written at the next attempt."""
        if not self._pending:
            return True
        try:
            os.makedirs(os.path.dirname(self.path) or ".", exist_ok=True)
            new = not os.path.exists(self.path)
            with open(self.path, "a", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(_HEADER)
                for row in self._pending:
                    w.writerow([_cell(row.get(k)) for k, _title in JOURNAL_FIELDS])
        except OSError as e:
            self._errors += 1
            del self._pending[:-self.MAX_PENDING]
            if self._errors == 1 and self.log is not None:
                self.log.warning(f"Cannot write to {self.path} ({e}). Is it open in Excel? The rows wait "
                                 "in memory and will be written as soon as the file is free. The bot goes on normally.")
            return False
        if self._errors and self.log is not None:
            self.log.info(f"The order journal is being written again ({len(self._pending)} waiting rows written).")
        self._pending.clear()
        self._errors = 0
        return True

    def read(self, since_server=None):
        """The rows (dicts with the keys from JOURNAL_FIELDS) newer than since_server (the broker's seconds)."""
        out = []
        try:
            with open(self.path, newline="", encoding="utf-8-sig") as f:
                for raw in csv_rows(f, _HEADER):
                    row = {_KEY_BY_HEADER.get(k, k): v for k, v in raw.items()}
                    ts = parse_server_dt(row.get("server_time") or "")
                    row["_ts"] = ts
                    if since_server is not None and (ts is None or ts < since_server):
                        continue
                    out.append(row)
        except OSError:
            return []
        return out


def _cell(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.10g}"
    return str(v)


def journal_row(*, ctx, symbol, side, volume, status, reason="", retcode=None, tick=None, point=None, digits=5,
                requested=None, filled=None, sl=None, tp=None, t_send=None, t_done=None, order=None, deal=None,
                text=""):
    """One journal row from what send_order/execute know at the moment."""
    point = point or 0.01
    bid = _f(getattr(tick, "bid", None)) if tick is not None else None
    ask = _f(getattr(tick, "ask", None)) if tick is not None else None
    srv = int(tick.time) if tick is not None and getattr(tick, "time", None) else None
    is_buy = side in (1, "BUY")
    slip = None
    if requested and filled:
        slip = round(((filled - requested) if is_buy else (requested - filled)) / point, 1)
    bar_close = _f(ctx.get("bar_close"))
    created = _f(ctx.get("created_at"))
    r = lambda x: None if x is None else round(x, digits)  # noqa: E731
    return {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "server_time": server_dt(srv).strftime("%Y-%m-%d %H:%M:%S") if srv else "",
        "login": ctx.get("login"), "server": ctx.get("server"), "symbol": symbol,
        "source": ctx.get("source", "ai"), "side": "BUY" if is_buy else "SELL", "volume": volume,
        "status": status, "reason": reason, "retcode": retcode,
        "signal": ctx.get("signal", ""), "signal_price": r(_f(ctx.get("signal_price"))),
        "bid": r(bid), "ask": r(ask),
        "spread_points": round((ask - bid) / point, 1) if bid and ask else None,
        "typical_spread_points": None if ctx.get("typical") is None else round(float(ctx["typical"]), 1),
        "requested": r(requested), "filled": r(filled), "slippage_points": slip,
        "sl": r(sl), "tp": r(tp),
        "close_to_send_s": round(srv - bar_close, 1) if srv and bar_close else None,
        "signal_to_send_ms": round((t_send - created) * 1000) if t_send and created else None,
        "send_to_fill_ms": round((t_done - t_send) * 1000, 1) if t_send and t_done else None,
        "order": order or None, "deal": deal or None, "text": text,
    }


# ---------- the report ----------
def summarize(deals, journal_rows, *, start, end, magics, point, money_per_price, currency="", tz=None,
              server_offset=None):
    """A report on the bot's closed positions in the window [start, end) by the broker's clock.

    deals: the deals from MT5 (history_deals_get), journal_rows: ExecutionJournal.read().
    magics: {magic: "ai" | "telegram"}: which positions are the bot's. money_per_price: how much
    money a 1.0 price move brings at 1 lot (100 for gold). The costs are positive numbers (money);
    negative slippage = a better price than the requested one.

    The spread and the slippage are already inside the profit from MT5; "without the costs" is roughly
    what a backtest that buys and sells at the mid price without delay would show."""
    point = point or 0.01
    mpp = money_per_price or 0.0
    by_pos = {}
    for d in deals or ():
        by_pos.setdefault(d.position_id, []).append(d)
    done_by_order, done_by_deal = {}, {}
    for row in journal_rows or ():
        if row.get("status") != "done":
            continue
        if _i(row.get("order")):
            done_by_order[_i(row.get("order"))] = row
        if _i(row.get("deal")):
            done_by_deal[_i(row.get("deal"))] = row

    trades, open_count = [], 0
    for pid, ds in by_pos.items():
        opens = [d for d in ds if d.entry == 0]
        if not opens or not any(d.magic in magics for d in opens):
            continue
        first = min(opens, key=lambda d: d.time_msc or d.time * 1000)
        closes = [d for d in ds if d.entry in (1, 3)]
        vol_in = sum(d.volume for d in opens)
        vol_out = sum(d.volume for d in closes)
        if not closes or vol_out < vol_in - 1e-9:
            open_count += 1
            continue
        last = max(closes, key=lambda d: d.time_msc or d.time * 1000)
        if not (start <= last.time < end):
            continue
        is_buy = first.type == 0
        row = done_by_order.get(pid) or done_by_deal.get(first.ticket)
        spread_cost = slip_cost = None
        if row is not None and mpp:
            sp = _f(row.get("spread_points"))
            spread_cost = sp * point * mpp * vol_in if sp is not None else None
            s_in = _f(row.get("slippage_points"))
            slip_cost = (s_in or 0.0) * point * mpp * vol_in
            entry = _f(row.get("requested")) or first.price
            sl_dist = abs(entry - _f(row.get("sl"))) if _f(row.get("sl")) else 0.0
            for c in closes:  # exit by SL/TP: the level's price against the price it closed at
                level = exit_level(c, row, sl_dist)
                if level is not None:
                    worse = (level - c.price) if is_buy else (c.price - level)
                    slip_cost += worse * mpp * c.volume
        commission = -sum(d.commission + getattr(d, "fee", 0.0) for d in ds)
        swap = -sum(d.swap for d in ds)
        profit = sum(d.profit for d in ds)
        net = profit - commission - swap
        before = profit + (spread_cost or 0.0) + (slip_cost or 0.0)
        source = magics.get(first.magic, "ai")
        trades.append({
            "position": pid, "source": source, "side": "BUY" if is_buy else "SELL", "volume": round(vol_in, 2),
            "open_server": first.time, "close_server": last.time, "open_price": first.price, "close_price": last.price,
            "exit": EXIT_NAMES.get(last.reason, "other"), "profit": round(profit, 2), "net": round(net, 2),
            "before": round(before, 2), "spread": None if spread_cost is None else round(spread_cost, 2),
            "slippage": None if slip_cost is None else round(slip_cost, 2), "commission": round(commission, 2),
            "swap": round(swap, 2), "journal": row is not None,
            "spread_points": _f(row.get("spread_points")) if row else None,
            "slippage_points": _f(row.get("slippage_points")) if row else None,
            "close_to_send_s": _f(row.get("close_to_send_s")) if row else None,
            "send_to_fill_ms": _f(row.get("send_to_fill_ms")) if row else None,
        })
    trades.sort(key=lambda t: t["close_server"])

    def totals(items):
        costs = {k: round(sum(t[k] or 0.0 for t in items), 2) for k in COST_KINDS}
        positive = {k: v for k, v in costs.items() if v > 0.005}
        return {"trades": len(items), "wins": sum(1 for t in items if t["net"] > 0),
                "net": round(sum(t["net"] for t in items), 2), "before": round(sum(t["before"] for t in items), 2),
                "costs": costs, "total_costs": round(sum(costs.values()), 2),
                "biggest": max(positive, key=positive.get) if positive else None,
                "volume": round(sum(t["volume"] for t in items), 2)}

    summary = totals(trades)
    summary["by_source"] = {src: totals([t for t in trades if t["source"] == src])
                            for src in sorted({t["source"] for t in trades})}
    summary["unmatched"] = sum(1 for t in trades if not t["journal"])
    summary["open"] = open_count
    summary["currency"] = currency

    rows = [r for r in (journal_rows or ()) if r.get("_ts") is not None and start <= r["_ts"] < end]
    skips = {k: 0 for k in SKIP_REASONS}
    for r in rows:
        if r.get("status") == "skipped" and r.get("reason") in skips:
            skips[r["reason"]] += 1
    problems = [r for r in rows if r.get("status") in ("rejected", "error")]
    done = [r for r in rows if r.get("status") == "done"]
    summary["skips"] = skips
    summary["orders"] = {"done": len(done), "rejected": len(problems),
                         "dry_run": sum(1 for r in rows if r.get("status") == "dry_run"),
                         "last_problem": (problems[-1].get("text") or "")[:160] if problems else ""}
    summary["timing"] = {
        "slippage_points": _round(_median(_f(r.get("slippage_points")) for r in done), 1),
        "close_to_send_s": _round(_median(_nonneg(_f(r.get("close_to_send_s")) for r in done)), 1),
        "signal_to_send_ms": _round(_median(_nonneg(_f(r.get("signal_to_send_ms")) for r in done)), 0),
        "send_to_fill_ms": _round(_median(_nonneg(_f(r.get("send_to_fill_ms")) for r in done)), 1),
    }
    to_local = (lambda ts: ts - server_offset) if server_offset is not None else None
    summary["last"] = [{
        "t": to_local(t["close_server"]) if to_local else None, "t_server": t["close_server"],
        "source": t["source"], "side": t["side"], "volume": t["volume"], "exit": t["exit"], "net": t["net"],
        "spread": t["spread"], "slippage": t["slippage"], "commission": t["commission"], "swap": t["swap"],
    } for t in trades[-5:]][::-1]
    summary["trades_list"] = trades
    return summary


_LEVEL_RE = re.compile(r"\[(sl|tp)\s+([0-9]+(?:\.[0-9]+)?)\]", re.I)


def exit_level(deal, row, sl_dist):
    """The level at which an SL/TP exit should have closed. First from the deal's comment
    ("[sl 3627.00]", written by the broker's server). Otherwise from the journal (SL/TP at opening), but
    only if the difference is under half of the distance to SL: a larger one means that the SL/TP was
    moved by hand (e.g. to break-even) and the old level no longer applies. None = not known."""
    if deal.reason not in (4, 5):
        return None
    kind = "sl" if deal.reason == 4 else "tp"
    m = _LEVEL_RE.search(getattr(deal, "comment", "") or "")
    if m and m.group(1).lower() == kind:
        return float(m.group(2))
    level = _f(row.get(kind))
    if not level or (sl_dist and abs(deal.price - level) > 0.5 * sl_dist):
        return None
    return level


def _nonneg(values):
    return (v for v in values if v is not None and v >= 0)


def _round(v, nd):
    return None if v is None else round(v, nd)


def learned_commission_per_lot(summary):
    """Commission per lot (opening + closing) from the trades in the report, or None if there are none."""
    vol = sum(t["volume"] for t in summary.get("trades_list", ()))
    if vol <= 0:
        return None
    return sum(t["commission"] for t in summary["trades_list"]) / vol


def week_bounds(server_now):
    """(start of this week, start of last week) by the broker's clock, Monday 00:00."""
    d = server_dt(server_now).date()
    monday = datetime.combine(d - timedelta(days=d.weekday()), dt_time(0, 0), tzinfo=timezone.utc)
    this_week = int(monday.timestamp())
    return this_week, this_week - 7 * 86400


def week_label(server_ts):
    y, w, _ = server_dt(server_ts).isocalendar()
    return f"{y}-W{w:02d}"


TRADE_CSV = [("open_server", "opened_broker"), ("close_server", "closed_broker"), ("source", "source"),
             ("side", "direction"), ("volume", "lots"), ("open_price", "entry"), ("close_price", "exit"),
             ("exit", "exit_by"), ("profit", "profit_mt5"), ("spread", "spread"), ("slippage", "slippage"),
             ("commission", "commission"), ("swap", "swap"), ("net", "result"), ("before", "without_costs"),
             ("spread_points", "spread_points"), ("slippage_points", "entry_slippage_points"),
             ("close_to_send_s", "close_to_order_s"), ("send_to_fill_ms", "order_to_fill_ms"),
             ("position", "position")]


def write_week_archive(folder, account_key, label, summary):
    """logs/reports/costs_<account>_<week>.csv (by trades, for Excel) and .json (the whole report)."""
    os.makedirs(folder, exist_ok=True)
    base = os.path.join(folder, f"costs_{account_key}_{label}")
    with open(base + ".csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow([title for _k, title in TRADE_CSV])
        for t in summary.get("trades_list", ()):
            w.writerow([server_dt(t[k]).strftime("%Y-%m-%d %H:%M:%S") if k in ("open_server", "close_server")
                        else _cell(t.get(k)) for k, _title in TRADE_CSV])
    with open(base + ".json", "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1, default=str)
    return base
