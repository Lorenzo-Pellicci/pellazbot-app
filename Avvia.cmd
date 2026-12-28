@echo off
chcp 65001 >nul
title PELLAZBOT
cd /d "%~dp0"
if not exist "hud.py" goto zip
".venv\Scripts\python.exe" -c "import playwright" >nul 2>&1 && goto via

echo.
echo   Prima accensione: preparo il programma. Serve internet, ci vuole qualche minuto...
set "UVEXE=%USERPROFILE%\.local\bin\uv.exe"
if exist "%UVEXE%" goto ambiente
for /f "delims=" %%U in ('where uv.exe 2^>nul') do set "UVEXE=%%U"
if exist "%UVEXE%" goto ambiente
echo   Installo uv, che prepara Python (da astral.sh)...
set "UV_NO_MODIFY_PATH=1"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol='Tls12'; irm https://astral.sh/uv/install.ps1 | iex"
if not exist "%UVEXE%" goto errore

:ambiente
"%UVEXE%" venv --python 3.13 --clear -q .venv || goto errore
"%UVEXE%" pip install --python .venv\Scripts\python.exe -q playwright==1.66.1 || goto errore
echo   Pronto.

:via
rem Crea l'icona PELLAZBOT in questa cartella: avvia Python senza finestra nera.
set "CARTELLA=%~dp0"
powershell -NoProfile -Command "$c=$env:CARTELLA; $s=(New-Object -ComObject WScript.Shell).CreateShortcut($c+'PELLAZBOT.lnk'); $s.TargetPath=$c+'.venv\Scripts\pythonw.exe'; $s.Arguments='programma\PELLAZBOT.pyw'; $s.WorkingDirectory=$c; $s.IconLocation=$c+'programma\pellazbot.ico'; $s.Description='PELLAZBOT'; $s.Save()" >nul 2>&1
if not exist "PELLAZBOT.lnk" goto vecchio
start "" "%~dp0PELLAZBOT.lnk"
exit /b

:vecchio
echo   Non riesco a creare l'icona PELLAZBOT: lo apro con questa finestra.
".venv\Scripts\python.exe" hud.py
pause
exit /b

:zip
echo.
echo   Prima estrai tutta la cartella dallo ZIP, poi apri Avvia.cmd da li'.
pause
exit /b 1

:errore
echo.
echo   Preparazione non riuscita. Controlla la connessione e riapri Avvia.cmd.
pause
exit /b 1
