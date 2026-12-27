@echo off
setlocal
set PYTHONUTF8=1
chcp 65001 >nul
python "%~dp0import_maps.py" %*
pause
