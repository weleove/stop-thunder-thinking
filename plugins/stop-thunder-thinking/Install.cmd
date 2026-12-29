@echo off
setlocal
pushd "%~dp0" || exit /b 1
python -I -S -X utf8 "%~dp0install.py" %*
set "rc=%errorlevel%"
popd
if not "%rc%"=="0" echo Setup failed. Check Python 3.9+ and Codex, then see README.md.
pause
exit /b %rc%
