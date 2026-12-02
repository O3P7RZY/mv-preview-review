@echo off
setlocal
where python >nul 2>&1 || goto launcher
python -B "%~dp0mv_review.py" serve --open --port 8878
goto finished
:launcher
py -3 -B "%~dp0mv_review.py" serve --open --port 8878
:finished
if errorlevel 1 pause
