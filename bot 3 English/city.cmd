@echo off
chcp 65001 >nul
title AI Forest city
cd /d "%~dp0"
python phone_app.py --city
if errorlevel 1 pause
exit /b %ERRORLEVEL%
