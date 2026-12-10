@echo off
REM Creates the Windows tasks that post on TikTok every day at the times in TIKTOK_TIMES, without a window.
call "%~dp0start.bat" tiktok-schedule
