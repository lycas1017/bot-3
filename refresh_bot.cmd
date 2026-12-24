@echo off
(title AI Forest refresh
cd /d "%~dp0"
python install_bot.py --refresh
exit
)
