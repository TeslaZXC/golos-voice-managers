@echo off
chcp 65001 >nul
cd /d "%~dp0"
set PYTHONUTF8=1
if exist .venv\Scripts\python.exe goto run
echo Первый запуск, ставлю библиотеки...
where uv >nul 2>nul && (uv venv --python 3.12 .venv && uv pip install --python .venv\Scripts\python.exe -r requirements.txt) || (py -3 -m venv .venv && .venv\Scripts\python.exe -m pip install -r requirements.txt)
if errorlevel 1 goto fail
:run
.venv\Scripts\python.exe run.py
if errorlevel 1 goto fail
exit /b
:fail
echo Не запустилось. Скопируйте текст выше и пришлите его.
pause
