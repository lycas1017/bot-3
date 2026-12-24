"""
news_guard.py
-------------
08.12: Пауза около важните икономически новини (решенията на Фед, заетостта NFP, инфлацията CPI и др.).

Ботът сам тегли седмичния икономически календар от интернет (ForexFactory: безплатен файл, без
регистрация и ключове) на всеки NEWS_REFRESH_HOURS часа, пази го в logs/news_calendar.json и не отваря
нови сделки от NEWS_PAUSE_BEFORE_MINUTES преди до NEWS_PAUSE_AFTER_MINUTES след новина с висок ефект
за валутата на пазара: USD за злато, сребро и индексите в САЩ; USD и EUR за EUR/USD. Отворените сделки
си остават със своите SL/TP.

Без интернет: последният запазен календар. Ако е по-стар от NEWS_STALE_DAYS дни или го няма:
вградените правила - решенията на Фед (по графика на Фед) и заетостта в САЩ (NFP, първия петък).

Градът (city_bot.py) тегли календара; AI ботът (trading_core.py) чете същия файл.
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
CACHE_FILE = None  # None = logs/news_calendar.json в config.LOG_DIR (тестовете и проверките го местят)
NY_TZ_GUESS = timezone(timedelta(hours=-5))  # ForexFactory пише часовете по Ню Йорк (с отместване)

# Решенията на Фед: вторият ден на срещата, 14:00 в Ню Йорк (пресконференцията е в 14:30).
# Графикът на Фед (federalreserve.gov), 2027 по ревизията от 12.11.2026; на 26-27.10.2027 решение няма.
FOMC_DECISIONS = ("2026-01-28", "2026-03-18", "2026-04-29", "2026-06-17", "2026-07-29", "2026-09-16",
                  "2026-10-28", "2026-12-09", "2027-01-27", "2027-03-17", "2027-04-28", "2027-06-09",
                  "2027-07-28", "2027-09-15", "2027-12-08")

log = logging.getLogger("news_guard")


def cfg(name, default):
    return getattr(config, name, default)


def local_hhmm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def currencies_for(market):
    """Валутите, чиито новини движат пазара."""
    m = str(market or "").upper()
    custom = cfg("NEWS_CURRENCIES", {}) or {}
    for k, v in custom.items():
        if m.startswith(str(k).upper()):
            return tuple(str(x).upper() for x in v)
    if len(m) == 6 and m.isalpha() and not m.startswith(("XAU", "XAG")):  # валутна двойка: и двете валути
        return tuple(dict.fromkeys((m[:3], m[3:])))
    return ("USD",)  # злато, сребро, индексите и опциите в САЩ


def parse_ts(s):
    try:
        dt = datetime.fromisoformat(str(s).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=NY_TZ_GUESS)
    return int(dt.timestamp())


def parse_rows(rows, impacts=None):
    """Редовете от ForexFactory -> [{"ts", "title", "country", "impact"}] само с важните новини."""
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
    """Вградените правила, когато календарът го няма: решенията на Фед и NFP (първия петък, 8:30 в Ню Йорк)."""
    out = []
    d = datetime.fromtimestamp(start_ts, tz=timezone.utc).date() - timedelta(days=1)
    last = datetime.fromtimestamp(end_ts, tz=timezone.utc).date() + timedelta(days=1)
    while d <= last:
        if d.isoformat() in FOMC_DECISIONS:
            out.append({"ts": int(et_to_utc(d, 14, 0).timestamp()), "title": "FOMC Statement", "country": "USD",
                        "impact": "High", "rule": True})
            out.append({"ts": int(et_to_utc(d, 14, 30).timestamp()), "title": "FOMC Press Conference",
                        "country": "USD", "impact": "High", "rule": True})
        if d.weekday() == 4 and d.day <= 7 and d.month != 1:  # през януари BLS често го мести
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
    """fetch=True: тегли календара сам (на фонова нишка, без да спира търговията);
    fetch=False: само чете файла (AI ботът, когато градът го тегли). С backup=True все пак го тегли, ако никой не го
    е обновил BACKUP_HOURS часа след срока: градът е спрял."""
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

    # ---------- файлът ----------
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
        """Друг процес (градът) е обновил файла: прочита го наново."""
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
            self.log.warning(f"Календарът с новините не се записа ({e}).")

    # ---------- теглене ----------
    def refresh(self, now=None):
        """Тегли календара, ако е време (на фонова нишка). Без интернет - нов опит след 15 мин."""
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
            self._next = self.fetched_at + float(cfg("NEWS_REFRESH_HOURS", 6)) * 3600  # след рестарт: не веднага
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
            except Exception as e:  # мрежа, HTTP 429/404, счупен файл: опитва пак по-късно
                errors.append(f"{url.rsplit('/', 1)[-1]}: {str(e)[:120]}")
        now = self.now()
        if not ok:
            with self._lock:
                self.error = "; ".join(errors)[:300]
                self.fail_since = self.fail_since or now
            self.log.warning(f"Календарът с новините не се изтегли ({self.error}); ползвам запазения "
                             "(или вградените правила).")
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
        self.log.info(f"Календарът с новините е обновен: {n_week} важни новини през следващата седмица.")
        return True

    # ---------- проверки ----------
    def stale(self, now):
        return not self.events or now - self.fetched_at > float(cfg("NEWS_STALE_DAYS", 4)) * 86400

    def effective_events(self, now):
        with self._lock:
            evs = list(self.events)
        if self.stale(now):
            evs = evs + rule_events(now - 86400, now + 8 * 86400)
        return evs

    def blocked(self, now, market):
        """Новината, заради която сега не се влиза в сделка на този пазар, или None."""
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
        return {"source": ("rules" if self.stale(now) else self.source or "cache"),
                "fetched_at": int(self.fetched_at or 0), "error": self.error,
                "failing_hours": round((now - self.fail_since) / 3600, 1) if self.fail_since else 0,
                "next": [{"ts": e["ts"], "title": e["title"], "country": e["country"]} for e in nxt[:6]]}
