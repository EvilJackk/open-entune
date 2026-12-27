@echo off
rem The unit in a window as with start_unit.bat, with one custom app on the Apps page:
rem press P, click OK, then the right arrow.
rem The app is the folder my_app, made by make_app.py. The firmware folder is not changed.
cd /d "%~dp0"
python -W ignore run_unit.py -app my_app -all -no io-pkt -n 5 -w 2>error.txt
if errorlevel 1 (
  echo.
  echo It stopped with an error. Last lines of error.txt:
  powershell -NoProfile -Command "Get-Content error.txt -Tail 6"
  pause
)
