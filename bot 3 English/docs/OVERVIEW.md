# How the program is put together

The bot trades through MetaTrader 5 (Windows). It has two parts: the **AI bot** on gold (XAUUSD, hourly bars), which
sends orders, and **the city**, a group of scalper robots, which at the moment only simulates.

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
| 1% risk per trade, 3% loss for the day, 1 open position, 6 trades a day | `RISK_PERCENT`, `MAX_DAILY_LOSS_PERCENT`, `MAX_OPEN_POSITIONS`, `MAX_TRADES_PER_DAY` |
| Around rollover, with a wide spread, with a cost too large for the target | `ROLLOVER_GUARD`, `MAX_SPREAD_MULTIPLE`, `MAX_COST_SHARE_OF_TARGET` |
| 10 minutes before and 20 minutes after important news | `NEWS_GUARD` |
| The emergency brake: the equity is 10% below its peak. Only "Continue trading" on the phone releases it | `BRAKE_DRAWDOWN_PERCENT` |
| The robots of the city do not send orders unless they are on the list (it is empty) | `CITY_LIVE_ALLOWLIST` |

## Files the bot writes

Everything is in `logs/`. Do not delete `brake.json`, `risk_state_*.json` and `city_state.json`: they hold the peak of the
emergency brake, the daily limits and the open simulated trades.

| File | What it is |
|---|---|
| `sync_bot.log`, `city_bot.log`, `phone_app.log` | What happened, in English |
| `status.json`, `city.json` | What the phone and the 3D city show |
| `executions_*.csv`, `spread_*.csv` | Every order, and the spread every minute |
| `city_trades.csv` | Every trade of the robots, the simulated ones too |
| `reports/` | The weekly reports |
