@echo off
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\pythonw.exe" (
    start "Sprachball" "%~dp0.venv\Scripts\pythonw.exe" "%~dp0desktop.py" %*
) else (
    start "Sprachball" pythonw "%~dp0desktop.py" %*
)
