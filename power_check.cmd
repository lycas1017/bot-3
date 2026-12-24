@echo off
(title AI Forest power check
cd /d "%~dp0"
(
echo === sleep states
powercfg /a
echo === power source
powershell -NoProfile -Command "Get-CimInstance Win32_Battery | Select-Object BatteryStatus,EstimatedChargeRemaining | Format-List"
echo === sleep settings
powercfg /query SCHEME_CURRENT SUB_SLEEP
echo === buttons and lid
powercfg /query SCHEME_CURRENT SUB_BUTTONS
echo === display
powercfg /query SCHEME_CURRENT SUB_VIDEO
echo === last wake
powercfg /lastwake
echo === power events
wevtutil qe System /q:"*[System[Provider[@Name='Microsoft-Windows-Kernel-Power' or @Name='Microsoft-Windows-Power-Troubleshooter' or @Name='User32' or @Name='Microsoft-Windows-Kernel-General' or @Name='EventLog' or @Name='Microsoft-Windows-Kernel-Boot']]]" /c:150 /rd:true /f:text
) > logs\power_check.txt 2>&1
powercfg /batteryreport /output logs\battery_report.html >nul 2>&1
exit
)
