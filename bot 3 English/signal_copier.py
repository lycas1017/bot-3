"""
signal_copier.py
----------------
Copies the signals from a public Telegram channel (TELEGRAM_CHANNEL in config.py, e.g.
LEO TRADES) into the MT5 account that the bars come from ('main'). The aim is to see on a
DEMO the channel's real result, including the losses that the channel does not publish.

How it works:
- Every TELEGRAM_POLL_SECONDS seconds it reads the channel's public page
  https://t.me/s/<channel>. No Telegram login, no passwords or keys.
- It recognises signals such as "GOLD SELL 3590 ... TP 1 : 3585 ... SL : 3601" (also
  XAUUSD and BUY). A message without SL or TP is skipped: we do not trade without a stop-loss.
- One trade per signal: SL from the signal, TP = target number TELEGRAM_TP_INDEX, lot by a risk
  of TELEGRAM_RISK_PERCENT % of the balance, but at most TELEGRAM_MAX_LOT lots.
- It skips the signal if it is older than TELEGRAM_MAX_SIGNAL_AGE_SECONDS, if the price is already
  further from the entry than TELEGRAM_MAX_ENTRY_DEVIATION, or has already passed TP1 / SL.
- DEMO account only, when TELEGRAM_DEMO_ONLY = True. With DRY_RUN = True in config.py
  or mode = "dry_run" for the account it only checks the order (order_check) without sending it.
- The channel's trades have a separate magic (TELEGRAM_MAGIC) and the comment "tg-<channel>", so
  that they can be told apart from the AI signals in the MT5 history. At most
  TELEGRAM_MAX_OPEN_POSITIONS positions from the channel at once, separate from the AI trades.
  The daily loss limit applies to the whole account.
- Every recognised signal and what happened to it is recorded in logs/telegram_signals.csv.

sync_bot.py starts the copying only if TELEGRAM_CHANNEL is not empty.
A check without trading: python signal_copier.py --check  (reads the channel and shows the signals)
"""

import argparse
import csv
import json
import logging
import math
import os
import re
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser

import config

log = logging.getLogger("telegram_copier")

SIDE_NAMES = {1: "BUY", -1: "SELL"}
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126 Safari/537.36"
MAX_BACKOFF_SECONDS = 300
COMMENT_MAX_LEN = 31  # MT5 cuts off a longer comment


class _Tag(logging.Filter):
    """The copier's lines are marked [tg] in the log and in the bot's window."""

    def filter(self, record):
        record.account = "tg"
        return True


log.addFilter(_Tag())


def channel_name(value: str) -> str:
    """'https://t.me/leotrades', 't.me/s/leotrades', '@leotrades' or 'leotrades' -> 'leotrades'."""
    value = (value or "").strip()
    m = re.search(r"(?:t(?:elegram)?\.me/(?:s/)?|@)([A-Za-z0-9_]{4,64})", value)
    if m:
        return m.group(1)
    return value if re.fullmatch(r"[A-Za-z0-9_]{4,64}", value) else ""


# ---------- the channel's page ----------
class ChannelPage(HTMLParser):
    """The public page t.me/s/<channel>: number, time (UTC) and text of each post.
    The text of a quoted post in a reply does not count as the new post's text."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.posts = []
        self._cur = None
        self._text_depth = 0   # > 0 while we are in the post's text (nested divs)
        self._reply_depth = 0  # > 0 while we are in the quote of a reply

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        classes = (a.get("class") or "").split()
        if tag == "div" and a.get("data-post") and "tgme_widget_message" in classes:
            num = a["data-post"].rsplit("/", 1)[-1]
            if num.isdigit():
                self._cur = {"id": int(num), "time": None, "text": ""}
                self.posts.append(self._cur)
            self._text_depth = self._reply_depth = 0
            return
        if self._cur is None:
            return
        if self._reply_depth:
            if tag in ("a", "div"):
                self._reply_depth += 1
            return
        if tag == "a" and "tgme_widget_message_reply" in classes:
            self._reply_depth = 1
            return
        if self._text_depth:
            if tag == "div":
                self._text_depth += 1
            elif tag == "br":
                self._cur["text"] += "\n"
            return
        if tag == "div" and "tgme_widget_message_text" in classes and not self._cur["text"]:
            self._text_depth = 1
        elif tag == "time" and a.get("datetime") and self._cur["time"] is None:
            try:
                t = datetime.fromisoformat(a["datetime"].replace("Z", "+00:00"))
                self._cur["time"] = t if t.tzinfo else t.replace(tzinfo=timezone.utc)
            except ValueError:
                pass

    def handle_endtag(self, tag):
        if self._reply_depth:
            if tag in ("a", "div"):
                self._reply_depth -= 1
            return
        if self._text_depth and tag == "div":
            self._text_depth -= 1

    def handle_data(self, data):
        if self._cur is not None and self._text_depth and not self._reply_depth:
            self._cur["text"] += data.replace("\xa0", " ")


def parse_channel_page(html_text):
    """The posts from the page, ordered by number (old -> new)."""
    page = ChannelPage()
    page.feed(html_text)
    page.close()
    posts = {}
    for p in page.posts:
        p["text"] = p["text"].strip()
        posts[p["id"]] = p  # if repeated, the last one counts
    return [posts[k] for k in sorted(posts)]


def fetch_channel_page(channel, timeout=15):
    req = urllib.request.Request(f"https://t.me/s/{channel}", headers={"User-Agent": USER_AGENT,
                                                                        "Accept-Language": "en"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


# ---------- recognising a signal ----------
_NUM = r"(\d{3,6}(?:\.\d+)?)"
_SYM = r"(?:GOLD|XAU\s*/?\s*USD)"
_HEAD_SYM_SIDE = re.compile(rf"\b{_SYM}\b[^\w\n]*(BUY|SELL)\b", re.I)
_HEAD_SIDE_SYM = re.compile(rf"\b(BUY|SELL)\b[^\w\n]*{_SYM}\b", re.I)
_ENTRY = re.compile(rf"^(?:[^\d\n]{{0,20}}?){_NUM}(?:\s*[-/~]\s*{_NUM})?")
_TP = re.compile(rf"\bTP\s*(?:(\d{{1,2}})\s*(?=[:=@\-\s]))?[:=@\-]?\s*{_NUM}", re.I)
_SL = re.compile(rf"\b(?:SL|STOP\s*LOSS)\b\s*[:=@\-]?\s*{_NUM}", re.I)
MAX_PRICE_SPREAD = 0.10  # TP/SL more than 10% away from the entry = a wrong number, we skip it


def parse_signal(text):
    """dict(side, entry, entry2, sl, tps) or None if the text is not a complete gold signal.
    entry is None if the signal has no entry price ("GOLD SELL NOW")."""
    if not text:
        return None
    m = _HEAD_SYM_SIDE.search(text) or _HEAD_SIDE_SYM.search(text)
    if not m:
        return None
    side = 1 if m.group(1).upper() == "BUY" else -1
    rest = text[m.end():]
    em = _ENTRY.match(rest)
    entry = float(em.group(1)) if em else None
    entry2 = float(em.group(2)) if em and em.group(2) else None
    sm = _SL.search(text)
    if not sm:
        return None
    sl = float(sm.group(1))
    tps = []
    for i, tm in enumerate(_TP.finditer(text), start=1):
        idx = int(tm.group(1)) if tm.group(1) else i
        tps.append((idx, float(tm.group(2))))
    if not tps:
        return None
    tps = [v for _, v in sorted(tps, key=lambda x: x[0])]

    ref = entry if entry is not None else (sl + tps[0]) / 2
    if any(abs(v - ref) > MAX_PRICE_SPREAD * ref for v in [sl, *tps, *([entry2] if entry2 else [])]):
        return None
    if side == 1:  # BUY: SL below the entry, the targets above it
        if sl >= ref:
            return None
        tps = [v for v in tps if v > ref]
    else:          # SELL: SL above the entry, the targets below it
        if sl <= ref:
            return None
        tps = [v for v in tps if v < ref]
    if not tps:
        return None
    return {"side": side, "entry": entry, "entry2": entry2, "sl": sl, "tps": tps}


def describe_signal(s):
    zone = "" if s["entry"] is None else (f" {s['entry']:g}" + (f"-{s['entry2']:g}" if s["entry2"] else ""))
    tps = ", ".join(f"{v:g}" for v in s["tps"])
    return f"{SIDE_NAMES[s['side']]}{zone or ' (no entry price)'} | SL {s['sl']:g} | TP {tps}"


def cap_lot(lot, max_lot, info=None):
    """The lot by risk, but at most max_lot (TELEGRAM_MAX_LOT), rounded down to the symbol's step.
    0 or None = no cap; lot 0 (skip the trade) stays 0."""
    if not max_lot or not lot or lot <= max_lot:
        return lot
    step = getattr(info, "volume_step", 0) or 0.01
    capped = math.floor(max_lot / step + 1e-9) * step
    return round(max(capped, getattr(info, "volume_min", 0) or step), 8)


def plan_trade(sig, bid, ask, *, max_deviation, tp_index):
    """Decides whether and how to copy the signal at the current price.
    Returns (plan, None) or (None, reason). plan: side, price, sl, tp, sl_dist, tp_dist."""
    side = sig["side"]
    price = ask if side == 1 else bid
    if sig["entry"] is not None:
        lo, hi = sorted((sig["entry"], sig["entry2"] or sig["entry"]))
        dev = 0.0 if lo <= price <= hi else min(abs(price - lo), abs(price - hi))
        if dev > max_deviation:
            return None, (f"the price {price:g} is {dev:.2f} away from the signal's entry (limit {max_deviation:g}) - "
                          "a late entry, skipping")
    tp1, sl = sig["tps"][0], sig["sl"]
    if side == 1 and not (sl < price < tp1) or side == -1 and not (tp1 < price < sl):
        return None, f"the price {price:g} has already passed TP1 {tp1:g} or SL {sl:g} - skipping"
    tp = sig["tps"][min(max(tp_index, 1), len(sig["tps"])) - 1]
    sl_dist, tp_dist = abs(price - sl), abs(price - tp)
    if sl_dist <= 0 or tp_dist <= 0:
        return None, "zero distance to SL or TP - skipping"
    return {"side": side, "price": price, "sl": sl, "tp": tp, "sl_dist": sl_dist, "tp_dist": tp_dist}, None


# ---------- copying into the account ----------
class TelegramCopier(threading.Thread):
    """A thread in sync_bot.py: follows the channel and copies the signals into one MT5 account (spec
    from accounts.toml). It has its own connection to the terminal (the Python package MetaTrader5
    keeps one connection per process, and the main process of sync_bot.py has no other)."""

    def __init__(self, spec, *, channel=None, fetch=fetch_channel_page, now=None, state_dir=None):
        super().__init__(name="telegram-copier", daemon=True)
        self.spec = spec
        self.channel = channel_name(channel if channel is not None else config.TELEGRAM_CHANNEL)
        self.fetch = fetch
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.state_dir = state_dir or config.LOG_DIR
        self.stop_event = threading.Event()
        self.session = None
        self.attached = False
        self.last_seen = self._load_last_seen()
        self.fetch_errors = 0

    # ---------- files ----------
    @property
    def state_file(self):
        return os.path.join(self.state_dir, f"telegram_{self.channel}.json")

    @property
    def journal_file(self):
        return os.path.join(self.state_dir, "telegram_signals.csv")

    def _load_last_seen(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                return int(json.load(f)["last_post"])
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _save_last_seen(self):
        try:
            os.makedirs(self.state_dir, exist_ok=True)
            with open(self.state_file, "w", encoding="utf-8") as f:
                json.dump({"channel": self.channel, "last_post": self.last_seen}, f)
        except OSError as e:
            log.warning(f"Cannot write {self.state_file}: {e}")

    def _journal(self, post, sig, status, text, plan=None):
        new = not os.path.exists(self.journal_file)
        try:
            with open(self.journal_file, "a", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["written", "post_utc", "channel", "post", "direction", "entry", "SL", "targets",
                                "price", "used_TP", "result", "details"])
                w.writerow([datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                            post["time"].strftime("%Y-%m-%d %H:%M:%S") if post.get("time") else "",
                            self.channel, post["id"], SIDE_NAMES[sig["side"]],
                            "" if sig["entry"] is None else f"{sig['entry']:g}" + (f"-{sig['entry2']:g}" if sig["entry2"] else ""),
                            f"{sig['sl']:g}", " ".join(f"{v:g}" for v in sig["tps"]),
                            f"{plan['price']:g}" if plan else "", f"{plan['tp']:g}" if plan else "", status, text])
        except OSError as e:
            log.warning(f"Cannot write {self.journal_file}: {e}")

    # ---------- life of the thread ----------
    def stop(self, timeout=10):
        self.stop_event.set()
        if self.is_alive():
            self.join(timeout)

    def run(self):
        log.info(f"Copying signals from the Telegram channel '{self.channel}' (t.me/s/{self.channel}) to account "
                 f"'{self.spec['name']}': entry within {config.TELEGRAM_MAX_ENTRY_DEVIATION:g} of the signal's price, "
                 f"TP{config.TELEGRAM_TP_INDEX}, risk {config.TELEGRAM_RISK_PERCENT:g}% by the signal's SL"
                 + (", demo only." if config.TELEGRAM_DEMO_ONLY else "."))
        delay = config.TELEGRAM_POLL_SECONDS
        while not self.stop_event.is_set():
            try:
                ok = self.poll_once()
                delay = config.TELEGRAM_POLL_SECONDS if ok else min(max(delay * 2, 30), MAX_BACKOFF_SECONDS)
            except Exception as e:  # the thread must not stop because of one bad post
                log.exception(f"Error while copying from Telegram: {e}")
                delay = min(max(delay * 2, 30), MAX_BACKOFF_SECONDS)
            self.stop_event.wait(delay)
        if self.attached:
            import MetaTrader5 as mt5
            mt5.shutdown()

    # ---------- one check of the channel ----------
    def poll_once(self) -> bool:
        try:
            posts = parse_channel_page(self.fetch(self.channel))
        except (urllib.error.URLError, OSError, ValueError) as e:
            self.fetch_errors += 1
            if self.fetch_errors in (1, 5) or self.fetch_errors % 30 == 0:
                log.warning(f"Cannot read t.me/s/{self.channel} ({e}) - next attempt later.")
            return False
        if self.fetch_errors:
            log.info(f"The channel '{self.channel}' is being read again.")
            self.fetch_errors = 0
        if not posts:
            log.warning(f"There are no posts at t.me/s/{self.channel} - is the channel public and is its name correct?")
            return False

        newest = posts[-1]["id"]
        if self.last_seen is None:  # first start: the old signals are not copied
            last = posts[-1]
            when = last["time"].astimezone().strftime("%d.%m %H:%M") if last["time"] else "?"
            preview = " ".join(last["text"].split())[:80]
            n_signals = sum(1 for p in posts if parse_signal(p["text"]))
            log.info(f"The channel '{self.channel}' is being read: {len(posts)} posts on the page, {n_signals} of "
                     "them are "
                     f"signals. The last post ({when}): \"{preview}\". Copying only new signals from now on.")
            self.last_seen = newest
            self._save_last_seen()
            return True

        for post in posts:
            if post["id"] <= self.last_seen:
                continue
            self.handle_post(post)
            self.last_seen = post["id"]
            self._save_last_seen()
        return True

    def handle_post(self, post):
        sig = parse_signal(post["text"])
        if sig is None:
            return
        log.info(f"New signal in '{self.channel}' (post {post['id']}): {describe_signal(sig)}")
        res = self.execute(post, sig)
        if res.get("status") not in ("done", "dry_run"):
            log.info(f"The signal was not copied: {res.get('text', '')}")

    # ---------- MT5 ----------
    def _ensure_session(self) -> bool:
        import MetaTrader5 as mt5
        from data_utils import connect
        from trading_core import AccountSession

        if self.attached and mt5.terminal_info() is None:
            log.warning("The connection to the terminal was lost - I will try again.")
            self.attached = False
            mt5.shutdown()
        if not self.attached:
            try:
                connect(path=self.spec["terminal"], portable=self.spec.get("portable", False))
            except Exception as e:
                log.warning(f"Cannot connect to {self.spec['terminal']}: {e}")
                return False
            self.attached = True
        if self.session is None:
            self.session = AccountSession(
                log=log, pinned_login=self.spec.get("login"), pinned_server=self.spec.get("server"),
                preferred_symbol=self.spec.get("symbol") or config.SYMBOL,
                risk_percent=config.TELEGRAM_RISK_PERCENT,
                max_daily_loss_percent=self.spec.get("max_daily_loss_percent", config.MAX_DAILY_LOSS_PERCENT),
                max_positions=config.TELEGRAM_MAX_OPEN_POSITIONS,
                dry_run=config.DRY_RUN or self.spec.get("mode") != "live",
                real_logins_allowed=(), real_confirmed=False)  # a real account: never from Telegram
        return self.session.refresh()

    def execute(self, post, sig) -> dict:
        import MetaTrader5 as mt5
        from trading_core import account_lock, brake_block, send_order, stop_requested

        def skip(text, status="skipped", plan=None):
            self._journal(post, sig, status, text, plan)
            return {"status": status, "text": text}

        if post.get("time") is None:
            return skip("the post has no time - cannot check whether it is fresh")
        age = (self.now() - post["time"]).total_seconds()
        if age > config.TELEGRAM_MAX_SIGNAL_AGE_SECONDS:
            return skip(f"the signal is from {age / 60:.0f} min ago (limit "
                        f"{config.TELEGRAM_MAX_SIGNAL_AGE_SECONDS // 60} min)"
                        " - the price is already different", "stale")
        if stop_requested():
            return skip("there is a STOP file")
        if not self._ensure_session():
            return skip(f"the account is not ready: {self.session.reason if self.session else 'no connection to MT5'}")
        s = self.session
        if s.consume_login_change() and s.kind != "demo" and config.TELEGRAM_DEMO_ONLY:
            log.warning(f"Account {s.login} is not a demo - the signals from Telegram are only checked, "
                        "without orders.")
        live = s.live_allowed() and (s.kind == "demo" or not config.TELEGRAM_DEMO_ONLY)

        tick = mt5.symbol_info_tick(s.symbol)
        if tick is None:
            return skip(f"no price for {s.symbol}")
        plan, why = plan_trade(sig, tick.bid, tick.ask, max_deviation=config.TELEGRAM_MAX_ENTRY_DEVIATION,
                               tp_index=config.TELEGRAM_TP_INDEX)
        if plan is None:
            return skip(why)
        if s.risk.daily_loss_limit_hit():
            return skip(f"the daily loss limit is reached ({s.risk.max_daily_loss_percent}%)", plan=plan)
        info = mt5.account_info()
        brake = brake_block((s.account_key(), float(info.equity)) if info is not None else None)
        if brake is not None:
            return skip(brake.text, plan=plan)
        try:
            with account_lock(s.account_key()):
                positions = mt5.positions_get(symbol=s.symbol)
                if positions is None:
                    return skip(f"positions_get() returned an error {mt5.last_error()}", plan=plan)
                mine = [p for p in positions if p.magic == config.TELEGRAM_MAGIC]
                if len(mine) >= config.TELEGRAM_MAX_OPEN_POSITIONS:
                    return skip(f"there is already {len(mine)} open position from the channel - waiting", plan=plan)
                lot = cap_lot(s.risk.calculate_lot_size(s.symbol, plan["sl_dist"]),
                              getattr(config, "TELEGRAM_MAX_LOT", 0), mt5.symbol_info(s.symbol))
                comment = f"tg-{self.channel}"[:COMMENT_MAX_LEN]
                # In the order journal (logs/executions_*.csv): the entry from the post against the price received.
                ctx = {"login": s.login, "server": s.server, "source": "telegram",
                       "signal": f"{self.channel}/{post['id']}", "signal_price": sig["entry"],
                       "created_at": post["time"].timestamp()}
                result = send_order(s.symbol, plan["side"], lot, plan["sl_dist"], plan["tp_dist"], dry_run=not live,
                                    deviation=config.DEVIATION_POINTS, magic=config.TELEGRAM_MAGIC,
                                    comment=comment, log=log, journal=s.journal, context=ctx)
        except TimeoutError as e:
            return skip(f"{e}", plan=plan)
        self._journal(post, sig, result["status"], result.get("text", ""), plan)
        return result


def copier_account(enabled_accounts):
    """The account to copy into: the source of the bars ('main'), otherwise the first enabled one."""
    for a in enabled_accounts:
        if a.signal_source:
            return a
    return enabled_accounts[0] if enabled_accounts else None


def start_copier(enabled_accounts):
    """Starts the thread if TELEGRAM_CHANNEL is set. None = off."""
    raw = getattr(config, "TELEGRAM_CHANNEL", "")
    if not raw:
        return None
    channel = channel_name(raw)
    if not channel:
        log.error(f"TELEGRAM_CHANNEL = {raw!r} does not look like a Telegram channel (e.g. \"leotrades\" or "
                  "\"https://t.me/leotrades\") - the copying is off.")
        return None
    account = copier_account(enabled_accounts)
    if account is None:
        log.warning("There is no enabled account - the copying from Telegram is off.")
        return None
    copier = TelegramCopier(account.as_dict(), channel=channel)
    copier.start()
    return copier


def main():
    parser = argparse.ArgumentParser(description="Check of the Telegram channel without trading")
    parser.add_argument("--check", action="store_true", help="read the channel and show the signals")
    parser.add_argument("--channel", default=None, help="channel (default TELEGRAM_CHANNEL from config.py)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    channel = channel_name(args.channel or config.TELEGRAM_CHANNEL)
    if not channel:
        raise SystemExit("Set TELEGRAM_CHANNEL in config.py or --channel <channel>.")
    posts = parse_channel_page(fetch_channel_page(channel))
    print(f"t.me/s/{channel}: {len(posts)} posts")
    for p in posts[-20:]:
        sig = parse_signal(p["text"])
        when = p["time"].astimezone().strftime("%d.%m %H:%M") if p["time"] else "?"
        line = " ".join(p["text"].split())[:70]
        print(f"  {p['id']:>6} {when}  {'SIGNAL ' + describe_signal(sig) if sig else '-'}  | {line}")


if __name__ == "__main__":
    main()
