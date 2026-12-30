# Decisions

## 30 Dec 2026, evening: three helpers for GOLD ORB, 22 robots paused (the owner's decision, demo account)

- **GOLD ORB has three helpers instead of one** (`CITY_HELPERS`). It is the only robot with a real profit both on 28 and 29 Dec
  (+520 USD) and on 30 Dec (+780 USD from 5 trades). The 11 helpers together lost 248 USD on 30 Dec, so the others got no more.
- **The limit for gold and silver is 4 trades in the same direction instead of 2** (`CITY_GROUP_MAX_SAME_FOR`): otherwise the
  new helpers could not enter. It holds for every robot on gold and silver. All other limits stay at 2.
- **The price:** a losing signal of GOLD ORB costs about four times its own stop (about 700 USD at a balance of 77,000 USD)
  instead of two. Five winning trades are not a proof.
- **22 losing robots are paused** in `logs/city_control.json`, without a restart. They do not trade, but they still vote.
- **Back:** `CITY_GROUP_MAX_SAME_FOR = {}` and one magic for GOLD ORB in `CITY_HELPERS`, then a restart.

## 30 Dec 2026: helpers and all hours (the owner's decision, demo account)

- **One helper for each of the 11 robots that made money on 28 and 29 Dec** (`CITY_HELPERS`). Same market, strategy and size
  rule, but its own magic and result. It enters only together with its robot. It doubles the profit and the loss of a
  signal, it does not improve the strategy. Before 28 Dec these 11 robots made +98 USD from 44 demo trades: not a proof.
- **The limits stay** (`CITY_GROUP_MAX_SAME`, `CITY_CURRENCY_MAX_SAME` = 2): a robot and its helper fill both places. If only
  one is free, the robot enters alone. This is why there is one helper and not three.
- **All 41 MT5 robots trade, in every hour their market is open** (`CITY_ALL_HOURS`). New: the night session, 23:00-02:00 in
  Sofia, Monday to Thursday. Metals close before their market's pause (00:00-01:00). The 30 robots without a helper lost about
  6,025 USD together on 28 and 29 Dec. The five options robots stay paused.
- **Back:** `CITY_ALL_HOURS = False` and `CITY_HELPERS = {}` in `config.py`, then a restart. The pauses are in
  `logs/city_control.json`.

## 27 Dec 2026: nothing stops the bot after a loss (the owner's decision, demo account)

- **The emergency brake was removed, not only turned off.** It had stopped the bot on 15 Dec (twice) and on 17 Dec. After it
  stopped the bots on 17 Dec, the account went on falling without a single trade of theirs, so the loss came from other
  trades in the same account. To bring it back: `git show 9e83400:"bot 3 English/city_bot.py"` (`brake_guard`) and
  `trading_core.py` (`brake_block`).
- **The daily limits and the pauses are off by a setting**, so one number brings each of them back (`docs/OVERVIEW.md`). A zero
  used to stop the city at once instead of meaning "no limit"; now it means the same everywhere.
- **`GOLD 369` and `GBPUSD 369` trade on the demo account.** The backtest of 24 Dec did not prove an edge (-0.03 of the risk
  per trade for both). Without them there would be almost no trades: the rule of the AI bot gives 1 trade in 17 years.
- **Before a real account the limits have to come back.** Now only the stop of each trade limits a loss.

## 27 Dec 2026: the code in English, the menu in Bulgarian

- **The Bulgarian texts are in one JSON file.** The other way was `\u0411\u0433`-style codes in the program: no Cyrillic,
  but nobody can read or change them.
- **The log is in English and the phone translates it.** The bot writes a message once. If the translation fails, the phone
  shows English and the trading is not affected.
- **CSV files with Bulgarian column names are read by position.** The columns and their order did not change, so the old
  journal does not have to be converted.
- **`AI_Forest_EA.ex5` was removed.** It was compiled from the Bulgarian source. `python install_ea.py` compiles the new one.

## 27 Dec 2026: moving from the old version

- **The old folder stays.** It is the way back. Its start files lead to the new folder, so it cannot start by accident.
- **`logs` is copied after the old bot has stopped.** The start of the day, the open simulated trades and the journal are in
  it. Without them the new version would start as if nothing had happened.
- **A difference in `config.py` stops the move.** One setting (`DRY_RUN`) decides whether orders are sent.
