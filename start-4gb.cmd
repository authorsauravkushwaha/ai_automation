@echo off
setlocal
pushd "%~dp0"
if errorlevel 1 exit /b 1
if not exist "%~dp0config.4gb.example.toml" (
    echo Missing config.4gb.example.toml. Extract or update the complete HINATA project first.
    popd
    pause
    exit /b 1
)
call "%~dp0hinata.cmd" --config "%~dp0config.4gb.example.toml" --fast gui
set "HINATA_EXIT=%ERRORLEVEL%"
if not "%HINATA_EXIT%"=="0" (
    echo.
    echo HINATA could not start. Run setup.cmd from this folder if setup is incomplete.
    pause
)
popd
exit /b %HINATA_EXIT%
