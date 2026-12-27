# Running the bot

## First installation

1. MetaTrader 5 is open and logged in to the demo account.
2. In the bot's folder: `python install_requirements.py`, then `python train_model.py` (makes `model.pkl`).
3. `python install_bot.py`.

This puts "AI Forest - start", "- stop", "- phone" and "- city" on the desktop, adds the bot to the start of Windows and
the daily restart (00:20) to Task Scheduler, and starts the bot in the window "AI Forest bot". The report is in
`logs/install_bot.log`.

`python install_bot.py --shortcuts "FOLDER"` puts the four shortcuts in a folder instead of on the desktop.

## Moving from the Bulgarian version

Put this folder next to the old one and run `python install_bot.py` in it. In this order it:

1. finds the old folder by the Bulgarian shortcuts (or `--old "FOLDER"`);
2. compares `config.py`. A different setting stops the move before anything is touched. Then make the settings the same,
   or use `--accept-settings` to work with the ones here. Since 27 Dec the loss limits and the pauses differ on purpose
   ([`DECISIONS.md`](DECISIONS.md)), so this option is needed;
3. copies `.env`, `accounts.toml`, `model.pkl` and the phone key, while the old bot is still running;
4. checks the packages and the accounts;
5. stops the old bot, its city and its phone server. The open positions stay with their stops. Only then it copies `logs`;
6. removes the Bulgarian shortcuts. The old start files lead to this folder, so an old shortcut starts this version;
7. starts this version and checks that the phone server answers.

**Never run two copies at the same time.** The "one bot at a time" protection works within one folder. Two copies could
open double trades in the same account.

**Going back:** stop this version, then run `python install_bot.py` in the old folder.

## Every day

| What | How |
|---|---|
| Start, stop | "AI Forest - start", "AI Forest - stop", or the phone |
| Is it working | The phone, or the last lines of `logs/sync_bot.log` |
| Check the phone server | `python phone_app.py --check` |
| Restart everything | `refresh_bot.cmd` |
| Remove it from the start of Windows | `python install_bot.py --uninstall` |

## Tests

`python -m unittest discover -s tests`. They use an artificial MetaTrader and temporary folders and send no orders.
