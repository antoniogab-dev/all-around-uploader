@echo off
REM Uploads to YouTube every video in the "upload" folder.
REM You can also drag one video (or a folder) and drop it on this file.
REM Uploaded videos are moved to "upload\done".
call "%~dp0start.bat" upload %*
