@echo off
setlocal
set "ROOT=%~dp0"
if "%PYTHONPATH%"=="" (
    set "PYTHONPATH=%ROOT%"
) else (
    set "PYTHONPATH=%ROOT%;%PYTHONPATH%"
)
python -B -m pixel_theater %*
exit /b %ERRORLEVEL%
