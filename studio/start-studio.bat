@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0.." || goto :failed
set "PY=studio\.venv\Scripts\python.exe"
set "READY=studio\.venv\.studio-ready"

if exist "%PY%" goto :dependencies
if exist "%READY%" del "%READY%" || goto :failed
echo Creating the Studio environment...
set "BOOT=python"
py -3 --version >nul 2>&1 && set "BOOT=py -3"
py -3.12 --version >nul 2>&1 && set "BOOT=py -3.12"
%BOOT% -c "import sys; sys.exit(sys.version_info < (3, 11))" >nul 2>&1 || (
    echo Please install Python 3.12 for Windows and try again.
    goto :failed
)
%BOOT% -m venv "studio\.venv" || goto :failed

:dependencies
if exist "%READY%" goto :launch
echo Installing Studio dependencies...
"%PY%" -m pip install -r "studio\gacha_web\requirements.txt" || goto :failed
type nul > "%READY%" || goto :failed

:launch
"%PY%" -m studio.launch || goto :failed
popd
exit /b 0

:failed
echo Studio could not start. Check the messages above and try again.
pause
exit /b 1
