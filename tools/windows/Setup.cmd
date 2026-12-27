@echo off
rem Only plain ASCII text here. build.py gives this file the line ends that Windows needs.
setlocal DisableDelayedExpansion
chcp 65001 >nul
title Project Iksha setup
set "PYTHON=%~dp0python\python.exe"
if not exist "%PYTHON%" (
    echo Setup cannot find the folder "python" next to it.
    echo Unpack the whole zip file first. Then start Setup.cmd in the unpacked folder.
    pause
    exit /b 1
)
echo Setting up Project Iksha. Nothing is downloaded, and Windows itself is not changed.
echo.
rem -P: a folder named iksha in the current folder must not be run instead.
"%PYTHON%" -P -m iksha shortcut --new %*
set "RESULT=%errorlevel%"
echo.
if "%RESULT%"=="0" (
    echo Setup is done. Keep this folder, because the icon starts Iksha from here.
    echo If you move or rename this folder, run Setup.cmd again. Your catalogue is kept.
) else (
    echo Setup did not finish. The message above says why.
)
echo.
pause
exit /b %RESULT%
