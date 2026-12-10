@echo off
setlocal
title IAC80 CAMELOT2 Mission Control - Observatorio del Teide

set "ROOT=%~dp0"
set "LOCAL_PY=%ROOT%.venv\Scripts\python.exe"

if exist "%LOCAL_PY%" (
    set "PY_EXE=%LOCAL_PY%"
    goto :run
)

echo Creando entorno virtual .venv e instalando dependencias...
where py >nul 2>nul
if %errorlevel%==0 (
    py -3 -m venv "%ROOT%.venv"
) else (
    python -m venv "%ROOT%.venv"
)

if errorlevel 1 (
    echo Error al crear .venv. Verifica que Python 3.11+ este instalado y en el PATH.
    pause
    exit /b 1
)

"%ROOT%.venv\Scripts\python.exe" -m pip install --upgrade pip
"%ROOT%.venv\Scripts\pip.exe" install -r "%ROOT%requirements.txt"
if errorlevel 1 (
    echo Error instalando dependencias desde requirements.txt.
    pause
    exit /b 1
)
set "PY_EXE=%LOCAL_PY%"

:run
"%PY_EXE%" "%ROOT%live_dashboard_ot.py" --port 8765
pause
