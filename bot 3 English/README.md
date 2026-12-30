# AI Trading Bot - MetaTrader 5 + Python (ML signals)

> **About this version.** The whole program is in English: the code, the messages, the logs, the CSV files, the
> shortcuts and the documentation. Only the menu on the phone is in Bulgarian, and its texts are in a separate file,
> [`menu_bg.json`](menu_bg.json) (English text: Bulgarian text). This README uses the English names of the buttons.
> Short guides: [`docs/`](docs/README.md).

An automated bot that trades on an **ML model** (Random Forest) trained on
technical indicators (RSI, MACD, EMA, Bollinger Bands, ATR, Stochastic, ADX), not
on martingale/grid increases of losing positions.

## Changes on 30 Dec 2026: helpers and all hours

At the owner's request, for the demo account: 11 robots have a helper that enters together with them, all 41 MT5 robots
trade in every hour their market is open, and there is a night session (23:00-02:00 in Sofia). In the evening GOLD ORB got
two more helpers (three in all), the limit for gold and silver went from 2 to 4 trades in the same direction, and 22 losing
robots were paused. The other limits did not change. Why and how to go back: [`docs/DECISIONS.md`](docs/DECISIONS.md).

## Changes on 27 Dec 2026 (evening): nothing stops the bot after a loss

At the owner's request, for the demo account:

1. **The emergency brake is gone.** It closed all of the bots' trades when the equity fell 10% below its peak and waited for
   a button on the phone. It was removed from the code, for MT5, Alpaca, the AI bot and Telegram.
2. **No daily loss limits.** `CITY_MAX_LOSS_PERCENT`, `CITY_TOTAL_MAX_LOSS_PERCENT` and `CITY_OPTION_MAX_LOSS_PERCENT` are 0,
   and `max_daily_loss_percent = 0` is now allowed in `accounts.toml`. Everywhere 0 means no limit.
3. **No pauses** around midnight and important news: `ROLLOVER_GUARD` and `NEWS_GUARD` are `False`.
4. **`GOLD 369` and `GBPUSD 369` send orders** to the demo account (`CITY_LIVE_ALLOWLIST`). The other robots only simulate.

What still limits the loss: a stop on every trade, 1% risk per trade for the AI bot and up to 0.25% for a robot, one open
position and at most 6 trades a day for the AI bot, the checks of the spread and the costs. **Before a real account, turn the
limits on again.** Why and how: [`docs/DECISIONS.md`](docs/DECISIONS.md).

## Changes on 27 Dec 2026: the English version

1. **No Cyrillic in the code.** Messages, logs, errors, CSV columns and shortcut names are in English. The trading
   rules, the settings and the numbers are the same as in the Bulgarian version.
2. **The menu stays in Bulgarian** (`menu_text.py`, `menu_bg.json`): the phone panel, the page with the QR code and what
   the bot reports in the panel. The log and the files stay in English.
3. **Moving from the Bulgarian version** (`take_over.py`): `python install_bot.py` in this folder finds the older copy by its
   shortcuts, compares `config.py`, copies the settings and the `logs` folder, stops the older bot and starts this one.
   After that only this version starts: with Windows, from the shortcuts and from the daily restart.
4. **Files of the Bulgarian version still work**: the order journal and the spread files with Bulgarian column names are
   read, and its simulated trades in `city_trades.csv` still count as simulated.
5. The compiled expert `AI_Forest_EA.ex5` is not here, because it was made from the Bulgarian source:
   `python install_ea.py` compiles the English one.

## Changes on 24 Dec 2026: strategy 369, an honest backtest and fixes

**369 Time & Price now works.** Until now there were only rules that check a ready context, and nothing found the
events. Now `strategy_369_detector.py` finds them in the 1-minute bars (POI, SMT, SMR, CSD, DOL), and three robots in
the city trade them: `GOLD 369`, `EURUSD 369` and `GBPUSD 369`, from 02:30 to 16:00 in New York (09:30-23:00 in Sofia).
The stop is behind the low or high that was taken, the target is the next untouched level.

**No strategy has a proven edge** (details: [`docs/BACKTEST_2026-12-24.md`](docs/BACKTEST_2026-12-24.md)).
So the new robots **only simulate** (`CITY_LIVE_ALLOWLIST` is empty), and the **AI bot will practically open no
trades**: the ML model never reaches the 0.55 threshold (at most 0.540 in 17 years), and Fibonacci almost never agrees
with Bollinger. This is on purpose: a weaker rule gives more losing trades, not more profit.

Fixes:

1. **One decision for the bot and the backtest** (`signal_engine.py`): `sync_bot.py`, `live_bot.py` and
   `strategy_backtest.py` use the same code. `live_bot.py` now follows `BOT_STRATEGY` (before, it looked only at the ML model).
2. **Bollinger had an impossible confirmation.** The breakout buys at a new high and Bollinger at a low, so they never
   agree. `structure_breakout` was removed from `BOLLINGER_CONFIRMATION_STRATEGIES`, and the bot refuses such a setting.
3. **The city is looked after.** If it crashes or hangs (10 min without a new `logs/city.json`), `sync_bot.py` starts it
   again: after 10 s, up to 5 times in 15 min. Stopped on purpose (the STOP file), it stays stopped.
4. **The emergency brake works without the city too.** The AI bot and the Telegram copying compare the equity with the
   last recorded peak in `logs/brake.json` themselves. Before, they relied on the city being alive to trigger it.
5. **The brake does not stop the simulation.** The simulated trades do not touch the account, so they go on and give data.
   The notification now also says how many positions were opened by hand: the bot never closes those.
6. **The daily limit can be restarted at most once a day** (`CITY_MAX_RESUMES_PER_DAY = 1`; 0 = unlimited).
7. **The news calendar** is downloaded even when the city is not running.
8. **The reports show the simulation too**, separate from the account: in total and by robot, and always for the three
   369 robots.
9. No "MT5 robots can't trade" notifications when no robot is allowed to send orders anyway.

Tests: `python -m unittest discover -s tests -v`. Backtest: `python export_fx.py --keep` (the prices), then
`python strategy_backtest.py`.

## Changes on the evening of 10 Dec: the currencies and metals in all sessions

1. **28 new robots** in `CITY_WORKERS`: ORB, VWAP and TREND for GBPUSD, USDJPY, USDCHF, AUDUSD, NZDUSD,
   USDCAD, plus VWAP and TREND for EURUSD, ORB and TREND for silver, and all three for platinum and palladium (magic
   20260839-20260866). They all start **paused** ("waiting for the check on history" in
   `logs/city_control.json`). Only those that make money on 60 days of 1-min history from MT5 after the
   spread and in both halves of the period are started, and only in the sessions where they make money.
2. **The sessions of every robot can be changed without a restart**: `city_control.json` -> `"sessions": {"gbpusd-orb":
   ["london", "us"]}`. Without an entry for the robot, the sessions from `config.py` apply.
3. **The city itself starts the price export**: `city_control.json` -> `"export_fx": <time>` starts
   `export_fx.py --keep` in a background process (no window, log in `logs/export_fx.log`, the prices in `logs/fx`).
   It only reads prices, it does not trade. It is not started if `logs/fx` already has a newer export.
4. **A limit by currency** (`CITY_CURRENCY_MAX_SAME = 2`): at most 2 trades at once may bet in the same
   direction on one currency (BUY EURUSD and BUY GBPUSD are two bets that the dollar falls; a third one
   waits). BUY and SELL on one pair at the same time: never. The metals count in their own group.

5. **18:45: all robots in MT5 trade** (your decision: also those that lost in the check; the sessions are
   the ones from `config.py`), and the **options in Alpaca are paused**: their strategies trade the funds in MT5
   (QQQM TREND/VWAP/ORB, VOO VWAP, IWM ORB). The check on history is in `logs/replay_fx_2026-12-10.txt`.
6. **10016 Invalid stops for QQQM**: when an order is refused because of the stops, it is tried once more with SL/TP
   far from all prices in MT5 (bid/ask, the last trade, the last bar), with a smaller lot (the money at
   SL/TP stays the same). The log says which prices there were, to show which one the broker looks at.
7. **20:20: the session loss limit is off** (your decision; it was 1500 USD:
   `CITY_SESSION_MAX_LOSS_USD = 0`). The stop from 19:20 (-1526 USD) is dropped at the first start with the new code,
   although it is recorded in `logs/city_state.json`. 0.5% per robot per day and 2% in total per day remain (about
   2040 USD). The limit can be brought back without a restart: `city_control.json` -> `"session_max_loss": 1500`
   (0 = off, without the key `config.py` applies).

## Changes on 10 Dec (after the review of the logs from 27 Nov to 10 Dec)

1. **The AI bot is back to a threshold of 0.55** (`PROB_THRESHOLD` in `config.py`). With the temporary 0.40 from 23 Nov
   there were 7 trades, 3 winners, -687 USD in total. With 0.55 it will trade rarely.
2. **The weekend** (only the AI bot, the broker's clock): on Friday from `WEEKEND_NO_NEW_FROM` (18:00) it opens
   no new trades, and from `WEEKEND_CLOSE_AT` (22:45) it closes its positions. On 4 Dec a SELL from 19:00 on
   Friday stayed open over the weekend and hit its SL at the Monday open: -1007 USD. The city, Telegram and
   manual trades are not touched. An empty string turns the rule off.
3. **SL/TP relative to the true price** (`trading_core.send_order`, for all orders in MT5). On the evening of 8 Dec the
   bid/ask of QQQM in MT5 lagged 17-47 cents behind the market, the stops ended up on the wrong side and
   the broker refused 3 of 5 orders (10016 Invalid stops). Now for exchange instruments SL/TP are measured
   from the last 1-min bar if bid/ask are stale, and always at least at the broker's minimum distance.
   If the stop is too close, SL and TP are moved away by the same factor and the lot shrinks by it (the money
   at SL and TP stays the same); above `MAX_STOP_WIDEN` (2x) the trade is skipped.
4. **The options send no orders while the market is closed.** On 5 Dec (Saturday) the SPY robot tried to sell 32
   times in 16 minutes (HTTP 422). Now it waits for the open and looks every 5 minutes, without orders.

Tests: `python -m unittest discover -s tests -p "test_fixes_1012.py" -v`.

## Before you start: read this

- **This is not financial advice.** It is an engineering tool; whether and how you
  trade is your decision.
- **Test on a demo account.** Weeks on a demo + an honest backtest before you even
  think about real money.
- **Past performance does not guarantee future results.** The backtest in this project is
  simplified (see below): the real market has spread, slippage and news, which are not
  always captured perfectly.
- If you see an ad of the kind "this AI is incredible" with a phone showing a jumping balance,
  such clips almost always show only the best moments, edited one next
  to the other. This bot is the opposite approach: transparent code, a realistic
  backtest, a clear risk per trade and **deliberately no martingale/grid**, which is
  what such ads show (increasing the lot after a loss can look good for
  a long time and then wipe out the account in minutes).

## Requirements

- **Windows** (the `MetaTrader5` package talks directly to the terminal through the Windows API,
  so it does not work on Mac/Linux). If you do not have a Windows machine, the easiest is a cheap Windows
  VPS (search for "forex VPS"), so that the bot works 24/5 without keeping your computer on.
- An installed **MetaTrader 5** terminal, logged in to a broker account (a demo is fine).
- Python 3.10+ (works with 3.14 too)
- In MT5: **Tools → Options → Expert Advisors → Allow algorithmic trading** ✅, and
  the green **"Algo Trading"** button in the toolbar must be on.

## Active mode

- The main profile is `live` to the active demo account in MT5. `allow_real = false` blocks real accounts.
- With no demo connection, Algo Trading off or a refused symbol the bot waits; it does not open a virtual equivalent.
- In the city only `GOLD 369` and `GBPUSD 369` send orders (27 Dec), and only to a demo account: their IDs are in
  `CITY_LIVE_ALLOWLIST`. The other robots **simulate** (`CITY_ALLOW_SIMULATION = True`). Orders to Alpaca paper are off.
- Before starting, check in MT5 that the demo account you want is logged in and Algo Trading is on.

## Installation

```bash
pip install -r requirements.txt
copy .env.example .env
```

In VS Code the same works without commands: open `install_requirements.py` and press the Run button (▷)
at the top right. `check_packages.py` checks whether Windows allows all packages to be loaded.

If MT5 is open and logged in to the account, `.env` can stay as it is: the bot
attaches to the open terminal and the password is not kept in a file. Otherwise remove the `#` in front of
`MT5_ACCOUNT`, `MT5_PASSWORD`, `MT5_SERVER` and fill them in (you can see them in MT5 → File →
Login to Trade Account). Fill in `MT5_PATH` only if the bot cannot find your MT5.

Open `config.py` and check the **exact name of the symbol** in Market Watch of your
MT5: brokers write it differently (`XAUUSD`, `XAUUSDm`, `GOLD`, `XAUUSD.a`...).
The default value is `"XAUUSD"`.

## Running on this computer (`install_bot.py`)

Run `python install_bot.py` once (or the Run button in VS Code). It:
1. Checks the packages, `model.pkl` and `accounts.toml`.
2. Creates `start_bot.cmd` and `stop_bot.cmd` in the bot's folder, and on the desktop
   **"AI Forest - start"** and **"AI Forest - stop"** (in another folder with `--shortcuts "FOLDER"`).
3. Adds the bot to the Windows automatic start: it starts by itself when you log in to your
   profile (for example after a Windows Update restart).
4. Stops a bot that is already running (for example in VS Code) and starts it in its own window,
   **"AI Forest bot"**. Do not close that window (you can minimise it): closing it
   stops the bot. Report: `logs/install_bot.log`.
5. If the Bulgarian version is installed on the computer, takes over from it (see below).

The trading mode does not change: `DRY_RUN` and `accounts.toml` stay as they are.

- While the bot runs, the computer does not go to sleep by itself (the screen can still turn off and
  lock; a locked screen does not bother the bot). In sleep the bot freezes and misses signals.
  Turned off with `KEEP_PC_AWAKE = False` in `config.py`. On a laptop: leave it on the charger and
  with the lid open.
- Only one bot from the folder runs at a time (`sync_bot.py` or `live_bot.py`): a second one
  refuses to start while the first one is still running.
- To stop: "AI Forest - stop" on the desktop (or `stop_bot.cmd`): it creates the `STOP` file
  and waits for the bot to finish. The open positions stay.
- Removing the automatic start and the files on the desktop: `python install_bot.py --uninstall`
  (or Task Manager -> Startup apps).

**Moving from the Bulgarian version.** Put this folder next to the old one and run `python install_bot.py` in it:
- it compares `config.py` in the two folders. If a setting differs (for example `DRY_RUN`), it says which one and stops,
  without touching the old bot;
- it copies `.env`, `accounts.toml`, `model.pkl` and the phone key, so the address on the phone stays the same;
- it stops the old bot (the open positions stay) and copies its `logs` folder: the daily limits and
  the trades go on from where they were;
- it removes the Bulgarian shortcuts, moves the automatic start and the daily restart here, and starts this version.

The old folder is not deleted. To go back, run `install_bot.py` in it. If the old version is not found by its shortcuts:
`python install_bot.py --old "FOLDER"`. Two copies must never run at the same time: the "one bot at a time" protection
works within a folder, so together they could open double trades in the same account.

## The bot on the phone (`phone_app.py`)

MetaTrader on a phone (iPhone and Android) cannot run robots, so the bot
works on the computer, and the phone shows and controls it:
- whether the bot is running, the mode (DRY RUN or live), the symbol and the threshold;
- the last signal (BUY/SELL/HOLD and confidence) and what happened in each account;
- the accounts: balance, equity, floating profit, today's result against the daily
  limit and the open positions (the bot's and the manual ones);
- the last events from the log;
- the buttons "Stop the bot" and "Start the bot".

The phone **cannot** send an order, change `DRY_RUN` or allow a real account:
that is done only on the computer. A real account trades only after YES, typed in the bot's
window on the computer. While the bot waits for this YES, the phone shows "Waiting for a confirmation
on the computer". A bot started from the phone does not ask (nobody is at the computer): the real
accounts then only watch, and the demo accounts work normally.

The panel is in Bulgarian. To change a word in it, change the Bulgarian text in `menu_bg.json` and restart the
bot: "menu" has the texts of the pages, "messages" what the bot reports ({1}, {2}... are the parts that change).
A text that is not in the file is shown in English.

The phone also shows why the bot did not start (for example `model.pkl` is missing or there is an error
in `accounts.toml`). The bot's window on the computer closes by itself on a normal stop,
and on an error it stays open with the message.

Everywhere, with a permanent address (recommended, once):
1. On the computer: **tailscale.com/download**, install Tailscale and log in (with a Google, Apple or
   Microsoft profile). It is free, the connection is encrypted and the computer is not opened to the internet.
2. On the phone: **Tailscale** from the App Store / Google Play, log in with the **same profile** and allow the VPN.
   It stays on by itself (on iPhone VPN On Demand keeps it on; on Android you can make it
   "Always-on VPN" in the VPN settings).
3. **"AI Forest - phone"** on the desktop opens a page with QR codes. Scan the code
   **"Everywhere"** and press the link. The address is the computer's name in Tailscale (for example
   `http://my-computer.tailXXXX.ts.net:8765/...`): it works over the home Wi-Fi, mobile data
   or any other network and does not change, even if the router gives the computer another IP. The server
   checks Tailscale every minute, so you do not have to restart anything.
4. Put the page on the home screen and it will open like an app: iPhone (Safari):
   the share button, then "Add to Home Screen"; Android (Chrome): the menu with the
   three dots, then "Add to Home screen". If you used the home address before that,
   the app itself will offer to switch to the permanent one (the button "Open the permanent address").

Without Tailscale it works only at home: the phone on the same Wi-Fi network and the code "Only at home".
This address contains the computer's IP in the home network and changes if the router gives it
another one. Then open "AI Forest - phone" again for a new code.

`install_bot.py`, `phone_app.py --link` and `--check` say whether Tailscale is working, what the
permanent address is and whether your phone is already in Tailscale.

If the phone does not open the page, the Windows firewall is blocking Python (pythonw.exe).
`install_bot.py` checks this and writes in its report what to do, and the page with the QR
code shows it at the very top. It is fixed once: Windows Security, Firewall & network
protection, Allow an app through firewall, Change settings, tick Private for Python
(pythonw.exe). Tailscale is a private (Private) network. For the home address, if the home network is
marked as public (Public), tick Public too or make the network private: Settings,
Network & internet, Wi-Fi, the name of the network, Network profile type: Private.

How it works: `sync_bot.py` writes `logs/status.json` every 5 seconds, and
`phone_app.py` is a small web server (port 8765, `PHONE_PORT` in `config.py`). It starts
without a window together with the bot (`start_bot.cmd`) and stays when you stop the bot, so that you can
start it again from the phone. The server only reads the file and never touches MetaTrader.

Security: the address contains a random key (the file `.phone_token`), which is like a password.
Without it the server answers that there is no such page. Keep it safe:
- over Tailscale the connection is encrypted and only your devices in Tailscale reach the bot;
- on the home address the connection is over http, without encryption. Anyone on the same Wi-Fi network
  who listens to the traffic can see the key. So use it only on a home network with a password;
- do not send the bot's folder to anyone (for example as a zip): the key is inside, in `.phone_token`;
- if the key has leaked: `python phone_app.py --new-token` (the old link stops at once,
  scan the new QR code).

The bot's trades are visible in the MetaTrader 5 app on the phone too, if you log in there to the
same account (comment "ai-signal").

Commands: `python phone_app.py --link` (the QR code), `--check` (a check, report in
`logs/phone_check.log`), `--stop` (stops the server), `--new-token`. Without the phone:
`PHONE_APP = False` in `config.py` and `python install_bot.py` again.

## Use, in order

### 1. Train the model
```bash
python train_model.py
```
Downloads historical data, calculates the indicators, trains the model and prints a
`classification_report` + a confusion matrix on data the model has **not seen**
(the last 20%), plus a short check whether the BUY/SELL signals are more accurate
than chance. If they are not, the model has no real edge with the current settings; try another
timeframe, `LABEL_HORIZON`/`LABEL_THRESHOLD` in `config.py`, or accept that not every
market/instrument has a predictable pattern with these features.

### 2. Backtest

All strategies, with the real spread and the bot's rules (risk, daily limit, rollover, weekend, news):
```bash
python export_fx.py --keep                         (downloads the 1-minute prices from MT5 to logs/fx)
python strategy_backtest.py                        (the AI bot and 369)
python strategy_backtest.py --only 369 --sensitivity
python strategy_backtest.py --slippage 5 --commission 7 --delay 1     (harsher conditions)
```
If you arrive at "no proven edge", believe it: it means that random entries would give a
similar result.

Only the ML model, simpler:
```bash
python backtest.py
python backtest.py --balance 1000     (with your real/demo balance)
```
Simulates trades bar by bar on the period the model has not seen
(`train_model.py` records where it starts), saves `backtest_equity.png` with the equity
curve and prints the return, win rate, profit factor and maximum drawdown. If
there are no trades, it says why (the model does not reach `PROB_THRESHOLD` or the balance is too
small for the minimum lot). **Look at these numbers honestly** and do not skip this step.

### 3. Run it live in DRY RUN (the default)
```bash
python live_bot.py
```
`config.DRY_RUN = True` by default → the bot only **logs** what it would do
(in the console and `logs/bot.log`), without sending real orders, and asks the broker
(`order_check`) whether it would accept the order. After starting, it waits for the current bar to
close (on H1 up to 60 minutes) before the first signal. Leave it like this for days/weeks and
compare the logs with the real movement of the market.

### 4. Only after that: real orders
Set `DRY_RUN = False` in `config.py` **only** once you are happy with
backtest.py and with the dry-run logs, and **on a demo account first**. Only after a
long successful period on a demo would it make sense to consider a real account,
and then with money you can afford to lose.

## Several accounts, switching the account and an EA in MetaTrader

Three ways for the bot to work. All three are in **DRY RUN** by default.

### A. One account that follows MT5 (`live_bot.py`)
If you switch the account in MT5 (File -> Login to Trade Account), the bot notices by itself and
goes on with the new one, without a restart: a separate daily limit (`logs/risk_state_<account>.json`),
the exact name of gold at this broker (XAUUSD, XAUUSDm, GOLD...) and a check whether
the account is demo or real. The first trade in the new account comes after the current
bar closes. If `.env` has `MT5_ACCOUNT=...`, the bot trades **only** in it and pauses on
another account (it never switches the account in MT5 by itself).

### B. One trade in several accounts at once (`sync_bot.py`)
```bash
python sync_bot.py            # normal work
python sync_bot.py --check    # only checks accounts.toml
```
1. **Every account must be in a separate installation of MT5.** The Python package connects
   to one terminal per process, and for several accounts at the same time a separate
   installation is needed for each. The easiest way: `python add_terminal.py` (copies MT5 to
   `~\MT5\account2`, puts a shortcut on the desktop and adds the account to
   `accounts.toml` as disabled). Open the new MT5 from the shortcut, log in to the account
   (tick "Save password") and in `accounts.toml` change `enabled = false` to `true`.
   Or by hand: run the MT5 installer once more -> **Settings** -> another folder.
2. Copy `accounts.example.toml` as `accounts.toml` and enter the path to
   `terminal64.exe` of every installation (in **single** quotes). If `accounts.toml`
   is missing, `sync_bot.py` creates it by itself with the open MT5 (one account, DRY RUN).
3. Run `python sync_bot.py`. A separate process starts for every account. The signal is
   calculated once (from the account with `signal_source = true`) and goes to all of them at the same time.
   Every account trades with **its own** lot (by its balance and `risk_percent`), its own
   daily limit and its own checks. If the source terminal fails, the bars come from
   the next account. If an account's process crashes, it is restarted (up to 5 times in 15 min).
   A bar seen more than 5 minutes after its close (lost connection) is skipped, and so is a signal
   that reaches an account more than 5 minutes late.
   One account does not trade twice: the processes on this computer (`sync_bot.py` and `live_bot.py`)
   wait for each other when ordering in the same account (a lock in `logs/`), two terminals with the
   same account do not get the signal twice, and a second signal within 45 min of a trade is skipped.
4. Log: `logs/sync_bot.log`, every line has the account's name.
5. To stop: "AI Forest - stop" on the desktop, Ctrl+C or an empty file `STOP` in the bot's
   folder. The file stays until you start a bot again (then it is deleted automatically).

`DRY_RUN = True` in `config.py` is the main switch: then no account sends
orders, whatever `accounts.toml` says.

### Real accounts
A real account **never** trades by default. There the bot only watches and writes
what it would do. For it to trade, all of these conditions are needed:
- `sync_bot.py`: `login = <the number>`, `allow_real = true`, `mode = "live"` in `accounts.toml`
  (`server = "..."` is recommended too, exactly as written in MT5: one number can exist
  at two brokers; the bot recognises the account by number AND server)
- `live_bot.py`: the number in `REAL_ACCOUNTS_ALLOWED = [...]` in `config.py`
- `DRY_RUN = False` in `config.py`
- you type `YES` at start (or start with `--yes`, if the bot is started automatically)

### C. An expert (EA) inside MetaTrader itself (`mql5/AI_Forest_EA.mq5`)
The same model and the same indicators, rewritten in MQL5. It works in MT5 without Python and can be
uploaded to an MQL5 VPS (DLLs are forbidden there, and the EA uses no DLLs). By default it sends orders
only to a demo account; a real one is blocked.
```bash
python install_ea.py          # export of the model + copying + compilation in MT5
python install_ea.py --all    # in all terminals from accounts.toml
```
1. `install_ea.py` turns `model.pkl` into `mql5/AI_Forest_Model.mqh`, puts the files into
   `MQL5\Experts\AI_Forest` of the terminal and compiles with MetaEditor. **Run it after every
   new training**, otherwise the EA stays with the old model.
2. In MT5: Navigator -> Expert Advisors -> AI_Forest -> **AI_Forest_EA**, drag it onto an
   **XAUUSD H1** chart -> OK. By default it sends orders to the demo account
   (`InpDryRun = false`); real accounts stay blocked (`InpAllowRealAccount = false`).
3. At start the EA calculates the signal for the last 100 bars. Run
   `python check_ea.py`: it compares them with the Python bot and writes that they MATCH or that there are
   DIFFERENCES. Without dragging by hand: `python start_ea.py` stops the bots (the STOP file), closes MT5
   normally, starts it again with the EA on XAUUSD H1 and runs the check by itself. Placed this way,
   the EA stays until MT5 closes (MT5 does not remember this chart); to keep it for good, drag it
   once by hand. Then start `sync_bot.py` again.
4. The signals are recorded in `MQL5\Files\AI_Forest\signals_<account>_<symbol>.csv`.
5. A real account: `InpAllowRealAccount = true` and `InpRealAccountLogin = <the number>`.

Do not run the EA and the Python bot in the same account at the same time: each of them will open a trade.

## Signals from a Telegram channel (`signal_copier.py`)

`sync_bot.py` can copy the signals of a public Telegram channel (for example LEO TRADES)
into the `main` account, so that you see on a **demo** how much they really earn, with the losses that
channels usually do not publish. It is turned on with the channel's name in `config.py`:

```python
TELEGRAM_CHANNEL = "https://t.me/channel_name"   # "" = off
```

and a restart of the bot ("AI Forest - stop", then "AI Forest - start"). The bot reads
the public page `t.me/s/<channel>` every 20 seconds: no Telegram login and no passwords.
In the bot's window the copier's lines are marked `[tg]`.

Rules (they are all in the section "SIGNALS FROM TELEGRAM" in `config.py`):

- Recognises "GOLD SELL 3590 ... TP 1 : 3585 ... SL : 3601" (also XAUUSD and BUY). It does not copy without an SL.
- One trade per signal: SL from the signal, TP = the second target (`TELEGRAM_TP_INDEX`), lot by
  1% risk of the balance to the SL (`TELEGRAM_RISK_PERCENT`), not "a big lot".
- Skips a signal older than 5 minutes, or if the price is more than 2 USD away from the entry,
  or has already passed TP1 or SL. At the first start the old posts are not copied.
- At most 1 position from the channel at a time. It does not stop the AI signals (a separate magic,
  `TELEGRAM_MAGIC`, comment `tg-<channel>`), and the daily loss limit applies to the whole account.
- Demo account only (`TELEGRAM_DEMO_ONLY = True`). `DRY_RUN = True` or `mode = "dry_run"`
  -> only checks the order without sending it.
- Every signal and what happened to it: `logs/telegram_signals.csv`. The results of the
  trades: MT5 -> History, comment `tg-<channel>`.
- A check without trading: `python signal_copier.py --check` (shows the last posts
  and which of them are signals).

## Execution costs (`execution_costs.py`)

Between the signal and the trade money is lost that the backtest does not see: spread, slippage,
delay, commission, swap and too many trades. The bot measures them and avoids
the most expensive moments. Open positions are not touched: the checks apply only to new trades.

- **The spread every minute** while the market is open: `logs/spread_<account>_<symbol>_<month>.csv`
  (the minute by the broker and in UTC, bid, ask, the spread in the last tick and the largest within the minute).
  From it the bot knows the usual spread (the median of the last 24 h) and the spread by hour.
- **No new trades around rollover** (off since 27 Dec: `ROLLOVER_GUARD = False`). At 17:00 in New York (usually 00:00 in Sofia) brokers
  change the day: the spread jumps, and gold stops for about an hour. The bot opens no trades from 15 min
  before to 75 min after it (usually 23:45-01:15 in Sofia). Summer and winter time are
  worked out automatically (for a few weeks in March and October/November the window is an hour earlier, 22:45-00:15).
  Settings: `ROLLOVER_GUARD`, `ROLLOVER_SKIP_BEFORE_MINUTES`, `ROLLOVER_SKIP_AFTER_MINUTES`.
- **A wide spread.** No trade if the current spread is more than 3 times the usual one (`MAX_SPREAD_MULTIPLE`,
  e.g. around news). The rule starts after about an hour of recorded spread; after a restart, right away,
  from the file. A fixed limit in points is possible too (`MAX_SPREAD_POINTS`, off by default).
- **The cost against the target.** No trade if the spread + the commission are above 10% of the distance to TP
  (`MAX_COST_SHARE_OF_TARGET`). The bot learns the commission by itself from its own trades; `COMMISSION_PER_LOT`
  applies only until then (on MetaQuotes-Demo it is 0).
- **Too many trades.** At most 6 new trades per day by the broker's clock
  (`MAX_TRADES_PER_DAY`). Every trade pays spread and commission again.
- **The order journal**: `logs/executions_<account>.csv`. Every order (filled, refused,
  DRY RUN) and every skipped signal: the price at the bar's close (the model calculated with it),
  bid/ask and the spread at the moment of the order, the requested and the received price, the slippage in points
  (+ = worse for us), SL/TP, how many seconds after the bar's close the order was sent and in
  how many milliseconds the broker filled it. The trades copied from Telegram go here too
  (`source = telegram`, the entry from the post against the received price). The checks above apply only
  to the model's signals, so that the channel is seen as it is. If the file is open in Excel,
  the rows wait in memory and are written as soon as you close it.
- **A report on the phone**: the card "Costs for 7 days" under the account. The trades, the result and
  roughly what it would be without the costs, the costs by kind and the biggest leak, the refused
  orders, the skipped signals by reason, how fast the orders are sent, the spread by hour
  (orange = around rollover) and the last 5 trades. It is refreshed every 10 minutes
  (`COST_REPORT_REFRESH_MINUTES`), right after a trade and as soon as a position closes.
- **A weekly report** at the start of every week: `logs/reports/costs_<account>_<year>-W<week>.csv`
  (by trades, for Excel) and `.json`.

How they are calculated: the spread is the spread at the moment of entry times the lot (for gold 1 point = 0.01 in price =
1 USD per lot). The slippage is the requested against the received price at entry plus the SL/TP level
against the closing price (the level is from the trade's comment `[sl ...]`/`[tp ...]`, otherwise from
the journal). The commission and the swap are from MT5. The spread and the slippage are already inside the result from
MT5, so "without the costs" is roughly what a backtest at the mid price without delay would
show. MetaQuotes-Demo is the test server of MetaQuotes, not a broker: the spread and the execution
there may differ from a real account.

The phone server keeps running when the bot stops. If its code was updated after it
was started, `sync_bot.py` restarts it by itself at start; then refresh the page on the phone.

## The city: scalper robots in the US session (`city_bot.py`)

Separately from the AI bot (H1) there are 46 robots (41 in MT5 and 5 for options). The idea is from a video: every scalper
watches 1-minute bars and waits for a **close above/below a level**. Above the level = BUY (for options: call), below
it = SELL (put). The level depends on the robot:

| Strategy  | Signal | Trades |
|-----------|--------|--------|
| VWAP      | a close above/below the session's VWAP | from 9:35 |
| 50 EMA    | a close above/below the 50 EMA         | from 9:35 |
| ORB       | a breakout of the 9:30-9:45 range      | from 9:45, one breakout per direction per day |
| 369       | a level taken that the comparison market did not take, a reversal and a close back | 02:30-16:00 |

369 is different from the scalpers: its stop and target come from the levels, not from ATR, and the trade is held to them or
until 15:55 (without the 45-minute limit, without a trailing stop). The rest below is about the scalpers.

The close must be at least 0.05 ATR beyond the level. No new trades in the last 30 minutes, everything
is closed 5 minutes before the end. The hours are New York time: 9:30-16:00 = **16:30-23:00 in Sofia** (in the US
and European summer too), and on early-close days (the day after Thanksgiving, Christmas Eve,
3 July) until 13:00 = 20:00. The NYSE holidays are worked out automatically.

**The robots**

- MT5 (the same account as the AI bot, only DEMO): `GOLD VWAP`, `GOLD TREND` (50 EMA), `GOLD ORB` on
  XAUUSD. If the broker has indexes: `NAS100 VWAP`, `US500 ORB` (otherwise they are not shown). Stop 1.5 x ATR,
  target 2.5 x ATR, risk 0.25% per trade. Every robot has its own magic (20260831-20260835): the AI bot
  does not count their positions towards its limit of 1 position.
- Options (Alpaca paper): `QQQ OG` (VWAP), `QQQ TREND` (50 EMA), `QQQ ORB`, `SPY` (VWAP), `IWM` (ORB).
  Buys an ATM call/put expiring on the next business day (1DTE) for about 2% of the equity; sells at
  +25% or -20% of the option price.

**A daily goal ("clocks out")**: when a robot reaches its goal for the day (MT5: +0.30% of the balance;
options: +0.5% of the equity), it stops until tomorrow. It also stops after 20 trades. The daily
loss limits (0.5% per robot, 2% for the whole city) are off since 27 Dec. It also exits when: the signal
reverses (a bar on the other side of the level again), 45 minutes in a trade, the end of the session.

**When it only simulates** (the trades are visible in the city marked TEST, but there are no orders): every robot whose
ID is not in `CITY_LIVE_ALLOWLIST` (since 27 Dec only `GOLD 369` and `GBPUSD 369` are), a real account in
MT5 (the city trades only on a demo), DRY RUN in `accounts.toml`, a netting account, the Algo Trading button
off, and the options while there are no Alpaca keys.

**Options in Alpaca**: a free paper account at alpaca.markets (an email is enough, no money). In Paper
Trading: API Keys, Generate New Keys. The keys are entered on the phone (the city page, "Add Alpaca keys":
the bot checks them with Alpaca and saves them to `.env`) or by hand in `.env`:
`ALPACA_API_KEY_ID=...` and `ALPACA_API_SECRET_KEY=...`. Paper only: with `ALPACA_PAPER=false` the city
refuses to trade options. Without keys the QQQ/SPY/IWM prices come from Yahoo, and the options are valued
by Black-Scholes (approximately).

**The 3D city**: on the phone the "City" button at the top right; on the computer "AI Forest - city" on the
desktop. Every robot is a tower: it grows with the profit towards the goal, a beam above it = an open trade (green BUY/call,
red SELL/put), the crown glows brighter the closer the signal is. In the centre is the Vault
(the total profit today), at the top the stock exchange clock (New York and local), on the left the ranking, at the bottom
the events. Tap a tower: the robot with a chart, a signal scanner, thoughts (why it enters or not), trades and
a pause button (no new trades). There is also a summary of the day and the last days, a map of the day, and
"2D", the same as cards (used automatically if the phone has no 3D).

It starts together with the AI bot (`sync_bot.py`) and stops with it (the STOP file). By hand: `python city_bot.py`.
To turn it off: `CITY_ENABLED = False` in `config.py`. The settings are in `config.py` (`CITY_*`).
Files: `logs/city_bot.log`, `logs/city_trades.csv` (every trade), `logs/city_days.json` (by day),
`logs/city.json` (for the 3D city), `logs/city_state.json` (remembers the day across a restart).

Important: these are scalping strategies from a video, not proven profit. The test below checks that
the bot does exactly what is described; whether it makes money will be shown by the weeks on a demo.

## Strategies from a video

The summarised rules for the three Fibonacci clips and the separate "369" clip are described in
[`STRATEGY_SKILLS.md`](STRATEGY_SKILLS.md). `BOT_STRATEGY = "fibonacci"` directs the main
XAUUSD H1 bot to the Fibonacci candidates through the shared risk and execution. 369 works on
1-minute bars and is therefore in the city (`strategy_369_detector.py` finds the events,
`strategy_369.py` checks that they are in the right order). Real accounts stay blocked.

The publicly described XAUUSD breakout idea of Scraper Gold is implemented only as
a separate, original research hypothesis (`BOT_STRATEGY = "structure_breakout"`),
without changing the current Bollinger default. It confirms a swing breakout with a closed
bar and uses the shared market execution. It is not a pending-order EA and has no
trailing stop; the exact differences and assumptions are in [`PUBLIC_BREAKOUT_PARITY.md`](PUBLIC_BREAKOUT_PARITY.md).

## Project structure

| File               | Role                                                             |
|--------------------|-------------------------------------------------------------------|
| `config.py`        | All settings (symbol, risk, thresholds, real accounts)           |
| `.env`              | MT5 login details (not uploaded to git, see `.gitignore`)        |
| `data_utils.py`     | Connection to MT5, historical data, account type, the symbol's name |
| `features.py`       | Indicators (features) + labels for the model                     |
| `train_model.py`    | Trains and saves the model (`model.pkl`)                         |
| `model_io.py`       | Saves/loads `model.pkl` and checks that it matches `config.py`   |
| `signal_engine.py`  | The AI bot's decision on closed bars (shared by the bots and the backtest) |
| `strategy_fibonacci.py`, `strategy_bollinger.py`, `strategy_structure_breakout.py` | The rules of the H1 strategies |
| `strategy_369_detector.py` | 369: the five events in the 1-minute bars and feeding them to the robot |
| `strategy_369.py`   | 369: the market profiles and the check that the events are in the right order |
| `strategy_backtest.py` | Backtest of all strategies with the bot's costs and rules      |
| `backtest.py`       | A simpler backtest of the ML model only                           |
| `risk_manager.py`   | Position size (% risk), daily loss limit                          |
| `trading_core.py`   | Signal, order and checks for one account (shared by the two bots) |
| `execution_costs.py` | Execution costs: spread, checks before a trade, order journal, report |
| `live_bot.py`       | Trading in one account, follows the account in MT5                |
| `sync_bot.py`       | One trade in several accounts (`accounts.toml`)                   |
| `signal_copier.py`  | Copies the signals from a Telegram channel (`TELEGRAM_CHANNEL`) into the demo account |
| `account_worker.py` | The process of one account for `sync_bot.py` (not started by hand) |
| `accounts.py`       | Reads and checks `accounts.toml`                                  |
| `export_ea.py`      | `model.pkl` -> `mql5/AI_Forest_Model.mqh`                          |
| `install_ea.py`     | Puts the EA into MT5 and compiles it                              |
| `check_ea.py`       | Compares the EA's signals with the Python bot                     |
| `start_ea.py`       | Restarts MT5 with the EA on XAUUSD H1 and checks its signals      |
| `add_terminal.py`   | One more MT5 (a copy) for another account + an entry in `accounts.toml` |
| `install_bot.py`    | Installs the bot: start/stop on the desktop, automatic start, restart |
| `take_over.py`      | Moves the computer from the older Bulgarian version to this one   |
| `stop_bot.py`       | Stops the bot calmly (the STOP file) and waits for it to finish   |
| `phone_app.py`      | The bot on the phone: web server, the phone page, the QR code     |
| `menu_text.py`, `menu_bg.json` | The menu on the phone in Bulgarian: the only file with Bulgarian texts |
| `report_page.py`    | The "Tests" page on the phone: the newest `docs/BACKTEST_*.md`    |
| `phone_status.py`   | `logs/status.json`: what the phone sees (written by `sync_bot.py`) |
| `city_bot.py`       | The city: the scalper robots (MT5 demo + options in Alpaca paper) |
| `scalp_strategies.py` | NYSE calendar, the sessions (369 too), VWAP / EMA / ORB, option valuation |
| `news_guard.py`     | A pause around important news (a calendar from ForexFactory)       |
| `bot_reports.py`, `notifier.py` | The reports and notifications on the phone and in Telegram |
| `scalp_brokers.py`  | MT5 for the city, Alpaca (options, data), Yahoo (data without keys) |
| `city_page.py`      | The 3D city (the page), `static/three.module.min.js`: Three.js (MIT) |
| `start_bot.cmd`, `stop_bot.cmd`, `phone.cmd`, `city.cmd` | Created by `install_bot.py` (with the path to Python on this computer) |
| `mql5/`             | The EA's source code (`AI_Forest_EA.mq5`, `AI_Forest_Core.mqh`)    |
| `tests/`            | Tests with an artificial MetaTrader5: `python -m unittest discover -s tests -v` |
| `tests/e2e_windows.py` | The whole bot with separate processes and a fake MetaTrader, in a temporary folder (about 6 min) |

## Risk management by default

- `RISK_PERCENT = 1.0`: a risk of 1% of the balance per trade (not a fixed lot). The lot is
  rounded **down**; if even the minimum lot would risk more, the trade is
  skipped and the bot says what balance is needed (for gold on H1 usually 1,000-3,000 USD).
- `MAX_DAILY_LOSS_PERCENT = 3.0`: at a 3% loss for the day the bot stops opening new
  trades. It is remembered in `logs/risk_state_<account>.json` (separately for every account), i.e.
  it applies after a restart too.
- `MAX_OPEN_POSITIONS = 1`: no stacking of positions
- SL = `ATR × 1.5`, TP = `ATR × 3.0` (risk:reward ≈ 1:2)
- `PROB_THRESHOLD = 0.55`: a trade is opened only if the model is "confident" above 55%
  (with 3 classes the random level is ~33%)

- Cost checks before every trade: around rollover, a wide spread, the cost against
  the target, at most 6 trades per day (see "Execution costs")

Everything is in `config.py` and you can change it, but every change of the risk is your
decision and your risk.

## Common problems

(The messages are quoted as they are in the log. The phone shows them in Bulgarian.)

- **`ModuleNotFoundError`**: run `pip install -r requirements.txt`.
- **"DLL load failed ... An Application Control policy has blocked this file"**: Windows Smart App
  Control could not verify a file of some package (usually from scikit-learn). Run
  `python check_packages.py` to see which files are blocked. Often a second start works;
  if not, try an older version of the package (e.g. `pip install scikit-learn==1.8.0`). Turning off
  Smart App Control (Windows Security -> App & browser control) is your decision: it lowers the protection.
- **"MT5 initialize() failed (-6): Terminal: Authorization failed"**: MT5 cannot log in to the
  account. File -> Login to Trade Account; if the demo account has expired: File -> Open an Account.
- **"MetaTrader 5 is open, but it is NOT connected to the broker's server"**: MT5 has no
  connection (bottom right). Without it the bot would work with old data, so it stops. The reason is in MT5, tab Journal.
- **"Unsupported filling mode" (10030)**: the bot now chooses FOK/IOC by itself according to
  the broker. If it still appears, check in the symbol's Specification which mode it supports.
- **"The path to MT5 points to a file that does not exist"**: correct the path to
  `terminal64.exe` or put a `#` in front of the line, so that the bot attaches to the open MT5.
- **"The symbol ... cannot be selected"**: check the exact name in Market Watch (see
  above) and put it in `config.SYMBOL`.
- **`MT5 initialize() failed`**: make sure that the MT5 terminal is open and has been
  logged in by hand at least once; check the details in `.env`.
- **"model.pkl does not match config.py"**: you changed the symbol, the timeframe or
  the indicators after the training; run `python train_model.py` again.
- **A backtest with 0 or few trades**: backtest.py says the reason. Do not lower
  `PROB_THRESHOLD` just so that it "trades": more trades do not mean profit.

## Simplifications in the backtests (important to know)

`strategy_backtest.py`: the entry is in the first minute after the signal, with the spread from MT5; if one bar reaches both
the stop and the target, the stop is assumed; the swap is the current one; for past news only the built-in dates of the Fed
and NFP apply. Slippage and commission are set separately. `backtest.py` (ML only):

The entry is at the open of the bar after the signal (as live), with a fixed spread
(`SPREAD_PRICE`), without commission and without swap (the overnight fee for gold is not small).
SL/TP are checked with the bar's high/low (not tick by tick); a gap through the SL is
closed at the open price. The results are indicative, not a guarantee of
live performance.

## Changes and test (21 Nov 2026)

Fixes:
- The live signal comes from the **closed** bar. Before, it came from the one that had just opened,
  whose high/low/close are not known yet: in a test 17% of the signals came out different,
  and the ATR (which SL/TP and the lot depend on) was understated by ~7%.
- A temporary error from MT5 no longer stops the bot (before, one failed request
  turned it off); after 3 errors in a row it reconnects.
- It does not trade on an old signal: neither right after starting nor right after a weekend.
- The lot never exceeds `RISK_PERCENT` (before, the minimum lot was opened even if
  it risked 1.5% with a 1000 USD account). If checking the positions or the symbol data
  fails, the bot does not trade (before, it was the other way round).
- The daily loss limit survives a restart.
- The filling mode (FOK/IOC) is chosen according to the broker, SL/TP are rounded to
  the symbol's step, and in DRY RUN the order is checked with `order_check`.
- `model.pkl` stores which symbol/timeframe it is for and where the unseen data starts;
  `backtest.py` tests exactly that data, and `live_bot.py` refuses a model that does not match.
- `backtest.py`: entry on the next bar, real lots, gaps, equity with
  the open position, profit factor and `--balance`.
- The files (`model.pkl`, `logs/`, the chart) are kept in the project folder,
  wherever you start the script from. `.env.example` does not force a path and a password. Added `.gitignore`.

A test on real hourly data for XAUUSD (2015-2025, simulated MT5):
- With the default settings the model gives not a single signal above 0.55 in
  the last ~10 weeks (highest confidence 0.45), i.e. the bot will not trade.
- The BUY/SELL signals are not more accurate than chance (0.27 against 0.27, 0.24 against 0.23).
- With 5 years of data (`TRAIN_BARS = 30000`) and 1 year of unseen test: at a threshold of 0.55
  the result is -5%; at a lower threshold from -6% to +16% with a profit factor of ~1.06, in a year
  in which gold rose by 46%. That is not a reliable edge.
- Conclusion: the code works correctly, but the strategy has no proven edge.
  Leave `DRY_RUN = True`.

Added when running it on this computer (21 Nov 2026):
- The bot stops with a clear message if MT5 is not connected to the broker or cannot log in to the account,
  instead of quietly working with old data.
- Added `install_requirements.py` (installs the packages) and `check_packages.py` (checks whether
  Windows blocks files of the packages).

Tested before uploading (21 Nov 2026), with simulated accounts and real historical gold prices:
- 4 accounts at once: the same trades on the same bars, a lot by the balance of each, the symbol
  XAUUSDm and another filling mode at the second "broker" found automatically; an account pinned
  with `login` to another account does not trade.
- The source terminal failing (the bars move to the next account), a process crash
  (restart), a late signal (skipped), the STOP file, a missing `accounts.toml` (it is created).
- After an independent review of the code: the account is recognised by number AND server, the type (demo/real)
  is checked every time, orders in one account go through the lock, late bars and
  repeated signals are skipped, the daily limit counts from the start of the day (UTC).
- Switching the account in MT5 (demo -> real): the real one only watches if it is not allowed;
  allowed and confirmed, it trades.
- The EA: the calculations (indicators, model, lot) were checked against the Python bot on 646
  windows of 300 bars each: the indicators match to the last bit, the probabilities to 2e-16.

## Changes (22 Nov 2026)

- `install_bot.py`: the bot starts in its own window (it does not depend on VS Code), has start and
  stop on the desktop and starts by itself with Windows.
- The computer does not go to sleep while the bot runs (`KEEP_PC_AWAKE`). Before that, the computer
  fell asleep on Saturday around 12:20 and the bot stood frozen until 02:46 on Sunday.
- Only one bot from the folder at a time (the lock `logs/bot_instance.lck`, released
  automatically when the process stops). `sync_bot.py --check` no longer deletes the `STOP` file.
- Tested: the six scenarios with several accounts, a second bot in the same folder (it refuses, without
  touching `STOP`), the installer (files, stopping the old bot, starting the new one) and `stop_bot.py`.
- The bot on the phone (`phone_app.py`): status, signal, accounts, positions, events, stopping and
  starting. `sync_bot.py` writes `logs/status.json`; every account sends its balance and positions
  every 5 seconds. Tested: the key (a wrong key, a new key), stopping and starting from
  the phone (a double press does not start two bots), "not responding", the QR code (it decodes to the
  exact address), the icons, the page at phone width (light and dark theme) and
  the installer. The six scenarios with several accounts give the same trades as before.

## Check and fixes (22 Nov 2026, afternoon)

- `sync_bot.py`: a short loss of the connection to the broker (or a change of the source of bars between
  two accounts on the same server) exactly at the close of a bar made the bot start over
  and miss the signal for that hour. Now the bot remembers the bar through the interruption: the closed bar
  is traded if the connection comes back within 5 minutes (`MAX_SIGNAL_DELAY_SECONDS`). On a change to
  an account on another server (another broker) the bot still starts over.
- `risk_manager.py`: an account with a balance of 0 no longer breaks the handling of the signal (division by zero).
- `risk_manager.py`: if the file `logs/risk_state_*.json` was incomplete (it had a day but no starting
  equity), the daily loss limit was off until the end of the day. Now the file is accepted only
  if both values are fine; otherwise the limit starts over from the current equity.
- `sync_bot.py` and `live_bot.py`: if after a lost connection MT5 already shows the new bar but the last
  price is from before it (the data is still synchronising), the bot cannot tell how late
  the bar is and skips it, instead of trading blindly. The next bar is traded normally.
- `trading_core.py`: if the account should send orders (live mode) but the Algo Trading button in
  MT5 is off, the bot says so in the log right away, not only at the first refused order (10027).
- Tested with a simulated MT5 on Python 3.13 and 3.14 (and with the computer's time zone): a lost connection at a bar's close, a change of
  the source, a weekend, a balance of 0, trading on a demo (Algo Trading off and on), a second bot in
  the folder, `stop_bot.py`, `live_bot.py`, the phone (key, status, stopping from the phone).
- The EA: `mql5/AI_Forest_Model.mqh` matches a new export from `model.pkl` byte for byte.
- The old versions of the changed files are in `backup_2026-11-22/`.

## Changes (23 Nov 2026)

- The bot trades on the demo account: `DRY_RUN = False`, `mode = "live"` only for
  `main` in `accounts.toml`. A real account has no permission (no `allow_real`).
- `PROB_THRESHOLD` is temporarily 0.40 (normally 0.55), to see orders sooner during the test.
- New `signal_copier.py`: the signals from a Telegram channel in the demo account (see above).
  `risk_manager.py`: the channel's positions do not stop the AI signals. Tested with an artificial MT5:
  recognising the post (and that replies and "TP HIT" are not signals), an old signal, a late
  entry, DRY_RUN, a real account, the STOP file, a refused order, the position limit, stopping the thread.

## Changes (27 Nov 2026)

- New `execution_costs.py`: checks before a trade (rollover, a wide spread, the cost against the target,
  trades per day), the spread every minute, an order journal, a cost report and a weekly archive
  (see "Execution costs").
- `trading_core.py`: the checks are in `AccountSession.execute`, so they apply to `sync_bot.py` and
  `live_bot.py` (in DRY RUN too). `send_order` records every order in the journal. The signal remembers the price
  at the bar's close. If the broker returns a price of 0 in the result, the price is taken from the deal.
- `account_worker.py` records the spread every 5 s and sends the report together with the balance to the phone;
  `live_bot.py` records the spread and the report too (without the phone).
- `signal_copier.py`: the trades from Telegram go into the order journal.
- `phone_app.py`: the card "Costs for 7 days". `sync_bot.py` restarts the phone server if
  its code was updated after it was started, and writes in the log which cost checks are on.
- `tests/`: an artificial MetaTrader5 and 63 tests (the checks; rollover for every hour from 2024 to 2030
  against the time zone database; the spread; the journal; the report; the account with orders, a refusal with
  Algo Trading off, DRY RUN and lot 0; Telegram; the page in Chrome at phone width, light and dark
  theme) and `tests/e2e_sync.py`: the whole `sync_bot.py` with a separate process for the account and a market that
  runs 60 times faster.
- `PROB_THRESHOLD` is still 0.40 (a test). Until 27 Nov the bot had not made a trade: Algo Trading in MT5 is
  off and the broker refuses the orders (10027).
- The EA (`mql5/`) has not changed: the cost checks are only in the Python bot.
- The old versions of the changed files are in `backup_2026-11-27/`.

## Changes (27 Nov 2026, evening): the city

- New `city_bot.py`, `scalp_strategies.py`, `scalp_brokers.py`, `city_page.py` and
  `static/three.module.min.js` (Three.js r160, MIT): the scalper robots and the 3D city (see "The city").
- `sync_bot.py` starts the city in a separate process without a window and stops it together with the AI bot.
- `risk_manager.py`: the city's (and Telegram's) positions do not stop the AI signals (`other_bot_magics`).
- `account_worker.py`: the positions on the phone carry the magic (which bot opened them).
- `phone_app.py`: the "City" button, the page `/<key>/city`, `/api/city`, pausing a robot,
  keys for Alpaca (a check and saving to `.env`), `python phone_app.py --city`.
- `install_bot.py`: "AI Forest - city" on the desktop (`city.cmd`).
- `tests/`: 36 new tests (NYSE calendar with holidays and early closes, indicators, signals,
  options; a whole simulated day with a fake MT5 and a fake Alpaca: orders, goals, limits, closing at the end,
  a restart; without keys through Yahoo; Algo Trading off; the 3D page in Chrome on a computer and
  a phone). 99 tests in total.

## Changes (28 Nov 2026): the city as in the clip

- Exits as in the clip: "profit locked" (the profit is locked after +1 ATR, for options after +12%,
  and the stop trails behind the price) and "stopped out". "Setup faded" now needs 3 bars in a row on the
  wrong side (by 0.25 ATR) and at least 5 min in the trade: one 1-min bar back is noise (on 27 Nov
  11 of 17 trades were closed that way within 1-3 minutes). Settings: `CITY_LOCK_*`, `CITY_FADE_*`,
  `CITY_MIN_HOLD_MINUTES`, `CITY_OPTION_LOCK*` in `config.py`.
- After an outage (computer asleep/off) a simulated position is closed by the 1-min bars
  where the robot would have closed it, not at the price on waking up. The old trades of that kind
  (on 27 Nov after 17:40) are recalculated once at start; in `city_trades.csv` the reason
  ends with "(from the bars after an outage)".
- The 3D city: a blue neon night, towers with labels (watching / charging ▲ CALL 84% / earned),
  a beam while building up and a "shot" on entry, a wave + a PROFIT LOCKED / STOPPED OUT sign on exit,
  the Vault (THE VAULT, tap = the day's payroll with Replay), screens with the 1-min charts
  (VWAP, EMA50, the trades; tap = a large chart), tiles with the result by day and a feed
  of the trades. Tapping a tower = you go inside: the robot at the desk, SIGNAL SCANNER, the thoughts,
  a 1-MIN chart, EARNED, WORKER HEATMAP, LEADERBOARD, the market. The signs in the city are in English
  as in the clip.
- `phone_app.py`: `/api/city/markets` (the charts, once a minute from `logs/city_markets.json`).
- Tests: locked profit, one bar does not close, an outage (by the bars and waiting for the bars),
  repair of an old trade, the file with the charts, the room, the chart, the payroll and Replay in Chrome.
  106 tests in total.

## Changes (1 Dec 2026): the battery and the missed days

Why there was not a single trade on Monday 30 Nov: on Saturday at 06:05 the laptop was taken off
the charger, the battery reached 4% at 15:18 and Windows put it to sleep (Kernel-Power 524 "Critical Battery
Trigger Met"). It woke up only on Tuesday 1 Dec at 10:19, when it was plugged in again. While it sleeps,
the bot and the city sleep too. The same happened on Friday: the charger was unplugged at 12:56, sleep at 17:38 at 10%.

- The city watches the power supply (it only reads `GetSystemPowerStatus`, it changes nothing). On battery:
  a red/yellow sign "🔋 45% · ON BATTERY · plug in the charger" at the top of the city and a yellow
  warning on the phone's main screen; events when the charger is unplugged, at 30% and 15%.
- Computer sleep is detected automatically (the city writes "alive until" every minute): a whole missed session
  goes into the history as a grey day "💤 missed · laptop asleep", a partly missed one with "💤 2h 5m
  asleep" under the day's result, plus an event in the feed at the bottom with the hours and the reason.
- Friday 27 Nov (2h 22m of sleep in the session) and Monday 30 Nov (missed) were recorded with `logs/city_fix.json`.
- The robots' thoughts in the rooms are kept across a restart; a new day starts them clean.
- **Important:** on trading days (16:30-23:00 Bulgarian time) the laptop must be on the charger,
  with the lid open and without "Sleep". The battery (≈75% of a new one) lasts about 4 hours, the session is 6.5.

## Changes (1 Dec 2026, noon): the Alpaca keys from a file on the desktop

- The city itself finds a text file whose name starts with "alpaca" (e.g. `alpaca.txt` on the
  desktop, in a folder "alpaca" there or in the bot's folder). The keys are copied into it as they are on the
  Alpaca site (Paper Trading → API Keys: "Key" PK... and "Secret"), in any language and format.
- Every pair is checked with Alpaca (paper only). The right one is saved to `.env` and the options robots
  switch to Alpaca paper within a minute. Real-money keys (AK...) are not used and not sent.
- The secret is not written in the log, the city or the phone: only `PKTE...90AB` is there. The file on the
  desktop is not touched; once the keys are in `.env`, you can delete it.
- If the keys were not accepted, the reason is in the city ("Options: simulating") and in `logs/city_bot.log`.
  A new attempt is made as soon as the file is saved again.

## Changes (1 Dec 2026, evening): shared contracts and the demo's indexes

- **Two robots with the same contract.** Alpaca puts the same contracts into one position. On 1 Dec
  QQQ OG and QQQ TREND bought the same PUT; QQQ OG sold the contracts of QQQ TREND too, and QQQ TREND
  recorded the profit of both as its own (+$211 instead of +$90). Now every robot sells only its own
  contracts (`DELETE /v2/positions/{contract}?qty=N`) and counts the profit only for them. The record from
  17:16 was corrected with `logs/city_fix.json` (in the history, in the feed and in `city_trades.csv`).
- **NAS100 and US500 on MetaQuotes-Demo.** The server shows prices for USTEC and US500 but refuses trades
  in them (10017 Trade disabled), and the robot was sending an order on every bar. Now the city looks at the symbol's mode
  in MT5 and at the refusals: when the broker does not trade the symbol, its robot switches to simulation
  (it says so once, and the room says why), without sending orders until the end of the day. Gold
  keeps trading on the demo as before.
- On another refusal from MT5 (closed market, stops, money) the robot tries again after 5 minutes
  (it can be changed with `CITY_REJECT_RETRY_MINUTES` in `config.py`), not on every bar.

## Changes (2 Dec 2026): the clock in the city

- The city and the phone page show the times by the computer's clock. Until now they used
  the browser's time zone, and Chrome on the laptop thought it was on UTC (probably because of an
  extension), and "Local" showed 07:19 instead of 09:19. New York was correct.

## Changes (2 Dec 2026, morning): everything starts by itself

- **MetaTrader 5 with Algo Trading on.** The bot starts MT5 by itself (when Windows starts and after a
  restart) and the Algo Trading button is on, without you pressing it. It works only with a DEMO account:
  with a real one the button stays in your hands. How: before MT5 starts, its settings
  (config/common.ini, section [Experts]) get Enabled=1 and AllowLiveTrading=1, and
  Account=0/Profile=0, so that the button does not turn off by itself on the next login (on 1 Dec
  at 20:21 it turned off that way). The original is kept in common.ini.aiforest.bak. If MT5 is already open with the
  button off when the bot starts, the bot closes it normally and starts it again (once;
  the positions stay at the broker with their SL/TP). Since 3 Dec the bot turns it on again also if it
  goes off during the day (see below). To turn all of this off: MT5_AUTO_ALGO = False in
  config.py.
- **The 3D city opens by itself** in the browser when the bot starts (if it is not open already: tabs do not
  pile up). The open pages (the city and the phone) reload by themselves after an update
  of the bot, and the city also at the start of every exchange day and if the 3D gets lost (the video card):
  then only a blue background was left. CITY_OPEN_ON_START = False stops the opening at start.
- **A daily restart** every day at 15:05 (DAILY_REFRESH_TIME in config.py, the task "AI Forest - daily
  refresh" in Task Scheduler): the bot, the city and the phone server start again, and Algo Trading
  in MT5 is turned on if it is off. If the computer was asleep at 15:05, the restart happens as soon as it
  wakes up. If you stopped the bot yourself ("AI Forest - stop" or from the phone), it does not start it. By hand:
  refresh_bot.cmd. Report: logs/install_bot.log.
- To stop trading use "AI Forest - stop" or the pause on the phone, not the button in MT5.

## Changes (3 Dec 2026): the original view of MT5

- On 1 Dec at 20:21 MT5 switched its profile to "Market Overview" (four currency charts) and
  hid the Market Watch, Navigator and Toolbox panels. The MT5 journal says so: "automated trading
  is disabled because profile has been changed" (which is why Algo Trading was turned off then too).
- **restore_mt5_view.cmd** (double click) restores the view: the bot stops, MT5 is closed normally,
  its settings get the Default profile (your charts, with XAUUSD H1 in front) and the panels
  (Market Watch on Symbols, Navigator on Common, Toolbox on Trade), then the bot starts again and
  opens MT5 by itself. The positions stay at the broker. The old files: *.view.bak in the MT5 folder
  (config/ and MQL5/Profiles/Charts/Default/). Report: logs/mt5_view.log. It was run on 3 Dec at 08:35.
- The Algo Trading button is pressed with ONE click: the MT5 journal several times has "enabled" and
  less than a second later "disabled" (a double click turns it on and right off again).

## Changes (3 Dec 2026, 10:13): bigger lots for the Telegram signals

- TELEGRAM_RISK_PERCENT = 3.0 (it was 1%): a signal with an SL of 10 USD is about 3 lots, a loss of about
  3000 USD at the SL. TELEGRAM_MAX_LOT = 3.0: never more than 3 lots per signal (0 = no cap).
  The AI bot stays at RISK_PERCENT = 1%. The daily limit (3%) applies to the whole account: one
  loss from the channel stops trading until the end of the day.
- The copying starts as soon as TELEGRAM_CHANNEL is filled in (a link to the public channel).

## Changes (3 Dec 2026, 14:00): Algo Trading stays on

- On 2 Dec and 3 Dec the Algo Trading button in MT5 was turning off by itself several times a day (on 3 Dec at
  09:17 and 10:56, usually soon after losing the connection to the broker). Then the AI bot and
  the robots in MT5 only simulated until someone turned it on. The reason is not clear (the MT5 journal
  says only "automated trading is disabled").
- **A guard (account_worker.py, mt5_autostart.AlgoWatch):** if the button goes off on a live demo account
  and stays off for 30 s, the bot closes MT5 normally and starts it again with the button on, as at
  start (the positions stay at the broker with their SL/TP; the restart takes about 15 s). At most
  once every 15 min and up to 8 times in 24 hours, so that MT5 does not go round in circles. logs/sync_bot.log
  shows when it went off and when it was turned on. Never with a real account or in DRY RUN.
- Settings in config.py: MT5_KEEP_ALGO_ON (False = only once at start, as before),
  MT5_ALGO_GRACE_SECONDS, MT5_ALGO_COOLDOWN_MINUTES, MT5_ALGO_MAX_RESTARTS_PER_DAY.
- **To stop trading**, use "AI Forest - stop" or the pause on the phone: the bot now turns
  the button in MT5 back on.
- NAS100 VWAP and US500 ORB go on simulating: on MetaQuotes-Demo all indexes (USTEC,
  US500, US30, US2000 and their mini versions), as well as QQQ and SPY, have trading disabled
  (a check with diag_symbols.cmd on 3 Dec at 13:48; the result is in logs/diag_symbols.txt). The ETFs
  QQQM (Nasdaq-100) and SPYM (S&P 500) are tradable.

## Changes (3 Dec 2026, 19:45): bigger trades in the evening (goal +3000 USD by 23:00)

- By request, "at least +3000 USD by 23:00 on the demo accounts", config.py raises only on the date
  EVENING_PUSH_DAY (2026-12-03): the risk per trade for the gold robots 0.25% -> 0.75% (~775 USD),
  the option budget 2% -> 5% (~5100 USD), the daily goal and loss limit per robot 1.5%, the limit for the whole
  city 2.5% (MT5 and options separately), up to 10 trades per robot. The AI bot is unchanged (1%, limit 3%).
- The robots that had already finished for the day (goal, limit, number of trades) go back to work if
  their result does not reach the new limits (city_bot.Worker.recheck_clock_out).
- From 4 Dec (the daily restart at 15:05) the usual values apply again. The goal is not guaranteed:
  bigger trades increase both the profits and the losses.
- (20:05) The goal / limit of a robot that traded live today is calculated only from its real
  trades: the ones simulated while Algo Trading was off no longer stop it for the day (at 19:57
  GOLD TREND finished because of a simulated profit of +1443 USD). city_bot.Worker.verdict_pnl.
- (Correction, 20:30) The guess that the button goes off while Claude is holding the computer (computer
  use) was not confirmed: at 20:23, 20:38, 20:54, 21:09, 21:40, 21:55 and 22:10 it went off 3-27 s
  after every restart of MT5, without Claude touching the computer. Nothing in the bot touches it, and MT5 writes only
  "automated trading is disabled" (as for a click). After 8 restarts in 24 hours (22:10) the guard stopped.

## Changes (3 Dec 2026, 22:35): a hint about who turns Algo Trading off

- When the button goes off, the bot records in the log and on the phone how many seconds ago the
  last mouse/keyboard action in Windows was (remote clicks count too) and which
  program is in front (only the program's name, no window titles). Up to ~10 s with terminal64.exe
  in front: probably a click; minutes: a program turned it off, not a click.
  mt5_autostart.who_switched_it.
- The guard no longer writes "MT5 did not close within 60 s... Turn it on with the button" when the city has started
  MT5 right after it closed (then the button is on, and that message only invited you to
  press it). mt5_autostart.close_terminal looks only at the old processes.
- It takes effect at the next start of the bot (the daily restart at 15:05 or refresh_bot.cmd).


## Changes (3 Dec 2026, 23:45): why MT5 "turns off" and what the bot does now

- MT5 was closing and opening every ~15 min: that is the bot's guard. It restarts MT5 when
  the Algo Trading button is off, because the button can be turned on only at start (common.ini).
- Why the button goes off (the MT5 journal): until 1 Dec, not once. On 2 Dec at 09:18, 09:36 and 20:48
  it was turned on and off within less than 1 s (a double click). Since 2 Dec 10:00 MT5 starts with the button already on, and
  almost every start of MT5 is followed by a switch-off within 3-27 s (3 Dec: 14 times, at any time of day).
  The bot does not touch the button. MT5 gives a reason only for an automatic switch-off (1 Dec: "because profile
  has been changed"), and these have no reason, as for a click. Most likely: a click "to turn it on" out of
  habit after opening MT5 (on the spot or remotely). Before 2 Dec it turned the button on, and now it
  turns it off. Another possibility is a program with access to MT5 (for example the MT5 MCP server,
  config/assistant.ini with PermissionsTrade=1).
- (1) The guard does not close MT5 while someone is using the computer (mouse/keyboard within the last
  MT5_ALGO_IDLE_SECONDS = 120 s). (2) The phone says "it is on, do not press the green button" or
  "it is off, the bot will turn it on; if you are at the computer and it is red, one click". (3) The bot and the city no
  longer write "turn it on" when the bot turns it on by itself (demo). (4) On a switch-off, in the log: how many
  seconds ago the mouse/keyboard was touched and which program is in front (only its name).
- Applies from the next start (the daily restart at 15:05 or refresh_bot.cmd).

## Changes (4 Dec 2026, 00:00): fewer interruptions of MT5

- As soon as the AI bot closed MT5 for a restart, the city started it by itself, and after it the AI bot did too:
  two MT5 at once ("terminal process already started" 11 times on 3 Dec), "MT5 did not close within
  60 s", and the AI bot did not answer for the bar (16:24, 21:24). Now only the AI bot starts MT5, and
  the city waits up to CITY_MT5_WAIT_SECONDS (90 s) and only then starts it itself (if the AI bot is not running).
  scalp_brokers.Mt5Desk.refresh.
- From 30 s before to 90 s after the full hour (when the AI bot decides on the closed bar) the guard does not
  restart MT5. mt5_autostart.AlgoWatch.
- The losses of the connection to the broker ("connection lost", 3 on 3 Dec) come from the network: MT5
  reconnects by itself within a minute, and the bot waits and goes on.
- Applies from the next start (the daily restart at 15:05 or refresh_bot.cmd).

## Changes (4 Dec 2026, 00:25): gold in the Asian session too

The demo account (MetaQuotes-Demo) has no Asian gold exchange, and the indexes JPN225, HK50, CHINA50 are
closed for trading. So the three gold robots (GOLD VWAP, GOLD TREND, GOLD ORB) trade XAUUSD in
the Asian hours too: from the Tokyo open (09:00 there, 02:00 in Sofia) to the Hong Kong close
(16:00 there, 10:00 in Sofia). Weekdays.

- The same strategies, risk and limits as in the New York session. VWAP, the ORB range (the first 15 min)
  and the entry hours are counted from 02:00. New trades until 09:30, everything is closed at 09:55.
- The city's day starts at 02:00 (00:00 UTC), with the Asian session. The daily goal and the limits for loss and
  number of trades apply to the whole day: if a robot reaches its goal in Asia, it rests in New York too.
- The breakout (ORB) is counted separately for Asia and for New York.
- The options (Alpaca) do not change: only in the NYSE hours.
- No Asian session on 25 Dec and 1 Jan (the gold market is closed).
- A restart during the Asian session: an open position taken over keeps the end of its session
  (09:55 in Sofia), not that of New York.
- To turn it off: CITY_GOLD_ASIA = False in config.py. The hours: CITY_ASIA_HOURS_UTC.
- scalp_strategies.asia_session / asia_clock, city_bot.CityEngine.asia_window / clock_for.
- Tests: test_city (5 new), test_scalp_strategies (3 new).

## Changes (4 Dec 2026, 01:15): small trades, a test before every order

- A test before the real order: every new order in MT5 (the AI bot, Telegram and the city) first goes through
  order_check: the broker says whether it would accept it (money, lot, stops, market), without sending it. Only after a
  successful test is the real order sent. Closing a position does not wait for a test. PRECHECK_ORDERS = False
  in config.py turns it off.
- Small trades, more of them:
  - the robots in MT5: the lot is such that the target (TP) brings about 60 USD (~50 after the spread), the risk by SL is
    ~36 USD (CITY_TRADE_TARGET_USD). Never above CITY_RISK_PERCENT (0.25%).
  - up to 20 trades per robot per day (it was 6), a daily goal of 0.5% (it was 0.3%).
  - the options: 0.6% of the equity per trade (~1 contract, it was 2%).
  - the AI bot: 0.25% risk per trade (accounts.toml, it was 1%).
  - the Telegram signals: 0.25% risk, at most 0.3 lots (they were 3% and 3 lots).

## Changes (4 Dec 2026, 01:40): the test trades apart, real markets for all robots

- TEST (simulation) and real trades are separate. A simulated trade (Algo Trading off, a market
  closed on the demo, no Alpaca keys) is a TEST: it does not count in the result of the robot and the city, in
  the days, in the limits or in the account. In the city: a TEST button (a window with only the tests and why the robot
  is testing) and a TRADES button (every real trade on the demo and in Alpaca paper, with a description).
- A description of every trade: what (BUY/SELL, lot, symbol), why it entered (e.g. "1-min close 2650.47
  crossed below VWAP 2650.91" or a breakout of the range), how it exited (target, stop, locked profit...),
  how much and where (MT5 demo / Alpaca paper / TEST). It is also visible in the robot's panel (LAST TRADES).
- An older city_state.json: the simulated trades in the history move to the tests on loading.
- USTEC and US500 are closed on MetaQuotes-Demo, so NAS100 VWAP and US500 ORB only simulated. Now
  real markets are traded on the demo (logs/diag_markets.txt): SILVER VWAP (XAGUSD, in the Asian
  session too) and EURUSD ORB (EURUSD). The ETFs (QQQM, VOO) are traded without leverage (100% margin) and are not
  suitable for small trades.
- Low leverage: the margin of one trade in the city is at most 2% of the balance (CITY_MAX_MARGIN_PERCENT; at
  1:100 the value of the trade is up to 2 x the balance).

## Changes (4 Dec 2026, 01:50): the city in Google Chrome

- "city_chrome.cmd" in the bot's folder opens the 3D city (with TRADES and TEST) in Google Chrome.
- The bot now opens the city in Chrome at start too (CITY_BROWSER = "chrome" in config.py; "" = the default
  browser). By hand: python phone_app.py --city --chrome

## Changes (4 Dec 2026, 04:45): the city does not start MT5 during a restart

- 01:55: the AI bot closed MT5 to start it with Algo Trading on. The old process was still closing,
  the city connected right away and so started a new MT5 without the setting: Algo Trading stayed off until 02:10.
  Now after losing the connection to MT5 the city waits 30 s (CITY_MT5_REATTACH_SECONDS) before connecting.

## Changes (4 Dec 2026, 09:00): bigger trades, a session goal, VWAP only in Asia

- The aim: the sessions end in the green, up to +3000 USD per session. Without any losing trades it is not possible (no
  strategy has only winners); so the losing trade is smaller than the winning one, the weakest
  combinations were removed and the session gets locked.
- Bigger trades in the city: CITY_TRADE_TARGET_USD 60 -> 300 (target ~300 USD, stop ~180 USD, the risk is still
  at most 0.25% of the balance), margin per trade up to 5% of the balance (CITY_MAX_MARGIN_PERCENT).
- A session goal and limit (the Asian one and the New York one separately): when the result reaches +3000 USD
  (CITY_SESSION_TARGET_USD), the open trades are closed and there are no new ones until the next session (the green is
  locked). At -1500 USD (CITY_SESSION_MAX_LOSS_USD) there are no new trades until the next session. At the top of the
  city: "session +X of $3,000".
- GOLD VWAP and SILVER VWAP trade only in the Asian session ("sessions": ["asia"] in CITY_WORKERS; without
  the key the robot trades in both). The reason: a check on 5 weeks of 1-minute history (27 Oct - 3 Dec, 55
  sessions) with the city's real engine and the new sizes: in New York VWAP lost (gold -3143 USD, 61%
  losing trades; silver -628 USD, 59%), in Asia it makes money.
- The AI bot: 1% risk per trade (accounts.toml, it was 0.25%). The options: up to 2% of the equity per trade.
- Checked on the same history and NOT included: a filter by the larger trend (EMA 200 on 1-min bars):
  a mixed result; locking the profit earlier (0.5 ATR instead of 1): worse.
- Checked and NOT included: R:R 1:1 (stop = target = 2 ATR): half the profit.
- What the history shows with the new rules (55 sessions, 27 Oct - 3 Dec): on average about +300 USD per session
  (median +395), 31 of 55 sessions in the green; the best +3061 (it reached the goal and locked), the worst
  -2423 (the limit stops new trades at -1500, the open ones finish with their SL/TP). The losing
  trades are ~51%, but they are smaller than the winning ones. +3000 per session is a cap, not a promise.

## Changes (8 Dec 2026): 24/5, a news pause, no stacking, an emergency brake, reports without Claude

- 24/5: the robots in MT5 trade in the London session too (10:00-16:30 in Sofia, CITY_LONDON), so there is a
  robot on shift from 02:00 to 23:00: Asia 02:00-10:00, London 10:00-16:30, New York 16:30-23:00. There is a break
  only around midnight, when gold stops for about an hour and the spread is widest. Every robot trades
  only in the sessions in which it made money in the check on 1-min history (27 Oct - 3 Dec, "sessions" in
  CITY_WORKERS): GOLD VWAP and SILVER VWAP only Asia; GOLD ORB in all three; EURUSD ORB London and New
  York. GOLD TREND lost everywhere (Asia -2,525 USD with 56% losing trades, London -1,865, New York -1,521)
  and is paused ("benched" in logs/city_control.json); it can be started again from the phone.
- The check on the same history (27 Oct - 3 Dec, only the robots in MT5, the news approximately), now against
  before: 497 trades instead of 778, losers 49% instead of 52%, +21,496 USD instead of +14,709, 50 of 80 sessions in
  the green (62%) instead of 35 of 59, the worst session -2,047 instead of -2,338. The sessions were chosen on the same 5
  weeks, so live the result will probably be lower: the evening report compares every day with this
  average (Asia +176, London +332, New York +270 USD per session, replay_expectations.json).
- A news pause (news_guard.py; off since 27 Dec): the bot downloads the weekly economic calendar by itself (ForexFactory,
  free, no keys) every 6 hours and opens no new trades from 10 min before to 20 min after a high-impact
  event for the market's currency (USD for gold, silver and the indexes; USD and EUR for EUR/USD). It applies to
  the AI bot too. Without internet: the saved calendar, and if it is old, the built-in dates of the Fed (FOMC) and NFP.
- No stacking (CITY_EXPOSURE_GROUPS): in the US indexes at most 2 trades in the same direction at once, in gold+silver
  4 since 30 Dec (the AI bot and Telegram count too), and never against an open trade: on
  3 Dec GOLD VWAP and GOLD TREND were in a SELL on gold while the AI bot was in a BUY.
- An emergency brake (BRAKE_DRAWDOWN_PERCENT = 10; removed on 27 Dec): if the account equity falls 10% below its highest
  value, all of the bots' trades are closed and there are no new ones until you press "Continue
  trading" on the phone. It is recorded in logs/brake.json (the AI bot stops too).
- Battery below 12% without a charger: the options are closed (they have no stop at the broker; that is how SPY stayed open
  over the weekend and expired on 7 Dec with -990 USD) and there are no new trades until the charger is plugged in.
- Reports without Claude (bot_reports.py, notifier.py): in the morning at 08:00 (yesterday, the open trades, today's
  important news, the checks), in the evening at 23:10 (today's trades by session against the average from the check,
  replay_expectations.json) and on Friday at 23:20 a weekly report (by robot, session and hour, Sharpe, maximum
  drawdown). A robot that lost money over the last 4 weeks (at least 20 trades, Sharpe below -0.5) is paused, as
  from the phone. The reports and warnings (brake, battery, MT5 not trading for over 10 min, the computer was
  turned off) are on the phone, in the card "Reports and notifications"; in Telegram, if you enter a
  token from @BotFather there.
- The daily restart is at 00:20 (DAILY_REFRESH_TIME), in gold's break, not at 15:05 in the middle of London.
  The task in Task Scheduler moves by itself at the next restart.

- Your rule (8 Dec, 16:50): the bot trades no matter what you do in MT5. If you turn Algo Trading off, after 30 s the bot restarts MT5 with the button on, even while you are using the computer (the next restart after 3 min at the earliest, up to 20 times a day). If MT5 does not close normally within 20 s (an open order window), the bot stops it by force; the positions stay at the broker. Trades opened by hand (magic 0) do not stop the robots and the AI bot, but they count in the account's common limits (the AI bot's 3% daily limit and the brake at 10%).
- 8 Dec evening: you want real trades in MT5, not only the options in Alpaca. QQQ, SPY and USTEC/US500 are closed on the demo, so three new MT5 robots trade funds in New York (16:30-23:00): QQQM TREND and QQQM VWAP (Nasdaq-100) and IWM ORB (Russell 2000). Shares without leverage (margin = the full value), a cap of 30% of the balance per trade. A check on 1-min history from MT5, 27 Oct - 7 Dec: 513 trades, +2,095 USD, 16 of 29 days in profit, worst day -446 (VOO and the other combinations lost and are off). The options in Alpaca stay; the funds in MT5 and the options in Alpaca are counted separately in the stacking limit. If MT5 refuses to short ("BUY only"), the robot skips only the SELL signals, and the BUYs stay real. The history is exported with diag_export_us.cmd.
