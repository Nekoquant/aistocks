@echo off
setlocal
rem =============================================================
rem  A-share watchlist alert - Windows scheduled-task runner
rem
rem  Files needed in this folder:
rem    run.bat         this file
rem    push.py         delivery layer (reads alert-out.json, pushes)
rem    push_token.txt  your token, one line, no quotes
rem
rem  Fetched by this script on every run:
rem    alert.py + surge.py   as ONE PAIR (see below)
rem    watchlist.json
rem    sync.py               cheap, idempotent; keeps the ledger tool current
rem  Fetched by alert.py itself via BOOTSTRAP_FILES (every run, content-compared):
rem    surge.py / sync.py / pool.py / etf_watch.py / etf_list.json
rem  Fetched by alert.py at runtime, never stored here:
rem    dynamic.json
rem
rem  Setup:
rem    1. Put your token into push_token.txt
rem    2. Set PY_EXE below to a python.exe full path. It is checked for real
rem       execution (see "prove the interpreter really runs") because the
rem       Microsoft Store stub python.exe exits 0 having done nothing.
rem    3. Test once:  run.bat debug
rem    4. Register a Scheduled Task (see the guide)
rem
rem  No signal = no message. Nothing is pushed unless a rule fires.
rem =============================================================

cd /d "%~dp0"

rem ---------- interpreter ----------
rem Leave empty to auto-detect. Set to a full path if needed, e.g.
rem set "PY_EXE=C:\Users\you\AppData\Local\Programs\WorkBuddy\resources\python\python.exe"
set "PY_EXE=C:\Users\Atlas\.workbuddy\binaries\python\versions\3.13.12\python.exe"

rem 2026-12-12: both Gitee accounts were banned one after another, so switch to GitCode.
rem GitCode web /raw/ returns an HTML shell; plain text lives on the api host and is public.
set "RAW=https://api.gitcode.com/api/v5/repos/neko-quant/aistocks/raw"
set "PYTHONIOENCODING=utf-8"

set "PYCMD="
if defined PY_EXE set PYCMD="%PY_EXE%"
if not defined PYCMD (
  where py >nul 2>&1 && set PYCMD=py -3
)
if not defined PYCMD (
  where python >nul 2>&1 && set PYCMD=python
)
if not defined PYCMD (
  echo [%date% %time%] ERROR python not found. Set PY_EXE in run.bat>> alert.log
  echo Python not found. Set PY_EXE at the top of run.bat to a python.exe path.
  if /i "%1"=="debug" pause
  exit /b 1
)

rem ---------- prove the interpreter really runs ----------
rem  The Microsoft Store ships a 121-byte python.exe placeholder: it exits 0,
rem  writes nothing, does nothing. So `where python` succeeding proves nothing,
rem  and the task looks healthy (LastResult=0) while no stock is ever judged.
rem  Ask the interpreter to write a file instead -- only a real python can.
rem  PY_FALLBACK is this machine's known-good full path.
set "PY_FALLBACK=C:\Users\Atlas\.workbuddy\binaries\python\versions\3.13.12\python.exe"

set "PYOK="
del /q _pyok.tmp >nul 2>&1
%PYCMD% -c "open('_pyok.tmp','w').write('1')" >nul 2>&1
if exist _pyok.tmp set "PYOK=1"
del /q _pyok.tmp >nul 2>&1
if defined PYOK goto :py_ready

echo [%date% %time%] WARN %PYCMD% produced no output (Store stub?), falling back>> alert.log
set "PYCMD="
if exist "%PY_FALLBACK%" set PYCMD="%PY_FALLBACK%"
if not defined PYCMD (
  where py >nul 2>&1 && set PYCMD=py -3
)
if not defined PYCMD (
  where python >nul 2>&1 && set PYCMD=python
)
del /q _pyok.tmp >nul 2>&1
%PYCMD% -c "open('_pyok.tmp','w').write('1')" >nul 2>&1
if exist _pyok.tmp set "PYOK=1"
del /q _pyok.tmp >nul 2>&1
if defined PYOK goto :py_ready

echo [%date% %time%] ERROR no interpreter actually executes. Set PY_EXE in run.bat>> alert.log
echo No working Python found. Set PY_EXE at the top of run.bat to a python.exe full path.
if /i "%1"=="debug" pause
exit /b 1

:py_ready

if /i "%1"=="debug" (
  echo Interpreter : %PYCMD%
  echo Folder      : %CD%
  if not exist push.py echo WARNING: push.py not found, nothing will be delivered.
  if not exist push_token.txt echo WARNING: push_token.txt not found.
)

rem  Force UTF-8 so %date% and python output share one encoding in alert.log
rem  (the default OEM codepage garbles one of the two).
chcp 65001 >nul
set "PYTHONUTF8=1"

rem ---------- rotate log at 5 MB ----------
if exist alert.log for %%A in (alert.log) do if %%~zA GTR 5242880 del /q alert.log

echo [%date% %time%] start session=%1 >> alert.log

rem ---------- catch-up guard: rebuild when a day was missed ----------
rem  If the App was offline or a scheduled run never fired, the board stays on yesterday
rem  and that day is lost forever. So: look at review-data.json d.generated only.
rem  Already today -> do nothing at all (idempotent). Otherwise rebuild + push once.
rem  Dashboards dir lookup: DASH_DIR env -> %~dp0dashboards -> this machine's fixed path.
set "DASH="
if defined DASH_DIR if exist "%DASH_DIR%\build.py" set "DASH=%DASH_DIR%"
if not defined DASH if exist "%~dp0dashboards\build.py" set "DASH=%~dp0dashboards"
if not defined DASH if exist "C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards\build.py" set "DASH=C:\Users\Atlas\WorkBuddy\2026-11-09-23-38-50\dashboards"
if not defined DASH (
  echo [%date% %time%] catch-up: dashboards dir not found, skip>> alert.log
  goto :catchup_end
)
set "CU="
if not exist "%DASH%\review-data.json" goto :catchup_nodata
%PYCMD% -c "import json,datetime,sys;d=json.load(open(sys.argv[1],encoding='utf-8'))['d'];g=(d.get('generated') or '');print('STALE' if g[:10]!=datetime.date.today().isoformat() else 'FRESH',g[:16])" "%DASH%\review-data.json" > "%~dp0_catchup.tmp" 2>nul
if exist "%~dp0_catchup.tmp" set /p CU=<"%~dp0_catchup.tmp"
del /q "%~dp0_catchup.tmp" >nul 2>&1
if not defined CU (
  echo [%date% %time%] catch-up: review-data.json unreadable, skip>> alert.log
  goto :catchup_end
)
echo [%date% %time%] catch-up check: %CU%>> alert.log
if /i "%1"=="debug" echo Catch-up  : %CU%
echo %CU%| findstr /b /c:"FRESH" >nul
if not errorlevel 1 goto :catchup_end
pushd "%DASH%"
echo [%date% %time%] catch-up rebuild start>> "%~dp0alert.log"
%PYCMD% build.py >> "%~dp0alert.log" 2>&1
if errorlevel 1 echo [%date% %time%] catch-up build FAILED>> "%~dp0alert.log"
%PYCMD% push_dashboard_data.py >> "%~dp0alert.log" 2>&1
if errorlevel 1 echo [%date% %time%] catch-up push FAILED>> "%~dp0alert.log"
popd
goto :catchup_end
:catchup_nodata
echo [%date% %time%] catch-up: no review-data.json, skip>> alert.log
:catchup_end
rem Maintenance: run.bat guard runs the guard only and exits, used to verify it safely.
if /i "%1"=="guard" (
  echo [%date% %time%] guard-only mode, exit>> alert.log
  exit /b 0
)

rem ---------- fetch latest code: alert.py + surge.py as ONE PAIR ----------
rem  alert.py imports surge.py and uses constants that only exist in a recent
rem  surge.py (e.g. VOLUP_SLOTS_MIN). Swapping one without the other gives:
rem  every symbol throws AttributeError, each one is caught per symbol, the
rem  process still exits 0 and the log stays clean -- a silent all-day
rem  blackout that looks like "nothing happened today".
rem  So: both downloads must succeed, then both must import, or neither
rem  replaces what is already on disk.
rem  Python tracebacks go to fetch.err, overwritten each run, so a flaky
rem  network cannot flood alert.log with 40 lines a minute.
rem  Keep these echo lines free of parentheses: ")" would close the block.
%PYCMD% -c "import urllib.request as u;[open(f+'.new','wb').write(u.urlopen(u.Request('%RAW%/'+f,headers={'User-Agent':'ashare/1.0'}),timeout=25).read()) for f in ['alert.py','surge.py']]" 2>fetch.err
if errorlevel 1 (
  echo [%date% %time%] WARN code download failed, keeping STALE alert.py + surge.py pair>> alert.log
) else (
  if exist alert.py copy /y alert.py alert.py.bak >nul
  if exist surge.py copy /y surge.py surge.py.bak >nul
  move /y alert.py.new alert.py >nul
  move /y surge.py.new surge.py >nul
  %PYCMD% -c "import alert, surge" 2>>fetch.err
  if errorlevel 1 (
    echo [%date% %time%] ERROR new code does not import, rolled back to previous pair>> alert.log
    if exist alert.py.bak move /y alert.py.bak alert.py >nul
    if exist surge.py.bak move /y surge.py.bak surge.py >nul
  )
)
if not exist alert.py (
  echo [%date% %time%] ERROR no alert.py and download failed>> alert.log
  echo Download failed and no local copy. Check network access to gitee.com.
  if /i "%1"=="debug" pause
  exit /b 2
)

rem ---------- fetch watchlist ----------
rem  A failed download that leaves an older copy used to pass silently, which
rem  makes "I changed the watchlist but nothing happened" impossible to
rem  diagnose. Say STALE out loud instead.
%PYCMD% -c "import urllib.request as u;r=u.urlopen(u.Request('%RAW%/watchlist.json',headers={'User-Agent':'ashare/1.0'}),timeout=20);open('watchlist.json.new','wb').write(r.read())" 2>fetch.err
if errorlevel 1 (
  echo [%date% %time%] WARN watchlist.json download failed, using STALE copy - config changes NOT applied>> alert.log
) else (
  move /y watchlist.json.new watchlist.json >nul
)
if not exist watchlist.json echo [%date% %time%] WARN no watchlist.json, config will fail>> alert.log

rem ---------- fetch ledger tool ----------
rem  Optional: sync.py is only used by the 15:05 snapshot task. Pulled every
rem  round anyway, because alert.py's own bootstrap refreshes it at most once
rem  per 20 hours and refuses to look at content before then (mtime only).
%PYCMD% -c "import urllib.request as u;r=u.urlopen(u.Request('%RAW%/sync.py',headers={'User-Agent':'ashare/1.0'}),timeout=20);open('sync.py.new','wb').write(r.read())" 2>fetch.err
if errorlevel 1 (
  echo [%date% %time%] WARN sync.py download failed, using STALE local copy>> alert.log
) else (
  move /y sync.py.new sync.py >nul
)

rem ---------- judge ----------
rem  The two timestamps bracketing the judge are what let you compute the real
rem  round duration from alert.log alone: "start session" -> "alert.py rc".
%PYCMD% alert.py --out alert-out.json >> alert.log 2>&1
set "RC=%errorlevel%"
echo [%date% %time%] alert.py rc=%RC% >> alert.log

rem ---------- deliver (only fires when a rule hits) ----------
rem  push.py exits 0 when there is nothing to send, so a quiet round leaves no
rem  trace beyond the lines above. Uses goto instead of nested if-blocks: a
rem  %errorlevel% expanded inside a block is captured at parse time and would
rem  log the previous command's code.
if not "%RC%"=="0" (
  echo [%date% %time%] skip push, judge failed>> alert.log
  goto :after_push
)
if not exist push.py (
  echo [%date% %time%] WARN push.py missing, signals NOT delivered>> alert.log
  goto :after_push
)
%PYCMD% push.py >> alert.log 2>&1
set "PRC=%errorlevel%"
echo [%date% %time%] push.py rc=%PRC% >> alert.log
:after_push

if /i "%1"=="debug" (
  chcp 65001 >nul
  echo.
  echo ---------- alert-out.json ----------
  if exist alert-out.json powershell -NoProfile -Command "Get-Content alert-out.json -Encoding UTF8"
  echo.
  echo ---------- last 20 log lines ----------
  if exist alert.log powershell -NoProfile -Command "Get-Content alert.log -Tail 20 -Encoding UTF8"
  echo.
  echo Exit code: %RC%
  pause
)
exit /b %RC%
