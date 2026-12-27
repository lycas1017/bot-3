@echo off
(title AI Forest - export currencies and metals
cd /d "%~dp0"
echo Reading currency pairs and precious metals from MetaTrader 5 (read only, no orders).
echo This takes 1-5 minutes. The window closes by itself when it is done.
echo.
python export_fx.py
echo.
echo Finished. This window closes in 20 seconds.
timeout /t 20 >nul
exit
)
