# How the program is put together

The bot trades through MetaTrader 5 (Windows). It has two parts: the **AI bot** on gold (XAUUSD, hourly bars), which
sends orders, and **the city**, a group of scalper robots. Two of them send orders to the demo account, the others
only simulate.

## Processes

| Process | Started by | Job |
|---|---|---|
| `sync_bot.py` | `start_bot.cmd` | The main process: one signal per closed bar, sent to every account |
| `account_worker.py` | `sync_bot.py`, one per account | Checks the risk and sends the order in its MT5 terminal |
| `city_bot.py` | `sync_bot.py`; again after a crash, up to 5 times in 15 minutes | The robots of the city |
| `phone_app.py` | `start_bot.cmd` | The web server for the phone (port 8765) and the 3D city |

## From a bar to an order

1. `sync_bot.py` takes the closed bars from the account with `signal_source = true`.
2. `signal_engine.py` decides: BUY, SELL or nothing. `strategy_backtest.py` uses the same code.
3. `trading_core.py` checks everything below, in every account separately.
4. If nothing stops it, the order goes with a stop loss and a take profit. Every order and every skipped signal goes to
   `logs/executions_<account>.csv`.

## What stops a trade

| Protection | Setting in `config.py` |
|---|---|
| Real accounts only watch, unless they are allowed and confirmed with YES | `REAL_ACCOUNTS_ALLOWED`, `accounts.toml` |
| The main switch: no orders at all | `DRY_RUN` |
| 1% risk per trade, 1 open position, 6 trades a day | `RISK_PERCENT`, `MAX_OPEN_POSITIONS`, `MAX_TRADES_PER_DAY` |
| With a wide spread, with a cost too large for the target | `MAX_SPREAD_MULTIPLE`, `MAX_COST_SHARE_OF_TARGET` |
| The robots of the city do not send orders unless they are on the list (`GOLD 369` and `GBPUSD 369` are) | `CITY_LIVE_ALLOWLIST` |

Off since 27 Dec, at the owner's request:

| Protection | To turn it on again |
|---|---|
| A loss limit for the day | `max_daily_loss_percent` in `accounts.toml`, `CITY_MAX_LOSS_PERCENT`, `CITY_TOTAL_MAX_LOSS_PERCENT` (0 = none) |
| No trades around rollover (23:45-01:15 in Sofia) | `ROLLOVER_GUARD = True` |
| No trades from 10 minutes before to 20 minutes after important news | `NEWS_GUARD = True` |

The emergency brake (a stop at 10% below the peak) is no longer in the code: see [`DECISIONS.md`](DECISIONS.md).
## Files the bot writes

Everything is in `logs/`. Do not delete `risk_state_*.json` and `city_state.json`: they hold the start of the
day and the open simulated trades.

| File | What it is |
|---|---|
| `sync_bot.log`, `city_bot.log`, `phone_app.log` | What happened, in English |
| `status.json`, `city.json` | What the phone and the 3D city show |
| `executions_*.csv`, `spread_*.csv` | Every order, and the spread every minute |
| `city_trades.csv` | Every trade of the robots, the simulated ones too |
| `reports/` | The weekly reports |
