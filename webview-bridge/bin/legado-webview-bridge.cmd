@echo off
setlocal
for %%I in ("%~dp0..") do set "BRIDGE_DIR=%%~fI"
if defined LEGADO_PYTHON (
  "%LEGADO_PYTHON%" -EsB "%BRIDGE_DIR%\src\bridge.py"
  exit /b %ERRORLEVEL%
)
python --version >nul 2>&1
if %ERRORLEVEL%==0 (
  python -EsB "%BRIDGE_DIR%\src\bridge.py"
  exit /b %ERRORLEVEL%
)
py -3 --version >nul 2>&1
if %ERRORLEVEL%==0 (
  py -3 -EsB "%BRIDGE_DIR%\src\bridge.py"
  exit /b %ERRORLEVEL%
)
python3 --version >nul 2>&1
if %ERRORLEVEL%==0 (
  python3 -EsB "%BRIDGE_DIR%\src\bridge.py"
  exit /b %ERRORLEVEL%
)
echo Python 3 is required for legado-webview-bridge. 1>&2
exit /b 2
