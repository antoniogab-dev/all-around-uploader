@echo off
REM Run by the Windows tasks at the TikTok times (hidden). Posts TIKTOK_PER_RUN new clip(s).
cd /d "%~dp0app"
uv run python -m ytuploader tiktok-upload --scheduled >nul 2>&1
