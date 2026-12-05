@echo off
setlocal
set "PYTHON_EXE=%~dp0..\.venv\Scripts\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=%USERPROFILE%\.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe"
if not exist "%PYTHON_EXE%" set "PYTHON_EXE=python"
cd /d "%~dp0\.."
if exist .env (
  "%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000 --env-file .env
) else (
  "%PYTHON_EXE%" -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
)
