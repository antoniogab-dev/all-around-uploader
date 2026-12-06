@echo off
REM Starts yt-uploader: uploads the videos in the "upload" folder to your YouTube channel.
REM The window always waits for a key at the end, so any error stays on screen.
setlocal
cd /d "%~dp0"
title yt-uploader

where uv >nul 2>nul
if errorlevel 1 (
  echo [yt-uploader] "uv" was not found.
  echo Install it with:  winget install astral-sh.uv
  echo Then sign out of Windows and back in ^(or restart^), and open start.bat again.
  goto :end
)
if not exist .env copy config.example.env .env >nul

cd app
uv run python -m ytuploader %*
if errorlevel 1 (
  echo.
  echo [yt-uploader] Something went wrong. Copy the messages above and send them.
)

:end
echo.
pause
endlocal
