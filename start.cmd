@echo off
rem Start the yubisaki daemon in this window (log also goes to yubisaki.log).
rem If it is already running (started by the MCP or yubisaki.lnk), follow its log instead,
rem so launch.json / the Claude app preview can attach to it. Closing this window leaves it running.
cd /d "%~dp0"
set YUBISAKI_CONSOLE=1
set YUBISAKI_FOLLOW=1
".venv\Scripts\python.exe" -m yubisaki
