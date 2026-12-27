# Decisions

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
- **`logs` is copied after the old bot has stopped.** The emergency brake and the daily limits are in it. Without them the
  new version would start trading as if nothing had happened.
- **A difference in `config.py` stops the move.** One setting (`DRY_RUN`) decides whether orders are sent.
