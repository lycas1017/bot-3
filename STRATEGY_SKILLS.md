# Strategy skills from the four videos

`sync_bot.py` calls `strategy_fibonacci.py` when `BOT_STRATEGY = "fibonacci"`.
That module returns candidates only; the account worker applies the shared risk
and execution checks before sending any order. Since 24.12.2026 the 369 events
are detected from 1-minute candles by `strategy_369_detector.py`; three city
robots trade them in simulation. No strategy module connects to MT5, reads
credentials, or sends orders directly.

## Fibonacci pullback: three related videos

Sources:

- [This Fibonacci Trading Strategy will Make MILLIONAIRES...](https://youtu.be/H3AeKS2APdk)
- [MASTER Fibonacci Trading in 85 Minutes (Complete Strategy Course)](https://youtu.be/ryq0FBCyOLM)
- [The ULTIMATE Fibonacci Retracement Tool Guide - Best Tips & Tricks](https://youtu.be/iL76k2A9ono)

The clips overlap. Their combined rules are:

1. Establish a clear swing trend, then draw the retracement from wick to wick.
2. Treat 23.6%, 38.2%, 50%, 61.8%, 78.6% and 100% as zones/guide levels. A
   50%-61.8% pullback is the default entry area in the code; 100% invalidates
   the impulse.
3. Do not enter on a level touch alone. Wait for a reversal candle. The code
   accepts a directional engulfing candle or a directional long-wick rejection.
4. Require an earlier pivot in the same support/resistance area by default.
   This operationalizes the course's confluence requirement; it is not a
   guarantee that the area will hold.
5. Candidate stop choices are below/above the signal candle (`pattern`) or
   beyond the 78.6% pullback (`deep`), with a configurable ATR buffer.
6. Candidate target levels are just before the prior swing and projected
   measured-move/extension levels (1.0, 1.272 and 1.618). The videos vary on
   partial exits, so the module reports levels but does not choose allocations.

Implementation: [strategy_fibonacci.py](./strategy_fibonacci.py), public entry
point `evaluate_fibonacci(candles, settings=None)`. It expects chronological,
completed OHLC candles and returns a `FibonacciDecision`. Pivots use a confirmed
three bars on each side by default; this and the ATR confluence tolerance are coding
choices that must be validated on the selected instrument/timeframe. The current
bot setting selects this strategy on its configured XAUUSD H1 feed. Orders use
the first valid target (front-running the prior swing); partial exits are not
implemented yet.

## 369 Time & Price

Source material: [original 369 video](https://youtu.be/bvnpqCevLpM), the
[current F369 method](https://f369.ai/what-is-f369/), and its [five-event
sequence](https://f369.ai/learn/five-events/). The current ruleset reads
POI → SMT → SMR → CSD → DOL in New York time, with 90-minute sessions and
nested 30-/10-minute cycles.

The bot now has independent profiles for EURUSD↔GBPUSD, GBPUSD↔EURUSD, and
XAUUSD↔XAGUSD. DXY is an optional inverse comparator; it is not in the local
history export yet. Both BUY and SELL are enabled in each profile. The exact
profile table and event requirements are documented in
[STRATEGY_369_SKILL.md](./STRATEGY_369_SKILL.md).

`strategy_369_detector.py` builds the events candle by candle and passes them
through the gate in `strategy_369.py`. The 15-week replay found no proven edge
([docs/BACKTEST_2026-12-24.md](./docs/BACKTEST_2026-12-24.md)), so the robots stay
in simulation. The official F369 SMT page
defines its examples around NQ/ES/YM, so the FX and metals comparator pairs are
explicit adapters rather than copied official pair rules.

## Bollinger band-touch candidate: latest three-link review

Sources: [video 1](https://youtu.be/TvWks6oJ-9U),
[video 2](https://youtu.be/86AlV6174KI), and
[video 3](https://youtu.be/UBt9I2Fx-MI).

### Reported by the accessible material

- The accessible summary for video 1 describes Dark Venus as using Bollinger
  Bands, with BUY at the lower band and SELL at the upper band. It also reports
  that aggressive selling during an uptrend preceded a large account loss.
  These are claims reported by the video summary, not independently verified
  performance data. The video page itself did not expose a transcript here.
- The searchable description for video 2 names the NNFX framework and a
  workflow of strategy construction, backtesting/optimization, forward testing,
  and broker/Telegram automation. It does not expose a complete, parameterized
  entry/exit rule set in the material available here.
- Video 3 could not be resolved to a title or transcript from the supplied URL
  in this review. No strategy rules from it are included below.

### Explicit implementation assumptions (not video facts)

`strategy_bollinger.py` makes a candidate on a touch by the latest completed
candle: low at/below the lower band = BUY; high at/above the upper band = SELL.
If one candle touches both, it abstains. The entry is anchored to the touched
band. The source does not specify band length/deviation, timeframe, confirmation,
stop, target, risk, session, or filters.

- Period 20 and deviation 2.0 are provisional coding values; they match the
  existing feature-engineering Bollinger calculation, not a setting proven by
  the video.
- The existing XAUUSD H1 feed remains the input. The existing shared SL/TP
  multipliers (1.5 ATR / 3.0 ATR), 1% risk, one-position limit, daily-loss and
  spread/rollover guards are reused; none of those values is attributed to the
  video.
- A 0.25 ATR maximum entry deviation is an engineering guard, not a video rule.
- No trend, session, news, or candle-reversal filter was added because the
  accessible source does not define one. The reported failure during an uptrend
  is a material warning to test SELL behaviour separately.

### Validation plan

1. Backtest chronological XAUUSD H1 data with realistic spread, commission,
   slippage, and rollover costs; compare this candidate against the current
   Fibonacci and a no-trade baseline before interpreting demo results.
2. Freeze 20/2, 1.5 ATR stop, 3.0 ATR target, 1% risk, and all guards for the
   first run. Report trade count, profit factor, expectancy after costs, max
   drawdown, exposure, and BUY/SELL results separately; do not tune against the
   final holdout period.
3. During the requested demo-order run, inspect every signal, order result, and
   skip reason. Do not copy the demo setting to a real account: `allow_real`
   must stay false unless separately reviewed and explicitly authorized.

## Current activation status

`BOT_STRATEGY` is set to `bollinger`; candidates are routed through the existing
account worker and shared risk, spread, stale-signal, and execution checks.
`DRY_RUN = False` is set only for the requested demo-order test: the enabled
`main` account is pinned to a demo server and has `allow_real = false`; `account2`
is disabled. The account worker also refuses real-account orders unless the
separate allowlist and explicit confirmation are satisfied. Existing account
limits remain in force (1% risk per trade, one open position, 3% daily-loss cap).
Fibonacci remains selectable. 369 remains outside this route until the event
builder and per-symbol historical validation are complete.

