"""
Градът (city_bot.py) през цял симулиран ден на борсата: фалшив MT5 (злато, 1-мин свещи)
и фалшив сървър на Alpaca (акции, опции, поръчки, позиции) и на Yahoo (данни без ключове).
Часовникът е симулиран: денят минава за секунди.
"""
import csv
import json
import math
import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock
from datetime import date, datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.join(HERE, "fake"), os.path.dirname(HERE)]

import MetaTrader5 as fake  # noqa: E402

import city_bot  # noqa: E402
import config  # noqa: E402
import scalp_brokers  # noqa: E402
import scalp_strategies as ss  # noqa: E402

DAY = date(2026, 11, 30)                 # понеделник, нормална сесия 14:30-21:00 UTC
SESSION = ss.session_for(DAY)
SERVER_OFFSET = 7200                     # брокерът: UTC+2
KEY_ID, SECRET = "PKTESTKEY1234567890AB", "secretsecretsecretsecretsecret1234567890"
CLOCK = [SESSION.open_ts - 3600]


def underlying_price(sym, t):
    x = (t - SESSION.open_ts) / 60.0
    if sym == "QQQ":
        return 500 + 2.2 * math.sin(x / 9.0) + 0.02 * x
    if sym == "SPY":
        return 600 + 1.8 * math.sin(x / 13.0 + 1.0)
    # IWM: тих диапазон в първите 15 мин, после силен тренд нагоре (пробив)
    return 230 + (0.15 * math.sin(x) if x < 15 else 0.25 + 0.05 * (x - 15))


def gold_price(t):
    x = (t - SESSION.open_ts) / 60.0
    return 2650 + 4.0 * math.sin(x / 11.0) + 1.5 * math.sin(x / 3.1)


def index_price(t):
    x = (t - SESSION.open_ts) / 60.0
    return 21000 + 32.0 * math.sin(x / 11.0) + 12.0 * math.sin(x / 3.1)


def add_index(trade_mode):
    """USTEC при брокера (като на MetaQuotes-Demo: цени има, а търговията може да е спряна)."""
    from types import SimpleNamespace
    fake.SYMBOLS["USTEC"] = SimpleNamespace(
        name="USTEC", digits=2, point=0.01, trade_tick_size=0.01, trade_tick_value=0.01, trade_tick_value_loss=0.01,
        trade_contract_size=1.0,
        trade_tick_value_profit=0.01, volume_min=0.1, volume_max=100.0, volume_step=0.1, filling_mode=2, visible=True,
        spread=150, trade_mode=trade_mode)
    times = list(range(SESSION.open_ts - 6 * 3600, SESSION.close_ts + 3600, 60))
    fake.M1_RATES["USTEC"] = fake.make_m1([t + SERVER_OFFSET for t in times], [index_price(t + 60) for t in times],
                                          rng=6.0)


def session_minutes(start_ts, end_ts):
    """Минутите на сесиите (за данните на акциите) между start и end."""
    out = []
    d = datetime.fromtimestamp(start_ts, tz=timezone.utc).date() - timedelta(days=1)
    while True:
        s = ss.session_for(d)
        if s.trading:
            t = max(s.open_ts, start_ts // 60 * 60)
            while t < min(s.close_ts, end_ts):
                out.append(t)
                t += 60
        if s.open_ts and s.open_ts > end_ts or d > datetime.fromtimestamp(end_ts, tz=timezone.utc).date():
            break
        d += timedelta(days=1)
    return sorted(set(out))


class FakeBroker:
    """Състоянието на фалшивия Alpaca: поръчки и позиции в опции."""

    def __init__(self):
        self.orders, self.positions, self.n = {}, {}, 0
        self.lock = threading.Lock()
        self.requests = []

    def quote(self, sym):
        root, exp, kind, strike = ss.parse_occ(sym)
        spot = underlying_price(root, CLOCK[0])
        theo = ss.bs_price(kind, spot, strike, ss.years_to_expiry(CLOCK[0], exp), 0.22)
        return round(max(0.01, theo * 0.99), 2), round(max(0.02, theo * 1.01), 2)

    def order(self, sym, qty, side, price):
        with self.lock:
            self.n += 1
            oid = f"o{self.n}"
            self.orders[oid] = {"id": oid, "symbol": sym, "qty": str(qty), "side": side, "status": "filled",
                                "filled_qty": str(qty), "filled_avg_price": f"{price:.2f}"}
            p = self.positions.get(sym)
            held, avg = (int(p["qty"]), float(p["avg_entry_price"])) if p else (0, 0.0)
            if side == "buy":  # като в Alpaca: еднаквите договори са една позиция със средна цена
                n = held + qty
                self.positions[sym] = {"symbol": sym, "qty": str(n), "avg_entry_price": f"{(avg * held + price * qty) / n:.4f}",
                                       "asset_class": "us_option"}
            elif held - qty > 0:
                p["qty"] = str(held - qty)
            else:
                self.positions.pop(sym, None)
            return self.orders[oid]


BROKER = FakeBroker()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, data):
        body = json.dumps(data).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        return self.headers.get("APCA-API-KEY-ID") == KEY_ID and self.headers.get("APCA-API-SECRET-KEY") == SECRET

    def do_GET(self):
        u = urlsplit(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        BROKER.requests.append(("GET", u.path))
        now = CLOCK[0]
        if u.path.startswith("/yahoo/"):
            sym = u.path.rsplit("/", 1)[1]
            days = 5 if q.get("range") == "5d" else 1
            mins = session_minutes(now - days * 86400, now + 60)  # с текущата (незатворена) минута
            mins = [t for t in mins if t <= now]
            return self._send(200, {"chart": {"result": [{"timestamp": mins, "indicators": {"quote": [{
                "open": [underlying_price(sym, t) for t in mins], "high": [underlying_price(sym, t) + 0.05 for t in mins],
                "low": [underlying_price(sym, t) - 0.05 for t in mins],
                "close": [underlying_price(sym, min(t + 60, now)) for t in mins],
                "volume": [1000 for _ in mins]}]}}]}})
        if not self._auth():
            return self._send(401, {"message": "unauthorized"})
        if u.path == "/v2/account":
            return self._send(200, {"status": "ACTIVE", "equity": "100000", "last_equity": "100000", "currency": "USD"})
        if u.path == "/v2/calendar":
            out = []
            d = date.fromisoformat(q["start"])
            while d <= date.fromisoformat(q["end"]):
                s = ss.session_for(d)
                if s.trading:
                    out.append({"date": d.isoformat(), "open": "09:30", "close": "13:00" if s.early else "16:00"})
                d += timedelta(days=1)
            return self._send(200, out)
        if u.path == "/v2/stocks/bars":
            start = int(datetime.strptime(q["start"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp())
            bars = {}
            for sym in q["symbols"].split(","):
                rows = []
                for t in session_minutes(max(start, now - 3 * 86400), now):
                    if t + 60 > now:
                        continue
                    o, c = underlying_price(sym, t), underlying_price(sym, t + 60)
                    rows.append({"t": datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                                 "o": o, "h": max(o, c) + 0.02, "l": min(o, c) - 0.02, "c": c, "v": 1000})
                bars[sym] = rows
            return self._send(200, {"bars": bars, "next_page_token": None})
        if u.path == "/v2/options/contracts":
            out = []
            lo, hi = float(q["strike_price_gte"]), float(q["strike_price_lte"])
            d = date.fromisoformat(q["expiration_date_gte"])
            while d <= date.fromisoformat(q["expiration_date_lte"]):
                if ss.session_for(d).trading:
                    for k in range(math.ceil(lo), math.floor(hi) + 1):
                        kind = "C" if q["type"] == "call" else "P"
                        out.append({"symbol": ss.occ_symbol(q["underlying_symbols"], d, kind, k),
                                    "expiration_date": d.isoformat(), "strike_price": str(k), "type": q["type"],
                                    "tradable": True})
                d += timedelta(days=1)
            return self._send(200, {"option_contracts": out, "next_page_token": None})
        if u.path == "/v1beta1/options/quotes/latest":
            sym = q["symbols"]
            bid, ask = BROKER.quote(sym)
            return self._send(200, {"quotes": {sym: {"bp": bid, "ap": ask}}})
        if u.path.startswith("/v2/orders/"):
            return self._send(200, BROKER.orders[u.path.rsplit("/", 1)[1]])
        if u.path == "/v2/positions":
            out = []
            for sym, p in BROKER.positions.items():
                bid, _ = BROKER.quote(sym)
                pl = (bid - float(p["avg_entry_price"])) * 100 * int(p["qty"])
                out.append({**p, "current_price": f"{bid:.2f}", "unrealized_pl": f"{pl:.2f}"})
            return self._send(200, out)
        return self._send(404, {"message": u.path})

    def do_POST(self):
        if not self._auth():
            return self._send(401, {"message": "unauthorized"})
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        BROKER.requests.append(("POST", body))
        _, ask = BROKER.quote(body["symbol"])
        limit = float(body.get("limit_price") or ask)
        if limit + 1e-9 < ask:  # лимитът под ask: не се изпълнява
            BROKER.n += 1
            oid = f"o{BROKER.n}"
            BROKER.orders[oid] = {"id": oid, "status": "new", "filled_qty": "0"}
            return self._send(200, BROKER.orders[oid])
        return self._send(200, BROKER.order(body["symbol"], int(body["qty"]), body["side"], ask))

    def do_DELETE(self):
        u = urlsplit(self.path)
        if u.path.startswith("/v2/positions/"):
            sym = u.path.rsplit("/", 1)[1]
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            BROKER.requests.append(("DELETE", {"symbol": sym, **q}))
            p = BROKER.positions.get(sym)
            if p is None:
                return self._send(404, {"message": f"position not found: {sym}"})
            qty = int(float(q.get("qty") or p["qty"]))  # без qty Alpaca продава цялата позиция
            if qty > int(p["qty"]):
                return self._send(403, {"message": f"insufficient qty available for order (requested: {qty}, "
                                                   f"available: {p['qty']})"})
            bid, _ = BROKER.quote(sym)
            return self._send(200, BROKER.order(sym, qty, "sell", bid))
        if u.path.startswith("/v2/orders/"):
            o = BROKER.orders.get(u.path.rsplit("/", 1)[1])
            if o:
                o["status"] = "canceled"
            return self._send(204, {})
        return self._send(404, {})


class CityDay(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.url = f"http://127.0.0.1:{cls.srv.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()

    # Обичайните лимити на роботите. config.py ги вдига само на EVENING_PUSH_DAY (03.12 вечерта);
    # тестовете проверяват поведението с обичайните, независимо от датата, на която се пускат.
    USUAL_LIMITS = dict(CITY_RISK_PERCENT=0.25, CITY_GOAL_PERCENT=0.30, CITY_MAX_LOSS_PERCENT=0.50,
                        CITY_TOTAL_MAX_LOSS_PERCENT=2.0, CITY_MAX_TRADES=6, CITY_OPTION_BUDGET_PERCENT=2.0,
                        CITY_OPTION_GOAL_PERCENT=0.5, CITY_OPTION_MAX_LOSS_PERCENT=0.8,
                        CITY_ALLOW_SIMULATION=True, CITY_ALLOW_PAPER_OPTIONS=True,
                        CITY_GOLD_ASIA=False,  # азиатската сесия има свои тестове (test_gold_trades_the_asian_session)
                        CITY_SESSION_TARGET_USD=0, CITY_SESSION_MAX_LOSS_USD=0,  # целта на сесията: свои тестове
                        # 08.12: лимитът за свързани пазари, Лондон, новините и спирачката - свои тестове
                        # (test_forest_0812.py); тук роботите се проверяват поотделно, както досега.
                        CITY_GROUP_MAX_SAME=0, CITY_GROUP_BLOCK_OPPOSITE=False, CITY_LONDON=False,
                        NEWS_GUARD=False, BRAKE_DRAWDOWN_PERCENT=0, REPORTS_ENABLED=False,
                        # 24.12: в config.py списъкът е празен (само симулация). Тук се проверяват и истинските
                        # поръчки към (фалшивото) демо, затова роботите от config.py са разрешени изрично.
                        CITY_LIVE_ALLOWLIST=["".join(c if c.isalnum() else "-" for c in w["name"].lower()).strip("-")
                                             for w in config.CITY_WORKERS] + ["nas100-vwap"])

    # До 04.12 роботът за Nasdaq търгуваше USTEC (спрян в MetaQuotes-Demo). Тестовете за спрян символ го ползват.
    INDEX_ROBOT = {"name": "NAS100 VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260834, "optional": True,
                   "symbols": ["NAS100", "US100", "USTEC", "NDX100", "NQ100", "USTECH"]}

    def with_index_robot(self):
        ws = [w for w in config.CITY_WORKERS if w.get("magic") != self.INDEX_ROBOT["magic"]] + [self.INDEX_ROBOT]
        patch = mock.patch.object(config, "CITY_WORKERS", ws)
        patch.start()
        self.addCleanup(patch.stop)

    def setUp(self):
        limits = mock.patch.multiple(config, **self.USUAL_LIMITS)
        limits.start()
        self.addCleanup(limits.stop)
        self.tmp = tempfile.mkdtemp()
        self.saved = {k: getattr(config, k) for k in ("LOG_DIR", "ENV_FILE", "STOP_FILE")}
        config.LOG_DIR = self.tmp
        config.ENV_FILE = os.path.join(self.tmp, ".env")
        config.STOP_FILE = os.path.join(self.tmp, "STOP")
        config.NEWS_FETCH = False  # 08.12: тестовете не теглят календара с новините от интернет
        self.desk = os.path.join(self.tmp, "Desktop")  # работният плот на теста (файлът "alpaca" с ключовете)
        os.makedirs(self.desk)
        config.ALPACA_KEYS_SEARCH = [self.desk]
        for name in ("STATE_FILE", "CITY_FILE", "DAYS_FILE", "TRADES_FILE", "CONTROL_FILE", "LOG_FILE", "MARKETS_FILE",
                     "FIX_FILE"):
            setattr(city_bot, name, os.path.join(self.tmp, os.path.basename(getattr(city_bot, name))))
        os.environ["ALPACA_TRADE_URL"] = os.environ["ALPACA_DATA_URL"] = self.url
        self.yahoo = scalp_brokers.YAHOO_URL
        scalp_brokers.YAHOO_URL = self.url + "/yahoo/"
        fake.reset(bid=2649.9, ask=2650.1, server_time=CLOCK[0] + SERVER_OFFSET)
        times = list(range(SESSION.open_ts - 6 * 3600, SESSION.close_ts + 3600, 60))
        fake.M1_RATES["XAUUSD"] = fake.make_m1([t + SERVER_OFFSET for t in times], [gold_price(t + 60) for t in times],
                                               rng=0.8)
        BROKER.orders.clear()
        BROKER.positions.clear()
        BROKER.requests.clear()

    def tearDown(self):
        for k, v in self.saved.items():
            setattr(config, k, v)
        config.__dict__.pop("ALPACA_KEYS_SEARCH", None)
        scalp_brokers.YAHOO_URL = self.yahoo
        for k in ("ALPACA_TRADE_URL", "ALPACA_DATA_URL"):
            os.environ.pop(k, None)
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_day(self, engine, start, end, step=30):
        for t in range(start, end, step):
            CLOCK[0] = t
            g = gold_price(t)
            fake.set_tick(round(g - 0.1, 2), round(g + 0.1, 2), server_time=t + SERVER_OFFSET)
            fake.mark_positions()
            engine.step()

    def engine(self):
        return city_bot.CityEngine(now_fn=lambda: CLOCK[0], mt5_spec={"mode": "live", "terminal": None})

    def test_full_day_with_keys(self):
        with open(config.ENV_FILE, "w") as f:
            f.write(f"ALPACA_API_KEY_ID={KEY_ID}\nALPACA_API_SECRET_KEY={SECRET}\nALPACA_PAPER=true\n")
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 1800, SESSION.close_ts + 600)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        ws = {w["name"]: w for w in snap["workers"]}
        self.assertNotIn("SILVER VWAP", ws)  # брокерът (фалшивият) няма сребро и EURUSD: роботите не се показват
        self.assertNotIn("EURUSD ORB", ws)
        self.assertEqual(snap["brokers"]["alpaca"]["state"], "ok")
        self.assertEqual(snap["brokers"]["mt5"]["mode"], "live")
        self.assertEqual(snap["brokers"]["data"]["source"], "alpaca")
        # сделки и при двата брокера
        mt5_trades = sum(ws[n]["trades"] for n in ("GOLD VWAP", "GOLD TREND", "GOLD ORB"))
        opt_trades = sum(ws[n]["trades"] for n in ("QQQ OG", "QQQ TREND", "QQQ ORB", "SPY", "IWM"))
        self.assertGreater(mt5_trades, 0, {n: ws[n]["thoughts"][-3:] for n in ws})
        self.assertGreater(opt_trades, 0, {n: ws[n]["thoughts"][-3:] for n in ws})
        # MT5: истински (фалшиви) поръчки с magic на робота; накрая нищо отворено
        magics = {r.get("magic") for r in fake.SENT}
        self.assertTrue(magics <= set(config.CITY_MAGICS), magics)
        self.assertEqual([p for p in fake.POSITIONS if p.magic in config.CITY_MAGICS], [])
        # 04.12: всяка истинска сделка е описана (какво, защо влезе, как излезе, къде)
        real = [h for w in snap["workers"] for h in w["history"]]
        self.assertTrue(real and all(h.get("desc") and " · in: " in h["desc"] for h in real))
        self.assertTrue(any("MT5 demo" in h["desc"] for h in real) and any("Alpaca paper" in h["desc"] for h in real))
        self.assertFalse(any("TEST" in h["desc"] for h in real))
        # опции: купени и продадени в Alpaca, нищо отворено след затварянето
        posts = [b for m, b in BROKER.requests if m == "POST"]
        self.assertTrue(any(b["side"] == "buy" for b in posts))
        self.assertEqual(BROKER.positions, {})
        for w in snap["workers"]:
            self.assertIsNone(w["position"], w["name"])
            self.assertLessEqual(w["trades"], config.CITY_MAX_TRADES)
            if w["clocked_out"] == "goal":
                self.assertGreaterEqual(w["realized"], w["goal"])
        # IWM пробива нагоре след 9:45: ORB купува call
        iwm = ws["IWM"]["history"]
        self.assertTrue(iwm and iwm[0]["side"] == 1 and iwm[0]["opened"] >= SESSION.open_ts + 15 * 60, iwm)
        # файловете
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual(rows[0], city_bot.TRADE_HEADER)
        self.assertEqual(len(rows) - 1, mt5_trades + opt_trades)
        days = json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]
        self.assertEqual(days[-1]["date"], DAY.isoformat())
        self.assertEqual(days[-1]["trades"], mt5_trades + opt_trades)
        self.assertAlmostEqual(days[-1]["pnl"], snap["totals"]["pnl"], places=1)
        self.assertEqual(snap["market"]["state"], "after")
        self.assertTrue(snap["events"])
        # рестарт: състоянието се зарежда, нови сделки няма след затварянето
        eng2 = self.engine()
        self.assertEqual({w.id: w.trades for w in eng2.workers}, {w.id: w.trades for w in eng.workers})

    def test_no_keys_simulates_options_with_yahoo(self):
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 3 * 3600, step=60)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["brokers"]["alpaca"]["state"], "no_keys")
        self.assertEqual(snap["brokers"]["data"]["source"], "yahoo")
        opts = [w for w in snap["workers"] if w["broker"] == "options"]
        self.assertTrue(all(w["mode"] == "sim" for w in opts))
        self.assertGreater(sum(w["test"]["trades"] for w in opts) + sum(1 for w in opts if w["position"]), 0,
                           [w["thoughts"][-2:] for w in opts])
        self.assertEqual(sum(w["trades"] for w in opts), 0)  # без ключове: само ТЕСТ, нищо истинско
        self.assertEqual([b for m, b in BROKER.requests if m == "POST"], [])  # без ключове - без поръчки

    def test_algo_trading_off_simulates_mt5(self):
        fake.TERMINAL.trade_allowed = False
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 2 * 3600, step=60)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["brokers"]["mt5"]["mode"], "sim")
        self.assertIn("Algo Trading", snap["brokers"]["mt5"]["mode_reason"])
        self.assertEqual(fake.SENT, [])
        gold = [w for w in snap["workers"] if w["broker"] == "mt5"]
        # 04.12: симулираните сделки са ТЕСТ: отделно, не са в резултата и в сметката
        self.assertGreater(sum(w["test"]["trades"] for w in gold) + sum(1 for w in gold if w["position"]), 0)
        self.assertEqual((sum(w["trades"] for w in gold), sum(w["pnl"] for w in gold)), (0, 0))
        self.assertEqual((snap["totals"]["trades"], snap["totals"]["pnl"]), (0, 0))
        self.assertEqual(snap["test_totals"]["trades"], sum(w["test"]["trades"] for w in snap["workers"]))
        self.assertTrue(all(w["position"]["test"] for w in gold if w["position"]))
        self.assertTrue(all(h["kind"] == "mt5sim" and "TEST" in h["desc"] for w in gold for h in w["test"]["history"]))

    def test_pause_from_phone_and_goal_clock_out(self):
        with open(city_bot.CONTROL_FILE, "w") as f:
            json.dump({"paused": ["gold-vwap", "gold-trend", "gold-orb"]}, f)
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 300, SESSION.open_ts + 3 * 3600, step=60)
        self.assertEqual(fake.SENT, [])
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        st = {w["id"]: w["status"] for w in snap["workers"]}
        self.assertEqual(st["gold-vwap"], "off")
        # цел: един робот с цел 1 USD приключва след първата печеливша сделка
        w = eng.workers[0]
        w.realized, w.clocked_out = 0.0, None
        self.assertTrue(w.live)
        config.CITY_GOAL_PERCENT, saved = 0.001, config.CITY_GOAL_PERCENT
        try:
            # 03.12 в 19:57: симулирана печалба (докато Algo Trading е изключен) не спира робот на живо
            w.pos = {"kind": "mt5sim", "symbol": "XAUUSD", "side": 1, "lot": 1, "entry": 1.0, "opened": CLOCK[0]}
            w.book(CLOCK[0], 2.0, 100.0, "tp")
            self.assertIsNone(w.clocked_out)
            self.assertEqual((w.realized, w.test["pnl"], w.verdict_pnl()), (0.0, 100.0, 0.0))  # тестът е отделно
            w.pos = {"kind": "mt5", "symbol": "XAUUSD", "side": 1, "lot": 1, "entry": 1.0, "opened": CLOCK[0]}
            w.book(CLOCK[0], 2.0, 100.0, "tp")
        finally:
            config.CITY_GOAL_PERCENT = saved
        self.assertEqual(w.clocked_out, "goal")
        self.assertIn("clocking out", w.thoughts[-1]["text"].lower())
        # 03.12 вечерта: целта е вдигната след като роботът е приключил -> връща се на работа
        w.pos = None
        self.assertTrue(w.recheck_clock_out(CLOCK[0]))
        self.assertIsNone(w.clocked_out)
        self.assertIn("back to work", w.thoughts[-1]["text"])
        # с цел, която резултатът още стига, остава приключил
        w.clocked_out = "goal"
        config.CITY_GOAL_PERCENT, saved = 0.001, config.CITY_GOAL_PERCENT
        try:
            self.assertFalse(w.recheck_clock_out(CLOCK[0]))
        finally:
            config.CITY_GOAL_PERCENT = saved
        self.assertEqual(w.clocked_out, "goal")

    # ---------- изходи: заключена печалба, прекъсване, поправка на стари сделки ----------
    def gold_pos(self, t, side=1, **kw):
        bid = round(gold_price(t) - 0.1, 2)
        entry = bid + 0.2 if side > 0 else bid
        p = {"kind": "mt5sim", "symbol": "XAUUSD", "side": side, "lot": 0.1, "entry": entry, "opened": t,
             "sl": entry - side * 30, "tp": entry + side * 30, "mpp": 100.0, "atr": 2.0, "spread": 0.2,
             "best": entry, "seen": t, "now": entry, "pnl": 0.0, "u_entry": entry}
        p.update(kw)
        return p

    def test_profit_lock_mt5sim(self):
        fake.TERMINAL.trade_allowed = False
        eng = self.engine()
        t = SESSION.open_ts + 3600
        self.run_day(eng, t - 120, t, step=60)
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        w.pos, w.clocked_out, w.trades = self.gold_pos(t, entry=2650.0, sl=2645.0, tp=2660.0), None, 0
        clock = ss.market_clock(t)
        fake.set_tick(2652.5, 2652.7, server_time=t + SERVER_OFFSET)
        w.manage_mt5sim(t, clock, False)
        self.assertAlmostEqual(w.pos["lock"], 2650.5)  # +1 ATR: стопът е над входа
        fake.set_tick(2650.4, 2650.6, server_time=t + 30 + SERVER_OFFSET)
        w.manage_mt5sim(t + 30, clock, False)
        self.assertIsNone(w.pos)
        h = w.test_history[-1]  # симулацията е ТЕСТ: отделно от истинските сделки
        self.assertEqual(w.history, [])
        self.assertEqual(h["why"], "lock")
        self.assertAlmostEqual(h["pnl"], 4.0)
        self.assertEqual(w.thoughts[-1]["text"], "TEST profit locked +$4")

    def test_one_bar_back_is_not_an_exit(self):
        """Една 1-мин свещ обратно през нивото вече не затваря сделката (беше 11 от 17 загуби)."""
        r = ss.Reading(atr=1.0, closes=[101.0, 101.2, 99.6], levels=[100.0] * 3, level=100.0, close=99.6)
        self.assertTrue(ss.invalidated(r, 1, 0.10))  # старото правило
        self.assertFalse(ss.setup_faded(r, 1, buffer_atr=0.25, bars_needed=3))
        eng = self.engine()
        w = eng.workers[0]
        w.reading = r
        t = SESSION.open_ts + 3600
        w.pos = self.gold_pos(t - 120)
        self.assertIsNone(w.exit_reason(t, ss.market_clock(t), True))  # под 5 мин в сделката
        w.reading = ss.Reading(atr=1.0, closes=[99.6, 99.5, 99.4], levels=[100.0] * 3, level=100.0)
        self.assertIsNone(w.exit_reason(t, ss.market_clock(t), True))
        self.assertEqual(w.exit_reason(t + 300, ss.market_clock(t + 300), True), "invalid")

    def test_outage_catch_up_books_on_the_bars(self):
        """Компютърът е изключен 3 часа: сделката се затваря там, където щеше, а не по цената при събуждане."""
        fake.TERMINAL.trade_allowed = False
        t_open = SESSION.open_ts + 3600
        t_wake = t_open + 3 * 3600
        eng = self.engine()
        g = next(w for w in eng.workers if w.name == "GOLD VWAP")
        g.pos = self.gold_pos(t_open, side=1)
        g.pos.update(tp=g.pos["entry"] + 1.5, sl=g.pos["entry"] - 40)
        q = next(w for w in eng.workers if w.name == "QQQ OG")
        spot = underlying_price("QQQ", t_open)
        exp = ss.next_trading_day(DAY, 1)
        ask = round(ss.bs_price("C", spot, round(spot), ss.years_to_expiry(t_open, exp), 0.22) * 1.02 + 0.01, 2)
        q.pos = {"kind": "optsim", "contract": ss.occ_symbol("QQQ", exp, "C", round(spot)), "side": 1, "qty": 5,
                 "entry": ask, "opened": t_open, "strike": float(round(spot)), "expiry": exp.isoformat(), "sigma": 0.22,
                 "now": ask, "pnl": 0.0, "spot": spot, "state": "open", "u_entry": spot, "best_ret": 0.0,
                 "seen": t_open}
        CLOCK[0] = t_wake
        fake.set_tick(round(gold_price(t_wake) - 0.1, 2), round(gold_price(t_wake) + 0.1, 2),
                      server_time=t_wake + SERVER_OFFSET)
        eng.step()
        for w in (g, q):
            self.assertIsNone(w.pos, w.name)
            h = w.test_history[-1]  # симулираните позиции са ТЕСТ
            self.assertLessEqual(h["t"], t_open + 46 * 60, (w.name, h))  # най-късно изходът по време (45 мин)
            self.assertGreater(h["t"], t_open)
        self.assertEqual(g.test_history[-1]["why"], "tp")
        self.assertAlmostEqual(g.test_history[-1]["exit"], g.test_history[-1]["entry"] + 1.5)
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual(len(rows), 3)

    def test_outage_waits_for_bars(self):
        """Без свещи за пропуснатото време позицията не се затваря по днешната цена (чака до 3 мин)."""
        fake.TERMINAL.trade_allowed = False
        t_open = SESSION.open_ts + 3600
        eng = self.engine()
        g = next(w for w in eng.workers if w.name == "GOLD VWAP")
        g.pos = self.gold_pos(t_open, side=1)
        saved = fake.M1_RATES.pop("XAUUSD")
        try:
            CLOCK[0] = t_open + 3 * 3600
            fake.set_tick(2700.0, 2700.2, server_time=CLOCK[0] + SERVER_OFFSET)
            eng.step()
            self.assertIsNotNone(g.pos)
            self.assertEqual(g.history, [])
        finally:
            fake.M1_RATES["XAUUSD"] = saved

    def test_legacy_gap_trade_repaired(self):
        """Сделка, затворена от старата версия 5 часа след входа по цената при събуждане, се
        преизчислява по свещите: в историята, в city_trades.csv и в city_days.json."""
        fake.TERMINAL.trade_allowed = False
        t_open, t_book = SESSION.open_ts + 3600 + 4, SESSION.open_ts + 6 * 3600 + 23
        eng = self.engine()
        CLOCK[0] = t_book
        eng.day = DAY
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        w.reset_day(DAY)
        entry = round(gold_price(t_open) - 0.1, 2)  # SELL на bid
        bogus_exit = round(gold_price(t_book) + 0.1, 2)
        bogus = round((bogus_exit - entry) * -1 * 100 * 0.42, 2)
        p = {"kind": "mt5sim", "symbol": "XAUUSD", "side": -1, "lot": 0.42, "opened": t_open, "entry": entry}
        w.history = [{"t": t_book, "opened": t_open, "side": -1, "pnl": bogus, "why": "sl", "entry": entry,
                      "exit": bogus_exit, "ret": None, "instrument": "XAUUSD"}]
        w.realized, w.trades = bogus, 1
        w.wins, w.losses = (1, 0) if bogus > 0 else (0, 1)
        eng.events.append({"t": t_open, "text": "GOLD VWAP: SELL XAUUSD", "kind": "open", "worker": w.id})
        eng.record_trade(w, p, bogus_exit, bogus, None, "sl", t_book)
        eng.save_state()
        eng2 = self.engine()
        CLOCK[0] = t_book + 120
        fake.set_tick(round(gold_price(CLOCK[0]) - 0.1, 2), round(gold_price(CLOCK[0]) + 0.1, 2),
                      server_time=CLOCK[0] + SERVER_OFFSET)
        eng2.step()
        w2 = next(x for x in eng2.workers if x.name == "GOLD VWAP")
        h = w2.history[0]
        self.assertTrue(h.get("fixed") is True, h)
        self.assertLessEqual(h["t"], t_open + 46 * 60)
        self.assertNotAlmostEqual(h["pnl"], bogus, places=0)
        self.assertAlmostEqual(w2.realized, h["pnl"])
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual(len(rows), 2)
        self.assertAlmostEqual(float(rows[1][12]), h["pnl"], places=2)
        self.assertIn("след прекъсване", rows[1][14])
        days = json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]
        self.assertAlmostEqual(days[-1]["workers"]["gold-vwap"]["pnl"], h["pnl"], places=2)
        # втори път не се пипа
        eng3 = self.engine()
        eng3.step()
        self.assertEqual(next(x for x in eng3.workers if x.name == "GOLD VWAP").history[0]["pnl"], h["pnl"])
        # city_fix.json (идва с обновяване): сделката се връща към записаното и се преизчислява отново
        eng3.save_state()
        key = datetime.fromtimestamp(t_book).strftime("%Y-%m-%d %H:%M:%S")
        with open(city_bot.FIX_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "trades": [{"worker": "gold-vwap", "opened": t_open, "t": t_book, "exit": bogus_exit,
                                                 "pnl": bogus, "why": "sl", "ret": None, "clocked_out": None,
                                                 "csv": [key, bogus_exit, bogus, "", "стоп (SL)"]}]}, f)
        eng4 = self.engine()
        w4 = next(x for x in eng4.workers if x.name == "GOLD VWAP")
        self.assertNotIn("fixed", w4.history[0])
        self.assertAlmostEqual(w4.realized, bogus)
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual((rows[1][10], rows[1][14]), (key, "стоп (SL)"))
        self.assertTrue(os.path.exists(city_bot.FIX_FILE + ".done") and not os.path.exists(city_bot.FIX_FILE))
        eng4.step()
        self.assertIs(w4.history[0].get("fixed"), True)
        self.assertAlmostEqual(w4.history[0]["pnl"], h["pnl"])

    def test_gold_trades_the_asian_session(self):
        """04.12: златните роботи търгуват и от Токио (09:00) до Хонконг (16:00); опциите спят."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        asia = ss.asia_session(DAY + timedelta(days=1))  # вторник 01.12, 00:00-08:00 UTC
        times = list(range(asia.open_ts - 6 * 3600, asia.close_ts + 3600, 60))
        fake.M1_RATES["XAUUSD"] = fake.make_m1([t + SERVER_OFFSET for t in times], [gold_price(t + 60) for t in times],
                                               rng=0.8)
        CLOCK[0] = asia.open_ts - 3600
        eng = self.engine()
        self.run_day(eng, asia.open_ts - 1800, asia.close_ts + 600)
        gold = [w for w in eng.workers if w.asia and not w.missing]  # среброто: фалшивият брокер го няма
        self.assertEqual(sorted(w.name for w in gold), ["GOLD ORB", "GOLD VWAP"])  # 08.12: GOLD TREND - само Ню Йорк
        self.assertGreater(sum(w.trades for w in gold), 0, {w.name: list(w.thoughts)[-4:] for w in gold})
        for w in gold:
            self.assertIsNone(w.pos)
            for h in w.history:
                self.assertTrue(asia.open_ts <= h["opened"] < asia.close_ts, h)
                self.assertLessEqual(h["t"], asia.close_ts, h)  # затворено преди края в Хонконг
        self.assertEqual(sum(w.trades for w in eng.workers if not w.asia), 0)  # опциите чакат Ню Йорк
        magics = {r.get("magic") for r in fake.SENT}
        self.assertTrue(magics and magics <= set(config.CITY_MAGICS), magics)  # истински (фалшиви) поръчки
        self.assertEqual([p for p in fake.POSITIONS if p.magic in config.CITY_MAGICS], [])
        self.assertEqual(eng.day, asia.day)  # денят на града започна с Азия (00:00 UTC)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        ws = {w["name"]: w for w in snap["workers"]}
        self.assertIn(ws["GOLD VWAP"]["status"], ("closed", "clocked_out", "stopped"))
        orb = next(w for w in gold if w.strategy == "orb")
        self.assertTrue(all(str(k).startswith("asia") for k in orb.orb_done), orb.orb_done)

    def test_gold_clock_around_the_asian_session(self):
        """Часът преди Токио (предния ден по UTC) вече е азиатски; после пак Ню Йорк."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        gold = next(w for w in eng.workers if w.asia)
        opt = next(w for w in eng.workers if not w.asia)
        asia = ss.asia_session(DAY + timedelta(days=1))
        for now, state, kind in ((asia.open_ts - 1800, "pre", "asia"), (asia.open_ts + 60, "open", "asia"),
                                 (asia.close_ts + 600, "after", "asia"), (asia.close_ts + 3600, "pre", "us"),
                                 (asia.open_ts - 7200, "after", "us")):
            c = eng.clock_for(gold, now, ss.market_clock(now))
            self.assertEqual((c.state, c.today.kind), (state, kind), now - asia.open_ts)
            self.assertEqual(eng.clock_for(opt, now, ss.market_clock(now)).today.kind, "us")
        saturday = int(datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc).timestamp())
        self.assertIsNone(eng.asia_window(saturday))

    def test_small_trades_win_about_60_usd(self):
        """04.12: много малки сделки. Лотът е такъв, че целта (TP) носи около 60 USD, а рискът по SL
        остава под CITY_RISK_PERCENT."""
        patch = mock.patch.object(config, "CITY_TRADE_TARGET_USD", 60)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 2 * 3600)
        opens = [r for r in fake.SENT if r["symbol"] == "XAUUSD" and not r.get("position")]
        self.assertTrue(opens)
        for r in opens:
            win = r["volume"] * abs(r["tp"] - r["price"]) * 100
            risk = r["volume"] * abs(r["price"] - r["sl"]) * 100
            self.assertLessEqual(win, 60.01, r)
            self.assertGreater(win, 60 - abs(r["tp"] - r["price"]) * 100 * 0.01 - 0.01, r)  # до една стъпка лот
            self.assertLessEqual(risk, 100000 * 0.25 / 100, r)
        self.assertEqual(len(fake.CHECKED), len(opens))  # всяка нова сделка мина теста преди изпращане (затварянето не чака)

    def test_session_goal_locks_the_green(self):
        """04.12: стигне ли сесията целта, отворените сделки се затварят и нови няма до следващата сесия."""
        patch = mock.patch.object(config, "CITY_SESSION_TARGET_USD", 150)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.close_ts + 600)
        self.assertEqual(eng.session_lock, ("goal", f"us:{DAY}"))
        lock_t = min(e["t"] for e in eng.events if e.get("act") == "goal" and "Session goal" in e["text"])
        trades = [h for w in eng.workers for h in w.history]
        self.assertGreaterEqual(sum(h["pnl"] for h in trades), 150 - 60)  # целта (+ отворените в момента)
        self.assertFalse([h for h in trades if h["opened"] > lock_t], "нова сделка след целта")
        self.assertTrue(all(w.pos is None for w in eng.workers))
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual((snap["session"]["locked"], snap["session"]["target"]), ("goal", 150.0))
        # рестарт в същата сесия: заключването остава; новата сесия го маха
        eng.save_state()
        eng2 = self.engine()
        self.assertEqual(eng2.session_lock, ("goal", f"us:{DAY}"))
        nxt = ss.session_for(DAY + timedelta(days=1))
        CLOCK[0] = nxt.open_ts + 60
        eng2.session_guard(CLOCK[0], ss.market_clock(CLOCK[0]))
        self.assertIsNone(eng2.session_lock)

    def test_session_loss_limit_stops_new_trades(self):
        patch = mock.patch.object(config, "CITY_SESSION_MAX_LOSS_USD", 1)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.close_ts + 600)
        trades = sorted((h for w in eng.workers for h in w.history), key=lambda h: h["t"])
        first_red = next((h for h in trades if h["pnl"] < 0), None)
        self.assertIsNotNone(first_red)
        self.assertEqual(eng.session_lock[0], "loss")
        later = [h for h in trades if h["opened"] > first_red["t"] + 60]
        running = 0.0
        for h in trades:  # след като сесията е на минус, нови сделки няма
            if h["opened"] > first_red["t"] + 60 and running <= -1:
                self.fail(f"нова сделка след лимита: {h}")
            running += h["pnl"]
        self.assertLessEqual(len(later), len(trades))

    def test_robot_limited_to_asia_skips_new_york(self):
        """04.12: VWAP роботите губеха в Ню Йорк (проверено върху 5 седмици история): с "sessions": ["asia"]
        роботът търгува само в Азия; в Ню Йорк мълчи, а другите си търгуват."""
        ws = [dict(w, sessions=["asia"]) if w["name"] == "GOLD VWAP" else w for w in config.CITY_WORKERS]
        patch = mock.patch.object(config, "CITY_WORKERS", ws)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        vwap = next(w for w in eng.workers if w.name == "GOLD VWAP")
        self.assertEqual(vwap.sessions, ("asia",))
        self.run_day(eng, SESSION.open_ts - 1800, SESSION.close_ts + 600)
        self.assertEqual(vwap.trades, 0)
        self.assertFalse([h for h in vwap.history + vwap.test_history], "без сделки (и без тестови)")
        self.assertFalse([x for x in vwap.thoughts if "skipped" in str(x)], "мълчи, не пише 'skipped' на всеки сигнал")
        others = [w for w in eng.workers if w.name in ("GOLD TREND", "GOLD ORB")]
        self.assertGreater(sum(w.trades for w in others), 0, {w.name: list(w.thoughts)[-3:] for w in others})
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        st = next(w for w in snap["workers"] if w["name"] == "GOLD VWAP")
        self.assertEqual(st["status_text"], "trades only in the Asian session")
        with mock.patch.object(config, "CITY_GOLD_ASIA", True):
            self.assertTrue(vwap.asia)  # в Азия търгува както досега

    def test_old_state_splits_test_trades_from_real(self):
        """По-стар файл: симулираните сделки бяха в историята и в резултата. При зареждане отиват при
        тестовете, а резултатът, броят и печалбите/загубите остават само за истинските."""
        eng = self.engine()
        w = next(x for x in eng.workers if x.name == "GOLD VWAP")
        st = {"day": DAY.isoformat(), "realized": 150.0, "trades": 3, "wins": 2, "losses": 1, "history": [
            {"t": 1, "opened": 0, "side": 1, "pnl": 100.0, "kind": "mt5", "why": "tp"},
            {"t": 2, "opened": 1, "side": 1, "pnl": 80.0, "kind": "mt5sim", "why": "tp"},
            {"t": 3, "opened": 2, "side": -1, "pnl": -30.0, "kind": "mt5", "why": "sl"}]}
        w.load(st)
        self.assertEqual((w.realized, w.trades, w.wins, w.losses), (70.0, 2, 1, 1))
        self.assertEqual([h["pnl"] for h in w.history], [100.0, -30.0])
        self.assertEqual((w.test["pnl"], w.test["trades"], w.test["wins"]), (80.0, 1, 1))
        self.assertEqual(len(w.test_history), 1)

    def test_margin_cap_keeps_leverage_small(self):
        """Марджинът на една сделка е до CITY_MAX_MARGIN_PERCENT от баланса (малък ливъридж)."""
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 120, SESSION.open_ts - 60)  # MT5 е свързан
        desk = eng.mt5
        # злато 2650, 100 унции, 1:100: 2650 USD марджин на лот; 2% от 100 000 = 2000 -> 0.75 лота
        self.assertAlmostEqual(desk.lot_for_margin("XAUUSD", 1, 2.0), 0.75)
        self.assertIsNone(desk.lot_for_margin("XAUUSD", 1, 0))
        self.assertEqual(desk.lot_for_margin("XAUUSD", 1, 0.002), 0.0)  # под минималния лот: без сделка

    def test_restart_adopts_an_asian_position_with_its_session(self):
        """Рестарт по време на азиатската сесия: поетата позиция пази своя край (16:00 в Хонконг)."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        asia = ss.asia_session(DAY + timedelta(days=1))
        times = list(range(asia.open_ts - 6 * 3600, asia.close_ts + 3600, 60))
        fake.M1_RATES["XAUUSD"] = fake.make_m1([t + SERVER_OFFSET for t in times], [gold_price(t + 60) for t in times],
                                               rng=0.8)
        opened = asia.open_ts + 1800
        g = gold_price(opened)
        fake.set_tick(round(g - 0.1, 2), round(g + 0.1, 2), server_time=opened + SERVER_OFFSET)
        magic = next(w["magic"] for w in config.CITY_WORKERS if w["name"] == "GOLD VWAP")
        fake.order_send({"action": fake.TRADE_ACTION_DEAL, "symbol": "XAUUSD", "volume": 0.1,
                         "type": fake.ORDER_TYPE_BUY, "price": g + 0.1, "sl": g - 20, "tp": g + 20, "magic": magic})
        CLOCK[0] = opened + 60  # преди минималното време в сделката: нищо не я затваря в тази стъпка
        eng = self.engine()
        self.run_day(eng, CLOCK[0], CLOCK[0] + 30)
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        self.assertEqual(w.pos and (w.pos["kind"], w.pos["sess"]), ("mt5", "asia"))
        self.assertEqual(w.flat_ts(w.pos), asia.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)

    def test_asian_trades_do_not_block_the_us_breakout(self):
        """ORB: пробивът, търгуван в Азия, не спира пробива в Ню Йорк същия ден."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        orb = next(w for w in eng.workers if w.asia and w.strategy == "orb")
        orb.orb_done = ["asia1", "asia-1"]
        self.assertNotIn(city_bot.Worker.orb_key(1, "us"), orb.orb_done)
        self.assertIn(city_bot.Worker.orb_key(1, "asia"), orb.orb_done)

    def test_asian_position_is_flattened_at_the_hong_kong_close(self):
        """Позиция от азиатската сесия: краят ѝ е 16:00 в Хонконг, не 16:00 в Ню Йорк."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        w = next(w for w in eng.workers if w.asia and w.strategy == "vwap")
        asia = ss.asia_session(DAY + timedelta(days=1))
        p = {"opened": asia.open_ts + 3600, "sess": "asia", "side": 1}
        self.assertEqual(w.flat_ts(p), asia.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)
        us = {"opened": SESSION.open_ts + 3600, "side": 1}  # без "sess" (и старите записи): Ню Йорк
        self.assertEqual(w.flat_ts(us), SESSION.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)

    def test_city_refuses_non_demo_accounts(self):
        desk = scalp_brokers.Mt5Desk({"mode": "live"}, now_fn=lambda: CLOCK[0])
        fake.ACCOUNT.trade_mode = fake.ACCOUNT_TRADE_MODE_CONTEST
        self.assertFalse(desk.refresh())
        self.assertIn("само на демо", desk.reason)
        result = desk.open("XAUUSD", 1, 0.1, 10.0, 20.0, config.CITY_MAGICS[0], "test")
        self.assertEqual(result["status"], "rejected")
        self.assertEqual(fake.SENT, [])

    def test_demo_unavailable_waits_without_simulation_or_alpaca_orders(self):
        with mock.patch.object(config, "CITY_ALLOW_SIMULATION", False), \
                mock.patch.object(config, "CITY_ALLOW_PAPER_OPTIONS", False):
            fake.TERMINAL.trade_allowed = False
            eng = self.engine()
            self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 2 * 3600, step=60)
            snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(fake.SENT, [])
        self.assertEqual(sum(w["test"]["trades"] for w in snap["workers"]), 0)
        options = [w for w in snap["workers"] if w["broker"] == "options"]
        self.assertTrue(options)
        self.assertTrue(all(w["mode"] == "disabled" and w["status"] == "off" for w in options))
        self.assertEqual([body for method, body in BROKER.requests if method == "POST"], [])

    def test_symbol_rejection_waits_without_virtual_position(self):
        add_index(fake.SYMBOL_TRADE_MODE_DISABLED)
        self.with_index_robot()
        with mock.patch.object(config, "CITY_ALLOW_SIMULATION", False):
            eng = self.engine()
            self.run_with_index(eng, SESSION.open_ts - 600, SESSION.open_ts + 3 * 3600)
            snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        nas = next(w for w in snap["workers"] if w["name"] == "NAS100 VWAP")
        self.assertEqual(nas["mode"], "disabled")
        self.assertIn("USTEC can't be traded", nas["mode_reason"])
        self.assertEqual((nas["test"]["trades"], nas["position"]), (0, None))
        self.assertEqual([r for r in fake.SENT if r["symbol"] == "USTEC"], [])

    def test_city_waits_for_the_ai_bot_to_start_mt5(self):
        """03.12: щом AI ботът затвореше MT5 за рестарт, градът веднага го пускаше сам ("terminal
        process already started", "MT5 не се затвори за 60 s"). Сега чака AI бота до 90 s."""
        exe = os.path.join(tempfile.mkdtemp(), "terminal64.exe")  # connect() иска истински файл
        open(exe, "w").close()
        self.addCleanup(shutil.rmtree, os.path.dirname(exe), True)
        desk = scalp_brokers.Mt5Desk({"mode": "live", "terminal": exe}, now_fn=lambda: CLOCK[0])
        running = []
        desk.running_fn = lambda path: running
        CLOCK[0] = SESSION.open_ts + 3600
        self.assertFalse(desk.refresh())
        self.assertIn("чакам AI бота", desk.reason)
        self.assertFalse(desk.attached)           # не пуска MT5 сам
        CLOCK[0] += 30
        running.append(4321)                      # AI ботът го пусна
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)
        desk.attached, running[:] = False, []     # пак е затворен, а AI ботът не го пуска
        desk.refresh()
        CLOCK[0] += 91
        self.assertTrue(desk.refresh())           # след 90 s градът го пуска сам

    def test_city_holds_off_while_mt5_restarts(self):
        """04.12 в 01:55: AI ботът затвори MT5 за рестарт с Algo Trading; процесът още се затваряше, градът
        се свърза веднага и пусна нов MT5 без настройката. След загубена връзка градът чака 30 s."""
        exe = os.path.join(tempfile.mkdtemp(), "terminal64.exe")
        open(exe, "w").close()
        self.addCleanup(shutil.rmtree, os.path.dirname(exe), True)
        desk = scalp_brokers.Mt5Desk({"mode": "live", "terminal": exe}, now_fn=lambda: CLOCK[0])
        running = [4321]                          # MT5 работи
        desk.running_fn = lambda path: running
        CLOCK[0] = SESSION.open_ts + 3600
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)
        with mock.patch.object(fake, "terminal_info", return_value=None):  # AI ботът затваря MT5
            self.assertFalse(desk.refresh())
        self.assertFalse(desk.attached)
        self.assertIn("рестартира", desk.reason)  # старият процес още е в списъка, но градът не се свързва
        CLOCK[0] += 10
        self.assertFalse(desk.refresh())
        self.assertFalse(desk.attached)
        CLOCK[0] += 25                            # 35 s след загубата: MT5 пак работи (пуснат от AI бота)
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)

    def test_broker_zone_only_from_live_ticks(self):
        """Стар или преподписан тик (пазарът е затворен) не сменя часовата зона на брокера."""
        desk = scalp_brokers.Mt5Desk({"mode": "live"}, now_fn=lambda: CLOCK[0])
        CLOCK[0] = SESSION.close_ts + 4 * 3600
        stale = CLOCK[0] - 7200
        fake.set_tick(2650, 2650.2, server_time=stale)  # последният тик е от преди часове
        self.assertIsNone(desk.update_offset("XAUUSD"))
        for k in range(3):  # MT5 преподписва стария тик (time_msc се сменя), времето не върви
            CLOCK[0] += 60
            fake.set_tick(2650, 2650.2 + k / 100, server_time=stale)
            self.assertIsNone(desk.update_offset("XAUUSD"))
        for k in range(2):  # жив пазар: времето на тика върви с часовника
            CLOCK[0] += 30
            fake.set_tick(2650.1, 2650.3, server_time=CLOCK[0] + SERVER_OFFSET)
            desk.update_offset("XAUUSD")
        self.assertEqual(desk.offset, SERVER_OFFSET)
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "day": None, "mt5_offset": -7200, "workers": {}}, f)
        self.assertIsNone(self.engine().mt5.offset)  # старото поле не се вярва
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "day": None, "mt5_offset_v2": 7200, "workers": {}}, f)
        self.assertEqual(self.engine().mt5.offset, 7200)

    def test_repair_refuses_misaligned_bars(self):
        """Ако свещите не съвпадат с цената на входа (грешна часова зона), сделката не се пипа."""
        fake.TERMINAL.trade_allowed = False
        t_open, t_book = SESSION.open_ts + 3600 + 4, SESSION.open_ts + 6 * 3600 + 23
        eng = self.engine()
        CLOCK[0] = t_book
        eng.day = DAY
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        w.reset_day(DAY)
        entry = round(gold_price(t_open) + 40, 2)  # цена, каквато свещите в този момент нямат
        p = {"kind": "mt5sim", "symbol": "XAUUSD", "side": 1, "lot": 0.4, "opened": t_open, "entry": entry}
        w.history = [{"t": t_book, "opened": t_open, "side": 1, "pnl": -100.0, "why": "sl", "entry": entry,
                      "exit": entry - 2.5, "ret": None, "instrument": "XAUUSD"}]
        w.realized, w.trades, w.losses = -100.0, 1, 1
        eng.record_trade(w, p, entry - 2.5, -100.0, None, "sl", t_book)
        eng.save_state()
        eng2 = self.engine()
        CLOCK[0] = t_book + 120
        fake.set_tick(round(gold_price(CLOCK[0]) - 0.1, 2), round(gold_price(CLOCK[0]) + 0.1, 2),
                      server_time=CLOCK[0] + SERVER_OFFSET)
        eng2.step()
        h = next(x for x in eng2.workers if x.name == "GOLD VWAP").history[0]
        self.assertEqual(h.get("fixed"), "mismatch")
        self.assertEqual(h["pnl"], -100.0)

    def test_markets_file_for_the_side_charts(self):
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 2 * 3600, step=60)
        m = json.load(open(city_bot.MARKETS_FILE, encoding="utf-8"))
        by = {x["id"]: x for x in m["markets"]}
        self.assertTrue({"XAUUSD", "QQQ", "SPY", "IWM"} <= set(by), list(by))
        q = by["QQQ"]
        self.assertEqual(len(q["c"]), len(q["vwap"]))
        self.assertGreater(len(q["c"]), 100)
        self.assertEqual(by["XAUUSD"]["label"], "GOLD")
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertTrue(snap["markets_rev"])
        trades = [t for x in m["markets"] for t in x["trades"]]
        self.assertTrue(trades)
        self.assertTrue(all(t["pe"] for t in trades), trades)

    def account_calls(self):
        return sum(1 for m, p in BROKER.requests if p == "/v2/account")

    def run_with_index(self, eng, start, end, step=60):
        for t in range(start, end, step):
            CLOCK[0] = t
            g, x = gold_price(t), index_price(t)
            fake.set_tick(round(g - 0.1, 2), round(g + 0.1, 2), server_time=t + SERVER_OFFSET)
            fake.set_tick(round(x - 0.75, 2), round(x + 0.75, 2), server_time=t + SERVER_OFFSET, symbol="USTEC")
            fake.mark_positions()
            eng.step()

    def test_index_the_broker_does_not_trade(self):
        """MetaQuotes-Demo показва USTEC, но не позволява търговия в него: NAS100 VWAP симулира, без
        да праща поръчки, и градът казва защо (веднъж). Златото си търгува на демото."""
        add_index(fake.SYMBOL_TRADE_MODE_DISABLED)
        self.with_index_robot()
        eng = self.engine()
        seen, event = [], eng.event  # всички събития (eng.events пази само последните 40)

        def spy(text, kind="info", worker=None, **extra):
            seen.append(dict(extra, text=text))
            return event(text, kind, worker, **extra)
        eng.event = spy
        self.run_with_index(eng, SESSION.open_ts - 600, SESSION.open_ts + 3 * 3600)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        ws = {w["name"]: w for w in snap["workers"]}
        nas = ws["NAS100 VWAP"]
        self.assertEqual(nas["mode"], "sim")
        self.assertIn("USTEC can't be traded on MetaQuotes-Demo", nas["mode_reason"])
        self.assertEqual((ws["GOLD VWAP"]["mode"], ws["GOLD VWAP"]["mode_reason"]), ("live", ""))
        self.assertEqual([r for r in fake.SENT if r["symbol"] == "USTEC"], [])
        self.assertTrue([r for r in fake.SENT if r["symbol"] == "XAUUSD"])
        # тества (TEST сделки, отделно от истинските); 04.12: с цел 300 USD на сделка стига дневната цел бързо
        self.assertGreater(nas["test"]["trades"] + (1 if nas["position"] else 0), 0, nas["thoughts"][-4:])
        self.assertEqual(nas["trades"], 0)  # нито една истинска
        ev = [e for e in seen if e.get("act") == "broker"]
        self.assertEqual(len(ev), 1, ev)
        self.assertIn("NAS100 VWAP", ev[0]["text"])

    def test_rejected_order_is_not_resent_every_minute(self):
        """USTEC изглежда търгуем, но сървърът отказва с 10017 (Trade disabled), както на 01.12 (11 отказа
        за час): след първия отказ роботът минава на симулация. При друг отказ - нов опит след 5 мин."""
        add_index(fake.SYMBOL_TRADE_MODE_FULL)
        self.with_index_robot()
        fake.SEND_RETCODE_BY_SYMBOL["USTEC"] = fake.TRADE_RETCODE_TRADE_DISABLED
        fake.SEND_RETCODE_BY_SYMBOL["XAUUSD"] = fake.TRADE_RETCODE_MARKET_CLOSED
        sent_at, real_send = [], fake.order_send

        def send(req):
            sent_at.append((req["symbol"], req.get("magic"), CLOCK[0]))
            return real_send(req)
        fake.order_send = send
        try:
            eng = self.engine()
            self.run_with_index(eng, SESSION.open_ts - 600, SESSION.open_ts + 3 * 3600)
        finally:
            fake.order_send = real_send
        nas = [x for x in sent_at if x[0] == "USTEC"]
        self.assertEqual(len(nas), 1, nas)
        w = next(x for x in eng.workers if x.name == "NAS100 VWAP")
        self.assertFalse(w.live)
        self.assertGreater(w.test["trades"] + (1 if w.pos else 0), 0)  # симулира (TEST) след отказа
        self.assertEqual(w.trades, 0)
        self.assertEqual(w.pos and w.pos["kind"], w.pos and "mt5sim")
        gold = [x for x in sent_at if x[0] == "XAUUSD"]
        self.assertTrue(gold)
        for magic in {m for _, m, _ in gold}:
            ts = [t for _, m, t in gold if m == magic]
            self.assertTrue(all(b - a >= 5 * 60 for a, b in zip(ts, ts[1:])), (magic, ts))
        # златен робот, на когото "пазарът е затворен" (04.12: GOLD VWAP търгува само в Азия)
        g = next(x for x in eng.workers if x.spec.get("magic") in {m for _, m, _ in gold})
        self.assertTrue(g.live)  # затворен пазар не е спряна търговия
        self.assertTrue(any("next try at" in t["text"] for t in g.thoughts), list(g.thoughts))

    def test_two_robots_share_one_contract(self):
        """QQQ OG и QQQ TREND купуват един и същ договор: в Alpaca това е една позиция. Всеки робот
        продава само своите договори и смята печалбата само за тях. На 01.12 QQQ OG продаде и
        договорите на QQQ TREND, а той записа печалбата на двамата като своя (+$211 вместо +$90)."""
        with open(config.ENV_FILE, "w") as f:
            f.write(f"ALPACA_API_KEY_ID={KEY_ID}\nALPACA_API_SECRET_KEY={SECRET}\nALPACA_PAPER=true\n")
        eng = self.engine()
        with open(city_bot.CONTROL_FILE, "w") as f:  # без други сделки по време на теста
            json.dump({"paused": [w.id for w in eng.workers]}, f)
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 20 * 60, step=60)
        og, tr = (next(w for w in eng.workers if w.id == k) for k in ("qqq-og", "qqq-trend"))
        self.assertIsNone(og.pos)
        self.assertIsNone(tr.pos)

        def buy_both():
            clock = ss.market_clock(CLOCK[0], eng.calendar or None)
            og.enter_option(CLOCK[0], -1, "▼ PUT", clock)
            tr.enter_option(CLOCK[0], -1, "▼ PUT", clock)
            self.assertEqual(og.pos["contract"], tr.pos["contract"])
            CLOCK[0] += 5
            eng.step()
            self.assertEqual((og.pos["state"], tr.pos["state"]), ("open", "open"))
            return og.pos["contract"], og.pos["qty"], tr.pos["qty"]

        def cash(sym):  # какво реално е спечелено при брокера (продажби минус покупки)
            return round(sum((1 if o["side"] == "sell" else -1) * float(o["filled_avg_price"]) * 100 *
                             int(o["filled_qty"]) for o in BROKER.orders.values()
                             if o.get("symbol") == sym and o.get("status") == "filled"), 2)

        c, q_og, q_tr = buy_both()
        self.assertEqual(int(BROKER.positions[c]["qty"]), q_og + q_tr)
        CLOCK[0] += 120
        eng.step()
        for w in (og, tr):  # печалбата е само за договорите на робота, а не за общата позиция
            self.assertAlmostEqual(w.pos["pnl"], round((w.pos["now"] - w.pos["entry"]) * 100 * w.pos["qty"], 2))
        og.pos["flatten"] = True
        for _ in range(2):
            CLOCK[0] += 5
            eng.step()
        self.assertIsNone(og.pos)
        dels = [b for m, b in BROKER.requests if m == "DELETE"]
        self.assertEqual(dels[-1], {"symbol": c, "qty": str(q_og)})
        self.assertEqual(int(BROKER.positions[c]["qty"]), q_tr)  # договорите на QQQ TREND са си там
        self.assertEqual(tr.pos["state"], "open")
        CLOCK[0] += 60
        eng.step()
        tr.pos["flatten"] = True
        for _ in range(2):
            CLOCK[0] += 5
            eng.step()
        self.assertIsNone(tr.pos)
        self.assertNotIn(c, BROKER.positions)
        self.assertEqual([h["why"] for h in og.history + tr.history], ["user", "user"])
        self.assertAlmostEqual(og.history[-1]["pnl"] + tr.history[-1]["pnl"], cash(c), places=2)
        # Човекът затваря всичко в приложението на Alpaca: всеки робот записва само своите договори.
        for o in list(BROKER.orders.values()):
            o["symbol"] = "old-" + o.get("symbol", "")
        CLOCK[0] += 4 * 60
        c, q_og, q_tr = buy_both()
        CLOCK[0] += 60
        eng.step()
        last = {w.id: (w.pos["now"], w.pos["entry"], w.pos["qty"]) for w in (og, tr)}
        BROKER.positions.pop(c)
        CLOCK[0] += 5
        eng.step()
        for w in (og, tr):
            now_px, entry, qty = last[w.id]
            self.assertIsNone(w.pos)
            self.assertEqual(w.history[-1]["why"], "gone")
            self.assertAlmostEqual(w.history[-1]["pnl"], round((now_px - entry) * 100 * qty, 2), places=2)

    def test_keys_from_desktop_file(self):
        """Файлът "alpaca" на работния плот, както е копиран от сайта на Alpaca: ключовете се проверяват
        (грешната тайна се пропуска), записват се в .env и опциите минават на Alpaca. Тайната не излиза никъде."""
        bad = "Zz9" * 13 + "Q"  # 40 знака, но не е тайната на ключа
        text = (f"Alpaca Paper Trading\nEndpoint: https://paper-api.alpaca.markets/v2\nAccount PA3ABCDE1234\n\n"
                f"Key: {KEY_ID}\nSecret (old): {bad}\nSecret: {SECRET}\n")
        path = os.path.join(self.desk, "alpaca.txt")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        CLOCK[0] = SESSION.open_ts - 1800
        eng = self.engine()
        with self.assertLogs("city", "INFO") as logs:
            eng.step()
        self.assertEqual(eng.alpaca_state, "ok")
        self.assertEqual(scalp_brokers.alpaca_keys()[:2], (KEY_ID, SECRET))
        env = open(config.ENV_FILE, encoding="utf-8").read()
        self.assertIn("ALPACA_PAPER=true", env)
        self.assertIn("alpaca.txt", env)  # откъде са взети
        self.assertEqual(open(path, encoding="utf-8").read(), text)  # файлът на човека не се пипа
        ev = [e for e in eng.events if e.get("act") == "broker"]
        self.assertEqual(len(ev), 1)
        self.assertIn("PKTE...90AB", ev[0]["text"])
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["brokers"]["alpaca"]["state"], "ok")
        self.assertEqual(snap["brokers"]["data"]["source"], "alpaca")
        for blob in ("\n".join(logs.output), json.dumps(snap), open(city_bot.STATE_FILE, encoding="utf-8").read()):
            self.assertNotIn(SECRET, blob)
            self.assertNotIn(bad, blob)
        # следващите минути: ключовете са в .env, файлът не се чете отново
        n = self.account_calls()
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n + 1)  # само обичайната проверка на сметката
        self.assertEqual(len([e for e in eng.events if e.get("act") == "broker"]), 1)

    def test_bad_or_live_keys_in_desktop_file(self):
        path = os.path.join(self.desk, "Alpaca keys.txt")
        with open(path, "w", encoding="utf-16") as f:  # Notepad може да пише и UTF-16
            f.write(f"Ключ: {KEY_ID}\nТайна: {'x' * 40}\n")
        CLOCK[0] = SESSION.open_ts - 1800
        eng = self.engine()
        eng.alpaca_client()
        self.assertEqual(eng.alpaca_state, "no_keys")
        self.assertIn("не прие", eng.alpaca_reason)
        self.assertFalse(os.path.exists(config.ENV_FILE))
        n = self.account_calls()
        self.assertEqual(n, 1)
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n)  # същият файл: без нови опити в Alpaca
        # ключове за истински пари: не се пращат никъде
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"API Key ID: AKLIVEKEY1234567890XY\nSecret Key: {SECRET}\n")
        os.utime(path, (CLOCK[0] + 5, CLOCK[0] + 5))
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n)
        self.assertIn("истински пари", eng.alpaca_reason)
        # човекът оправя файла: при следващата проверка ключовете са вътре
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'{{"key": "{KEY_ID}", "secret": "{SECRET}"}}')
        os.utime(path, (CLOCK[0] + 10, CLOCK[0] + 10))
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(eng.alpaca_state, "ok")

    def test_parse_alpaca_key_text(self):
        p = scalp_brokers.parse_alpaca_keys
        sec2 = "A1b2C3d4" * 5
        self.assertEqual(p(f"APCA_API_KEY_ID={KEY_ID}\nAPCA_API_SECRET_KEY={SECRET}\n")[0][0], (KEY_ID, SECRET))
        self.assertEqual(p(f"{KEY_ID}\n{SECRET}")[0][0], (KEY_ID, SECRET))
        self.assertEqual(p(f"Secret: {SECRET}\nKey ID: {KEY_ID}")[0][0], (KEY_ID, SECRET))  # тайната е първа
        two = p(f"old\nKey: PKOLDKEY12345678901A\nSecret: {sec2}\nnew\nKey: {KEY_ID}\nSecret: {SECRET}")[0]
        self.assertEqual(two[:2], [("PKOLDKEY12345678901A", sec2), (KEY_ID, SECRET)])
        self.assertEqual(p("Endpoint: https://paper-api.alpaca.markets/v2 account PA3ABCDE1234"), ([], set()))
        self.assertEqual(p(f"Key: AKLIVEKEY1234567890XY Secret: {SECRET}"), ([], {"AK"}))
        self.assertLessEqual(len(p(" ".join(f"PKKEY{i:015d}" for i in range(4)) + " " +
                                   " ".join(sec2[:-1] + str(i) for i in range(4)))[0]), 6)

    def test_battery_warnings(self):
        """Лаптопът на батерия: градът предупреждава при изваждане на зарядното, при 30% и 15%, и при включване."""
        cur = [{"ac": True, "pct": 90, "left": None}]
        eng = city_bot.CityEngine(now_fn=lambda: CLOCK[0], mt5_spec={"mode": "live", "terminal": None},
                                  power_fn=lambda: cur[0])
        t = SESSION.open_ts - 1800
        for i, p in enumerate([(True, 90), (False, 77), (False, 40), (False, 28), (False, 26), (False, 14),
                               (False, 13), (True, 14)]):
            cur[0] = {"ac": p[0], "pct": p[1], "left": None if p[0] else 4000}
            CLOCK[0] = t + 40 * i
            eng.step()
        texts = [e["text"] for e in eng.events if e.get("act") == "power"]
        self.assertEqual(len(texts), 4, texts)
        self.assertIn("unplugged", texts[0])
        self.assertIn("77%", texts[0])
        self.assertIn("28%", texts[1])
        self.assertIn("14%", texts[2])
        self.assertIn("plugged in", texts[3])
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["power"], {"ac": True, "pct": 14, "left": None})
        # пак на батерия, после рестарт: второто "unplugged" не се повтаря след рестарта
        cur[0] = {"ac": False, "pct": 60, "left": 5000}
        CLOCK[0] += 40
        eng.step()
        self.assertEqual(sum(1 for e in eng.events if "unplugged" in e["text"]), 2)
        eng2 = city_bot.CityEngine(now_fn=lambda: CLOCK[0], mt5_spec={"mode": "live", "terminal": None},
                                   power_fn=lambda: cur[0])
        CLOCK[0] += 40
        eng2.step()
        self.assertEqual(sum(1 for e in eng2.events if "unplugged" in e["text"]), 2)

    def test_sleep_marks_missed_days(self):
        """Батерията свършва преди сесията в понеделник, лаптопът се събужда в сряда в 10:30:
        понеделник и вторник са изпуснати (missed), от сряда липсват 60 минути, градът казва защо."""
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 1800, SESSION.open_ts - 600, step=60)
        eng.power = {"ac": False, "pct": 4, "left": 60}
        eng.save_state()
        wake = SESSION.open_ts + 2 * 86400 + 3600
        CLOCK[0] = wake
        eng2 = self.engine()  # рестарт или продължаване след сън: "жив до" идва от състоянието
        eng2.step()
        days = {d["date"]: d for d in json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]}
        for k in ("2026-11-30", "2026-12-01"):
            self.assertTrue(days[k]["missed"], days[k])
            self.assertEqual(days[k]["trades"], 0)
            self.assertEqual(days[k]["reason"], "the battery ran out")
            self.assertEqual(days[k]["asleep_min"], 390)
        self.assertNotIn("2026-12-02", days)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["asleep_min"], 60)
        ev = [e for e in eng2.events if e.get("act") == "outage"]
        self.assertEqual(len(ev), 1, ev)
        self.assertIn("missed Mon 11/30, Tue 12/01", ev[0]["text"])
        self.assertIn("the battery ran out", ev[0]["text"])
        # кратък рестарт (под 5 мин) не е сън
        eng2.save_state()
        CLOCK[0] = wake + 200
        eng3 = self.engine()
        eng3.step()
        self.assertEqual(sum(1 for e in eng3.events if e.get("act") == "outage"), 1)
        # денят без сделки, но със сън, остава в историята
        eng3.archive_day(date(2026, 12, 2))
        days = {d["date"]: d for d in json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]}
        self.assertEqual(days["2026-12-02"]["asleep_min"], 60)
        self.assertNotIn("missed", days["2026-12-02"])

    def test_fix_file_records_old_outages(self):
        """Сънят отпреди тази версия (петък частично, понеделник изцяло) идва с city_fix.json."""
        with open(city_bot.DAYS_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "days": [{"date": "2026-11-27", "pnl": -100.0, "trades": 3, "wins": 1,
                                               "losses": 2, "workers": {}, "final": True}]}, f)
        fri = ss.session_for(date(2026, 11, 27))  # след Деня на благодарността: до 13:00
        self.assertTrue(fri.early)
        with open(city_bot.FIX_FILE, "w", encoding="utf-8") as f:
            json.dump({"outages": [
                {"from": fri.open_ts + 3600, "to": fri.close_ts + 7200, "quiet": True},
                {"from": fri.close_ts + 86400, "to": SESSION.close_ts + 3600, "reason": "the battery ran out"}]}, f)
        CLOCK[0] = SESSION.close_ts + 3700
        eng = self.engine()
        days = {d["date"]: d for d in json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]}
        self.assertEqual(days["2026-11-27"]["asleep_min"], 150)
        self.assertEqual(days["2026-11-27"]["trades"], 3)
        self.assertTrue(days["2026-11-30"]["missed"])
        self.assertEqual(len([e for e in eng.events if e.get("act") == "outage"]), 1)
        self.assertFalse(os.path.exists(city_bot.FIX_FILE))

    def test_thoughts_survive_a_restart(self):
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 3 * 3600, step=60)
        before = {w.id: list(w.thoughts) for w in eng.workers}
        self.assertTrue(any(before.values()))
        eng.save_state()
        self.assertEqual({w.id: list(w.thoughts) for w in self.engine().workers}, before)
        # по-стар файл без мисли: събират се от днешните събития на робота, без името отпред
        with open(city_bot.STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
        for v in st["workers"].values():
            v.pop("thoughts", None)
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
        eng3 = self.engine()
        traded = [w for w in eng3.workers if w.history]
        self.assertTrue(traded)
        for w in traded:  # от историята (тя е поправената): покупка и затваряне за всяка сделка
            th = list(w.thoughts)
            self.assertEqual(sum(1 for t in th if t["kind"] == "fire"), min(len(w.history), 7), (w.name, th))
            self.assertEqual([t["t"] for t in th], sorted(t["t"] for t in th))
            last = w.history[-1]
            self.assertTrue(any(t["t"] == last["t"] and t["kind"] in ("win", "loss") for t in th), th)
        self.assertEqual([w.name for w in eng3.workers if not w.history and w.thoughts], [])
        # нов ден: вчерашните мисли не остават
        w = traded[0]
        w.reset_day(w.day + timedelta(days=3))
        self.assertEqual(list(w.thoughts), [])

    def test_weekend_idle_and_holiday_text(self):
        eng = self.engine()
        sat = int(datetime(2026, 11, 28, 15, 0, tzinfo=timezone.utc).timestamp())
        CLOCK[0] = sat
        fake.set_tick(2650, 2650.2, server_time=sat + SERVER_OFFSET)
        eng.step()
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["market"]["state"], "closed")
        self.assertTrue(all(w["status"] in ("closed", "offline", "warming") for w in snap["workers"]),
                        [(w["name"], w["status"]) for w in snap["workers"]])


class RiskIgnoresCity(unittest.TestCase):
    def test_ai_limit_ignores_city_positions(self):
        from risk_manager import RiskManager
        fake.reset()
        fake.POSITIONS.append(type("P", (), {"magic": config.CITY_MAGICS[0], "symbol": "XAUUSD"})())
        rm = RiskManager(1.0, 3.0, 1, state_file=os.path.join(tempfile.mkdtemp(), "r.json"))
        self.assertTrue(rm.can_open_position("XAUUSD"))
        fake.POSITIONS.append(type("P", (), {"magic": 0, "symbol": "XAUUSD"})())  # 08.12: отворена на ръка в MT5
        self.assertTrue(rm.can_open_position("XAUUSD"))
        fake.POSITIONS.append(type("P", (), {"magic": config.MAGIC_NUMBER, "symbol": "XAUUSD"})())
        self.assertFalse(rm.can_open_position("XAUUSD"))


if __name__ == "__main__":
    unittest.main()
