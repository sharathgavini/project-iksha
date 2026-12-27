@echo off
rem Only plain ASCII text here. build.py gives this file the line ends that Windows needs.
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Project Iksha picture search setup
set "PYTHON=%~dp0python\python.exe"
if not exist "%PYTHON%" (
    echo Setup cannot find the folder "python" next to it.
    echo Unpack the whole zip file first. Then start this file in the unpacked folder.
    pause
    exit /b 1
)
"%PYTHON%" -P "%~dp0picture_model\install.py" %*
set "RESULT=%errorlevel%"
echo.
if not "%RESULT%"=="0" echo The picture search was not set up. The message above says why.
pause
exit /b %RESULT%
