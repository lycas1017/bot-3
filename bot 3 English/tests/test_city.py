"""
The city (city_bot.py) through a whole simulated exchange day: a fake MT5 (gold, 1-min bars),
a fake Alpaca server (shares, options, orders, positions) and a fake Yahoo (data without keys).
The clock is simulated: the day passes in seconds.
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
config.CITY_VOTE_MIN = 0  # these tests check single robots; the joint vote has its own tests (test_committee.py)
import scalp_brokers  # noqa: E402
import scalp_strategies as ss  # noqa: E402

DAY = date(2026, 11, 30)                 # Monday, a normal session 14:30-21:00 UTC
SESSION = ss.session_for(DAY)
SERVER_OFFSET = 7200                     # the broker: UTC+2
KEY_ID, SECRET = "PKTESTKEY1234567890AB", "secretsecretsecretsecretsecret1234567890"
CLOCK = [SESSION.open_ts - 3600]


def underlying_price(sym, t):
    x = (t - SESSION.open_ts) / 60.0
    if sym == "QQQ":
        return 500 + 2.2 * math.sin(x / 9.0) + 0.02 * x
    if sym == "SPY":
        return 600 + 1.8 * math.sin(x / 13.0 + 1.0)
    # IWM: a quiet range in the first 15 min, then a strong uptrend (breakout)
    return 230 + (0.15 * math.sin(x) if x < 15 else 0.25 + 0.05 * (x - 15))


def gold_price(t):
    x = (t - SESSION.open_ts) / 60.0
    return 2650 + 4.0 * math.sin(x / 11.0) + 1.5 * math.sin(x / 3.1)


def index_price(t):
    x = (t - SESSION.open_ts) / 60.0
    return 21000 + 32.0 * math.sin(x / 11.0) + 12.0 * math.sin(x / 3.1)


def add_index(trade_mode):
    """USTEC at the broker (as on MetaQuotes-Demo: there are prices, but trading may be disabled)."""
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
    """The minutes of the sessions (for the share data) between start and end."""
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
    """The state of the fake Alpaca: orders and option positions."""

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
            if side == "buy":  # as in Alpaca: the same contracts are one position with an average price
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
            mins = session_minutes(now - days * 86400, now + 60)  # including the current (not closed) minute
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
        if limit + 1e-9 < ask:  # the limit is below the ask: not filled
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
            qty = int(float(q.get("qty") or p["qty"]))  # without qty Alpaca sells the whole position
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

    # The robots' usual limits. config.py raises them only on EVENING_PUSH_DAY (the evening of 3 Dec);
    # the tests check the behaviour with the usual ones, whatever date they are run on.
    USUAL_LIMITS = dict(CITY_RISK_PERCENT=0.25, CITY_GOAL_PERCENT=0.30, CITY_MAX_LOSS_PERCENT=0.50,
                        CITY_TOTAL_MAX_LOSS_PERCENT=2.0, CITY_MAX_TRADES=6, CITY_OPTION_BUDGET_PERCENT=2.0,
                        CITY_OPTION_GOAL_PERCENT=0.5, CITY_OPTION_MAX_LOSS_PERCENT=0.8,
                        CITY_ALLOW_SIMULATION=True, CITY_ALLOW_PAPER_OPTIONS=True,
                        CITY_GOLD_ASIA=False,  # Asia has its own tests (test_gold_trades_the_asian_session)
                        CITY_SESSION_TARGET_USD=0, CITY_SESSION_MAX_LOSS_USD=0,  # the session goal: its own tests
                        # 8 Dec: the limit on related markets, London and the news have their own tests
                        # (test_forest_0812.py); here the robots are checked one by one, as before.
                        CITY_GROUP_MAX_SAME=0, CITY_GROUP_MAX_SAME_FOR={}, CITY_GROUP_BLOCK_OPPOSITE=False,
                        CITY_LONDON=False, NEWS_GUARD=False, REPORTS_ENABLED=False,
                        # In config.py only a few robots send orders. Real orders to the (fake) demo are checked
                        # here for all of them, so they are allowed explicitly.
                        CITY_LIVE_ALLOWLIST=["".join(c if c.isalnum() else "-" for c in w["name"].lower()).strip("-")
                                             for w in config.CITY_BASE_WORKERS] + ["nas100-vwap"],
                        CITY_WORKERS=config.CITY_BASE_WORKERS)  # 30 Dec: all hours and helpers: test_helpers_night.py

    # Until 4 Dec the Nasdaq robot traded USTEC (disabled on MetaQuotes-Demo). The disabled-symbol tests use it.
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
        config.NEWS_FETCH = False  # 8 Dec: the tests do not download the news calendar from the internet
        self.desk = os.path.join(self.tmp, "Desktop")  # the test's desktop (the "alpaca" file with the keys)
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
        self.assertNotIn("SILVER VWAP", ws)  # the (fake) broker has no silver or EURUSD: the robots are not shown
        self.assertNotIn("EURUSD ORB", ws)
        self.assertEqual(snap["brokers"]["alpaca"]["state"], "ok")
        self.assertEqual(snap["brokers"]["mt5"]["mode"], "live")
        self.assertEqual(snap["brokers"]["data"]["source"], "alpaca")
        # trades at both brokers
        mt5_trades = sum(ws[n]["trades"] for n in ("GOLD VWAP", "GOLD TREND", "GOLD ORB"))
        opt_trades = sum(ws[n]["trades"] for n in ("QQQ OG", "QQQ TREND", "QQQ ORB", "SPY", "IWM"))
        self.assertGreater(mt5_trades, 0, {n: ws[n]["thoughts"][-3:] for n in ws})
        self.assertGreater(opt_trades, 0, {n: ws[n]["thoughts"][-3:] for n in ws})
        # MT5: real (fake) orders with the robot's magic; nothing open at the end
        magics = {r.get("magic") for r in fake.SENT}
        self.assertTrue(magics <= set(config.CITY_MAGICS), magics)
        self.assertEqual([p for p in fake.POSITIONS if p.magic in config.CITY_MAGICS], [])
        # 4 Dec: every real trade is described (what, why it entered, how it exited, where)
        real = [h for w in snap["workers"] for h in w["history"]]
        self.assertTrue(real and all(h.get("desc") and " · in: " in h["desc"] for h in real))
        self.assertTrue(any("MT5 demo" in h["desc"] for h in real) and any("Alpaca paper" in h["desc"] for h in real))
        self.assertFalse(any("TEST" in h["desc"] for h in real))
        # options: bought and sold in Alpaca, nothing open after the close
        posts = [b for m, b in BROKER.requests if m == "POST"]
        self.assertTrue(any(b["side"] == "buy" for b in posts))
        self.assertEqual(BROKER.positions, {})
        for w in snap["workers"]:
            self.assertIsNone(w["position"], w["name"])
            self.assertLessEqual(w["trades"], config.CITY_MAX_TRADES)
            if w["clocked_out"] == "goal":
                self.assertGreaterEqual(w["realized"], w["goal"])
        # IWM breaks out upwards after 9:45: ORB buys a call
        iwm = ws["IWM"]["history"]
        self.assertTrue(iwm and iwm[0]["side"] == 1 and iwm[0]["opened"] >= SESSION.open_ts + 15 * 60, iwm)
        # the files
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual(rows[0], city_bot.TRADE_HEADER)
        self.assertEqual(len(rows) - 1, mt5_trades + opt_trades)
        days = json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]
        self.assertEqual(days[-1]["date"], DAY.isoformat())
        self.assertEqual(days[-1]["trades"], mt5_trades + opt_trades)
        self.assertAlmostEqual(days[-1]["pnl"], snap["totals"]["pnl"], places=1)
        self.assertEqual(snap["market"]["state"], "after")
        self.assertTrue(snap["events"])
        # restart: the state is loaded, no new trades after the close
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
        self.assertEqual(sum(w["trades"] for w in opts), 0)  # without keys: TEST only, nothing real
        self.assertEqual([b for m, b in BROKER.requests if m == "POST"], [])  # no keys, no orders

    def test_algo_trading_off_simulates_mt5(self):
        fake.TERMINAL.trade_allowed = False
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.open_ts + 2 * 3600, step=60)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["brokers"]["mt5"]["mode"], "sim")
        self.assertIn("Algo Trading", snap["brokers"]["mt5"]["mode_reason"])
        self.assertEqual(fake.SENT, [])
        gold = [w for w in snap["workers"] if w["broker"] == "mt5"]
        # 4 Dec: the simulated trades are TEST: separate, not in the result or the account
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
        # goal: a robot with a goal of 1 USD is done after the first winning trade
        w = eng.workers[0]
        w.realized, w.clocked_out = 0.0, None
        self.assertTrue(w.live)
        config.CITY_GOAL_PERCENT, saved = 0.001, config.CITY_GOAL_PERCENT
        try:
            # 3 Dec at 19:57: a simulated profit (while Algo Trading is off) does not stop a live robot
            w.pos = {"kind": "mt5sim", "symbol": "XAUUSD", "side": 1, "lot": 1, "entry": 1.0, "opened": CLOCK[0]}
            w.book(CLOCK[0], 2.0, 100.0, "tp")
            self.assertIsNone(w.clocked_out)
            self.assertEqual((w.realized, w.test["pnl"], w.verdict_pnl()), (0.0, 100.0, 0.0))  # the test is separate
            w.pos = {"kind": "mt5", "symbol": "XAUUSD", "side": 1, "lot": 1, "entry": 1.0, "opened": CLOCK[0]}
            w.book(CLOCK[0], 2.0, 100.0, "tp")
        finally:
            config.CITY_GOAL_PERCENT = saved
        self.assertEqual(w.clocked_out, "goal")
        self.assertIn("clocking out", w.thoughts[-1]["text"].lower())
        # the evening of 3 Dec: the goal was raised after the robot had finished -> it goes back to work
        w.pos = None
        self.assertTrue(w.recheck_clock_out(CLOCK[0]))
        self.assertIsNone(w.clocked_out)
        self.assertIn("back to work", w.thoughts[-1]["text"])
        # with a goal the result still reaches, it stays finished
        w.clocked_out = "goal"
        config.CITY_GOAL_PERCENT, saved = 0.001, config.CITY_GOAL_PERCENT
        try:
            self.assertFalse(w.recheck_clock_out(CLOCK[0]))
        finally:
            config.CITY_GOAL_PERCENT = saved
        self.assertEqual(w.clocked_out, "goal")

    # ---------- exits: locked profit, outage, repair of old trades ----------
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
        self.assertAlmostEqual(w.pos["lock"], 2650.5)  # +1 ATR: the stop is above the entry
        fake.set_tick(2650.4, 2650.6, server_time=t + 30 + SERVER_OFFSET)
        w.manage_mt5sim(t + 30, clock, False)
        self.assertIsNone(w.pos)
        h = w.test_history[-1]  # the simulation is TEST: separate from the real trades
        self.assertEqual(w.history, [])
        self.assertEqual(h["why"], "lock")
        self.assertAlmostEqual(h["pnl"], 4.0)
        self.assertEqual(w.thoughts[-1]["text"], "TEST profit locked +$4")

    def test_one_bar_back_is_not_an_exit(self):
        """One 1-min bar back through the level no longer closes the trade (it was 11 of 17 losses)."""
        r = ss.Reading(atr=1.0, closes=[101.0, 101.2, 99.6], levels=[100.0] * 3, level=100.0, close=99.6)
        self.assertTrue(ss.invalidated(r, 1, 0.10))  # the old rule
        self.assertFalse(ss.setup_faded(r, 1, buffer_atr=0.25, bars_needed=3))
        eng = self.engine()
        w = eng.workers[0]
        w.reading = r
        t = SESSION.open_ts + 3600
        w.pos = self.gold_pos(t - 120)
        self.assertIsNone(w.exit_reason(t, ss.market_clock(t), True))  # under 5 min in the trade
        w.reading = ss.Reading(atr=1.0, closes=[99.6, 99.5, 99.4], levels=[100.0] * 3, level=100.0)
        self.assertIsNone(w.exit_reason(t, ss.market_clock(t), True))
        self.assertEqual(w.exit_reason(t + 300, ss.market_clock(t + 300), True), "invalid")

    def test_outage_catch_up_books_on_the_bars(self):
        """The computer is off for 3 hours: the trade closes where it would have, not at the price on waking up."""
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
            h = w.test_history[-1]  # the simulated positions are TEST
            self.assertLessEqual(h["t"], t_open + 46 * 60, (w.name, h))  # the time exit at the latest (45 min)
            self.assertGreater(h["t"], t_open)
        self.assertEqual(g.test_history[-1]["why"], "tp")
        self.assertAlmostEqual(g.test_history[-1]["exit"], g.test_history[-1]["entry"] + 1.5)
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual(len(rows), 3)

    def test_outage_waits_for_bars(self):
        """Without bars for the missed time the position is not closed at today's price (waits up to 3 min)."""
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
        """A trade closed by the old version 5 hours after the entry at the price on waking up is
        recalculated from the bars: in the history, in city_trades.csv and in city_days.json."""
        fake.TERMINAL.trade_allowed = False
        t_open, t_book = SESSION.open_ts + 3600 + 4, SESSION.open_ts + 6 * 3600 + 23
        eng = self.engine()
        CLOCK[0] = t_book
        eng.day = DAY
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        w.reset_day(DAY)
        entry = round(gold_price(t_open) - 0.1, 2)  # SELL at the bid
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
        self.assertIn("after an outage", rows[1][14])
        days = json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]
        self.assertAlmostEqual(days[-1]["workers"]["gold-vwap"]["pnl"], h["pnl"], places=2)
        # the second time it is not touched
        eng3 = self.engine()
        eng3.step()
        self.assertEqual(next(x for x in eng3.workers if x.name == "GOLD VWAP").history[0]["pnl"], h["pnl"])
        # city_fix.json (comes with an update): the trade returns to what was recorded and is recalculated again
        eng3.save_state()
        key = datetime.fromtimestamp(t_book).strftime("%Y-%m-%d %H:%M:%S")
        with open(city_bot.FIX_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "trades": [{"worker": "gold-vwap", "opened": t_open, "t": t_book, "exit": bogus_exit,
                                                 "pnl": bogus, "why": "sl", "ret": None, "clocked_out": None,
                                                 "csv": [key, bogus_exit, bogus, "", "stop (SL)"]}]}, f)
        eng4 = self.engine()
        w4 = next(x for x in eng4.workers if x.name == "GOLD VWAP")
        self.assertNotIn("fixed", w4.history[0])
        self.assertAlmostEqual(w4.realized, bogus)
        rows = list(csv.reader(open(city_bot.TRADES_FILE, encoding="utf-8-sig"), delimiter=";"))
        self.assertEqual((rows[1][10], rows[1][14]), (key, "stop (SL)"))
        self.assertTrue(os.path.exists(city_bot.FIX_FILE + ".done") and not os.path.exists(city_bot.FIX_FILE))
        eng4.step()
        self.assertIs(w4.history[0].get("fixed"), True)
        self.assertAlmostEqual(w4.history[0]["pnl"], h["pnl"])

    def test_gold_trades_the_asian_session(self):
        """4 Dec: the gold robots also trade from Tokyo (09:00) to Hong Kong (16:00); the options sleep."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        asia = ss.asia_session(DAY + timedelta(days=1))  # Tuesday 1 Dec, 00:00-08:00 UTC
        times = list(range(asia.open_ts - 6 * 3600, asia.close_ts + 3600, 60))
        fake.M1_RATES["XAUUSD"] = fake.make_m1([t + SERVER_OFFSET for t in times], [gold_price(t + 60) for t in times],
                                               rng=0.8)
        CLOCK[0] = asia.open_ts - 3600
        eng = self.engine()
        self.run_day(eng, asia.open_ts - 1800, asia.close_ts + 600)
        gold = [w for w in eng.workers if w.asia and not w.missing]  # silver: the fake broker does not have it
        self.assertEqual(sorted(w.name for w in gold), ["GOLD ORB", "GOLD VWAP"])  # 8 Dec: GOLD TREND only in New York
        self.assertGreater(sum(w.trades for w in gold), 0, {w.name: list(w.thoughts)[-4:] for w in gold})
        for w in gold:
            self.assertIsNone(w.pos)
            for h in w.history:
                self.assertTrue(asia.open_ts <= h["opened"] < asia.close_ts, h)
                self.assertLessEqual(h["t"], asia.close_ts, h)  # closed before the end in Hong Kong
        self.assertEqual(sum(w.trades for w in eng.workers if not w.asia), 0)  # the options wait for New York
        magics = {r.get("magic") for r in fake.SENT}
        self.assertTrue(magics and magics <= set(config.CITY_MAGICS), magics)  # real (fake) orders
        self.assertEqual([p for p in fake.POSITIONS if p.magic in config.CITY_MAGICS], [])
        self.assertEqual(eng.day, asia.day)  # the city's day started with Asia (00:00 UTC)
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        ws = {w["name"]: w for w in snap["workers"]}
        self.assertIn(ws["GOLD VWAP"]["status"], ("closed", "clocked_out", "stopped"))
        orb = next(w for w in gold if w.strategy == "orb")
        self.assertTrue(all(str(k).startswith("asia") for k in orb.orb_done), orb.orb_done)

    def test_gold_clock_around_the_asian_session(self):
        """The hour before Tokyo (the previous day in UTC) is already Asian; afterwards New York again."""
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
        """4 Dec: many small trades. The lot is such that the target (TP) brings about 60 USD, and the risk
        by SL stays below CITY_RISK_PERCENT."""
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
            self.assertGreater(win, 60 - abs(r["tp"] - r["price"]) * 100 * 0.01 - 0.01, r)  # to within one lot step
            self.assertLessEqual(risk, 100000 * 0.25 / 100, r)
        self.assertEqual(len(fake.CHECKED), len(opens))  # each new trade was tested before sending (closing does not wait)

    def test_session_goal_locks_the_green(self):
        """4 Dec: when the session reaches its goal, the open trades are closed and no new ones start until the next."""
        patch = mock.patch.object(config, "CITY_SESSION_TARGET_USD", 150)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 600, SESSION.close_ts + 600)
        self.assertEqual(eng.session_lock, ("goal", f"us:{DAY}"))
        lock_t = min(e["t"] for e in eng.events if e.get("act") == "goal" and "Session goal" in e["text"])
        trades = [h for w in eng.workers for h in w.history]
        self.assertGreaterEqual(sum(h["pnl"] for h in trades), 150 - 60)  # the goal (+ the ones open right now)
        self.assertFalse([h for h in trades if h["opened"] > lock_t], "a new trade after the goal")
        self.assertTrue(all(w.pos is None for w in eng.workers))
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual((snap["session"]["locked"], snap["session"]["target"]), ("goal", 150.0))
        # a restart in the same session: the lock stays; the new session removes it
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
        for h in trades:  # once the session is in the red, there are no new trades
            if h["opened"] > first_red["t"] + 60 and running <= -1:
                self.fail(f"a new trade after the limit: {h}")
            running += h["pnl"]
        self.assertLessEqual(len(later), len(trades))

    def test_robot_limited_to_asia_skips_new_york(self):
        """4 Dec: the VWAP robots lost in New York (checked on 5 weeks of history): with "sessions": ["asia"]
        the robot trades only in Asia; in New York it keeps quiet while the others trade."""
        ws = [dict(w, sessions=["asia"]) if w["name"] == "GOLD VWAP" else w for w in config.CITY_WORKERS]
        patch = mock.patch.object(config, "CITY_WORKERS", ws)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        vwap = next(w for w in eng.workers if w.name == "GOLD VWAP")
        self.assertEqual(vwap.sessions, ("asia",))
        self.run_day(eng, SESSION.open_ts - 1800, SESSION.close_ts + 600)
        self.assertEqual(vwap.trades, 0)
        self.assertFalse([h for h in vwap.history + vwap.test_history], "no trades (and no test ones)")
        self.assertFalse([x for x in vwap.thoughts if "skipped" in str(x)], "it keeps quiet, no 'skipped' on every signal")
        others = [w for w in eng.workers if w.name in ("GOLD TREND", "GOLD ORB")]
        self.assertGreater(sum(w.trades for w in others), 0, {w.name: list(w.thoughts)[-3:] for w in others})
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        st = next(w for w in snap["workers"] if w["name"] == "GOLD VWAP")
        self.assertEqual(st["status_text"], "trades only in the Asian session")
        with mock.patch.object(config, "CITY_GOLD_ASIA", True):
            self.assertTrue(vwap.asia)  # in Asia it trades as before

    def test_old_state_splits_test_trades_from_real(self):
        """An older file: the simulated trades were in the history and in the result. On loading they go to
        the tests, and the result, the count and the wins/losses stay only for the real ones."""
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
        """The margin of one trade is at most CITY_MAX_MARGIN_PERCENT of the balance (low leverage)."""
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 120, SESSION.open_ts - 60)  # MT5 is connected
        desk = eng.mt5
        # gold 2650, 100 ounces, 1:100: 2650 USD margin per lot; 2% of 100,000 = 2000 -> 0.75 lots
        self.assertAlmostEqual(desk.lot_for_margin("XAUUSD", 1, 2.0), 0.75)
        self.assertIsNone(desk.lot_for_margin("XAUUSD", 1, 0))
        self.assertEqual(desk.lot_for_margin("XAUUSD", 1, 0.002), 0.0)  # below the minimum lot: no trade

    def test_restart_adopts_an_asian_position_with_its_session(self):
        """A restart during the Asian session: the position taken over keeps its own end (16:00 in Hong Kong)."""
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
        CLOCK[0] = opened + 60  # before the minimum time in the trade: nothing closes it in this step
        eng = self.engine()
        self.run_day(eng, CLOCK[0], CLOCK[0] + 30)
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        self.assertEqual(w.pos and (w.pos["kind"], w.pos["sess"]), ("mt5", "asia"))
        self.assertEqual(w.flat_ts(w.pos), asia.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)

    def test_asian_trades_do_not_block_the_us_breakout(self):
        """ORB: a breakout traded in Asia does not block the breakout in New York on the same day."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        orb = next(w for w in eng.workers if w.asia and w.strategy == "orb")
        orb.orb_done = ["asia1", "asia-1"]
        self.assertNotIn(city_bot.Worker.orb_key(1, "us"), orb.orb_done)
        self.assertIn(city_bot.Worker.orb_key(1, "asia"), orb.orb_done)

    def test_asian_position_is_flattened_at_the_hong_kong_close(self):
        """A position from the Asian session: its end is 16:00 in Hong Kong, not 16:00 in New York."""
        patch = mock.patch.object(config, "CITY_GOLD_ASIA", True)
        patch.start()
        self.addCleanup(patch.stop)
        eng = self.engine()
        w = next(w for w in eng.workers if w.asia and w.strategy == "vwap")
        asia = ss.asia_session(DAY + timedelta(days=1))
        p = {"opened": asia.open_ts + 3600, "sess": "asia", "side": 1}
        self.assertEqual(w.flat_ts(p), asia.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)
        us = {"opened": SESSION.open_ts + 3600, "side": 1}  # without "sess" (the old records too): New York
        self.assertEqual(w.flat_ts(us), SESSION.close_ts - config.CITY_FLAT_BEFORE_CLOSE * 60)

    def test_city_refuses_non_demo_accounts(self):
        desk = scalp_brokers.Mt5Desk({"mode": "live"}, now_fn=lambda: CLOCK[0])
        fake.ACCOUNT.trade_mode = fake.ACCOUNT_TRADE_MODE_CONTEST
        self.assertFalse(desk.refresh())
        self.assertIn("only in a demo", desk.reason)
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
        """3 Dec: as soon as the AI bot closed MT5 for a restart, the city started it by itself ("terminal
        process already started", "MT5 did not close within 60 s"). Now it waits for the AI bot up to 90 s."""
        exe = os.path.join(tempfile.mkdtemp(), "terminal64.exe")  # connect() wants a real file
        open(exe, "w").close()
        self.addCleanup(shutil.rmtree, os.path.dirname(exe), True)
        desk = scalp_brokers.Mt5Desk({"mode": "live", "terminal": exe}, now_fn=lambda: CLOCK[0])
        running = []
        desk.running_fn = lambda path: running
        CLOCK[0] = SESSION.open_ts + 3600
        self.assertFalse(desk.refresh())
        self.assertIn("waiting for the AI bot", desk.reason)
        self.assertFalse(desk.attached)           # does not start MT5 by itself
        CLOCK[0] += 30
        running.append(4321)                      # the AI bot started it
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)
        desk.attached, running[:] = False, []     # closed again, and the AI bot does not start it
        desk.refresh()
        CLOCK[0] += 91
        self.assertTrue(desk.refresh())           # after 90 s the city starts it by itself

    def test_city_holds_off_while_mt5_restarts(self):
        """4 Dec at 01:55: the AI bot closed MT5 for a restart with Algo Trading; the process was still closing, the
        city connected right away and started a new MT5 without the setting. After losing MT5 the city waits 30 s."""
        exe = os.path.join(tempfile.mkdtemp(), "terminal64.exe")
        open(exe, "w").close()
        self.addCleanup(shutil.rmtree, os.path.dirname(exe), True)
        desk = scalp_brokers.Mt5Desk({"mode": "live", "terminal": exe}, now_fn=lambda: CLOCK[0])
        running = [4321]                          # MT5 is running
        desk.running_fn = lambda path: running
        CLOCK[0] = SESSION.open_ts + 3600
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)
        with mock.patch.object(fake, "terminal_info", return_value=None):  # the AI bot closes MT5
            self.assertFalse(desk.refresh())
        self.assertFalse(desk.attached)
        self.assertIn("restarting", desk.reason)  # the old process is still in the list, but the city does not connect
        CLOCK[0] += 10
        self.assertFalse(desk.refresh())
        self.assertFalse(desk.attached)
        CLOCK[0] += 25                            # 35 s after the loss: MT5 is running again (started by the AI bot)
        self.assertTrue(desk.refresh())
        self.assertTrue(desk.attached)

    def test_broker_zone_only_from_live_ticks(self):
        """An old or re-stamped tick (the market is closed) does not change the broker's time zone."""
        desk = scalp_brokers.Mt5Desk({"mode": "live"}, now_fn=lambda: CLOCK[0])
        CLOCK[0] = SESSION.close_ts + 4 * 3600
        stale = CLOCK[0] - 7200
        fake.set_tick(2650, 2650.2, server_time=stale)  # the last tick is from hours ago
        self.assertIsNone(desk.update_offset("XAUUSD"))
        for k in range(3):  # MT5 re-stamps the old tick (time_msc changes), the time does not move
            CLOCK[0] += 60
            fake.set_tick(2650, 2650.2 + k / 100, server_time=stale)
            self.assertIsNone(desk.update_offset("XAUUSD"))
        for k in range(2):  # a live market: the tick time moves with the clock
            CLOCK[0] += 30
            fake.set_tick(2650.1, 2650.3, server_time=CLOCK[0] + SERVER_OFFSET)
            desk.update_offset("XAUUSD")
        self.assertEqual(desk.offset, SERVER_OFFSET)
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "day": None, "mt5_offset": -7200, "workers": {}}, f)
        self.assertIsNone(self.engine().mt5.offset)  # the old field is not trusted
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "day": None, "mt5_offset_v2": 7200, "workers": {}}, f)
        self.assertEqual(self.engine().mt5.offset, 7200)

    def test_repair_refuses_misaligned_bars(self):
        """If the bars do not match the entry price (a wrong time zone), the trade is not touched."""
        fake.TERMINAL.trade_allowed = False
        t_open, t_book = SESSION.open_ts + 3600 + 4, SESSION.open_ts + 6 * 3600 + 23
        eng = self.engine()
        CLOCK[0] = t_book
        eng.day = DAY
        w = next(w for w in eng.workers if w.name == "GOLD VWAP")
        w.reset_day(DAY)
        entry = round(gold_price(t_open) + 40, 2)  # a price that the bars do not have at that moment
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
        """MetaQuotes-Demo shows USTEC but does not allow trading in it: NAS100 VWAP simulates without
        sending orders, and the city says why (once). Gold keeps trading on the demo."""
        add_index(fake.SYMBOL_TRADE_MODE_DISABLED)
        self.with_index_robot()
        eng = self.engine()
        seen, event = [], eng.event  # all events (eng.events keeps only the last 40)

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
        # it tests (TEST trades, apart from the real ones); 4 Dec: at 300 USD per trade it soon reaches the daily goal
        self.assertGreater(nas["test"]["trades"] + (1 if nas["position"] else 0), 0, nas["thoughts"][-4:])
        self.assertEqual(nas["trades"], 0)  # not a single real one
        ev = [e for e in seen if e.get("act") == "broker"]
        self.assertEqual(len(ev), 1, ev)
        self.assertIn("NAS100 VWAP", ev[0]["text"])

    def test_rejected_order_is_not_resent_every_minute(self):
        """USTEC looks tradable, but the server refuses with 10017 (Trade disabled), as on 1 Dec (11 refusals in
        an hour): after the first refusal the robot switches to simulation. Another refusal: a new try after 5 min."""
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
        self.assertGreater(w.test["trades"] + (1 if w.pos else 0), 0)  # it simulates (TEST) after the refusal
        self.assertEqual(w.trades, 0)
        self.assertEqual(w.pos and w.pos["kind"], w.pos and "mt5sim")
        gold = [x for x in sent_at if x[0] == "XAUUSD"]
        self.assertTrue(gold)
        for magic in {m for _, m, _ in gold}:
            ts = [t for _, m, t in gold if m == magic]
            self.assertTrue(all(b - a >= 5 * 60 for a, b in zip(ts, ts[1:])), (magic, ts))
        # a gold robot for which "the market is closed" (4 Dec: GOLD VWAP trades only in Asia)
        g = next(x for x in eng.workers if x.spec.get("magic") in {m for _, m, _ in gold})
        self.assertTrue(g.live)  # a closed market is not disabled trading
        self.assertTrue(any("next try at" in t["text"] for t in g.thoughts), list(g.thoughts))

    def test_two_robots_share_one_contract(self):
        """QQQ OG and QQQ TREND buy the same contract: in Alpaca that is one position. Each robot
        sells only its own contracts and counts the profit only for them. On 1 Dec QQQ OG sold the contracts
        of QQQ TREND too, and the latter recorded the profit of both as its own (+$211 instead of +$90)."""
        with open(config.ENV_FILE, "w") as f:
            f.write(f"ALPACA_API_KEY_ID={KEY_ID}\nALPACA_API_SECRET_KEY={SECRET}\nALPACA_PAPER=true\n")
        eng = self.engine()
        with open(city_bot.CONTROL_FILE, "w") as f:  # no other trades during the test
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

        def cash(sym):  # what was really earned at the broker (sales minus purchases)
            return round(sum((1 if o["side"] == "sell" else -1) * float(o["filled_avg_price"]) * 100 *
                             int(o["filled_qty"]) for o in BROKER.orders.values()
                             if o.get("symbol") == sym and o.get("status") == "filled"), 2)

        c, q_og, q_tr = buy_both()
        self.assertEqual(int(BROKER.positions[c]["qty"]), q_og + q_tr)
        CLOCK[0] += 120
        eng.step()
        for w in (og, tr):  # the profit is only for the robot's contracts, not for the shared position
            self.assertAlmostEqual(w.pos["pnl"], round((w.pos["now"] - w.pos["entry"]) * 100 * w.pos["qty"], 2))
        og.pos["flatten"] = True
        for _ in range(2):
            CLOCK[0] += 5
            eng.step()
        self.assertIsNone(og.pos)
        dels = [b for m, b in BROKER.requests if m == "DELETE"]
        self.assertEqual(dels[-1], {"symbol": c, "qty": str(q_og)})
        self.assertEqual(int(BROKER.positions[c]["qty"]), q_tr)  # the contracts of QQQ TREND are still there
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
        # The person closes everything in the Alpaca app: each robot records only its own contracts.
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
        """The "alpaca" file on the desktop, as copied from the Alpaca site: the keys are checked (the wrong
        secret is skipped), saved to .env, and the options move to Alpaca. The secret appears nowhere."""
        bad = "Zz9" * 13 + "Q"  # 40 characters, but not the key's secret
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
        self.assertIn("alpaca.txt", env)  # where they were taken from
        self.assertEqual(open(path, encoding="utf-8").read(), text)  # the person's file is not touched
        ev = [e for e in eng.events if e.get("act") == "broker"]
        self.assertEqual(len(ev), 1)
        self.assertIn("PKTE...90AB", ev[0]["text"])
        snap = json.load(open(city_bot.CITY_FILE, encoding="utf-8"))
        self.assertEqual(snap["brokers"]["alpaca"]["state"], "ok")
        self.assertEqual(snap["brokers"]["data"]["source"], "alpaca")
        for blob in ("\n".join(logs.output), json.dumps(snap), open(city_bot.STATE_FILE, encoding="utf-8").read()):
            self.assertNotIn(SECRET, blob)
            self.assertNotIn(bad, blob)
        # the next minutes: the keys are in .env, the file is not read again
        n = self.account_calls()
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n + 1)  # only the usual account check
        self.assertEqual(len([e for e in eng.events if e.get("act") == "broker"]), 1)

    def test_bad_or_live_keys_in_desktop_file(self):
        path = os.path.join(self.desk, "Alpaca keys.txt")
        with open(path, "w", encoding="utf-16") as f:  # Notepad can write UTF-16 too
            f.write(f"\u041a\u043b\u044e\u0447: {KEY_ID}\n\u0422\u0430\u0439\u043d\u0430: {'x' * 40}\n")
        CLOCK[0] = SESSION.open_ts - 1800
        eng = self.engine()
        eng.alpaca_client()
        self.assertEqual(eng.alpaca_state, "no_keys")
        self.assertIn("did not accept", eng.alpaca_reason)
        self.assertFalse(os.path.exists(config.ENV_FILE))
        n = self.account_calls()
        self.assertEqual(n, 1)
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n)  # the same file: no new attempts with Alpaca
        # real-money keys: they are not sent anywhere
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"API Key ID: AKLIVEKEY1234567890XY\nSecret Key: {SECRET}\n")
        os.utime(path, (CLOCK[0] + 5, CLOCK[0] + 5))
        CLOCK[0] += 61
        eng.alpaca_client()
        self.assertEqual(self.account_calls(), n)
        self.assertIn("real money", eng.alpaca_reason)
        # the person fixes the file: at the next check the keys are in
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
        self.assertEqual(p(f"Secret: {SECRET}\nKey ID: {KEY_ID}")[0][0], (KEY_ID, SECRET))  # the secret comes first
        two = p(f"old\nKey: PKOLDKEY12345678901A\nSecret: {sec2}\nnew\nKey: {KEY_ID}\nSecret: {SECRET}")[0]
        self.assertEqual(two[:2], [("PKOLDKEY12345678901A", sec2), (KEY_ID, SECRET)])
        self.assertEqual(p("Endpoint: https://paper-api.alpaca.markets/v2 account PA3ABCDE1234"), ([], set()))
        self.assertEqual(p(f"Key: AKLIVEKEY1234567890XY Secret: {SECRET}"), ([], {"AK"}))
        self.assertLessEqual(len(p(" ".join(f"PKKEY{i:015d}" for i in range(4)) + " " +
                                   " ".join(sec2[:-1] + str(i) for i in range(4)))[0]), 6)

    def test_battery_warnings(self):
        """Laptop on battery: the city warns when the charger is unplugged, at 30% and 15%, and when plugged in."""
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
        # on battery again, then a restart: the second "unplugged" is not repeated after the restart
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
        """The battery runs out before Monday's session, the laptop wakes up on Wednesday at 10:30:
        Monday and Tuesday are missed, Wednesday lacks 60 minutes, and the city says why."""
        eng = self.engine()
        self.run_day(eng, SESSION.open_ts - 1800, SESSION.open_ts - 600, step=60)
        eng.power = {"ac": False, "pct": 4, "left": 60}
        eng.save_state()
        wake = SESSION.open_ts + 2 * 86400 + 3600
        CLOCK[0] = wake
        eng2 = self.engine()  # a restart or going on after sleep: "alive until" comes from the state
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
        # a short restart (under 5 min) is not sleep
        eng2.save_state()
        CLOCK[0] = wake + 200
        eng3 = self.engine()
        eng3.step()
        self.assertEqual(sum(1 for e in eng3.events if e.get("act") == "outage"), 1)
        # a day without trades but with sleep stays in the history
        eng3.archive_day(date(2026, 12, 2))
        days = {d["date"]: d for d in json.load(open(city_bot.DAYS_FILE, encoding="utf-8"))["days"]}
        self.assertEqual(days["2026-12-02"]["asleep_min"], 60)
        self.assertNotIn("missed", days["2026-12-02"])

    def test_fix_file_records_old_outages(self):
        """The sleep from before this version (Friday partly, Monday completely) comes with city_fix.json."""
        with open(city_bot.DAYS_FILE, "w", encoding="utf-8") as f:
            json.dump({"version": 1, "days": [{"date": "2026-11-27", "pnl": -100.0, "trades": 3, "wins": 1,
                                               "losses": 2, "workers": {}, "final": True}]}, f)
        fri = ss.session_for(date(2026, 11, 27))  # after Thanksgiving: until 13:00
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
        # an older file without thoughts: they are collected from the robot's events today, without the name in front
        with open(city_bot.STATE_FILE, encoding="utf-8") as f:
            st = json.load(f)
        for v in st["workers"].values():
            v.pop("thoughts", None)
        with open(city_bot.STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(st, f)
        eng3 = self.engine()
        traded = [w for w in eng3.workers if w.history]
        self.assertTrue(traded)
        for w in traded:  # from the history (it is the repaired one): a buy and a close for every trade
            th = list(w.thoughts)
            self.assertEqual(sum(1 for t in th if t["kind"] == "fire"), min(len(w.history), 7), (w.name, th))
            self.assertEqual([t["t"] for t in th], sorted(t["t"] for t in th))
            last = w.history[-1]
            self.assertTrue(any(t["t"] == last["t"] and t["kind"] in ("win", "loss") for t in th), th)
        self.assertEqual([w.name for w in eng3.workers if not w.history and w.thoughts], [])
        # a new day: yesterday's thoughts do not stay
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
        fake.POSITIONS.append(type("P", (), {"magic": 0, "symbol": "XAUUSD"})())  # 8 Dec: opened by hand in MT5
        self.assertTrue(rm.can_open_position("XAUUSD"))
        fake.POSITIONS.append(type("P", (), {"magic": config.MAGIC_NUMBER, "symbol": "XAUUSD"})())
        self.assertFalse(rm.can_open_position("XAUUSD"))


if __name__ == "__main__":
    unittest.main()
