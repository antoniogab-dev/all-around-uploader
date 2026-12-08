@echo off
REM Removes the Windows task created by instagram-schedule.bat.
schtasks /Delete /F /TN "All-Around Uploader - Instagram"
pause
