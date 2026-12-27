@echo off
rem The unit in a window with the data of your own truck, from a full copy (docs/full-copy.md):
rem its colors, page order, clock and Home page. The copy is only read; what the unit writes stays
rem in the PC's memory.
rem PRIVATE: the window shows real names, numbers and places. All pictures and logs go to the folder
rem "private". Do not publish them.
rem Mouse and keys as with start_unit.bat.
rem start_with_copy.bat test   clicks through some pages by itself and ends after about 35 seconds.
rem start_with_copy.bat 5      clicks by itself for 5 minutes.
rem The copy is the folder unit_copy in entune.ini (made by unpack\unpack_dump.py), or the variable
rem TRUCK if it is set.
cd /d "%~dp0"
if "%TRUCK%"=="" for /f "delims=" %%i in ('python ..\entune_config.py unit_copy') do set TRUCK=%%i
if not exist "%TRUCK%\files" (
  echo The copy of the truck was not found: %TRUCK%
  pause
  exit /b 1
)
if not exist private mkdir private
python -W ignore run_unit.py -truck "%TRUCK%" -all -no io-pkt -n 5 -w %1 2>private\error.txt
if errorlevel 1 (
  echo.
  echo It stopped with an error. Last lines of private\error.txt:
  powershell -NoProfile -Command "Get-Content private\error.txt -Tail 6"
  pause
)
