@echo off
setlocal
pushd "%~dp0" || exit /b 1
where py >nul 2>&1
if errorlevel 1 goto use_python
py -3 -X utf8 "duet\view_pose.py" --simulate --port 18772 --open-browser
goto done
:use_python
python -X utf8 "duet\view_pose.py" --simulate --port 18772 --open-browser
:done
if errorlevel 1 goto failed
popd
exit /b 0
:failed
pause
popd
exit /b 1
