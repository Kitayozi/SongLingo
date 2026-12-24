@echo off
rem SongLingo: first run creates its own Python environment in %USERPROFILE%\.songlingo
set "VENV=%USERPROFILE%\.songlingo\venv"
if exist "%VENV%\Scripts\pythonw.exe" goto run
echo Installing SongLingo, about a minute...
python -m venv "%VENV%" || goto fail
"%VENV%\Scripts\python.exe" -m pip install -r "%~dp0requirements.txt" || goto fail
:run
start "" "%VENV%\Scripts\pythonw.exe" "%~dp0main.py" %*
exit /b 0
:fail
echo Installation failed. Check the internet connection and run start.bat again.
pause