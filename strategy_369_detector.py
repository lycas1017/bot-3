"""
strategy_369_detector.py
------------------------
Открива петте събития на 369 Time & Price (правила F369_TIME_PRICE_2026) в 1-минутни свещи:

  POI  цената взима връх или дъно на завършен период: 90-минутен цикъл, сесия, предишния ден или седмица
  SMT  сравнителният пазар (злато: сребро, EURUSD: GBPUSD и обратно) НЕ взима своето ниво от същия период
  SMR  обръщането: крайната точка на движението е потвърдена от следващите свещи
  CSD  свещ затваря с тялото си отвъд началото на движението, взело нивото, и връщането е достатъчно силно
  DOL  най-близкото още нетрогнато ниво в посоката на сделката - то е целта

Събитията трябва да станат в този ред и в един и същ 90-минутен цикъл от Лондон, Ню Йорк сутрин или
Ню Йорк следобед (часовете са по Ню Йорк, с лятното време). Стопът е отвъд крайната точка.

Детекторът чете свещите една по една и помни само миналото, затова на живо и в бектеста дава еднакъв
резултат и не може да "надникне" напред. Готовият контекст минава през проверката в strategy_369.py.
Тук няма MetaTrader и поръчки: само "има ли сетъп и къде са входът, стопът и целта".

Числата в F369Settings са инженерни решения, взети ПРЕДИ бектеста: публичният материал за 369 не ги дава.
"""
from collections import deque
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from execution_costs import new_york_offset_hours
from strategy_369 import (Strategy369Context, _canonical_symbol, evaluate_369_context, get_369_profile)

BAR_SECONDS = 60
CYCLE_MINUTES = 90
DAY_OPEN_MINUTE = 18 * 60  # търговският ден започва в 18:00 в Ню Йорк
# (сесия, начало и край в минути след 18:00 в Ню Йорк, 90-минутните ѝ цикли). Азия (18:00-02:30) само
# подрежда нивата за деня: в нея, и след 16:00, 369 не търси обръщане.
SESSIONS = (("asia", 0, 510, ()),
            ("london", 510, 780, ("LO1", "LO2", "LO3")),
            ("ny_am", 780, 1050, ("AM1", "AM2", "AM3")),
            ("ny_pm", 1050, 1320, ("PM1", "PM2", "PM3")))
SESSION_NAMES = {"asia": "Азия", "london": "Лондон", "ny_am": "Ню Йорк сутрин", "ny_pm": "Ню Йорк следобед"}
SESSION_MINUTES = {name: hi - lo for name, lo, hi, _cycles in SESSIONS}
EXPECTED_MINUTES = {"90m": CYCLE_MINUTES, "previous_day": 1320, "previous_week": 5 * 1320}
RANK = {"previous_week": 4, "previous_day": 3, "session": 2, "90m": 1}  # при няколко взети нива важи по-голямото


@dataclass(frozen=True)
class F369Settings:
    pivot_bars: int = 2             # SMR: толкова свещи без ново дъно/връх след крайната точка
    atr_period: int = 14            # ATR на 1-минутните свещи
    displacement_atr: float = 1.0   # CSD: връщането от крайната точка е поне толкова ATR
    stop_buffer_atr: float = 0.10   # стопът е толкова ATR отвъд крайната точка
    min_reward_risk: float = 1.0    # без сделка, ако целта (DOL) е по-близо от стопа
    max_skew_seconds: int = 60      # толкова най-много може да изостава сравнителният пазар
    min_coverage: float = 0.6       # период с по-малко от този дял свещи (празник, прекъсване) не дава нива
    run_lookback: int = 45          # най-дълго назад се търси началото на движението (свещи)


@dataclass(frozen=True)
class Place:
    """Къде във времето на 369 е дадена минута."""
    day: date           # търговският ден (18:00 в Ню Йорк отваря следващия)
    session: str        # asia | london | ny_am | ny_pm | "" (16:00-18:00)
    cycle: str          # LO1..LO3, AM1..AM3, PM1..PM3 | ""


@dataclass
class Pool:
    """Ниво с ликвидност: върхът или дъното на завършен период, за основния и за сравнителните пазари."""
    kind: str
    name: str
    top: bool
    level: float
    levels: dict                                   # сравнителен пазар -> неговото съответно ниво
    taken: Optional[int] = None                    # кога основният пазар го е взел
    comp_taken: dict = field(default_factory=dict)  # сравнителен пазар -> кога го е взел


@dataclass
class _Setup:
    side: int
    pool: Pool
    day: date
    cycle: str
    poi_time: int
    failed: tuple          # сравнителните пазари, които не са взели нивото си (SMT)
    extreme: float
    extreme_time: int
    extreme_index: int
    key: Optional[float]   # началото на движението, взело нивото: затваряне отвъд него е CSD


@dataclass(frozen=True)
class F369Signal:
    symbol: str
    side: int              # 1 = BUY, -1 = SELL
    cycle: str
    entry: float           # затварянето на потвърждаващата свещ
    stop: float
    target: float
    poi_name: str
    poi_level: float
    dol_name: str
    smr_level: float
    csd_level: float
    poi_time: int
    smt_time: int
    smr_time: int
    csd_time: int          # краят на потвърждаващата свещ: по-рано сигналът не съществува
    atr: float
    context: Strategy369Context

    @property
    def reward_risk(self):
        return abs(self.target - self.entry) / abs(self.entry - self.stop)

    @property
    def text(self):
        word = "BUY" if self.side > 0 else "SELL"
        return (f"369 {self.cycle}: {word}, взето ниво {self.poi_name} ({self.poi_level:g}), "
                f"{'/'.join(self.context.smt_confirming_symbols)} не го потвърди, обръщане от {self.smr_level:g}, "
                f"затваряне отвъд {self.csd_level:g}; цел {self.dol_name} ({self.target:g}), "
                f"печалба към риск {self.reward_risk:.1f}")


_places = {}


def locate(ts) -> Place:
    """Търговският ден, сесията и 90-минутният цикъл на дадена минута (UTC секунди)."""
    slot = int(ts) // 1800  # всички граници са на кръгъл или половин час
    hit = _places.get(slot)
    if hit is not None:
        return hit
    start = slot * 1800
    ny = start + new_york_offset_hours(datetime.fromtimestamp(start, tz=timezone.utc)) * 3600
    day = datetime.fromtimestamp(ny + 6 * 3600, tz=timezone.utc).date()
    minute = (ny // 60 - DAY_OPEN_MINUTE) % 1440
    place = Place(day, "", "")
    for name, lo, hi, cycles in SESSIONS:
        if lo <= minute < hi:
            place = Place(day, name, cycles[(minute - lo) // CYCLE_MINUTES] if cycles else "")
    if len(_places) > 20_000:
        _places.clear()
    _places[slot] = place
    return place


class Detector369:
    """Една двойка пазари (основен + сравнителни). update() се вика с всяка затворена 1-мин свещ, по ред."""

    def __init__(self, symbol, comparators, settings=None):
        profile = get_369_profile(symbol)
        if profile is None:
            raise ValueError(f"369 няма профил за {symbol}: сравнителният пазар не е определен")
        relations = {c.symbol: c.relationship for c in profile.comparators}
        self.symbol, self.comparators = symbol, tuple(comparators)
        canon = {name: _canonical_symbol(name) for name in self.comparators}
        unknown = [name for name in self.comparators if canon[name] not in relations]
        missing = {c.symbol for c in profile.comparators if c.required} - set(canon.values())
        if unknown or missing:
            raise ValueError(f"369 за {symbol}: непознат сравнителен пазар {unknown}" if unknown else
                             f"369 за {symbol}: липсва сравнителният пазар {sorted(missing)}")
        self.profile = profile
        self.settings = settings or F369Settings()
        self.inverse = {name: relations[canon[name]] == "inverse" for name in self.comparators}
        self.pools = []
        self.setups = {}         # посока -> _Setup
        self.last_t = None
        self.last_reason = ""    # защо последният сетъп не стана сделка (за лога и телефона)
        self.place = None
        self._periods = {}       # вид период -> [ключ, {пазар: [връх, дъно, брой свещи]}]
        self._seen = {}          # сравнителен пазар -> времето на последната му свещ
        self._bars = deque(maxlen=max(self.settings.run_lookback, self.settings.atr_period) + 2)
        self._index = -1
        self._atr, self._true_ranges, self._prev_close = None, [], None
        self._chop = None        # (ден, цикъл), в който SMT е имало и в двете посоки

    # ---------- вход: една затворена свещ ----------
    def update(self, bar, comparators) -> Optional[F369Signal]:
        """bar: затворена свещ на основния пазар; comparators: {пазар: свещта му за същата минута или None}.
        Връща сигнал само когато петото условие току-що е изпълнено. Стара или повторена свещ се прескача."""
        if self.last_t is not None and bar.t <= self.last_t:
            return None
        self.last_t = bar.t
        self.place = place = locate(bar.t)
        self._roll_periods(place)
        self._index += 1
        self._bars.append(bar)
        self._update_atr(bar)
        for name in self.comparators:
            other = comparators.get(name)
            if other is not None and other.t == bar.t:
                self._seen[name] = other.t
                self._mark_comparator(name, other)
                self._add(name, other)
        swept = self._sweep(bar)
        self._add(self.symbol, bar)
        if place.cycle:
            for side in (1, -1):
                if swept[side]:
                    self._on_poi(side, swept[side], bar, place)
        for side in (1, -1):
            signal = self._advance(side, bar, place)
            if signal is not None:
                return signal
        return None

    @property
    def atr(self):
        return self._atr

    def watching(self):
        """Сетъпите в момента: [(посока, взетото ниво, обърнала ли се е цената, нивото за CSD)]. Само за показване."""
        return [(side, s.pool.name, self._index - s.extreme_index >= self.settings.pivot_bars, s.key)
                for side, s in self.setups.items()]

    # ---------- нивата ----------
    @staticmethod
    def _keys(place):
        week = place.day - timedelta(days=place.day.weekday())
        return {"90m": (place.day, place.cycle) if place.cycle else None,
                "session": (place.day, place.session) if place.session else None,
                "previous_day": (place.day,), "previous_week": (week,)}

    def _roll_periods(self, place):
        """Завършилите периоди стават нива; нивата от стария ден отпадат."""
        for kind, key in self._keys(place).items():
            current = self._periods.get(kind)
            if current is not None and current[0] == key:
                continue
            if current is not None and current[0] is not None:
                self._finish(kind, *current)
            self._periods[kind] = [key, {}]
            if kind == "previous_day" and current is not None:
                self.pools = [p for p in self.pools if p.kind not in ("90m", "session")]

    def _finish(self, kind, key, ranges):
        expected = SESSION_MINUTES[key[1]] if kind == "session" else EXPECTED_MINUTES[kind]
        own = ranges.get(self.symbol)
        need = expected * self.settings.min_coverage
        if kind in ("previous_day", "previous_week"):
            self.pools = [p for p in self.pools if p.kind != kind]
        if own is None or own[2] < need:
            return
        others = {name: r for name, r in ranges.items() if name != self.symbol and r[2] >= need}
        label = {"90m": key[-1], "session": SESSION_NAMES.get(key[-1]), "previous_day": "вчера",
                 "previous_week": "миналата седмица"}[kind]
        for top in (True, False):
            levels = {name: r[0 if top != self.inverse[name] else 1] for name, r in others.items()}
            self.pools.append(Pool(kind, f"{label} {'връх' if top else 'дъно'}", top, own[0 if top else 1], levels))

    def _add(self, name, bar):
        for key, ranges in self._periods.values():
            if key is None:
                continue
            r = ranges.get(name)
            if r is None:
                ranges[name] = [bar.h, bar.l, 1]
            else:
                r[0], r[1], r[2] = max(r[0], bar.h), min(r[1], bar.l), r[2] + 1

    def _mark_comparator(self, name, bar):
        for p in self.pools:
            level = p.levels.get(name)
            if level is None or name in p.comp_taken:
                continue
            up = p.top != self.inverse[name]
            if (bar.h > level) if up else (bar.l < level):
                p.comp_taken[name] = bar.t

    def _sweep(self, bar):
        """{1: взетите дъна (бичи сетъп), -1: взетите върхове (мечи сетъп)} - само току-що взетите."""
        out = {1: [], -1: []}
        for p in self.pools:
            if p.taken is None and ((bar.h > p.level) if p.top else (bar.l < p.level)):
                p.taken = bar.t
                out[-1 if p.top else 1].append(p)
        return out

    def _update_atr(self, bar):
        prev = self._prev_close
        tr = bar.h - bar.l if prev is None else max(bar.h - bar.l, abs(bar.h - prev), abs(bar.l - prev))
        self._prev_close, n = bar.c, self.settings.atr_period
        if self._atr is not None:
            self._atr = (self._atr * (n - 1) + tr) / n
            return
        self._true_ranges.append(tr)
        if len(self._true_ranges) == n:
            self._atr = sum(self._true_ranges) / n

    # ---------- събитията ----------
    def _on_poi(self, side, swept, bar, place):
        """POI + SMT: нивото е взето от основния пазар, а поне един сравнителен не е взел своето."""
        if self._chop == (place.day, place.cycle):
            return
        for name in self.comparators:
            if bar.t - self._seen.get(name, -10**12) > self.settings.max_skew_seconds:
                self.last_reason = f"SMT: няма пресни свещи на {name}"
                return
        for pool in sorted(swept, key=lambda p: RANK[p.kind], reverse=True):
            if any(name not in pool.levels for name in self.comparators):
                self.last_reason = f"SMT: няма съответно ниво ({pool.name}) за {'/'.join(self.comparators)}"
                continue
            failed = tuple(name for name in self.comparators if name not in pool.comp_taken)
            if not failed:
                self.last_reason = f"SMT: и сравнителният пазар взе {pool.name}"
                continue
            self.setups[side] = _Setup(side, pool, place.day, place.cycle, bar.t, failed,
                                       bar.l if side > 0 else bar.h, bar.t, self._index, self._run_start(side))
            break
        if len(self.setups) == 2:  # разминаване и при върховете, и при дъната: няма посока до края на цикъла
            self.setups.clear()
            self._chop = (place.day, place.cycle)
            self.last_reason = f"SMT и в двете посоки в {place.cycle}: без посока до края на цикъла"

    def _run_start(self, side):
        """Отварянето на първата от поредните свещи в посоката на движението, стигнало до крайната точка."""
        bars = list(self._bars)
        if bars and (bars[-1].c - bars[-1].o) * side > 0:
            bars.pop()  # самата крайна свещ вече се е обърнала
        key = None
        for b in reversed(bars[-self.settings.run_lookback:]):
            if (b.c - b.o) * side >= 0:
                break
            key = b.o
        return key

    def _advance(self, side, bar, place):
        """SMR -> CSD -> DOL за сетъпа в тази посока, ако има такъв."""
        s, cfg = self.setups.get(side), self.settings
        if s is None:
            return None
        if (place.day, place.cycle) != (s.day, s.cycle):
            return self._cancel(side, f"CSD: цикълът {s.cycle} свърши без потвърждение")
        if all(name in s.pool.comp_taken for name in s.failed):
            return self._cancel(side, f"SMT отпадна: и {'/'.join(s.failed)} взе {s.pool.name}")
        edge = bar.l if side > 0 else bar.h
        if (s.extreme - edge) * side > 0:  # ново дъно (връх): обръщането се мести
            s.extreme, s.extreme_time, s.extreme_index, s.key = edge, bar.t, self._index, self._run_start(side)
        if self._index - s.extreme_index < cfg.pivot_bars or self._atr is None:
            return None
        if s.key is None:
            self.last_reason = "CSD: движението няма ясно начало"
            return None
        if (bar.c - s.key) * side <= 0:
            self.last_reason = f"CSD: чака затваряне отвъд {s.key:g}"
            return None
        if (bar.c - s.extreme) * side < cfg.displacement_atr * self._atr:
            self.last_reason = "CSD: връщането е слабо"
            return None
        del self.setups[side]
        return self._signal(s, bar)

    def _cancel(self, side, reason):
        del self.setups[side]
        self.last_reason = reason

    def _signal(self, s, bar):
        side, cfg, entry = s.side, self.settings, bar.c
        stop = s.extreme - side * cfg.stop_buffer_atr * self._atr
        ahead = [p for p in self.pools if p.taken is None and p.top == (side > 0) and (p.level - entry) * side > 0]
        if not ahead:
            self.last_reason = "DOL: няма нетрогнато ниво в посоката на сделката"
            return None
        dol = min(ahead, key=lambda p: abs(p.level - entry))
        ratio = abs(dol.level - entry) / abs(entry - stop)
        if ratio < cfg.min_reward_risk:
            self.last_reason = f"DOL: {dol.name} е твърде близо (печалба към риск {ratio:.2f})"
            return None
        failed = tuple(name for name in s.failed if name not in s.pool.comp_taken)
        csd_time = bar.t + BAR_SECONDS
        context = Strategy369Context(
            primary_symbol=self.symbol, comparison_symbols=self.comparators,
            ruleset_id=self.profile.ruleset_id, cycle_definition_id=self.profile.cycle_definition_id,
            active_window_id=f"{s.day.isoformat()}/{s.cycle}", window_active=True, poi_reached=True,
            bias="BUY" if side > 0 else "SELL", liquidity_sweep="LOW" if side > 0 else "HIGH",
            smt_divergence="BULLISH" if side > 0 else "BEARISH", smt_confirming_symbols=failed,
            smr_confirmed=True, displacement_confirmed=True, csd_confirmed=True,
            poi_time=s.poi_time, smt_time=s.poi_time, smr_time=s.extreme_time, csd_time=csd_time,
            csd_key_level=s.key, csd_close_price=bar.c, entry=entry, stop=stop, targets=(dol.level,),
            dol_price=dol.level)
        decision = evaluate_369_context(context)
        if decision.candidate is None:
            self.last_reason = decision.reason
            return None
        self.last_reason = ""
        return F369Signal(self.symbol, side, s.cycle, entry, stop, dol.level, s.pool.name, s.pool.level, dol.name,
                          s.extreme, s.key, s.poi_time, s.poi_time, s.extreme_time, csd_time, self._atr, context)


class Feed369:
    """Подава на детектора затворените свещи от брокера: по ред и всяка точно веднъж, както в бектеста.

    При старт, при дълго прекъсване, при смяна на часовника на брокера и на всеки час детекторът се строи наново от
    дългата история: MT5 понякога допълва липсващи минути със закъснение. Детекторът зависи само от свещите, затова
    стига до същото състояние и нищо не се пази на диск."""

    HISTORY_BARS = 15_000     # около 11 търговски дни: предишната седмица да е цяла
    REBUILD_SECONDS = 3600
    WAIT_SECONDS = 60         # толкова се чака сравнителният пазар, ако изостава с повече от LAG_SECONDS:
    LAG_SECONDS = 180         # без неговите свещи би излязло фалшиво разминаване (SMT)
    RETRY_SECONDS = 30        # MT5 тегли старата история при първото поискване: пита се отново
    PATIENCE = 6              # след толкова опита се работи и с по-къса история

    def __init__(self, symbol, comparator, history, settings=None, stagger=0):
        """symbol, comparator: каноничните имена (XAUUSD, XAGUSD). history(брой) -> (свещи, свещи на сравнителния).
        stagger: с толкова секунди по-рядко се строи наново, за да не го правят всички роботи в един и същ миг."""
        self.symbol, self.comparator, self.history, self.settings = symbol, comparator, history, settings
        self.rebuild_seconds = self.REBUILD_SECONDS + stagger
        self.detector = None
        self._clock = None
        self._built = 0.0
        self._next_try = 0.0
        self._tries = 0
        self._behind_since = None

    @property
    def ready(self):
        return self.detector is not None

    @property
    def reason(self):
        return self.detector.last_reason if self.detector else "загрявам: чакам историята от MT5"

    def update(self, bars, other, now, clock_offset=0) -> Optional[F369Signal]:
        """bars, other: последните затворени свещи на двата пазара. Връща сигнала от новите свещи, ако има."""
        if not bars or not other:
            return None
        if other[-1].t < bars[-1].t - self.LAG_SECONDS:
            self._behind_since = self._behind_since or now
            if now - self._behind_since < self.WAIT_SECONDS:
                return None
        else:
            self._behind_since = None
        det = self.detector
        if det is None or clock_offset != self._clock or bars[0].t > det.last_t + BAR_SECONDS:
            self.detector = None  # състоянието не важи: без сигнали, докато не се построи новото
            return self._rebuild(now, clock_offset, bars[-1].t - BAR_SECONDS)
        if now - self._built >= self.rebuild_seconds and bars[-1].t > det.last_t:
            signal = self._rebuild(now, clock_offset, det.last_t)
            if self.detector is not det:
                return signal
        return self._feed([b for b in bars if b.t > det.last_t], other)

    def _rebuild(self, now, clock_offset, after):
        """Наново от историята. Сигналите до свещта after са стари и не се връщат."""
        if now < self._next_try:
            return None
        self._next_try, self._tries = now + self.RETRY_SECONDS, self._tries + 1
        own, other = (closed(rows, now) for rows in self.history(self.HISTORY_BARS))
        full = min(len(own), len(other)) >= 0.8 * self.HISTORY_BARS
        if not own or not other or (not full and self._tries < self.PATIENCE):
            return None
        self.detector = Detector369(self.symbol, [self.comparator], self.settings)
        self._clock, self._built, self._tries, self._next_try = clock_offset, now, 0, 0.0
        signal = self._feed(own, other)
        return signal if signal is not None and signal.csd_time > after + BAR_SECONDS else None

    def _feed(self, bars, other):
        signal, pairs = None, {}
        if bars:
            for b in reversed(other):
                if b.t < bars[0].t:
                    break
                pairs[b.t] = b
        for b in bars:
            signal = self.detector.update(b, {self.comparator: pairs.get(b.t)}) or signal
        return signal


def closed(bars, now):
    """Без свещта, която още се формира."""
    return [b for b in bars if b.t + BAR_SECONDS < now]
