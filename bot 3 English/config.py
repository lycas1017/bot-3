"""
config.py
---------
All the bot's settings in one place. The login details (account/password/server)
do NOT live here: they are in the .env file (see .env.example), so they never end
up in the git history or in a chat by accident. Which accounts trade together
(sync_bot.py) is set in accounts.toml (see accounts.example.toml).
"""

import os

import MetaTrader5 as mt5

# The project folder. model.pkl, logs/ and the backtest chart are kept here, no matter
# which folder the script is started from (VS Code, double click, another terminal).
BASE_DIR = os.path.dirname(os.path.realpath(__file__))  # the full path, even when started through an 8.3 name
ENV_FILE = os.path.join(BASE_DIR, ".env")
# By default the runtime files stay next to the project. In a restricted environment
# AI_FOREST_RUNTIME_DIR lets the logs/state live in a separate allowed folder,
# without changing ACLs or moving the source code.
RUNTIME_DIR = os.path.abspath(os.environ.get("AI_FOREST_RUNTIME_DIR", "").strip() or BASE_DIR)

# ============ MARKET ============
# The symbol the model was trained on. Brokers spell it differently
# ("XAUUSD", "XAUUSDm", "XAUUSD.a", "GOLD"): the bot finds the exact name in
# every account by itself. If it finds more than one, it lists them in the log so
# you can choose (in accounts.toml: symbol = "...").
SYMBOL = "XAUUSD"
TIMEFRAME = mt5.TIMEFRAME_H1  # M1, M5, M15, M30, H1, H4, D1 (mt5.TIMEFRAME_*)

# ============ DATA / TRAINING ============
TRAIN_BARS = 6000          # number of bars downloaded for training/backtest
LABEL_HORIZON = 3          # how many bars ahead we look at the result for the label
LABEL_THRESHOLD = 0.0015   # % move needed to count as a real BUY/SELL signal (0.0015 = 0.15%)
TRAIN_TEST_SPLIT = 0.8     # 80% training / 20% test (split by time, not shuffled!)

# ============ MODEL ============
MODEL_PATH = os.path.join(BASE_DIR, "model.pkl")
# Minimum model confidence to enter a position. The model has 3 classes
# (BUY/HOLD/SELL), so the random level is ~0.33, not 0.5.
PROB_THRESHOLD = 0.55  # 10 Dec: back to 0.55 (with the temporary 0.40 from 23 Nov: 7 trades, 3 winners, -687 USD)

# ============ STRATEGY FROM A VIDEO ============
# "ml" = the existing model; "fibonacci" = Fibonacci pullback skill;
# "bollinger" = Bollinger band-touch skill (the rule is incomplete in the video).
# "structure_breakout" = our own H1 swing-breakout hypothesis; not a copy of an EA.
# 369 Time & Price is not here: it works on 1-minute bars and trades in the city (the "... 369" robots in
# CITY_WORKERS).
BOT_STRATEGY = "bollinger"
# Bollinger stays the mandatory trigger; the others only confirm ("ml", "ml_lean", "fibonacci": signal_engine.py).
# 24 Dec: "structure_breakout" was removed: it buys at a new high and Bollinger at a low, so they never agree (in 33
# of 33 cases they pointed the opposite way). Checked on gold since 2009 (docs/BACKTEST_2026-12-24.md): without
# confirmation Bollinger loses (4,751 trades, on average -0.06 of the risk), and with this rule the bot practically
# does not trade (1 trade in 17 years; the model never reaches PROB_THRESHOLD). It stays strict on purpose: a weaker
# rule means more losing trades.
BOLLINGER_CONFIRMATION_STRATEGIES = ("ml", "fibonacci")
BOLLINGER_MIN_CONFIRMERS = 1
FIBONACCI_ENTRY_ZONE = (0.50, 0.618)
FIBONACCI_STOP_MODE = "pattern"  # stop behind the confirmation candle; "deep" = behind 78.6%
FIBONACCI_MAX_ENTRY_DEVIATION_ATR = 0.25  # skip if the price has moved away from the signal by > 0.25 ATR
# Engineering values, not rules stated in the video. 20/2 is also the
# setting used by the existing feature engineering part.
BOLLINGER_PERIOD = 20
BOLLINGER_DEVIATIONS = 2.0
BOLLINGER_MAX_ENTRY_DEVIATION_ATR = 0.25
# Values for a research-only breakout interpretation; they are not known settings
# of the external EA. The entry is at market after a closed bar, not a pending stop.
STRUCTURE_BREAKOUT_LOOKBACK_BARS = 200
STRUCTURE_BREAKOUT_PIVOT_STRENGTH = 2
STRUCTURE_BREAKOUT_ATR_PERIOD = 14
STRUCTURE_BREAKOUT_ENTRY_BUFFER_ATR = 0.05
STRUCTURE_BREAKOUT_MAX_ENTRY_DEVIATION_ATR = 0.25

# ============ RISK MANAGEMENT ============
RISK_PERCENT = 1.0             # % of the balance risked on ONE trade
MAX_DAILY_LOSS_PERCENT = 0     # stop trading for the day at this % loss; 0 = no limit (27 Dec: off at your request,
                               # it was 3.0). Every account has its own value in accounts.toml.
MAX_OPEN_POSITIONS = 1         # no stacking/martingale: at most 1 position at a time
SL_ATR_MULT = 1.5              # Stop Loss = ATR * this number
TP_ATR_MULT = 3.0              # Take Profit = ATR * this number (RR ≈ 1:2)
MAGIC_NUMBER = 20260825        # unique ID, so the bot can recognise its own trades

# 10 Dec: the weekend for the AI bot (broker clock; on MetaQuotes-Demo it currently matches Sofia time; gold stops
# on Friday ~23:55 and starts on Monday ~01:00). On 4 Dec a SELL from 19:00 on Friday stayed open over the weekend
# and hit its SL at the Monday open: -1007 USD.
# Only the AI bot's trades (MAGIC_NUMBER): the city, Telegram and manual trades are not touched. "" = off.
WEEKEND_NO_NEW_FROM = "18:00"  # Friday from this time: the AI bot opens no new trades
WEEKEND_CLOSE_AT = "22:45"     # Friday from this time: the AI bot closes its open positions

# 10 Dec: the stops relative to the broker (for all MT5 orders: AI bot, city, Telegram). If SL/TP are closer to the
# price than allowed, both are moved away by the same factor and the lot shrinks by it too (the money at SL and TP
# stays the same). Above this factor the trade is skipped.
MAX_STOP_WIDEN = 2.0

# ============ EXECUTION ============
CHECK_INTERVAL_SECONDS = 30    # how often (in seconds) it checks for a new bar
DEVIATION_POINTS = 20          # allowed slippage for a market order

# The main execution switch. False is set for the requested test with
# demo orders. In accounts.toml the active account is pinned to a demo server,
# allow_real stays false, and account2 is disabled. Real accounts are not allowed.
DRY_RUN = False

# ============ REAL ACCOUNTS ============
# By default the bot does NOT trade in a real account, even with DRY_RUN = False:
# there it only watches (logs what it would do). To allow a real account for
# live_bot.py, put its number here, e.g. REAL_ACCOUNTS_ALLOWED = [12345678].
# On start the bot will ask you to confirm with YES. Demo accounts do not need this.
# (For sync_bot.py real accounts are allowed in accounts.toml.)
REAL_ACCOUNTS_ALLOWED = []

# ============ SEVERAL ACCOUNTS (sync_bot.py) ============
ACCOUNTS_FILE = os.path.join(BASE_DIR, "accounts.toml")
# If the signal reaches an account later than this many seconds after it was
# calculated (slow terminal, restart), the trade is skipped there,
# because the price is already different.
MAX_SIGNAL_DELAY_SECONDS = 300

# Create an empty file named STOP in the bot's folder to stop it calmly
# (all accounts and both bots). The file stays until you start a bot again:
# then it is deleted automatically.
STOP_FILE = os.path.join(RUNTIME_DIR, "STOP")

# While the bot runs, the computer does not go to sleep by itself (the screen can still turn off and
# lock). In sleep the bot freezes and misses signals. False = without this protection.
KEEP_PC_AWAKE = True

LOG_DIR = os.path.join(RUNTIME_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "bot.log")
SYNC_LOG_FILE = os.path.join(LOG_DIR, "sync_bot.log")

# ============ SIGNALS FROM TELEGRAM (signal_copier.py) ============
# sync_bot.py reads the channel's public page (t.me/s/<channel>) and copies its signals
# ("GOLD SELL 3590 ... TP 1 : 3585 ... SL : 3601") into the 'main' account, so you can see
# the channel's real result, losses included. No Telegram login and no passwords.
# "" = off. The full link works too: "https://t.me/channel".
TELEGRAM_CHANNEL = ""
TELEGRAM_POLL_SECONDS = 20              # how many seconds between checks of the channel
TELEGRAM_MAX_SIGNAL_AGE_SECONDS = 300   # a signal older than 5 min is not copied
TELEGRAM_MAX_ENTRY_DEVIATION = 2.0      # the price may be at most this far (in USD for gold) from the entry
TELEGRAM_TP_INDEX = 2                   # which target of the signal (TP2); if there are fewer, the last one
TELEGRAM_RISK_PERCENT = 0.25            # risk per signal by its own SL (4 Dec: small trades; on 3 Dec it was 3%)
TELEGRAM_MAX_LOT = 0.3                  # but at most 0.3 lots per signal (0 = no cap; on 3 Dec it was 3)
TELEGRAM_MAX_OPEN_POSITIONS = 1         # positions from the channel at once (separate from the AI trades)
TELEGRAM_MAGIC = MAGIC_NUMBER + 1       # separate ID: the channel's trades are visible separately in MT5
TELEGRAM_DEMO_ONLY = True               # never a real account, even if the AI bot is allowed to use one

# ============ PHONE (phone_app.py) ============
# The bot on the phone: you open the address on the phone and see the accounts, the signal and
# the events, and you can stop or start the bot. The phone can NOT trade, change
# DRY_RUN or allow a real account: that is done only here, on the computer.
# False = without the phone server.
PHONE_APP = True
PHONE_PORT = 8765
PHONE_HOST = "0.0.0.0"  # all of the computer's networks (Wi-Fi, cable, Tailscale)
STATUS_FILE = os.path.join(LOG_DIR, "status.json")          # written by sync_bot.py, read by the phone
PHONE_TOKEN_FILE = os.path.join(RUNTIME_DIR, ".phone_token")   # the key in the phone address (like a password)
PHONE_LINK_FILE = os.path.join(RUNTIME_DIR, "phone_link.html")  # the QR code for the phone

# ============ AUTOMATIC START (install_bot.py, mt5_autostart.py) ============
# The bot starts together with Windows and launches MetaTrader 5 with the Algo Trading button on (only with
# a DEMO account; with a real one the button is only in your hands). The 3D city opens in the browser by itself.
# Every day at DAILY_REFRESH_TIME (Task Scheduler) the bot, the city and the phone server start
# again and MT5 is checked. 15:05 is before the US stock exchange opens (16:30, and 15:30 for 2-3 weeks a
# year). "" = no daily restart. After changing it, run install_bot.py.
MT5_AUTO_ALGO = True
# If the Algo Trading button gets turned off during the day (live demo account), the bot restarts MT5 with
# the button on: after MT5_ALGO_GRACE_SECONDS, at most once every MT5_ALGO_COOLDOWN_MINUTES and up to
# MT5_ALGO_MAX_RESTARTS_PER_DAY times in 24 hours (3 Dec: on 2-3 Dec it was turning off by itself several
# times a day). False = only once at start, as before. To stop trading use "AI Forest - stop" or
# the pause on the phone, not the button in MT5.
# 8 Dec (your rule: "trade no matter what I do in MT5"): a restart 3 min after the previous one at the
# earliest and up to 20 times in 24 hours (it was 15 min and 8), without waiting for the mouse to rest (it was 120 s).
# If MT5 does not close normally within MT5_ALGO_FORCE_CLOSE_SECONDS (at 16:40 an open window held it),
# it is stopped by force; 0 = never by force. Trades opened by hand (magic 0) stay and do not
# get in the bots' way.
MT5_KEEP_ALGO_ON = True
MT5_ALGO_GRACE_SECONDS = 30
MT5_ALGO_COOLDOWN_MINUTES = 3
MT5_ALGO_MAX_RESTARTS_PER_DAY = 20
MT5_ALGO_FORCE_CLOSE_SECONDS = 20
# While someone is using the computer (mouse/keyboard, also through AnyDesk, within the last N seconds),
# the bot does not close MT5 under their hands but waits. 0 = without this rule (8 Dec: off).
MT5_ALGO_IDLE_SECONDS = 0
CITY_OPEN_ON_START = True
CITY_BROWSER = "chrome"           # 4 Dec: the 3D city opens in Google Chrome ("" = the default browser)
CITY_MT5_REATTACH_SECONDS = 30     # 4 Dec: after losing MT5 (restart by the AI bot) the city waits this long
# 8 Dec: the robots trade 24/5 (Asia 02:00, London 10:00, New York 16:30-23:00), so the restart is in
# gold's daily break around midnight (no new trades 23:45-01:15), not at 15:05 in the middle of London.
# The new time is written to Task Scheduler by itself at the next restart (install_bot.py --refresh).
DAILY_REFRESH_TIME = "00:20"

# ============ EXECUTION COSTS (execution_costs.py) ============
# Between the signal and the trade money is lost that the backtest does not see: spread, slippage,
# delay, commission, swap and too many trades. The bot records the spread every minute
# (logs/spread_*.csv) and every order, the price seen against the price received (logs/executions_*.csv),
# and skips a trade when the cost is unusually high. The report is on the phone.

# Around rollover (17:00 in New York = usually 00:00 in Sofia) brokers widen the spread, and
# gold stops for about an hour. No new trades from 15 min before to 75 min after it (usually
# 23:45-01:15 in Sofia). Summer and winter time are worked out automatically. False = no check.
ROLLOVER_GUARD = False  # 27 Dec: off at your request (it was True)
ROLLOVER_SKIP_BEFORE_MINUTES = 15
ROLLOVER_SKIP_AFTER_MINUTES = 75

# No trade if the current spread is more than this many times the usual one (the median of the last
# 24 h, which the bot learns by itself after about an hour of work). 0 = without this check.
MAX_SPREAD_MULTIPLE = 3.0
# Upper limit for the spread in points (for gold 1 point = 0.01). 0 = no limit.
MAX_SPREAD_POINTS = 0

# No trade if the spread + the commission are above this share of the distance to TP (0.10 = 10%):
# with a small target the costs eat the profit. 0 = without this check.
MAX_COST_SHARE_OF_TARGET = 0.10
# Commission per lot for opening + closing (in the account currency), if the broker charges one.
# The bot learns it by itself from its own trades; this value applies only until then.
COMMISSION_PER_LOT = 0.0

# At most this many new trades per day (a day by the broker's clock). Against too many
# trades: each one pays spread and commission again. 0 = no limit.
MAX_TRADES_PER_DAY = 6

COST_REPORT_DAYS = 7                 # the report on the phone covers this many recent days
COST_REPORT_REFRESH_MINUTES = 10     # how often it is refreshed (and right after a trade)
REPORTS_DIR = os.path.join(LOG_DIR, "reports")  # the weekly report: CSV by trades + JSON

# ============ THE CITY (city_bot.py) ============
# Scalper robots in the US stock exchange session (9:30-16:00 New York = 16:30-23:00 in Sofia,
# on early-close days until 13:00 = 20:00 in Sofia). 1-minute bars; a close above the level = BUY
# (call), below it = SELL (put). The level is VWAP, the 50 EMA or the range of the first 15 minutes.
# Only the robots in CITY_LIVE_ALLOWLIST send orders, and only to a demo account; all others are shadow trades.
# The simulations do not change the MT5 balance.
# The 3D city is on the phone (the "City" button) and on the desktop ("AI Forest - city").
CITY_ENABLED = True               # False = without the city (the AI bot works as before)
CITY_ALLOW_SIMULATION = True      # shadow mode records the candidates as virtual trades
# 28 Dec: all MT5 robots send orders to the DEMO account at the owner's request (before: gold-369, gbpusd-369).
# Paused and benched robots stay off. Real accounts stay blocked.
CITY_LIVE_ALLOWLIST = [
    "gold-vwap", "gold-trend", "gold-orb", "silver-vwap", "eurusd-orb", "eurusd-vwap",
    "eurusd-trend", "gbpusd-orb", "gbpusd-vwap", "gbpusd-trend", "usdjpy-orb", "usdjpy-vwap",
    "usdjpy-trend", "usdchf-orb", "usdchf-vwap", "usdchf-trend", "audusd-orb", "audusd-vwap",
    "audusd-trend", "nzdusd-orb", "nzdusd-vwap", "nzdusd-trend", "usdcad-orb", "usdcad-vwap",
    "usdcad-trend", "silver-orb", "silver-trend", "platinum-orb", "platinum-vwap", "platinum-trend",
    "palladium-orb", "palladium-vwap", "palladium-trend", "qqqm-trend", "qqqm-vwap", "iwm-orb",
    "qqqm-orb", "voo-vwap", "gold-369", "eurusd-369", "gbpusd-369",
]
# 27 Dec: the strategies vote together (committee.py). A robot enters only if at least CITY_VOTE_MIN different
# strategies agree within the window and outnumber the other side. 0 = off (as before).
CITY_VOTE_MIN = 2
CITY_VOTE_WINDOW_MINUTES = 60
CITY_ALLOW_PAPER_OPTIONS = False  # active orders only to the MT5 demo, not to Alpaca paper
CITY_LOOP_SECONDS = 5             # how often the robots check
CITY_RISK_PERCENT = 0.25          # MT5: risk per trade (% of the balance), by the SL (cap)
CITY_SL_ATR = 1.5                 # MT5: stop = 1.5 x ATR(14) on 1-min bars
CITY_TP_ATR = 2.5                 # MT5: target = 2.5 x ATR
# 4 Dec: the lot is sized so that the target (TP) brings about this many USD (a bit less after the spread); the risk
# by SL is ~0.6 of that (at 300: ~180 USD) and never above CITY_RISK_PERCENT. 0 = lot by risk only.
CITY_TRADE_TARGET_USD = 300       # 4 Dec 07:40: bigger trades, goal $3000 per session (it was 60)
# 4 Dec: low leverage. The margin of one trade is at most this % of the balance (at 1:100 and 2% the value of the
# trade is up to 2 x the balance). 0 = no cap.
CITY_MAX_MARGIN_PERCENT = 5.0     # 4 Dec 07:40: it was 2.0
# 4 Dec: goal and limit per SESSION (the Asian one and the New York one separately) for the city's robots. When the
# result (closed + open) reaches the goal, the open trades are closed and there are no new ones until the next
# session: the session ends in the green. At the loss limit: no new trades until the next session. 0 = none.
CITY_SESSION_TARGET_USD = 3000
CITY_SESSION_MAX_LOSS_USD = 0  # 10 Dec evening: off at your request (it was 1500)
CITY_GOAL_PERCENT = 1.50          # daily goal of an MT5 robot: reached = done for today (4 Dec: 1.5, session stop at +3000)
CITY_MAX_LOSS_PERCENT = 0         # daily loss limit of an MT5 robot; 0 = none (27 Dec: off at your request, it was 0.50)
CITY_TOTAL_MAX_LOSS_PERCENT = 0   # loss limit for the whole city; 0 = none (27 Dec: off at your request, it was 2.0)
CITY_MAX_RESUMES_PER_DAY = 1      # 24 Dec: how many times a day the phone button resets the daily limit (0 = unlimited)
CITY_MAX_TRADES = 20              # most trades per robot per day (4 Dec: 6 -> 20, many small trades)
CITY_COOLDOWN_MINUTES = 3         # pause after a trade
CITY_MAX_HOLD_MINUTES = 45        # longest time in one trade
CITY_BREAK_ATR = 0.05             # the close must be at least this many ATR beyond the level
# Exits (as in the clip: "profit locked" / "stopped out"; one bar back no longer cuts the trade):
CITY_MIN_HOLD_MINUTES = 5        # "setup faded" no earlier than 5 min after the entry
CITY_FADE_BARS = 3               # ... and only if 3 bars in a row close on the wrong side of the level
CITY_FADE_BUFFER_ATR = 0.25      # ... by at least 0.25 ATR
CITY_LOCK_ATR = 1.0              # MT5: after +1 ATR the stop moves past the entry (the profit is locked)
CITY_LOCK_KEEP_ATR = 0.1         # ... to entry + 0.1 ATR
CITY_TRAIL_ATR = 1.0             # ... and then trails 1 ATR behind the best price
CITY_START_AFTER_MINUTES = 5      # VWAP / EMA: trades from 9:35
CITY_OR_MINUTES = 15              # the 9:30-9:45 range (ORB: trades after 9:45)
CITY_STOP_ENTRIES_BEFORE_CLOSE = 30  # no new trades in the last 30 min
CITY_FLAT_BEFORE_CLOSE = 5        # everything is closed 5 min before the end of the session
# The Asian session (4 Dec): the gold robots also trade XAUUSD from the Tokyo open (09:00, i.e.
# 02:00 in Sofia) to the Hong Kong close (16:00, i.e. 10:00 in Sofia), with the same strategies and limits.
# The city's day then starts at 00:00 UTC. False = only the New York session, as before.
CITY_GOLD_ASIA = True
# 369 Time & Price (24 Dec): the "... 369" robots trade from 02:30 to 16:00 New York (09:30-23:00 in Sofia). A signal
# older than this many seconds (restart, laptop asleep) is skipped: the price is already different.
CITY_369_MAX_DELAY_SECONDS = 90
CITY_ASIA_HOURS_UTC = ((0, 0), (8, 0))  # (open, close) in UTC: Tokyo 09:00 - Hong Kong 16:00
CITY_MAX_SPREAD_MULTIPLE = 3.0    # MT5: no trade when the spread is above 3 x the usual one
CITY_MAX_COST_SHARE = 0.15        # MT5: no trade if the spread is above 15% of the target
# Options (Alpaca): an ATM contract that expires after CITY_OPTION_DTE business days (0 = the same day).
CITY_OPTION_DTE = 1
CITY_OPTION_BUDGET_PERCENT = 2.0  # per trade: % of the account's equity (~2000 USD; 4 Dec 07:40 back to 2.0)
CITY_OPTION_TP = 0.25             # sells at +25% of the option price
CITY_OPTION_SL = 0.20             # and at -20%
CITY_OPTION_LOCK = 0.12           # after +12% the profit is locked (sells if it falls to +2%)
CITY_OPTION_LOCK_KEEP = 0.02
CITY_OPTION_TRAIL = 0.10          # ... and the limit trails 10% below the best result
CITY_OPTION_MAX_SPREAD = 0.15     # no trade if (ask - bid) is above 15% of the mid price
CITY_OPTION_GOAL_PERCENT = 1.0    # daily goal of an options robot (% of equity; 4 Dec: 0.5 -> 1.0)
CITY_OPTION_MAX_LOSS_PERCENT = 0    # 0 = no daily loss limit (27 Dec: off at your request, it was 0.8)
CITY_OPTION_SIGMA = {"QQQ": 0.22, "SPY": 0.16, "IWM": 0.25}  # only for the simulation without keys
CITY_SIM_EQUITY = 100000.0        # equity for the simulation without a broker
# 3 Dec 2026 in the evening (by request: "at least +3000 USD by 23:00 on the demo accounts"): on that date
# only, bigger trades and higher daily limits for the robots. Applies from the bot's restart; from 4 Dec
# (the daily restart at 15:05) the values above apply again. Demo and paper accounts, not real ones.
EVENING_PUSH_DAY = "2026-12-03"
if __import__("datetime").date.today().isoformat() == EVENING_PUSH_DAY:
    CITY_RISK_PERCENT = 0.75            # MT5: 3 x the risk per trade (~775 USD)
    CITY_GOAL_PERCENT = 1.5             # goal of an MT5 robot (~1550 USD)
    CITY_MAX_LOSS_PERCENT = 1.5         # loss limit of an MT5 robot
    CITY_TOTAL_MAX_LOSS_PERCENT = 2.5   # limit for the whole city, MT5 and options separately (~2600 USD)
    CITY_MAX_TRADES = 10
    CITY_OPTION_BUDGET_PERCENT = 5.0    # options: ~5100 USD per trade (2.5 x)
    CITY_OPTION_GOAL_PERCENT = 1.5
    CITY_OPTION_MAX_LOSS_PERCENT = 1.5
# ============ 8 DEC: 24/5, NEWS, NO STACKING, REPORTS ============
# The London session: 08:00 UTC (10:00 in Sofia) until the New York open (16:30 in Sofia, summer time is worked out
# automatically). The robots with "london" in "sessions" trade then too. False = without London.
CITY_LONDON = True
# News pause (news_guard.py): the bot downloads the weekly calendar by itself (ForexFactory, no keys) every
# NEWS_REFRESH_HOURS hours and opens no new trades from ... minutes before to ... minutes after a high-impact event
# for the market's currency (USD for gold, silver and the indexes; USD and EUR for EUR/USD). Applies to the robots and
# the AI bot. Without internet: the saved calendar; if it is older than NEWS_STALE_DAYS days, the built-in Fed and NFP
# dates.
NEWS_GUARD = False  # 27 Dec: no pause, at your request (it was True); the calendar stays on the phone
NEWS_FETCH = True
NEWS_PAUSE_BEFORE_MINUTES = 10
NEWS_PAUSE_AFTER_MINUTES = 20
NEWS_REFRESH_HOURS = 6
NEWS_STALE_DAYS = 4
NEWS_IMPACTS = ("High",)          # which news stops trading ("Medium" adds the medium ones too)
# No stacking: in one group of related markets at most CITY_GROUP_MAX_SAME trades in the same direction at once (the
# AI bot and Telegram in MT5 count too), and never against an open trade (the robots do not fight each other).
CITY_EXPOSURE_GROUPS = {
    "gold/silver": ["XAUUSD", "GOLD", "XAGUSD", "SILVER"],
    "US indexes": ["QQQ", "SPY", "IWM", "USTEC", "US500", "NAS100", "US30", "VOO", "IVV", "SPYM"],  # QQQM matches "QQQ"
    "EUR/USD": ["EURUSD"],
}
CITY_GROUP_MAX_SAME = 2
# 30 Dec evening (the owner's decision, demo account): a group can have its own limit. Gold and silver: 4, so that GOLD ORB
# and its three helpers fit. It holds for every robot in the group. {} = the common limit everywhere, as before.
CITY_GROUP_MAX_SAME_FOR = {"gold/silver": 4}
CITY_GROUP_BLOCK_OPPOSITE = True
# 10 Dec: the currencies. Every pair is a bet on two currencies: BUY EURUSD = euro up and dollar down, BUY USDJPY =
# dollar up. At most this many trades at once may bet in the same direction on one currency (BUY EURUSD and
# BUY GBPUSD are two bets that the dollar falls: a third one waits). A pair without a group above is a group by
# itself (never BUY and SELL on one pair at the same time). The metals count in their own group. 0 = no limit.
CITY_CURRENCY_MAX_SAME = 2
# Battery below this % (no charger): the options are closed (they have no stop at the broker, and the laptop will
# soon fall asleep) and there are no new trades until the charger is plugged in. 0 = without this.
CITY_BATTERY_HOLD_PERCENT = 12
# The reports the bot sends by itself (bot_reports.py): on the phone ("Reports and notifications") and in Telegram,
# if .env has TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID (the card on the phone saves them). Sofia time; morning and
# evening on weekdays, the weekly one on Friday.
REPORTS_ENABLED = True
TELEGRAM_NOTIFY = True
MORNING_REPORT_TIME = "08:00"
EVENING_REPORT_TIME = "23:10"
WEEKLY_REPORT_TIME = "23:20"
# The weekly check: a robot that lost money over the last CITY_BENCH_DAYS days (at least CITY_BENCH_MIN_TRADES real
# trades and a Sharpe below CITY_BENCH_SHARPE) is paused, as from the phone, and starts again with the button there.
CITY_AUTO_BENCH = True
CITY_BENCH_DAYS = 28
CITY_BENCH_MIN_TRADES = 20
CITY_BENCH_SHARPE = -0.5

# The robots. magic (MT5) must be unique: the bot recognises its trades by it.
# optional = True: if the broker does not have this market, the robot is simply not shown.
CITY_WORKERS = [
    # 4 Dec: VWAP (return to the mean) loses in New York, where gold and silver trend in one direction:
    # checked on 5 weeks of history (Oct-Dec). "sessions": ["asia"] = trades only in the Asian session.
    # 8 Dec (24/5): each robot trades only in the sessions where it made money in the check on 1-min history from
    # 27 Oct to 3 Dec: Asia 02:00-10:00, London 10:00-16:30, New York 16:30-23:00 (Sofia time).
    #   GOLD VWAP: Asia +2,090; London -7,583 and New York -2,254 -> Asia only.
    #   GOLD TREND: loses everywhere: Asia -2,525 (287 trades, 56% losers), London -1,865, and with a full day in
    #       New York -1,521 (183 trades, 52% losers) -> paused since 8 Dec (logs/city_control.json); it can be
    #       started again from the phone. "us" stays, in case you start it.
    #   GOLD ORB: makes money in all three -> Asia, London, New York.
    #   SILVER VWAP: Asia +776; London with the real limits -1,176 (57% losers) -> Asia only.
    #   EURUSD ORB: Asia -8,545; London +7,346, New York +5,756 -> London and New York.
    {"name": "GOLD VWAP", "strategy": "vwap", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260831, "sessions": ["asia"]},
    {"name": "GOLD TREND", "strategy": "ema50", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260832, "sessions": ["us"]},
    {"name": "GOLD ORB", "strategy": "orb", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True,
     "magic": 20260833, "sessions": ["asia", "london", "us"]},
    # 4 Dec: USTEC and US500 are closed for trading on MetaQuotes-Demo (the robots only simulated). These two
    # robots trade real markets in the demo: silver (in the Asian session too, like gold) and EUR/USD.
    {"name": "SILVER VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260834, "optional": True, "asia": True,
     "symbols": ["XAGUSD", "SILVER"], "sessions": ["asia"]},
    {"name": "EURUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260835, "optional": True,
     "symbols": ["EURUSD"], "sessions": ["london", "us"]},
    # 10 Dec evening (the currencies and metals, in all sessions): one robot for each strategy on the major
    # pairs against the dollar, silver, platinum and palladium. They all start PAUSED (logs/city_control.json,
    # "waiting for the check on history"): only those that make money on 60 days of 1-min history from MT5
    # after the spread and in both halves of the period are started, and only in the sessions where they make
    # money ("sessions" in city_control.json, no restart). Symbol missing at the broker: the robot drops out
    # silently ("optional").
    {"name": "EURUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260839, "optional": True,
     "asia": True, "symbols": ["EURUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "EURUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260840, "optional": True,
     "asia": True, "symbols": ["EURUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260841, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260842, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "GBPUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260843, "optional": True,
     "asia": True, "symbols": ["GBPUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY ORB", "strategy": "orb", "broker": "mt5", "magic": 20260844, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260845, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDJPY TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260846, "optional": True,
     "asia": True, "symbols": ["USDJPY"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF ORB", "strategy": "orb", "broker": "mt5", "magic": 20260847, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260848, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCHF TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260849, "optional": True,
     "asia": True, "symbols": ["USDCHF"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260850, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260851, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "AUDUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260852, "optional": True,
     "asia": True, "symbols": ["AUDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260853, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260854, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "NZDUSD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260855, "optional": True,
     "asia": True, "symbols": ["NZDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD ORB", "strategy": "orb", "broker": "mt5", "magic": 20260856, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260857, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "USDCAD TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260858, "optional": True,
     "asia": True, "symbols": ["USDCAD"], "sessions": ["asia", "london", "us"]},
    {"name": "SILVER ORB", "strategy": "orb", "broker": "mt5", "magic": 20260859, "optional": True,
     "asia": True, "symbols": ["XAGUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "SILVER TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260860, "optional": True,
     "asia": True, "symbols": ["XAGUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260861, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260862, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PLATINUM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260863, "optional": True,
     "asia": True, "symbols": ["XPTUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260864, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260865, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    {"name": "PALLADIUM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260866, "optional": True,
     "asia": True, "symbols": ["XPDUSD"], "sessions": ["asia", "london", "us"]},
    # 8 Dec evening (you want real trades in MT5, not only options in Alpaca): QQQ, SPY and USTEC/US500 are closed for
    # trading in the demo, but the funds QQQM (Nasdaq-100), VOO (S&P 500) and IWM (Russell 2000) are tradable (shares,
    # no leverage: margin = the full value, hence the cap of 30% of the balance per trade). Checked on 1-min
    # history from MT5, New York 27 Oct - 7 Dec (29 days), each robot alone, 40%:
    #   QQQM TREND +970 (313 trades), QQQM VWAP +551 (178), IWM ORB +790 (34)  -> these three;
    #   QQQM ORB -325, VOO VWAP -68, VOO TREND -476, VOO ORB +131 (together +9), IWM VWAP -808, IWM TREND -563.
    #   The three together with the real limits and 30%: 549 trades, +1,793, 16 of 29 days in profit, worst day -391.
    {"name": "QQQM TREND", "strategy": "ema50", "broker": "mt5", "magic": 20260836, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "QQQM VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260837, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "IWM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260838, "optional": True,
     "symbols": ["IWM"], "sessions": ["us"], "max_margin_percent": 30},
    # 10 Dec evening (you want every trade in MT5): the options in Alpaca are paused (logs/city_control.json), and their
    # strategies trade the funds in MT5: QQQ -> QQQM (TREND and VWAP are already there), QQQ ORB -> QQQM ORB,
    # SPY (VWAP) -> VOO VWAP, IWM (ORB) -> IWM ORB (already there).
    {"name": "QQQM ORB", "strategy": "orb", "broker": "mt5", "magic": 20260867, "optional": True,
     "symbols": ["QQQM"], "sessions": ["us"], "max_margin_percent": 30},
    {"name": "VOO VWAP", "strategy": "vwap", "broker": "mt5", "magic": 20260868, "optional": True,
     "symbols": ["VOO", "SPYM", "IVV"], "sessions": ["us"], "max_margin_percent": 30},
    # 24 Dec: 369 Time & Price (strategy_369_detector.py). "compare" = the comparison market for the divergence (SMT);
    # without it the robot is not shown. The 15-week backtest (docs/BACKTEST_2026-12-24.md) did not prove an edge.
    # The ones in CITY_LIVE_ALLOWLIST send orders to the demo account, the others only simulate.
    {"name": "GOLD 369", "strategy": "f369", "broker": "mt5", "symbols": ["XAUUSD", "GOLD"], "gold": True, "optional": True,
     "compare": ["XAGUSD", "SILVER"], "magic": 20260869, "sessions": ["f369"]},
    {"name": "EURUSD 369", "strategy": "f369", "broker": "mt5", "symbols": ["EURUSD"], "optional": True,
     "compare": ["GBPUSD"], "magic": 20260870, "sessions": ["f369"]},
    {"name": "GBPUSD 369", "strategy": "f369", "broker": "mt5", "symbols": ["GBPUSD"], "optional": True,
     "compare": ["EURUSD"], "magic": 20260871, "sessions": ["f369"]},
    {"name": "QQQ OG", "strategy": "vwap", "broker": "options", "underlying": "QQQ"},
    {"name": "QQQ TREND", "strategy": "ema50", "broker": "options", "underlying": "QQQ"},
    {"name": "QQQ ORB", "strategy": "orb", "broker": "options", "underlying": "QQQ"},
    {"name": "SPY", "strategy": "vwap", "broker": "options", "underlying": "SPY"},
    {"name": "IWM", "strategy": "orb", "broker": "options", "underlying": "IWM"},
]
# 30 Dec (the owner's decision, demo account): the currency and metal robots trade in every hour their market is open.
# "night" = 23:00-02:00 in Sofia (from the New York close to Tokyo); metals pause while their market is closed (00:00-01:00).
# The funds (QQQM, IWM, VOO) exist only in the exchange's hours, and the hours of 369 are part of the strategy itself.
# False = the "sessions" written above, as before.
CITY_ALL_HOURS = True
CITY_BASE_WORKERS = CITY_WORKERS  # the robots exactly as written above (the older tests check them)
if CITY_ALL_HOURS:
    CITY_WORKERS = [dict(w, asia=True, sessions=["asia", "london", "us", "night"])
                    if w["broker"] == "mt5" and w["strategy"] != "f369" and not w.get("max_margin_percent") else w
                    for w in CITY_WORKERS]
# 30 Dec: one helper for each robot that made money on 28 and 29 Dec: {robot: the helper's magic}, or a tuple of magics for
# several helpers (GOLD ORB has three since the evening of 30 Dec). A helper has the same market, strategy and size rule,
# but its own magic, trades and result. It enters only together with its robot, and the limits on related markets count
# it as a separate trade. {} = no helpers.
CITY_HELPERS = {
    "GOLD ORB": (20260872, 20260883, 20260884), "SILVER ORB": 20260873, "EURUSD 369": 20260874, "SILVER VWAP": 20260875,
    "AUDUSD ORB": 20260876, "USDCHF ORB": 20260877, "QQQM ORB": 20260878, "PALLADIUM VWAP": 20260879,
    "QQQM TREND": 20260880, "PALLADIUM ORB": 20260881, "PLATINUM ORB": 20260882,
}


def with_helpers(workers, helpers):
    """The helpers come right after their robot: the robots are asked in this order, so all enter in the same cycle."""
    out = []
    for w in workers:
        out.append(w)
        magics = helpers.get(w["name"], ())
        for i, magic in enumerate(magics if isinstance(magics, tuple) else (magics,), 1):
            out.append(dict(w, name=f"{w['name']} Helper {i}", magic=magic, helper_of=w["name"]))
    return out


CITY_WORKERS = with_helpers(CITY_WORKERS, CITY_HELPERS)
CITY_LIVE_ALLOWLIST += [w["name"].lower().replace(" ", "-") for w in CITY_WORKERS if w.get("helper_of")]
CITY_MAGICS = tuple(w["magic"] for w in CITY_WORKERS if w.get("magic"))


def other_bot_magics():
    """The trades of the other bots in the same account (Telegram, the city): the AI bot does not count them
    towards its own MAX_OPEN_POSITIONS limit."""
    return {int(m) for m in (TELEGRAM_MAGIC, *CITY_MAGICS) if m}


def risk_state_file(login, server=""):
    """Here the bot remembers the balance at the start of the day, so that a restart does
    not "reset" the daily loss limit. A separate file for each account (number + server),
    so the limits do not mix when you switch accounts or trade in several."""
    safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in str(server or ""))
    return os.path.join(LOG_DIR, f"risk_state_{login}_{safe}.json" if safe else f"risk_state_{login}.json")


def pid_file(name):
    """logs/<bot>.pid while the bot is running (start_ea.py uses it to wait for the bot to stop)."""
    return os.path.join(LOG_DIR, f"{name}.pid")
