@echo off
rem Runs the unit's own programs and shows its screen in a window (Home after 15 seconds).
rem Mouse = touch panel (hold and drag = swipe).
rem Keys: H Home, A Audio, P Apps, I Info, U Setup, T Phone,
rem       N message box of our program notify, R reverse on/off, S save picture, Esc end.
rem start_unit.bat test   clicks through some pages by itself, saves live_1.png to live_6.png and
rem                       ends after about 35 seconds.
cd /d "%~dp0"
python -W ignore run_unit.py -all -no io-pkt -n 5 -w %1 2>error.txt
if errorlevel 1 (
  echo.
  echo It stopped with an error. Last lines of error.txt:
  powershell -NoProfile -Command "Get-Content error.txt -Tail 6"
  pause
)
