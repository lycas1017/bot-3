---
name: strategy-369-time-price
description: Analyze a market using the versioned 369 Time & Price framework and return a fully explained candidate or abstention. Works through configurable market profiles; never places orders.
status: implemented in the city as simulation; no proven edge in the 15-week replay
---

# 369 Time & Price — bot skill

## Purpose

Read time first, then price. Build a chronological, explainable 369 context for
the configured market and its comparison market(s). Return either a candidate
with the complete evidence chain or an explicit abstention reason. This skill
does not send, modify, or close MT5 orders.

The framework is instrument-configurable. Do not assume that one comparison
pair or broker symbol works for every market. A profile must name the primary
symbol, comparator symbols, relationship, data source, timezone, and session
calendar.

## Source hierarchy and variants

Use the current public F369 Time & Price material as the default ruleset:

- [F369: What is F369?](https://f369.ai/what-is-f369/)
- [The five events](https://f369.ai/learn/five-events/)
- [90-minute cycles](https://f369.ai/learn/90-minute-cycles/)
- [Point of Interest](https://f369.ai/learn/point-of-interest/)
- [Liquidity pools](https://f369.ai/learn/liquidity-pools/)
- [SMT divergence](https://f369.ai/learn/smt-divergence/)
- [CSD confirmation](https://f369.ai/learn/csd-confirmed/)
- [Draw on Liquidity](https://f369.ai/learn/draw-on-liquidity/)
- [Session and cycle clock](https://f369.ai/tools/session-clock/)

Set `ruleset_id = "F369_TIME_PRICE_2026"` for this version.

Frank369's older [369 time thread](https://threadreaderapp.com/thread/1971962531230220766)
also describes intraday time-count variants using hour-plus-minute or
minute-only counts that resolve to 3, 6, or 9. Keep this as a separate,
optional ruleset (`ICT_369_DIGIT_TIME_2025`). Never combine its time filter
with the 2026 F369 cycle map unless a separate experiment explicitly requests
that combination.

## 2026 F369 event sequence

All five events are evaluated in this order. A missing event means abstain;
time alone is never an entry signal.

1. **POI reached.** A Point of Interest is a time-based liquidity pool: the
   high or low of a completed 90-minute cycle, a session, or the prior day,
   week, or month. Price must take that level. Mark the exact level, side,
   cycle, timestamp, and source timeframe.
2. **SMT.** At the POI, one or more configured related markets take the
   corresponding high/low while at least one comparator fails to take its
   corresponding level. Compare synchronized timestamps and equivalent
   swings. SMT by itself is not a trade signal. If the configured markets show
   conflicting divergence on both sides, classify the context as chop and
   abstain.
3. **SMR.** Record the reversal swing where the turn begins on the 1-minute
   chart, together with the POI and SMT that support it. The public method says
   SMR always comes with SMT. The precise pivot algorithm must be versioned in
   code; do not silently infer it from a single wick.
4. **CSD confirmed.** After displacement, require a candle **body close**
   through the configured key level. A later body close back through the same
   level cancels the setup. Record the level and the bars that established the
   displacement and confirmation.
5. **DOL.** Name the next reachable, untapped, time-based liquidity pool in the
   direction of the confirmed read. DOL is a studied destination, not a
   guaranteed price or an automatic order target.

The official material calls for POI → SMT → SMR → CSD → DOL. It defines CSD as
the confirmation. An imbalance/FVG retest is not listed as a sixth required
event in this version. If the earlier video-specific imbalance/inversion
retest model is chosen, use a distinct `ruleset_id` and test it separately.

## Time model

Use `America/New_York` as the source timezone and convert MT5/server timestamps
with a daylight-saving-aware timezone database. Do not hard-code Sofia or
broker-local wall-clock offsets.

- Asia: 18:00–02:30 New York time; read as the stage for the day, not as the
  reversal session in the official cycle guide.
- London: 02:30–07:00; LO1 starts 02:30, LO2 04:00, LO3 05:30.
- New York AM: 07:00–11:30; AM1 starts 07:00, AM2 08:30, AM3 10:00.
- New York PM: 11:30–16:00; PM1 starts 11:30, PM2 13:00, PM3 14:30.
- Each London, NY AM, and NY PM session contains three 90-minute cycles.
  The official material also nests 30-minute and 10-minute cycles inside
  them. These smaller cycles may be used only when their anchor and labeling
  rules are configured and logged.
- A/M/D (Accumulation, Manipulation, Distribution) labels describe the
  cycle's role; they do not prove direction or authorize an entry.
- Check holidays and the instrument's actual trading hours separately.

## Instrument profiles

Required profile fields:

```text
profile_id
primary_symbol
comparison_symbols[]
relationship: same_direction | inverse
ruleset_id
timezone: America/New_York
session_calendar_id
price_source_id
bar_timeframe
swing_matching_tolerance_bars
correlation_validation_window
```

Configured profiles in `strategy_369.py`:

| Primary quote | Required SMT comparator | Optional comparator | Directions |
|---|---|---|---|
| EURUSD | GBPUSD, same direction | DXY, inverse | BUY and SELL |
| GBPUSD | EURUSD, same direction | DXY, inverse | BUY and SELL |
| XAUUSD | XAGUSD, same direction | DXY, inverse | BUY and SELL |

These are separate profiles, not one shared signal copied to every symbol.
The local M1 export contains EURUSD, GBPUSD, XAUUSD, and XAGUSD. It has no DXY
file, so DXY remains optional and cannot contribute until the broker supplies
aligned history and quotes. `GOLD` and short broker suffixes resolve to the
canonical XAUUSD profile.

The official F369 overview lists NQ, ES, YM, EURUSD, GBPUSD, and XAUUSD as
markets covered by its educational method; its public SMT definition is
specifically written around NQ, ES, and YM. The FX and metal pairings above
are instrument adapters informed by general SMT references such as
[FX Blue's glossary](https://www.fxblue.com/glossary/smt-divergence), not
official F369 comparator requirements. Keep their calibration status as
`needs_per_symbol_validation` until each has been replayed on the local broker's
data.

Before detecting SMT, require both feeds to have fresh, overlapping bars and
the same timezone/session boundaries. Confirm the configured relationship
using the chosen historical calibration window. Correlations can change;
never auto-select a comparator from a short-lived correlation spike. If the
comparator is missing, stale, closed, or misaligned, abstain.

## Stops, targets, and risk

- The public 369 material does not set a universal numeric stop size,
  risk percentage, reward/risk ratio, or partial-exit schedule.
- The prior project draft describes a structural stop beyond the sweep / swing
  that invalidates the idea. Treat that as a bot execution policy requiring
  its own versioned rule and validation, not as a fixed F369 formula.
- Keep the stop as an **absolute structural price level**. At the actual fill,
  recalculate risk from fill-to-stop distance and size the position through
  the shared `RiskManager`. If the stop is invalid, too close, or cannot meet
  account/broker constraints without exceeding configured risk, abstain.
- Use DOL as contextual destination. A separate, explicit exit policy must
  determine whether it is an order target, a partial target, or only a journal
  annotation. Never invent partial exits or move stops silently.
- Keep execution, spread checks, daily loss limits, position limits, and
  order routing in the bot's shared risk/execution layer.

## Candidate requirements

The evaluator may return a candidate only if it can record all of:

```text
ruleset_id, profile_id, primary_symbol, comparison_symbols
timezone, session_id, cycle_id, completed_bar_end_time
poi_level, poi_side, poi_source
smt_side, each_market_swing, comparator_that_failed
smr_swing, displacement_level, csd_key_level, csd_close_time
dol_level, entry_rule_id, entry_price, absolute_stop, target_policy_id
evidence_bar_ids, data_quality_flags
```

Every field must be derived from completed, time-aligned bars. Emit a reasoned
abstention for incomplete event order, missing SMT, conflicting SMT/chop,
unclear SMR/CSD, no reachable DOL, stale feed, unsupported symbol profile, or
invalid stop/target geometry. Never fill missing evidence with a default BUY
or SELL.

## Existing bot integration status

Implemented on 24.12.2026. `strategy_369_detector.py` (`Detector369`) reads one
closed 1-minute candle at a time, never looks ahead, and passes the finished
context through the gate in `strategy_369.py`. `Feed369` feeds it the broker's
candles in order; `city_bot.Worker369` turns the signal into a (simulated) trade.

The public material gives no numbers, so these choices were fixed before the
first backtest and were not tuned on its result:

| Event | Mechanical rule |
|---|---|
| POI | the first trade beyond the high or low of a completed 90-minute cycle or session of the current day, the previous day, or the previous week (each with at least 60% of its candles; the previous month needs more history than the terminal keeps) |
| SMT | at that minute the comparator has not taken its own level of the same period, and its candles are at most 60 s old; the setup dies if it takes the level before CSD |
| Chop | SMT on both sides in one cycle: no trade until the next cycle |
| SMR | the extreme is followed by at least 2 candles without a new extreme |
| CSD | a candle body closes beyond the open of the first candle of the run into the extreme, at least 1 ATR(14) from the extreme |
| DOL | the nearest untapped level in the trade direction; abstain if it is closer than the stop |
| Stop | 0.10 ATR beyond the extreme |
| Exit | stop, DOL, or 5 minutes before 16:00 New York; no partial exits and no trailing |
| Cycle | the whole sequence must finish inside the same 90-minute cycle (LO1-3, AM1-3, PM1-3) |

Results and robustness checks: [docs/BACKTEST_2026-12-24.md](./docs/BACKTEST_2026-12-24.md).
Keep the three robots out of `CITY_LIVE_ALLOWLIST` until a longer forward test
in simulation shows an edge.

## Validation checklist before any order routing

1. Freeze one `ruleset_id` and one instrument profile at a time.
2. Verify timezone/DST, session boundaries, cycle anchors, market hours, and
   comparator feed synchronization on historical data.
3. Define mechanical swing matching, liquidity-take tolerance, SMR pivot,
   displacement, CSD key level, entry timing, and invalidation stop.
4. Replay bars sequentially with no future data; log each event and each
   abstention. Include spread, commission, swaps, gaps, and broker stop rules.
5. Review a sufficiently broad sample across sessions and volatility regimes;
   do not optimize the time or pair rules on the same small sample used to
   report performance.
6. Shadow-test first, then demo-test. Keep live execution disabled until the
   event log and absolute stop price match the intended chart rules.

F369's public material describes an educational method and explicitly says
past examples do not predict future sessions. This skill records a testable
interpretation; it does not claim that the method has a verified trading edge.
