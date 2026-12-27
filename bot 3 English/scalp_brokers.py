"""
scalp_brokers.py
----------------
The connections of "the city" (city_bot.py) to the markets:
  Mt5Desk      the MT5 account (gold and indexes as CFDs): 1-min bars, orders, trades of the day
  AlpacaClient real options on QQQ/SPY/IWM in an Alpaca paper account (the keys are in .env)
  EquityFeed   1-min bars of QQQ/SPY/IWM: from Alpaca (IEX), and without keys from Yahoo
There is no strategy here: only "bring data" and "send an order". The decisions are in city_bot.py.
"""
import json
import logging
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

import config
from execution_costs import broker_offset, new_york_offset_hours
from scalp_strategies import Bar

log = logging.getLogger("city")

ALPACA_PAPER_URL = "https://paper-api.alpaca.markets"
ALPACA_LIVE_URL = "https://api.alpaca.markets"
ALPACA_DATA_URL = "https://data.alpaca.markets"
YAHOO_URL = "https://query1.finance.yahoo.com/v8/finance/chart/"
KEY_RE = re.compile(r"^[A-Za-z0-9]{16,64}$")


class HttpError(Exception):
    def __init__(self, code, text):
        super().__init__(f"HTTP {code}: {text}")
        self.code, self.text = code, text


def http_json(method, url, *, headers=None, body=None, timeout=12.0):
    """A JSON request with urllib (no new packages). Errors return the code and the text from the server."""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={
        "Accept": "application/json", "User-Agent": "Mozilla/5.0 (AI Forest city)",
        **({"Content-Type": "application/json"} if data is not None else {}), **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as e:
        try:
            text = e.read().decode("utf-8", "replace")[:300]
            text = json.loads(text).get("message", text)
        except (ValueError, AttributeError, OSError):
            text = str(e.reason)
        raise HttpError(e.code, text) from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise HttpError(0, str(getattr(e, "reason", e))) from None


# ---------- the Alpaca keys (.env) ----------
def read_env(path=None) -> dict:
    """The keys from .env without python-dotenv in the process memory: that way new keys
    saved from the phone are seen without a restart."""
    out = {}
    try:
        with open(path or config.ENV_FILE, encoding="utf-8-sig") as f:
            for line in f:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except OSError:
        pass
    return out


def alpaca_keys(path=None):
    """(key_id, secret, paper) or None."""
    env = read_env(path)
    kid, sec = env.get("ALPACA_API_KEY_ID", ""), env.get("ALPACA_API_SECRET_KEY", "")
    if not (KEY_RE.match(kid) and KEY_RE.match(sec)):
        return None
    return kid, sec, env.get("ALPACA_PAPER", "true").lower() not in ("false", "0", "no")


def mask_key(k):
    return f"{k[:4]}...{k[-4:]}" if k and len(k) > 8 else "?"


def save_alpaca_keys(key_id, secret, path=None, source="the phone"):
    """Saves the keys to .env (the other lines stay). Paper only: no real money."""
    path = path or config.ENV_FILE
    try:
        with open(path, encoding="utf-8-sig") as f:
            lines = f.read().splitlines()
    except OSError:
        lines = []
    keep = [ln for ln in lines if not re.match(r"\s*#?\s*ALPACA_(API_KEY_ID|API_SECRET_KEY|PAPER)\s*=", ln)]
    keep += ["", f"# Alpaca (options in the city): saved from {source}",
             f"ALPACA_API_KEY_ID={key_id}", f"ALPACA_API_SECRET_KEY={secret}", "ALPACA_PAPER=true"]
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write("\n".join(keep).strip("\n") + "\n")
    os.replace(tmp, path)


# ---------- the keys from the "alpaca" file on the desktop ----------
FOLDERID_DESKTOP = "B4BFCC3A-DB2C-424C-B029-7FE99A87C641"
KEY_FILE_EXT = ("", ".txt", ".text", ".env", ".json", ".ini", ".cfg", ".conf", ".md", ".csv")
KEY_ID_TOKEN = re.compile(r"[PAC]K[A-Z0-9]{14,40}")   # PK... = paper, AK... = real money, CK... = Broker API
TOKEN_RE = re.compile(r"[A-Za-z0-9]{16,}")


def desktop_dirs():
    """The desktop (it may have been moved, e.g. to OneDrive): the person puts the "alpaca" file there."""
    home = os.path.expanduser("~")
    out = []
    if os.name == "nt":
        try:
            import ctypes
            import uuid
            from ctypes import wintypes
            fn = ctypes.windll.shell32.SHGetKnownFolderPath
            fn.argtypes = [ctypes.c_char_p, wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_wchar_p)]
            fn.restype = ctypes.HRESULT
            p = ctypes.c_wchar_p()
            fn(uuid.UUID(FOLDERID_DESKTOP).bytes_le, 0, None, ctypes.byref(p))
            try:
                out.append(p.value)
            finally:
                ctypes.windll.ole32.CoTaskMemFree(p)
        except Exception:
            pass
    return out + [os.path.join(home, "Desktop"), os.path.join(home, "OneDrive", "Desktop")]


def alpaca_key_files():
    """The files with Alpaca keys: every text file whose name starts with "alpaca" (alpaca.txt,
    "Alpaca keys.txt"...), on the desktop or in the bot's folder, and the text files in an "alpaca..."
    folder there. The newest comes first. The path can also be set with ALPACA_KEYS_FILE in config.py."""
    dirs = getattr(config, "ALPACA_KEYS_SEARCH", None)
    if dirs is None:
        dirs = desktop_dirs() + [config.BASE_DIR]
    found = []
    fixed = getattr(config, "ALPACA_KEYS_FILE", "") or ""
    if fixed:
        found.append(fixed)
    seen = set()
    for d in dirs:
        key = os.path.normcase(os.path.abspath(d or ""))
        if not d or key in seen:
            continue
        seen.add(key)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            if not name.lower().startswith("alpaca"):
                continue
            p = os.path.join(d, name)
            if os.path.isdir(p):
                try:
                    found += [os.path.join(p, n) for n in os.listdir(p)
                              if os.path.splitext(n)[1].lower() in KEY_FILE_EXT]
                except OSError:
                    pass
            elif os.path.splitext(name)[1].lower() in KEY_FILE_EXT:
                found.append(p)
    out = {}
    for p in found:
        try:
            st = os.stat(p)
        except OSError:
            continue
        if os.path.isfile(p) and 0 < st.st_size <= 256_000:
            out.setdefault(os.path.normcase(os.path.abspath(p)), (p, st.st_mtime, st.st_size))
    return sorted(out.values(), key=lambda x: -x[1])


def read_text_file(path, limit=256_000):
    """Text from a file saved by Notepad or another program (UTF-8, UTF-16, Windows-1251)."""
    with open(path, "rb") as f:
        raw = f.read(limit)
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16", "replace")
    for enc in ("utf-8-sig", "cp1251"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("latin-1", "replace")


def parse_alpaca_keys(text, limit=6):
    """The (key_id, secret) pairs from free text: copied from the Alpaca site ("Key", "Secret",
    "Endpoint"), lines from .env, JSON or simply two lines, in any language. A Key ID is PK + capital
    letters and digits; a Secret is 30-64 letters and digits. Each key first with the nearest secret after it.
    Returns (the pairs for paper, {"AK", "CK"}: the prefixes of keys that are not for paper)."""
    ids, secrets, other = [], [], set()
    for m in TOKEN_RE.finditer(text or ""):
        t = m.group()
        if KEY_ID_TOKEN.fullmatch(t):
            if t.startswith("PK"):
                ids.append((m.start(), t))
            else:
                other.add(t[:2])
        elif 30 <= len(t) <= 64:
            secrets.append((m.start(), t))
    ranked = [[s for _, s in sorted(secrets, key=lambda x: (x[0] < pos, abs(x[0] - pos)))] for pos, _ in ids]
    pairs = []
    for depth in range(max((len(r) for r in ranked), default=0)):
        for (_, kid), r in zip(ids, ranked):
            if depth < len(r) and (kid, r[depth]) not in pairs:
                pairs.append((kid, r[depth]))
    return pairs[:limit], other


def import_alpaca_key_file(path, current=None, check=None):
    """The keys from the person's file: a check with Alpaca (paper only) and saving to .env. The secret is not
    written anywhere else (not in the log, not in the city). Returns (result, detail):
    saved (detail = key_id) | same (already in .env) | no_keys | live | rejected | error (network)."""
    name = os.path.basename(path)
    try:
        pairs, other = parse_alpaca_keys(read_text_file(path))
    except OSError as e:
        return "error", f"the file {name} cannot be read ({e})"
    if not pairs:
        if other:
            return "live", (f"the file {name} has keys for real money ({'/'.join(sorted(other))}...): the city "
                            "trades options only in Paper Trading. Create keys there (they start with PK).")
        return "no_keys", (f"cannot find keys for Alpaca in the file {name} (the Key ID starts with PK, "
                           "the Secret is about 40 characters long)")
    if current and tuple(current) in pairs:
        return "same", current[0]
    check = check or (lambda k, s: AlpacaClient(k, s, paper=True).account())
    for kid, sec in pairs:
        try:
            check(kid, sec)
        except HttpError as e:
            if e.code in (401, 403):
                continue
            return "error", f"Alpaca is not answering ({e.text}); I will try again in 5 minutes"
        save_alpaca_keys(kid, sec, source=path)
        return "saved", kid
    return "rejected", (f"Alpaca did not accept the keys from {name} (401): keys from Paper Trading are needed, "
                        "copied whole (Key and Secret)")


class AlpacaClient:
    """Alpaca Trading API v2 + Market Data. The addresses can be changed through variables
    (ALPACA_TRADE_URL, ALPACA_DATA_URL): the tests use a fake server."""

    def __init__(self, key_id, secret, paper=True):
        self.paper = paper
        self.trade = os.environ.get("ALPACA_TRADE_URL") or (ALPACA_PAPER_URL if paper else ALPACA_LIVE_URL)
        self.data = os.environ.get("ALPACA_DATA_URL") or ALPACA_DATA_URL
        self._h = {"APCA-API-KEY-ID": key_id, "APCA-API-SECRET-KEY": secret}

    def _get(self, base, path, params=None, timeout=12.0):
        q = ("?" + urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})) if params else ""
        return http_json("GET", f"{base}{path}{q}", headers=self._h, timeout=timeout)

    # ---------- account and calendar ----------
    def account(self):
        return self._get(self.trade, "/v2/account")

    def clock(self):
        return self._get(self.trade, "/v2/clock")

    def calendar(self, start, end):
        """{date: ("09:30", "16:00")} for the working days between start and end."""
        out = {}
        for d in self._get(self.trade, "/v2/calendar", {"start": start.isoformat(), "end": end.isoformat()}) or []:
            try:
                out[datetime.strptime(d["date"], "%Y-%m-%d").date()] = (d["open"][:5], d["close"][:5])
            except (KeyError, ValueError, TypeError):
                continue
        return out

    # ---------- options ----------
    def contracts(self, underlying, kind, exp_gte, exp_lte, strike_gte, strike_lte):
        out, token = [], None
        for _ in range(5):
            res = self._get(self.trade, "/v2/options/contracts", {
                "underlying_symbols": underlying, "type": "call" if kind == "C" else "put", "status": "active",
                "expiration_date_gte": exp_gte.isoformat(), "expiration_date_lte": exp_lte.isoformat(),
                "strike_price_gte": f"{strike_gte:.2f}", "strike_price_lte": f"{strike_lte:.2f}", "limit": 1000,
                "page_token": token}) or {}
            out += res.get("option_contracts") or []
            token = res.get("next_page_token")
            if not token:
                break
        return out

    def option_quote(self, symbol):
        """(bid, ask) or (None, None). The free plan: 'indicative' prices."""
        res = self._get(self.data, "/v1beta1/options/quotes/latest", {"symbols": symbol, "feed": "indicative"}) or {}
        q = (res.get("quotes") or {}).get(symbol) or {}
        bid, ask = q.get("bp"), q.get("ap")
        return (float(bid) if bid else None), (float(ask) if ask else None)

    # ---------- shares (bars) ----------
    def stock_bars(self, symbols, start, feed="iex"):
        """{symbol: [Bar]} 1-minute bars from start (UTC datetime)."""
        out, token = {s: [] for s in symbols}, None
        for _ in range(10):
            res = self._get(self.data, "/v2/stocks/bars", {
                "symbols": ",".join(symbols), "timeframe": "1Min", "start": start.strftime("%Y-%m-%dT%H:%M:%SZ"),
                "limit": 10000, "feed": feed, "adjustment": "raw", "sort": "asc", "page_token": token}) or {}
            for sym, rows in (res.get("bars") or {}).items():
                for b in rows or []:
                    try:
                        t = int(datetime.strptime(b["t"][:19], "%Y-%m-%dT%H:%M:%S").replace(
                            tzinfo=timezone.utc).timestamp())
                        out.setdefault(sym, []).append(Bar(t, float(b["o"]), float(b["h"]), float(b["l"]),
                                                           float(b["c"]), float(b.get("v") or 0)))
                    except (KeyError, ValueError, TypeError):
                        continue
            token = res.get("next_page_token")
            if not token:
                break
        return out

    # ---------- orders ----------
    def submit(self, symbol, qty, side, *, limit=None, client_id=None):
        body = {"symbol": symbol, "qty": str(int(qty)), "side": side, "time_in_force": "day",
                "type": "limit" if limit else "market"}
        if limit:
            body["limit_price"] = f"{limit:.2f}"
        if client_id:
            body["client_order_id"] = client_id
        return http_json("POST", f"{self.trade}/v2/orders", headers=self._h, body=body)

    def order(self, order_id):
        return self._get(self.trade, f"/v2/orders/{urllib.parse.quote(order_id)}")

    def cancel(self, order_id):
        try:
            http_json("DELETE", f"{self.trade}/v2/orders/{urllib.parse.quote(order_id)}", headers=self._h)
        except HttpError as e:
            if e.code not in (404, 422):
                raise

    def positions(self):
        """{symbol: position} for the options only."""
        rows = self._get(self.trade, "/v2/positions") or []
        return {p["symbol"]: p for p in rows if p.get("asset_class") in ("us_option", None) or len(p["symbol"]) > 12}

    def close_position(self, symbol, qty=None):
        """Sells the position. With qty, only that many contracts: Alpaca puts the same contracts of all robots into
        one position, and each robot sells only its own (on 1 Dec QQQ OG sold those of QQQ TREND too)."""
        q = f"?qty={int(qty)}" if qty else ""
        return http_json("DELETE", f"{self.trade}/v2/positions/{urllib.parse.quote(symbol)}{q}", headers=self._h)


# ---------- bars of QQQ / SPY / IWM ----------
def yahoo_bars(symbol, rng="1d", timeout=12.0):
    res = http_json("GET", f"{YAHOO_URL}{urllib.parse.quote(symbol)}?range={rng}&interval=1m&includePrePost=false",
                    timeout=timeout)
    r = ((res or {}).get("chart") or {}).get("result") or []
    if not r:
        return []
    ts = r[0].get("timestamp") or []
    q = ((r[0].get("indicators") or {}).get("quote") or [{}])[0]
    out = []
    for i, t in enumerate(ts):
        try:
            o, h, lo, c = q["open"][i], q["high"][i], q["low"][i], q["close"][i]
        except (KeyError, IndexError):
            continue
        if None in (o, h, lo, c):
            continue
        v = (q.get("volume") or [0] * len(ts))[i] or 0
        out.append(Bar(int(t) // 60 * 60, float(o), float(h), float(lo), float(c), float(v)))
    return out


class EquityFeed:
    """1-min bars of the shares from Alpaca (if there are keys) or from Yahoo. Keeps them in memory
    and downloads only what is new; on an error it waits, so as not to bombard the server."""

    def __init__(self, symbols, client_fn, *, now_fn=time.time):
        self.symbols = list(dict.fromkeys(symbols))
        self.client_fn = client_fn  # -> AlpacaClient or None
        self.now = now_fn
        self.bars = {s: [] for s in self.symbols}
        self.source = None
        self.error = ""
        self._next = 0.0
        self._full_day = None
        self._logged = ("", 0.0)

    def refresh(self, every=15.0, force=False):
        from scalp_strategies import merge_bars, ny_date
        now = self.now()
        if not force and now < self._next:
            return False
        self._next = now + every
        day = ny_date(datetime.fromtimestamp(now, tz=timezone.utc))
        client = self.client_fn()
        try:
            if client is not None:
                have = [b.t for s in self.symbols for b in self.bars[s][-1:]]
                full = self._full_day != day or not have or self.source != "alpaca"
                start = (datetime.fromtimestamp(now, tz=timezone.utc) - timedelta(days=5)) if full else \
                    datetime.fromtimestamp(min(have) - 180, tz=timezone.utc)
                got = client.stock_bars(self.symbols, start)
                self.source = "alpaca"
            else:
                full = self._full_day != day or self.source != "yahoo"
                got = {s: yahoo_bars(s, "5d" if full else "1d") for s in self.symbols}
                self.source = "yahoo"
            for s in self.symbols:
                self.bars[s] = merge_bars([] if full else self.bars[s], got.get(s) or [])
            self._full_day = day
            self.error = ""
            return True
        except HttpError as e:
            self.error = f"{self.source or 'data'}: {e}"
            self._next = now + (90 if e.code == 429 else 45)
            if str(e) != self._logged[0] or now - self._logged[1] > 600:  # the same error: once every 10 min
                self._logged = (str(e), now)
                log.warning(f"The bars for {', '.join(self.symbols)} were not updated ({e}).")
            return False


# ---------- MT5 ----------
class Mt5Desk:
    """The MT5 account in which the CFD robots trade (the same terminal as the AI bot).
    The city sends orders only to a demo account; a real or contest one is refused."""

    def __init__(self, spec, *, now_fn=time.time):
        self.spec = spec or {}
        self.now = now_fn
        self.attached = False
        self.ok, self.reason = False, "no connection to MT5"
        self.login = self.server = self.kind = self.currency = None
        self.balance = self.equity = 0.0
        self.hedging = True
        self.trade_allowed = False
        self.offset = None  # the broker's clock minus UTC [s]
        self._symbols = {}
        self._tick_seen = {}  # symbol -> (tick time, clock) at the last check
        self._blocked = {}  # symbol -> (reason, until when): the broker refuses trades in it
        self.running_fn = None    # which processes of this terminal64.exe are running (tests); otherwise mt5_autostart
        self._closed_since = None  # since when MT5 has been closed (the city waits for the AI bot to start it)
        self._detached_at = None   # when the city lost the connection to MT5 (restart by the AI bot)

    def _mt5_closed(self):
        """True if this terminal64.exe is not running; None if unknown (not Windows or no path)."""
        path, fn = self.spec.get("terminal"), self.running_fn
        if not path:
            return None
        if fn is None:
            if os.name != "nt":
                return None
            from mt5_autostart import running_pids as fn
        try:
            return not fn(path)
        except Exception:
            return None

    def _mt5(self):
        import MetaTrader5 as mt5
        return mt5

    def _active_demo(self):
        info = self._mt5().account_info()
        if info is None or (info.login, info.server) != (self.login, self.server):
            return False
        from data_utils import account_kind
        return account_kind(info) == "demo"

    def refresh(self) -> bool:
        mt5 = self._mt5()
        if self.attached and mt5.terminal_info() is None:
            self.attached = False
            mt5.shutdown()
            self._detached_at = self.now()
        if not self.attached:
            # 4 Dec at 01:55: the AI bot closed MT5 to start it with Algo Trading on; the old process was still
            # closing, the city connected and so started a new MT5 without the setting (Algo stayed off for
            # 15 more min). After losing the connection the city waits CITY_MT5_REATTACH_SECONDS before connecting.
            hold = float(getattr(config, "CITY_MT5_REATTACH_SECONDS", 30))
            if self._detached_at is not None and self.now() - self._detached_at < hold:
                self.ok, self.reason = False, "MT5 is restarting: waiting"
                return False
            # 3 Dec: as soon as the AI bot closed MT5 for a restart, the city started it by itself, and then the AI
            # bot did too ("terminal process already started", two MT5 at once, "did not close within 60 s").
            # Only the AI bot starts it; the city waits up to CITY_MT5_WAIT_SECONDS and only then starts it itself.
            closed, now = self._mt5_closed(), self.now()
            if closed:
                self._closed_since = (self._closed_since if self._closed_since is not None else
                                      self._detached_at if self._detached_at is not None else now)
                if now - self._closed_since < float(getattr(config, "CITY_MT5_WAIT_SECONDS", 90)):
                    self.ok, self.reason = False, "MT5 is closed: waiting for the AI bot to start it again"
                    return False
            else:
                self._closed_since = None
            from data_utils import connect
            try:
                connect(path=self.spec.get("terminal"), portable=self.spec.get("portable", False))
            except Exception as e:
                self.ok, self.reason = False, f"no connection to MT5 ({str(e).splitlines()[0][:120]})"
                return False
            self.attached, self._detached_at = True, None
        term, info = mt5.terminal_info(), mt5.account_info()
        if term is None or not term.connected or info is None:
            self.ok, self.reason = False, "MT5 has no connection to the broker's server"
            return False
        from data_utils import account_kind
        if (info.login, info.server) != (self.login, self.server):
            self._symbols = {}
        self.login, self.server, self.kind = info.login, info.server, account_kind(info)
        self.currency, self.balance, self.equity = info.currency, float(info.balance), float(info.equity)
        self.hedging = getattr(info, "margin_mode", 2) == getattr(mt5, "ACCOUNT_MARGIN_MODE_RETAIL_HEDGING", 2)
        self.trade_allowed = bool(term.trade_allowed)
        pin_login, pin_server = self.spec.get("login"), self.spec.get("server")
        if (pin_login and int(pin_login) != info.login) or (pin_server and pin_server != info.server):
            self.ok, self.reason = False, (f"MT5 is on account {info.login}, and the city is pinned to "
                                           f"{pin_login or pin_server}")
            return False
        if self.kind != "demo":
            kind = {"real": "real", "contest": "contest"}.get(self.kind, "unknown")
            self.ok, self.reason = False, f"The city sends orders only in a demo account (now: {kind})"
            return False
        self.ok, self.reason = True, ""
        return True

    @property
    def account_key(self):
        return f"{self.login}_{re.sub(r'[^A-Za-z0-9._-]', '_', self.server or '')}"

    # ---------- can the symbol be traded ----------
    # Refusals after which the symbol is not traded until the end of the day: its robot switches to simulation
    # instead of sending an order on every bar (on 1 Dec USTEC and US500 returned 10017 Trade disabled 11 times in an
    # hour).
    BLOCK_RETCODES = {10017: "trading is disabled", 10044: "only closing is allowed",
                      10042: "only BUY is allowed", 10043: "only SELL is allowed"}

    def trade_block(self, symbol, side=0):
        """'' = the broker accepts new trades in the symbol (side: 1 BUY, -1 SELL, 0 either direction);
        otherwise why not (in English, for the city). Looks at the symbol's mode in MT5 and today's refusals."""
        if not symbol:
            return ""
        b = self._blocked.get(symbol)
        if b and self.now() < b[1]:
            banned = b[2] if len(b) > 2 else 0
            if not banned or side == banned:  # 8 Dec: only one direction is forbidden -> the other one is free
                return b[0]
        mt5 = self._mt5()
        info = mt5.symbol_info(symbol)
        mode = getattr(info, "trade_mode", None) if info is not None else None
        where = self.server or "this broker"
        if mode is None or mode == getattr(mt5, "SYMBOL_TRADE_MODE_FULL", 4):
            return ""
        if mode == getattr(mt5, "SYMBOL_TRADE_MODE_DISABLED", 0):
            return f"{symbol} can't be traded on {where} (trading disabled)"
        if mode == getattr(mt5, "SYMBOL_TRADE_MODE_CLOSEONLY", 3):
            return f"{symbol} is close-only on {where}"
        if side > 0 and mode == getattr(mt5, "SYMBOL_TRADE_MODE_SHORTONLY", 2):
            return f"{where} allows only SELL in {symbol}"
        if side < 0 and mode == getattr(mt5, "SYMBOL_TRADE_MODE_LONGONLY", 1):
            return f"{where} allows only BUY in {symbol}"
        return ""

    ONE_SIDE_RETCODES = {10042: -1, 10043: 1}  # 8 Dec: "BUY only" stops only SELL and vice versa

    def note_reject(self, symbol, retcode):
        """A rejected order: with a code from BLOCK_RETCODES the symbol is kept for 12 hours. -> the reason or ''.
        8 Dec: with "BUY/SELL only" only the forbidden direction is kept (the funds in MT5 may not allow shorting)."""
        what = self.BLOCK_RETCODES.get(retcode)
        if not what or not symbol:
            return ""
        why = f"{symbol}: {what} on {self.server or 'this broker'} ({retcode})"
        self._blocked[symbol] = (why, self.now() + 12 * 3600, self.ONE_SIDE_RETCODES.get(retcode, 0))
        return why

    def one_side_block(self, symbol):
        """8 Dec: 1 or -1 if the broker refused only this direction in the symbol today; otherwise 0."""
        b = self._blocked.get(symbol)
        return b[2] if b and len(b) > 2 and self.now() < b[1] else 0

    def live_reason(self):
        """'' = can send orders; otherwise why it only simulates."""
        if self.spec.get("mode") != "live" or config.DRY_RUN:
            return "the account is in DRY RUN (accounts.toml) - the robots only simulate"
        if self.kind != "demo":
            return "the city sends orders only to a demo account"
        if not self.hedging:
            return "the account is netting (one position per symbol) - the robots only simulate"
        if not self.trade_allowed:
            if self.kind == "demo" and getattr(config, "MT5_AUTO_ALGO", True) and getattr(config, "MT5_KEEP_ALGO_ON", True):
                return ("the Algo Trading button in MT5 is off - the robots simulate until the bot turns it on "
                        "again (if you are at the computer and the button is red: one click)")
            return "the Algo Trading button in MT5 is off - the robots simulate until you turn it on"
        return ""

    # ---------- symbols ----------
    def find_symbol(self, candidates):
        """The first existing name from the list (or with a short suffix: US100.cash, NAS100m)."""
        key = tuple(candidates)
        if key in self._symbols:
            return self._symbols[key]
        mt5 = self._mt5()
        found = None
        for c in candidates:
            if mt5.symbol_info(c) is not None:
                found = c
                break
        if found is None:
            names = [s.name for s in (mt5.symbols_get() or ())]
            for c in candidates:
                # A suffix such as ".cash", "m", "#" is the same instrument; a capital letter after the name is not.
                hits = [n for n in names if n.upper().startswith(c.upper()) and len(n) - len(c) <= 5
                        and not ("A" <= n[len(c):][:1] <= "Z")]
                if hits:
                    found = sorted(hits, key=len)[0]
                    break
        if found and not mt5.symbol_select(found, True):
            found = None
        self._symbols[key] = found
        return found

    # ---------- time and bars ----------
    def update_offset(self, symbol):
        """The broker's time zone from the last price, only if the price is live: between two checks
        (at least 20 s apart) the tick time must have moved as much as the clock. After the market
        closes, the last tick is old (or MT5 re-stamps it) and gave a wrong zone
        (on the evening of 27 Nov: -1:45 h and -2 h instead of +2 h)."""
        tick = self._mt5().symbol_info_tick(symbol)
        if tick is None:
            return self.offset
        t, now = float(tick.time), self.now()
        prev = self._tick_seen.get(symbol)
        if prev is not None and now - prev[1] < 20:
            return self.offset
        self._tick_seen[symbol] = (t, now)
        if prev is None:
            return self.offset
        d_tick, d_now = t - prev[0], now - prev[1]
        if d_tick <= 0 or abs(d_tick - d_now) > 15:
            return self.offset  # the price does not move with the clock: the market is not trading
        lag = t - now
        q = round(lag / 1800.0) * 1800  # brokers' time zones are whole (or half) hours
        if abs(lag - q) < 120 and -12 * 3600 <= q <= 14 * 3600:
            self.offset = int(q)
        return self.offset

    def server_offset(self):
        if self.offset is not None:
            return self.offset
        now = datetime.fromtimestamp(self.now(), tz=timezone.utc)
        return (new_york_offset_hours(now) + 7) * 3600  # most brokers: New York + 7 h

    def bars(self, symbol, count=720):
        rates = self._mt5().copy_rates_from_pos(symbol, self._mt5().TIMEFRAME_M1, 0, count)
        if rates is None or len(rates) == 0:
            return []
        off = self.server_offset()
        return [Bar(int(r["time"]) - off, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                    float(r["tick_volume"])) for r in rates]

    def history(self, symbol, count):
        """A long history (weeks). The broker's clock may have changed between the old and the new bars, so the
        offset is calculated for each bar, not once for all as in bars()."""
        rates = self._mt5().copy_rates_from_pos(symbol, self._mt5().TIMEFRAME_M1, 0, count)
        if rates is None or len(rates) == 0:
            return []
        now_off, now = self.server_offset(), self.now()
        fits = [r for r in ("eu", "ny") if broker_offset(now, r) == now_off]
        # In most months both rules give the same offset; then the server name decides.
        rule = fits[0] if len(fits) == 1 or (fits and "MetaQuotes" in (self.server or "")) else fits[-1] if fits else None
        hours, out = {}, []
        for r in rates:
            t = int(r["time"])
            off = hours.get(t // 3600)
            if off is None:  # the clock changes on Sunday, when the market is closed: close enough
                off = hours[t // 3600] = broker_offset(t - now_off, rule) if rule else now_off
            out.append(Bar(t - off, float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]),
                           float(r["tick_volume"])))
        return out

    def quote(self, symbol):
        """(bid, ask) or (None, None)."""
        t = self._mt5().symbol_info_tick(symbol)
        return (float(t.bid), float(t.ask)) if t is not None and t.bid and t.ask else (None, None)

    def money_per_price(self, symbol):
        info = self._mt5().symbol_info(symbol)
        if info is None or not info.trade_tick_size:
            return 0.0
        return (info.trade_tick_value_loss or info.trade_tick_value) / info.trade_tick_size

    def lot_for_risk(self, symbol, sl_dist, risk_percent):
        from risk_manager import compute_lot_size
        info = self._mt5().symbol_info(symbol)
        mpp = self.money_per_price(symbol)
        if info is None or mpp <= 0:
            return 0.0
        return compute_lot_size(self.balance, risk_percent, sl_dist, mpp, info.volume_min, info.volume_max,
                                info.volume_step)

    def lot_for_target(self, symbol, tp_dist, money):
        """4 Dec: small trades. The lot at which the target (TP) brings about money (e.g. 60 USD, ~50 after
        the spread). Rounded down to the step, but at least the broker's minimum lot."""
        import math
        info = self._mt5().symbol_info(symbol)
        mpp = self.money_per_price(symbol)
        if info is None or mpp <= 0 or tp_dist <= 0 or money <= 0:
            return 0.0
        from risk_manager import volume_floor
        step = info.volume_step or 0.01
        lot = math.floor(money / (tp_dist * mpp) / step + 1e-9) * step
        lot = max(info.volume_min, min(lot, info.volume_max))
        lot = volume_floor(lot, step)
        return lot if lot >= info.volume_min - 1e-9 else 0.0

    def lot_for_margin(self, symbol, side, percent):
        """4 Dec: low leverage. The largest lot whose margin is at most percent% of the balance (at 1:100 and 2%
        the value of the trade is up to 2 x the balance). None = no cap (no data or percent = 0)."""
        import math
        mt5 = self._mt5()
        calc = getattr(mt5, "order_calc_margin", None)
        info, tick = mt5.symbol_info(symbol), mt5.symbol_info_tick(symbol)
        if not percent or percent <= 0 or calc is None or info is None or tick is None or not self.balance:
            return None
        price = tick.ask if side > 0 else tick.bid
        try:
            per_lot = calc(mt5.ORDER_TYPE_BUY if side > 0 else mt5.ORDER_TYPE_SELL, symbol, 1.0, price)
        except Exception:  # noqa: BLE001  (old terminal / no price)
            return None
        if not per_lot or per_lot <= 0:
            return None
        from risk_manager import volume_floor
        step = info.volume_step or 0.01
        lot = math.floor(self.balance * percent / 100 / per_lot / step + 1e-9) * step
        lot = volume_floor(lot, step)
        return lot if lot >= info.volume_min - 1e-9 else 0.0

    # ---------- positions and orders ----------
    def positions(self, magic):
        rows = self._mt5().positions_get()
        if rows is None:
            return None
        return [p for p in rows if getattr(p, "magic", 0) == magic]

    def all_positions(self):
        """8 Dec: all positions in the account (the AI bot's and Telegram's too), for the limit on related markets."""
        rows = self._mt5().positions_get()
        return None if rows is None else list(rows)

    def open(self, symbol, side, lot, sl_dist, tp_dist, magic, comment):
        if not self._active_demo():
            return {"status": "rejected", "text": "The city sends orders only to the active demo account"}
        from trading_core import send_order
        return send_order(symbol, side, lot, sl_dist, tp_dist, dry_run=False, deviation=config.DEVIATION_POINTS,
                          magic=magic, comment=comment[:31], log=log,
                          expected_identity=(self.login, self.server), expected_kind="demo")

    def close(self, pos, comment):
        """Closes a position at the market price. {'status': 'done'|'error', 'price', 'text'}."""
        if not self._active_demo():
            return {"status": "error", "text": "The city closes positions only in the active demo account"}
        mt5 = self._mt5()
        from trading_core import pick_filling_mode
        info, tick = mt5.symbol_info(pos.symbol), mt5.symbol_info_tick(pos.symbol)
        if info is None or tick is None:
            return {"status": "error", "text": f"no price for {pos.symbol}"}
        buy = pos.type == mt5.POSITION_TYPE_BUY
        req = {"action": mt5.TRADE_ACTION_DEAL, "symbol": pos.symbol, "volume": float(pos.volume),
               "type": mt5.ORDER_TYPE_SELL if buy else mt5.ORDER_TYPE_BUY, "position": pos.ticket,
               "price": tick.bid if buy else tick.ask, "deviation": config.DEVIATION_POINTS, "magic": pos.magic,
               "comment": comment[:31], "type_time": mt5.ORDER_TIME_GTC, "type_filling": pick_filling_mode(info)}
        if not self._active_demo():
            return {"status": "error", "text": "the active MT5 account changed; the closing was refused"}
        res = mt5.order_send(req)
        if res is None or res.retcode not in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_DONE_PARTIAL):
            code = getattr(res, "retcode", None)
            return {"status": "error", "text": f"the closing failed ({code}: {getattr(res, 'comment', '')})"}
        return {"status": "done", "price": float(res.price or req["price"]), "text": "closed"}

    def closed_trades(self, magic, since_ts):
        """The robot's closed trades since since_ts (UTC): [{position, time, profit, price, reason}]."""
        mt5 = self._mt5()
        off = self.server_offset()
        lo = int(since_ts) + off
        deals = mt5.history_deals_get(lo - 2 * 86400, int(self.now()) + off + 2 * 86400)
        if deals is None:
            return None
        out = []
        for d in deals:
            if d.magic != magic or d.time < lo or d.entry not in (1, 3):  # 1 = OUT, 3 = OUT_BY
                continue
            out.append({"position": d.position_id, "time": int(d.time) - off, "price": float(d.price),
                        "profit": float(d.profit) + float(d.commission) + float(d.swap) + float(getattr(d, "fee", 0)),
                        "reason": int(getattr(d, "reason", 0)), "comment": getattr(d, "comment", "")})
        return out

    def entry_cost(self, position_id):
        """The commission at opening (for the position's exact profit)."""
        deals = self._mt5().history_deals_get(position=position_id) or ()
        return sum(float(d.commission) for d in deals if d.entry == 0)
