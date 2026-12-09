@echo off
setlocal
pushd "%~dp0" || exit /b 1
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
    if not errorlevel 1 goto local_env
)
where py >nul 2>&1
if not errorlevel 1 (
    py -3 -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
    if not errorlevel 1 goto py_launcher
)
python -c "import sys; sys.exit(sys.version_info < (3, 10))" >nul 2>&1
if errorlevel 1 goto need_python
python -X utf8 "duet\connect_duet.py" --ensemble
goto done
:py_launcher
py -3 -X utf8 "duet\connect_duet.py" --ensemble
goto done
:local_env
".venv\Scripts\python.exe" -X utf8 "duet\connect_duet.py" --ensemble
:done
if errorlevel 1 goto failed
popd
exit /b 0
:need_python
echo Install Python 3.10 or later for Windows, enable Add python.exe to PATH, and try again.
:failed
pause
popd
exit /b 1
