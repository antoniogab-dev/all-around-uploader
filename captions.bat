@echo off
REM Shows the subtitle tracks of the LongCut videos already uploaded, and sends the .srt again to
REM any video that has none. You can also pass one video id: captions.bat VIDEO_ID
call "%~dp0start.bat" captions %*
