@echo off
(title AI Forest update
cd /d "%~dp0"
python apply_update.py
if errorlevel 1 (
echo.
echo UPDATE FAILED - see logs\update_city.log
pause
exit
)
python install_bot.py --no-link
echo.
echo Update finished. This window closes in 45 seconds.
timeout /t 45 >nul
exit
)
