# The publicly described breakout EA and AI Forest Bot

This is a comparison of functions, not a copy of code. The public page describes
Scraper Gold v3.92 as an XAUUSD breakout EA: it scans H1 swing levels on a new H1
or M15 bar, places pending Buy Stop/Sell Stop orders with a fixed SL/TP, manages
a trailing stop, clears outdated pending orders and has four engines/profiles.
The page does not publish all of the exact rules, parameters and source code.

## What we added

`strategy_structure_breakout.py` is an independent, original hypothesis for
closed H1 bars: pivot strength 2, a lookback of up to 200 bars, a level without a
later wick break, and confirmation by a close beyond the level. SL/TP are ATR
multiples from the AI Forest configuration. These values are engineering
assumptions, not rules published by the EA's author.

The mode is chosen separately with `BOT_STRATEGY = "structure_breakout"`.
`bollinger` stays the current default. The new mode uses the existing
checks for the account, lot size, daily loss, costs, spread, news,
weekend, broker stop distance and OrderCheck.

## What is not parity

- The candidate is executed as a market order after the bar closes; there are no
  two-sided pending stop orders and no pending-order expiry/OCO lifecycle.
- There are no four independent engines Scrap A-D, per-engine profiles, limits and
  statistics.
- There is no new engine-specific trailing/virtual trailing or slippage compensation.
- The exit is ATR-based; the public page gives no exact SL/TP/trailing
  values, so full equivalence cannot be proven.

These gaps are significant; we do not present the new mode as a copy of the paid
EA or as a system proven to be profitable. AI Forest keeps its demo-only restriction,
and a real account is blocked by the current configuration.
