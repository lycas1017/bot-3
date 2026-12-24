@echo off
(title AI Forest - US funds history export
cd /d "%~dp0"
python diag_export_us.py
exit
)
