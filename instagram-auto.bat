@echo off
REM Run by the Windows task every 15 minutes (hidden). Posts the Reels whose time has come.
cd /d "%~dp0app"
uv run python -m ytuploader instagram-post >nul 2>&1
