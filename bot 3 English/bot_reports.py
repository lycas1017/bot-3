"""
bot_reports.py
--------------
8 Dec: The reports the bot writes by itself (without Claude), and the weekly check of the robots.

  Morning (MORNING_REPORT_TIME, weekdays): yesterday's result, the open trades, today's important news
      (the pauses), the checks (Algo Trading, charger, the brake).
  Evening (EVENING_REPORT_TIME, weekdays): today's trades by session (Asia, London, New York) against the
      average from the check on history (replay_expectations.json), the best and the worst trade.
  Friday (WEEKLY_REPORT_TIME): the week by robot, session and hour, Sharpe and maximum drawdown, the losing trades.
      A robot that lost money over the last CITY_BENCH_DAYS days (and a Sharpe below CITY_BENCH_SHARPE) is paused
      (CITY_AUTO_BENCH), as from the phone, and starts again with the button there.

The reports go to logs/notifications.json (the phone shows them) and to Telegram, if it is set up (notifier.py).
"""
import csv
import json
import math
import os
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import config
import scalp_strategies as ss
from notifier import notify

TRADES_FILE = STATE_FILE = CONTROL_FILE = None  # None = in config.LOG_DIR (the tests and the check move them)


def _log_path(override, name):
    return override or os.path.join(config.LOG_DIR, name)


EXPECT_FILE = os.path.join(config.BASE_DIR, "replay_expectations.json")
SESSION_NAMES = {"asia": "Asia", "london": "London", "us": "New York"}
# How the simulated trades are marked in city_trades.csv. The second name is from the rows that the older
# Bulgarian version wrote: without it they would count as real trades.
SIM_MODES = ("simulation", "\u0441\u0438\u043c\u0443\u043b\u0430\u0446\u0438\u044f")


def cfg(name, default):
    return getattr(config, name, default)


def usd(x):
    return f"{'+' if x > 0 else '-' if x < 0 else ''}${abs(x):,.0f}"


def hhmm(s, default):
    try:
        h, m = (int(x) for x in str(s or default).split(":"))
        return h, m
    except ValueError:
        h, m = (int(x) for x in default.split(":"))
        return h, m


# ---------- data ----------
def read_trades(path=None):
    """The robots' trades (real; the simulated ones apart): [{robot, market, mode, side, opened, closed, pnl}]."""
    out = []
    try:
        with open(path or _log_path(TRADES_FILE, "city_trades.csv"), encoding="utf-8-sig", newline="") as f:
            rows = list(csv.reader(f, delimiter=";"))
    except OSError:
        return out
    for r in rows[1:]:
        if len(r) < 13:
            continue
        try:
            opened = datetime.strptime(r[8], "%Y-%m-%d %H:%M:%S")
            closed = datetime.strptime(r[10], "%Y-%m-%d %H:%M:%S")
            pnl = float(r[12])
        except ValueError:
            continue
        out.append({"robot": r[1], "market": r[3], "mode": r[4], "side": r[5], "opened": opened, "closed": closed,
                    "pnl": pnl, "sim": r[4] in SIM_MODES, "why": r[14] if len(r) > 14 else ""})
    return out


def session_of(t, broker_options=False):
    """Which session a trade was opened in (by the computer's local time)."""
    ts = t["opened"].timestamp()
    if t.get("mode") == "Alpaca paper" or broker_options:
        return "us"
    d = datetime.fromtimestamp(ts, tz=timezone.utc).date()
    lo = ss.london_session(d)
    if lo.trading and lo.open_ts <= ts < lo.close_ts:
        return "london"
    a = ss.asia_session(d)
    if a.trading and a.open_ts - 3600 <= ts < a.close_ts + 600:
        return "asia"
    return "us"


def sharpe(daily):
    if len(daily) < 2:
        return 0.0
    m = sum(daily) / len(daily)
    sd = math.sqrt(sum((x - m) ** 2 for x in daily) / (len(daily) - 1))
    return 0.0 if sd == 0 else m / sd * math.sqrt(252)


def max_drawdown(pnls):
    peak = run = dd = 0.0
    for x in pnls:
        run += x
        peak = max(peak, run)
        dd = min(dd, run - peak)
    return dd


def stats(trades):
    n = len(trades)
    pnl = sum(t["pnl"] for t in trades)
    red = sum(t["pnl"] < 0 for t in trades)
    return {"n": n, "pnl": pnl, "red": red, "red_pct": (red / n * 100) if n else 0.0,
            "wins": sum(t["pnl"] > 0 for t in trades)}


def load_expectations(path=None):
    try:
        with open(path or EXPECT_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


# ---------- the texts ----------
def day_lines(trades, ai=None):
    """Lines for one day: total, by session, the AI bot, the best and the worst."""
    real = [t for t in trades if not t["sim"]]
    s = stats(real)
    lines = []
    if real:
        lines.append(f"Robots: {usd(s['pnl'])} from {s['n']} trades ({s['wins']} wins, {s['red']} losses).")
    else:
        lines.append("Robots: no real trades.")
    if ai:
        ai_pnl = sum(x["profit"] for x in ai)
        lines.append(f"AI gold bot: {usd(ai_pnl)} from {len(ai)} closed trade{'s' if len(ai) != 1 else ''}.")
    if real:
        best = max(real, key=lambda t: t["pnl"])
        worst = min(real, key=lambda t: t["pnl"])
        lines.append(f"Best: {best['robot']} {usd(best['pnl'])}. Worst: {worst['robot']} {usd(worst['pnl'])}.")
    return lines + sim_lines(trades)


def sim_lines(trades):
    """24 Dec: the simulated trades apart (not in the account): they decide which robot deserves orders."""
    sim = [t for t in trades if t["sim"]]
    if not sim:
        return []
    s = stats(sim)
    rob = defaultdict(list)
    for t in sim:
        rob[t["robot"]].append(t)
    ranked = sorted(rob, key=lambda k: -stats(rob[k])["pnl"])
    show = list(dict.fromkeys(ranked[:2] + [k for k in ranked if k.endswith(" 369")] + ranked[-2:]))
    return [f"Simulation, not on the account: {usd(s['pnl'])} from {s['n']} trades ({s['wins']} wins, {s['red']} losses).",
            "Simulated by robot: " + "; ".join(f"{k} {usd(stats(rob[k])['pnl'])} ({len(rob[k])}t)" for k in show) + "."]


def session_vs_replay(trades, expect):
    """By session: today's result against the average from the check on history."""
    exp = (expect or {}).get("sessions", {})
    by = defaultdict(list)
    opts = []
    for t in trades:
        if t["sim"]:
            continue
        if t.get("mode") == "Alpaca paper":  # options are not in the check on history: a separate line
            opts.append(t)
        else:
            by[session_of(t)].append(t)
    lines = []
    if opts:
        so = stats(opts)
        lines.append(f"Options (not in the replay): {usd(so['pnl'])} ({so['n']} trades, {so['red_pct']:.0f}% red)")
    for k in ("asia", "london", "us"):
        ts = by.get(k, [])
        e = exp.get(k)
        if not ts and not e:
            continue
        s = stats(ts)
        line = f"{SESSION_NAMES[k]}: {usd(s['pnl'])} ({s['n']} trades, {s['red_pct']:.0f}% red)"
        if e:
            line += f" vs replay average {usd(e.get('avg_pnl', 0))} ({e.get('trades', 0):.1f} trades, {e.get('red_pct', 0):.0f}% red)"
        lines.append(line)
    return lines


def week_lines(trades, expect, today):
    """The weekly report: by robot, by session, the worst hours, Sharpe, the maximum drawdown."""
    start = today - timedelta(days=today.weekday())
    wk = [t for t in trades if not t["sim"] and start <= t["closed"].date() <= today]
    s = stats(wk)
    lines = [f"Week {start:%d %b}-{today:%d %b}: {usd(s['pnl'])} from {s['n']} trades, {s['red_pct']:.0f}% red."]
    daily = defaultdict(float)
    for t in wk:
        daily[t["closed"].date()] += t["pnl"]
    if len(daily) >= 2:
        lines.append(f"Sharpe (this week): {sharpe(list(daily.values())):.2f}. Biggest drop: "
                     f"{usd(max_drawdown([t['pnl'] for t in sorted(wk, key=lambda x: x['closed'])]))}.")
    rob = defaultdict(list)
    for t in wk:
        rob[t["robot"]].append(t)
    if rob:
        lines.append("By robot: " + "; ".join(f"{k} {usd(stats(v)['pnl'])} ({stats(v)['n']}t, {stats(v)['red_pct']:.0f}% red)"
                                              for k, v in sorted(rob.items(), key=lambda kv: -stats(kv[1])['pnl'])) + ".")
    sess = defaultdict(list)
    for t in wk:
        sess[session_of(t)].append(t)
    exp = (expect or {}).get("sessions", {})
    for k in ("asia", "london", "us"):
        if sess.get(k):
            n_sess = len({t["opened"].date() for t in sess[k]})
            avg = stats(sess[k])["pnl"] / max(1, n_sess)
            e = exp.get(k)
            lines.append(f"{SESSION_NAMES[k]}: {usd(stats(sess[k])['pnl'])} in {n_sess} sessions, average {usd(avg)}"
                         + (f" (replay average {usd(e['avg_pnl'])})" if e and "avg_pnl" in e else "") + ".")
    hours = defaultdict(float)
    for t in wk:
        hours[t["opened"].hour] += t["pnl"]
    worst = [h for h in sorted(hours, key=lambda h: hours[h]) if hours[h] < 0][:3]
    if worst:
        lines.append("Worst hours: " + ", ".join(f"{h:02d}:00 {usd(hours[h])}" for h in worst) + ".")
    return lines + sim_lines([t for t in trades if start <= t["closed"].date() <= today])


def robots_to_bench(trades, today, days=None, min_trades=None, sharpe_max=None):
    """The robots with a loss over the last `days` days (at least min_trades real trades, Sharpe below sharpe_max)."""
    days = int(days or cfg("CITY_BENCH_DAYS", 28))
    min_trades = int(min_trades or cfg("CITY_BENCH_MIN_TRADES", 20))
    sharpe_max = float(cfg("CITY_BENCH_SHARPE", -0.5) if sharpe_max is None else sharpe_max)
    since = today - timedelta(days=days)
    by = defaultdict(list)
    for t in trades:
        if not t["sim"] and t["closed"].date() > since:
            by[t["robot"]].append(t)
    out = []
    for robot, ts in by.items():
        if len(ts) < min_trades:
            continue
        daily = defaultdict(float)
        for t in ts:
            daily[t["closed"].date()] += t["pnl"]
        sh = sharpe(list(daily.values()))
        pnl = sum(t["pnl"] for t in ts)
        if pnl < 0 and sh < sharpe_max:
            out.append((robot, pnl, sh, len(ts)))
    return out


# ---------- the schedule ----------
class Reporter:
    """Called by the city on every cycle (tick): sends the reports at their time, once a day."""

    def __init__(self, engine, *, trades_file=None, state_file=None, control_file=None):
        self.eng = engine
        self.trades_file = trades_file or _log_path(TRADES_FILE, "city_trades.csv")
        self.state_file = state_file or _log_path(STATE_FILE, "reports_state.json")
        self.control_file = control_file or _log_path(CONTROL_FILE, "city_control.json")
        self.state = self._load()

    def _load(self):
        try:
            with open(self.state_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.state_file), exist_ok=True)
            tmp = self.state_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.state, f)
            os.replace(tmp, self.state_file)
        except OSError:
            pass

    def due(self, key, now_local, hm, weekday_ok=True):
        h, m = hm
        if not weekday_ok:
            return False
        if (now_local.hour, now_local.minute) < (h, m) or now_local.hour >= 24:
            return False
        return self.state.get(key) != now_local.date().isoformat()

    def tick(self, now):
        if not cfg("REPORTS_ENABLED", True):
            return
        loc = datetime.fromtimestamp(now)
        wd = loc.weekday() < 5
        if self.due("morning", loc, hhmm(cfg("MORNING_REPORT_TIME", "08:00"), "08:00"), wd):
            self._run("morning", loc, self.morning)
        if self.due("evening", loc, hhmm(cfg("EVENING_REPORT_TIME", "23:10"), "23:10"), wd):
            self._run("evening", loc, self.evening)
        if self.due("weekly", loc, hhmm(cfg("WEEKLY_REPORT_TIME", "23:20"), "23:20"), loc.weekday() == 4):
            self._run("weekly", loc, self.weekly)

    def _run(self, key, loc, fn):
        self.state[key] = loc.date().isoformat()
        self._save()
        try:
            title, lines = fn(loc)
        except Exception as e:  # the report is secondary: an error in it does not stop the city
            import logging
            logging.getLogger("city").exception(f"Report {key}: {e}")
            return
        notify("\n".join(lines), kind="report", title=title, dedupe_seconds=60)

    # ---------- data from the city ----------
    def ai_closed(self, since_local):
        eng = self.eng
        if not (eng.mt5 and eng.mt5.ok):
            return []
        try:
            rows = eng.mt5.closed_trades(int(config.MAGIC_NUMBER), since_local.timestamp()) or []
        except Exception:
            return []
        return [r for r in rows if isinstance(r, dict) and r.get("profit") is not None]

    def open_lines(self):
        eng = self.eng
        out = []
        for w in eng.workers:
            p = w.pos
            if p and p.get("kind") not in ("mt5sim", "optsim"):
                out.append(f"{w.name} {w.word(p['side'])} {usd(p.get('pnl') or 0)}")
        if eng.mt5 and eng.mt5.ok:
            try:
                import MetaTrader5 as mt5
                for p in eng.mt5.all_positions() or []:
                    if getattr(p, "magic", 0) == int(config.MAGIC_NUMBER):
                        side = "BUY" if p.type == mt5.POSITION_TYPE_BUY else "SELL"
                        out.append(f"AI gold {side} {p.volume:g} lot {usd(float(p.profit))}")
            except Exception:
                pass
        return out

    def checks_line(self):
        eng = self.eng
        bits = []
        if eng.mt5 and eng.mt5.ok:
            bits.append("Algo Trading on" if getattr(eng.mt5, "trade_allowed", True) else "ALGO TRADING OFF")
        elif eng.mt5:
            bits.append("MT5 not connected")
        p = eng.power or {}
        if p.get("ac") is False:
            bits.append(f"ON BATTERY {p.get('pct')}%: plug the charger in")
        elif p.get("ac"):
            bits.append("charger in")
        b = eng.brake_info()
        for broker, a in b.get("accounts", {}).items():
            bits.append(f"{'MT5' if broker == 'mt5' else 'Alpaca'} {a['drop']:.1f}% below peak (brake at {b['percent']:g}%)")
        if b.get("tripped"):
            bits.append("DRAWDOWN BRAKE ON: tap Resume on the phone")
        st = eng.news.status(eng.now())
        if st.get("failing_hours", 0) >= 12:
            bits.append("news calendar not updating: using the saved one / built-in Fed and jobs dates")
        return "Checks: " + ", ".join(bits) + "." if bits else ""

    # ---------- the reports ----------
    def morning(self, loc):
        trades = read_trades(self.trades_file)
        prev = loc.date() - timedelta(days=3 if loc.weekday() == 0 else 1)
        y = [t for t in trades if t["closed"].date() == prev]
        ai = [x for x in self.ai_closed(datetime.combine(prev, datetime.min.time()))
              if datetime.fromtimestamp(x["time"]).date() == prev] if self.eng.mt5 else []
        lines = [f"{'Friday' if loc.weekday() == 0 else 'Yesterday'} ({prev:%a %d %b}):"] + day_lines(y, ai)
        op = self.open_lines()
        lines.append("Open now: " + ("; ".join(op) if op else "nothing") + ".")
        news = self.eng.news.upcoming(self.eng.now(), hours=24, markets=("XAUUSD", "EURUSD"))
        if news:
            before = cfg("NEWS_PAUSE_BEFORE_MINUTES", 10)
            after = cfg("NEWS_PAUSE_AFTER_MINUTES", 20)
            lines.append(f"Big news today (no new trades {before} min before to {after} min after): " +
                         "; ".join(f"{datetime.fromtimestamp(e['ts']):%H:%M} {e['country']} {e['title']}" for e in news) + ".")
        else:
            lines.append("Big news today: none on the calendar.")
        days = self.eng.load_days() if hasattr(self.eng, "load_days") else []
        miss = [d for d in days[-3:] if d.get("missed")]
        if miss:
            lines.append("Missed while the PC was off: " + ", ".join(d["date"] for d in miss) + ".")
        ck = self.checks_line()
        if ck:
            lines.append(ck)
        return f"Morning brief {loc:%a %d %b}", lines

    def evening(self, loc):
        trades = read_trades(self.trades_file)
        today = [t for t in trades if t["closed"].date() == loc.date()]
        ai = [x for x in self.ai_closed(datetime.combine(loc.date(), datetime.min.time()))
              if datetime.fromtimestamp(x["time"]).date() == loc.date()]
        lines = day_lines(today, ai)
        lines += session_vs_replay(today, load_expectations())
        op = self.open_lines()
        lines.append("Open overnight: " + ("; ".join(op) if op else "nothing") + ".")
        ck = self.checks_line()
        if ck:
            lines.append(ck)
        return f"Evening report {loc:%a %d %b}", lines

    def weekly(self, loc):
        trades = read_trades(self.trades_file)
        lines = week_lines(trades, load_expectations(), loc.date())
        benched = self.auto_bench(trades, loc.date())
        if benched:
            lines.append("Paused for losing over the last 4 weeks (turn back on from the phone): " +
                         "; ".join(f"{r} {usd(p)} in {n} trades, Sharpe {s:.2f}" for r, p, s, n in benched) + ".")
        return f"Weekly report {loc:%d %b}", lines

    def auto_bench(self, trades, today):
        if not cfg("CITY_AUTO_BENCH", True):
            return []
        bad = robots_to_bench(trades, today)
        if not bad:
            return []
        names = {w.name: w for w in self.eng.workers}
        try:
            with open(self.control_file, encoding="utf-8") as f:
                ctl = json.load(f)
        except (OSError, ValueError):
            ctl = {}
        paused = set(ctl.get("paused") or [])
        benched = dict(ctl.get("benched") or {})
        done = []
        for robot, pnl, sh, n in bad:
            w = names.get(robot)
            if w is None or w.id in paused:
                continue
            paused.add(w.id)
            benched[w.id] = {"date": today.isoformat(), "pnl": round(pnl, 2), "sharpe": round(sh, 2), "trades": n}
            done.append((robot, pnl, sh, n))
        if done:
            ctl["paused"], ctl["benched"] = sorted(paused), benched
            tmp = self.control_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(ctl, f)
            os.replace(tmp, self.control_file)
        return done
