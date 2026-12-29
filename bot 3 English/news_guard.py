"""
news_guard.py
-------------
8 Dec: A pause around important economic news (the Fed decisions, NFP employment, CPI inflation and others).

The bot downloads the weekly economic calendar from the internet by itself (ForexFactory: a free file, no
registration or keys) every NEWS_REFRESH_HOURS hours, keeps it in logs/news_calendar.json and opens no
new trades from NEWS_PAUSE_BEFORE_MINUTES before to NEWS_PAUSE_AFTER_MINUTES after a high-impact event
for the market's currency: USD for gold, silver and the US indexes; USD and EUR for EUR/USD. Open trades
stay with their SL/TP.

Without internet: the last saved calendar. If it is older than NEWS_STALE_DAYS days or missing: the
built-in rules, i.e. the Fed decisions (by the Fed's schedule) and US employment (NFP, the first Friday).

The city (city_bot.py) downloads the calendar; the AI bot (trading_core.py) reads the same file.
"""
import json
import logging
import os
import threading
import time
import urllib.request
from datetime import datetime, timedelta, timezone

import config
from scalp_strategies import et_to_utc

FEEDS = ("https://nfs.faireconomy.media/ff_calendar_thisweek.json",
         "https://nfs.faireconomy.media/ff_calendar_nextweek.json")
CACHE_FILE = None  # None = logs/news_calendar.json in config.LOG_DIR (the tests and the checks move it)
NY_TZ_GUESS = timezone(timedelta(hours=-5))  # ForexFactory gives the times in New York time (with an offset)

# The Fed decisions: the second day of the meeting, 14:00 in New York (the press conference is at 14:30).
# The Fed's schedule (federalreserve.gov), 2027 as revised on 12 Nov 2026; no decision on 26-27 Oct 2027.
FOMC_DECISIONS = ("2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16",
                  "2026-10-28", "2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
                  "2027-07-28", "2027-09-15", "2027-12-08")

log = logging.getLogger("news_guard")


def cfg(name, default):
    return getattr(config, name, default)


def local_hhmm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def currencies_for(market):
    """The currencies whose news moves the market."""
    m = str(market or "").upper()
    custom = cfg("NEWS_CURRENCIES", {}) or {}
    for k, v in custom.items():
        if m.startswith(str(k).upper()):
            return tuple(str(x).upper() for x in v)
    if len(m) == 6 and m.isalpha() and not m.startswith(("XAU", "XAG")):  # a currency pair: both currencies
        return tuple(dict.fromkeys((m[:3], m[3:])))
    return ("USD",)  # gold, silver, the indexes and the US options


def parse_ts(s):
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=NY_TZ_GUESS)
    return int(dt.timestamp())


def parse_rows(rows, impacts=None):
    """The rows from ForexFactory -> [{"ts", "title", "country", "impact"}] with the important news only."""
    impacts = tuple(impacts or cfg("NEWS_IMPACTS", ("High",)))
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or str(r.get("impact") or "") not in impacts:
            continue
        ts = parse_ts(r.get("date"))
        if ts is None:
            continue
        out.append({"ts": ts, "title": str(r.get("title") or "?")[:80], "country": str(r.get("country") or "").upper(),
                    "impact": str(r.get("impact"))})
    return out


def rule_events(start_ts, end_ts):
    """The built-in rules when there is no calendar: the Fed decisions and NFP (first Friday, 8:30 in New York)."""
    out = []
    d = datetime.fromtimestamp(start_ts, tz=timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end_ts, tz=timezone.utc).date() + timedelta(days=1)
    while d <= last:
        if d.isoformat() in FOMC_DECISIONS:
            out.append({"ts": int(et_to_utc(d, 14, 0).timestamp()), "title": "FOMC Statement", "country": "USD",
                        "impact": "High", "rule": True})
            out.append({"ts": int(et_to_utc(d, 14, 30).timestamp()), "title": "FOMC Press Conference",
                        "country": "USD", "impact": "High", "rule": True})
        if d.weekday() == 4 and d.day <= 7 and d.month != 1:  # in January the BLS often moves it
            out.append({"ts": int(et_to_utc(d, 8, 30).timestamp()), "title": "Non-Farm Employment Change",
                        "country": "USD", "impact": "High", "rule": True})
        d += timedelta(days=1)
    return out


def _http_get(url, timeout=20.0):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (AI Forest bot; news calendar)",
                                               "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", errors="replace")


def _write_json_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


class NewsGuard:
    """fetch=True: downloads the calendar itself (on a background thread, without stopping trading);
    fetch=False: only reads the file (the AI bot, when the city downloads it). With backup=True it still downloads it
    if nobody has refreshed it BACKUP_HOURS hours after it was due: the city has stopped."""
    BACKUP_HOURS = 1

    def __init__(self, *, cache_file=None, now_fn=time.time, fetch=True, backup=False, logger=None, opener=None):
        self.cache_file = cache_file or CACHE_FILE or os.path.join(config.LOG_DIR, "news_calendar.json")
        self.now = now_fn
        self.fetch_enabled = bool(fetch) and bool(cfg("NEWS_FETCH", True))
        self.backup = bool(backup) and bool(cfg("NEWS_FETCH", True))
        self.log = logger or log
        self.events, self.fetched_at, self.source, self.error = [], 0.0, "", ""
        self.fail_since = 0.0
        self._lock = threading.Lock()
        self._thread = None
        self._next = 0.0
        self._mtime = None
        self._opener = opener or _http_get
        self.load_cache()

    # ---------- the file ----------
    def load_cache(self):
        try:
            m = os.path.getmtime(self.cache_file)
            with open(self.cache_file, encoding="utf-8") as f:
                d = json.load(f)
        except (OSError, ValueError):
            return False
        evs = [e for e in d.get("events", []) if isinstance(e, dict) and isinstance(e.get("ts"), int)]
        with self._lock:
            self.events, self.fetched_at = evs, float(d.get("fetched_at") or 0)
            self.source = self.source or "cache"
            self.error = str(d.get("error") or "")
            self.fail_since = float(d.get("fail_since") or 0)
        self._mtime = m
        return True

    def maybe_reload(self):
        """Another process (the city) refreshed the file: reads it again."""
        try:
            m = os.path.getmtime(self.cache_file)
        except OSError:
            return
        if m != self._mtime:
            self.load_cache()

    def save_cache(self):
        with self._lock:
            data = {"version": 1, "fetched_at": self.fetched_at, "source": "ForexFactory",
                    "error": self.error, "fail_since": self.fail_since, "events": self.events}
        try:
            _write_json_atomic(self.cache_file, data)
            self._mtime = os.path.getmtime(self.cache_file)
        except OSError as e:
            self.log.warning(f"The news calendar was not written ({e}).")

    # ---------- downloading ----------
    def refresh(self, now=None):
        """Downloads the calendar if it is time (on a background thread). No internet: a new attempt after 15 min."""
        now = self.now() if now is None else now
        if not self.fetch_enabled:
            self.maybe_reload()
            late = (float(cfg("NEWS_REFRESH_HOURS", 6)) + self.BACKUP_HOURS) * 3600
            if not self.backup or now - self.fetched_at < late:
                self._next = 0.0
                return
        if now < self._next or (self._thread is not None and self._thread.is_alive()):
            return
        if self.fetched_at and now - self.fetched_at < float(cfg("NEWS_REFRESH_HOURS", 6)) * 3600 and not self._next:
            self._next = self.fetched_at + float(cfg("NEWS_REFRESH_HOURS", 6)) * 3600  # after a restart: not right away
            return
        self._next = now + 900
        self._thread = threading.Thread(target=self.fetch_now, name="news-calendar", daemon=True)
        self._thread.start()

    def fetch_now(self):
        got, errors, ok = [], [], 0
        for url in FEEDS:
            try:
                got.extend(parse_rows(json.loads(self._opener(url))))
                ok += 1
            except Exception as e:  # network, HTTP 429/404, broken file: tries again later
                errors.append(f"{url.rsplit('/', 1)[-1]}: {str(e)[:120]}")
        now = self.now()
        if not ok:
            with self._lock:
                self.error = "; ".join(errors)[:300]
                self.fail_since = self.fail_since or now
            self.log.warning(f"The news calendar was not downloaded ({self.error}); using the saved one "
                             "(or the built-in rules).")
            self.save_cache()
            return False
        with self._lock:
            first_new = min((e["ts"] for e in got), default=now)
            keep = [e for e in self.events if now - 8 * 86400 < e["ts"] < first_new and not e.get("rule")]
            merged = {(e["ts"], e["country"], e["title"]): e for e in keep + got}
            self.events = sorted(merged.values(), key=lambda e: e["ts"])
            self.fetched_at, self.source, self.error, self.fail_since = now, "calendar", "", 0.0
            self._next = now + float(cfg("NEWS_REFRESH_HOURS", 6)) * 3600
            n_week = sum(1 for e in self.events if now - 86400 < e["ts"] < now + 7 * 86400)
        self.save_cache()
        self.log.info(f"The news calendar is updated: {n_week} important news items in the next week.")
        return True

    # ---------- checks ----------
    def stale(self, now):
        return not self.events or now - self.fetched_at > float(cfg("NEWS_STALE_DAYS", 4)) * 86400

    def effective_events(self, now):
        with self._lock:
            evs = list(self.events)
        if self.stale(now):
            evs = evs + rule_events(now - 86400, now + 8 * 86400)
        return evs

    def blocked(self, now, market):
        """The news event that blocks entering a trade on this market right now, or None."""
        if not cfg("NEWS_GUARD", True):
            return None
        if not self.fetch_enabled:
            self.maybe_reload()
        before = float(cfg("NEWS_PAUSE_BEFORE_MINUTES", 10)) * 60
        after = float(cfg("NEWS_PAUSE_AFTER_MINUTES", 20)) * 60
        cur = currencies_for(market)
        for e in self.effective_events(now):
            if e.get("country") in cur and e["ts"] - before <= now <= e["ts"] + after:
                return e
        return None

    def reason(self, now, market):
        e = self.blocked(now, market)
        if e is None:
            return ""
        return f"news pause: {e['country']} {e['title']} at {local_hhmm(e['ts'])}"

    def upcoming(self, now, hours=24.0, markets=("XAUUSD",)):
        cur = set()
        for m in markets:
            cur.update(currencies_for(m))
        return [e for e in sorted(self.effective_events(now), key=lambda e: e["ts"])
                if e.get("country") in cur and now - 1800 <= e["ts"] <= now + hours * 3600]

    def status(self, now):
        nxt = self.upcoming(now, 24 * 7)
        nxt = [e for e in nxt if e["ts"] >= now - float(cfg("NEWS_PAUSE_AFTER_MINUTES", 20)) * 60]
        return {"pause": bool(cfg("NEWS_GUARD", True)), "source": ("rules" if self.stale(now) else self.source or "cache"),
                "fetched_at": int(self.fetched_at or 0), "error": self.error,
                "failing_hours": round((now - self.fail_since) / 3600, 1) if self.fail_since else 0,
                "next": [{"ts": e["ts"], "title": e["title"], "country": e["country"]} for e in nxt[:6]]}
