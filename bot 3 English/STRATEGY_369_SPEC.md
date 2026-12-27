# Draft of the "369" strategy

**Status (24 Dec 2026):** a historical draft. The strategy has since been implemented by the public F369 rules of 2026:
see [`STRATEGY_369_SKILL.md`](STRATEGY_369_SKILL.md) for the exact rules and
[`docs/BACKTEST_2026-12-24.md`](docs/BACKTEST_2026-12-24.md) for the results. The text below describes only the clip.

**Source:** [The Only Trading Framework You'll Ever Need (369 In Action)](https://youtu.be/bvnpqCevLpM), Frank369, 27:02. The chapters of the clip include Introduction to 369, Morning session trade, Student trade analysis, SMT and time distortion, Afternoon price action, PM session and inversions, Power hour and conclusion.

## Working interpretation

1. **Context from a higher timeframe.** First mark the main range/balance zone, the nearby swing highs and lows and the likely liquidity pool levels. The clip says to look for entries on a lower timeframe only when the direction and the zone are visible on the higher one too.
2. **Time context.** The video uses the New York session, the London high/low, 30- and 90-minute cycles, midnight open and certain hours linked to "369". Time is a context for watching, not a sufficient entry on its own.
3. **Divergence between markets (SMT).** NASDAQ and ES are compared. An example of a bearish context is one market making a new high while the other does not confirm it; for a bullish one, divergence at new lows.
4. **Confirmation on a lower timeframe.** After the sweep/divergence, wait for a strong displacement of the price, the forming of a zone/imbalance and a return to it. The clip also discusses CB/inversion/FVG structures.
5. **Exit.** Partial profit-taking at logical liquidity levels; the remaining target is the next pool or the other end of the range. The stop goes beyond the sweep/invalidating swing. The clip does not give fixed numbers for stops, targets or risk per position.

## What must be clarified before there is executable code

- Target markets: the clip demonstrates NASDAQ and ES; the main model of the current bot is XAUUSD on H1. In the City configuration USTEC/US500 are marked as closed for trading in demo mode, and QQQM/VOO are the available MT5 fund instruments. QQQM/VOO are only proxies and are not the same as the NQ/ES futures. Moving it to gold would be a separate adaptation and would not be the same strategy.
- An exact definition of RCB/RECB/CB and how the zones and imbalances are calculated. The clip's automatic transcript does not recognise these terms reliably.
- An exact formula for "369" and the base hour/time zone for the 30-/90-minute cycles, including summer time.
- A specific entry timeframe and rules for confirmation, stop, target, partial close and re-entry.
- Simultaneous, synchronised quotes for NASDAQ and ES in the target MT5 demo terminal; for now the configuration does not confirm such futures symbols.

## Proposed way to add it

Done on 24 Dec 2026 by the 2026 version of F369 (without the retest of the imbalance, which is only in the clip).
