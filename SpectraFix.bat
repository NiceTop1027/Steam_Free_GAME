@echo off
chcp 65001 >nul
cd /d "%~dp0"
title SpectraFix

set "PY="
where python >nul 2>nul
if %errorlevel%==0 set "PY=python"
if not defined PY (
    where py >nul 2>nul
    if %errorlevel%==0 set "PY=py"
)
if not defined PY goto nopython

"%PY%" "%~dp0SpectraFix.py" %*
goto end

:nopython
echo Python 을 찾지 못했습니다. python.org 에서 설치 후 다시 실행하세요.
pause
exit /b 1

:end
echo.
pause
