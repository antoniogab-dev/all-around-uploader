@echo off
REM Shows what upload.bat would send, in which order and at what times. Uploads nothing.
call "%~dp0start.bat" upload --dry-run
