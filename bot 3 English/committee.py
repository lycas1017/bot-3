"""
committee.py (27 Dec): the robots and the hourly strategies vote together.
Every strategy that signals BUY or SELL on a market casts a vote that stays valid for CITY_VOTE_WINDOW_MINUTES.
A city robot may open a trade only if at least CITY_VOTE_MIN different strategies (its own included) agree and
they outnumber the other side. CITY_VOTE_MIN = 0 or 1 turns the gate off. Decisions go to logs/committee.csv.
It can only stop an entry; it never opens a trade on its own and never changes the lot, the stop or the target.
"""
import csv
import logging
import os
from datetime import datetime, timezone

import config

log = logging.getLogger("city")
H1_STRATEGIES = ("bollinger", "fibonacci", "structure_breakout")
H1_BARS = 300


class Committee:
    def __init__(self):
        self.votes = {}        # (market, strategy) -> (side, time)
        self._h1_done = {}     # market -> the hour already evaluated

    def minimum(self):
        return int(getattr(config, "CITY_VOTE_MIN", 0) or 0)

    def vote(self, market, strategy, side, now):
        if side:
            self.votes[(market, strategy)] = (1 if side > 0 else -1, now)

    def count(self, market, side, now):
        """(strategies agreeing with side, strategies against it) among the votes still valid."""
        window = 60 * float(getattr(config, "CITY_VOTE_WINDOW_MINUTES", 60))
        live = {k[1]: v[0] for k, v in self.votes.items() if k[0] == market and 0 <= now - v[1] <= window}
        return (sorted(n for n, s in live.items() if s == side), sorted(n for n, s in live.items() if s != side))

    def block(self, market, strategy, side, now):
        """'' or the reason why this entry is not allowed."""
        need = self.minimum()
        if need <= 1:
            return ""
        self.vote(market, strategy, side, now)
        agree, against = self.count(market, side, now)
        ok = len(agree) >= need and len(agree) > len(against)
        self._record(market, strategy, side, now, agree, against, ok)
        if ok:
            return ""
        return f"committee: {len(agree)} for, {len(against)} against (needs {need} and a majority)"

    def refresh_h1(self, market, symbol, now):
        """Once an hour: what Bollinger, Fibonacci and the structure breakout say on the last closed H1 candle."""
        hour = int(now // 3600)
        if self.minimum() <= 1 or not symbol or self._h1_done.get(market) == hour:
            return
        self._h1_done[market] = hour
        try:
            import MetaTrader5 as mt5
            import pandas as pd
            import signal_engine
            from features import add_features

            rates = mt5.copy_rates_from_pos(symbol, mt5.TIMEFRAME_H1, 1, H1_BARS)
            if rates is None or len(rates) < H1_BARS:
                self._h1_done.pop(market, None)
                return
            df = pd.DataFrame(rates)
            df["time"] = pd.to_datetime(df["time"], unit="s")
            df = add_features(df.set_index("time")[["open", "high", "low", "close", "tick_volume"]])
            base = {k: getattr(config, k) for k in dir(config) if k.isupper()}
            for name in H1_STRATEGIES:
                over = dict(base, BOT_STRATEGY=name, BOLLINGER_CONFIRMATION_STRATEGIES=(), BOLLINGER_MIN_CONFIRMERS=0)
                settings = signal_engine.signal_settings(type("Cfg", (), over))
                side = signal_engine.decide(df, settings).side
                if side:
                    self.vote(market, name, 1 if side in (1, "BUY", "buy") else -1, now)
        except Exception as e:  # noqa: BLE001 - the vote must never stop the city
            log.warning(f"committee: no H1 vote for {market}: {e}")

    def _record(self, market, strategy, side, now, agree, against, ok):
        try:
            path = os.path.join(config.LOG_DIR, "committee.csv")
            new = not os.path.exists(path)
            os.makedirs(config.LOG_DIR, exist_ok=True)
            with open(path, "a", newline="", encoding="utf-8-sig") as f:
                w = csv.writer(f)
                if new:
                    w.writerow(["time_utc", "market", "robot_strategy", "side", "for", "against", "decision"])
                w.writerow([datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d %H:%M:%S"), market, strategy,
                            "BUY" if side > 0 else "SELL", " ".join(agree), " ".join(against),
                            "enter" if ok else "skip"])
        except OSError as e:
            log.warning(f"committee: could not write the journal: {e}")
