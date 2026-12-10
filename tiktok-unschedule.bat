@echo off
REM Removes the Windows tasks created by tiktok-schedule.bat.
for /f "tokens=1 delims=," %%t in ('schtasks /Query /FO CSV /NH ^| findstr /C:"All-Around Uploader - TikTok"') do schtasks /Delete /F /TN %%t
pause
