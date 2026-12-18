@echo off
rem ============================================================
rem  Campus AI Assistant - One-click launcher
rem
rem  Capabilities:
rem    1. Locate the project root (current folder first, then parent folders).
rem    2. Detect Python (python / py / python3).
rem    3. Check backend dependencies; install missing packages via pip mirror.
rem    4. Select free ports when 8000 / 5500 are occupied.
rem    5. Start backend and frontend, open the browser, print the LAN URL.
rem
rem  This file is ASCII-only: non-ASCII text in a .bat file may be garbled
rem  when the file encoding differs from the console code page.
rem ============================================================
setlocal enabledelayedexpansion
title Campus AI Assistant

rem ---- 0. Locate project root ----
rem
rem  Resolution order:
rem    1) Use the script's own folder when it contains backend\main.py and frontend\index.html.
rem    2) Otherwise search parent folders (up to 4 levels) and report that the root
rem       was resolved from a parent directory.
rem    3) Print the build tag from the selected root for comparison with the package manifest.
set "ROOT=%~dp0"
if "%ROOT:~-1%"=="\" set "ROOT=%ROOT:~0,-1%"

set "FOUND="
set "WALKED="
set /a STEP=0
:search
set /a STEP+=1
if exist "!ROOT!\backend\main.py" (
  if exist "!ROOT!\frontend\index.html" (
    set "FOUND=!ROOT!"
    if !STEP! GTR 1 set "WALKED=1"
    goto :found
  )
)
if !STEP! GEQ 5 goto :found
set "PARENT=!ROOT!"
:trim
set "LAST=!PARENT:~-1!"
if "!LAST!"=="\" goto :trimmed
if "!LAST!"==":" goto :trimmed
set "PARENT=!PARENT:~0,-1!"
if not "!PARENT!"=="" goto :trim
:trimmed
if "!LAST!"=="\" set "PARENT=!PARENT:~0,-1!"
set "ROOT=!PARENT!"
if "!ROOT!"=="" goto :found
goto :search

:found

rem ---- Read the build tag of the selected tree ----
rem  The build tag (backend\build.txt) is printed next to the root path so the active
rem  build can be compared with the package manifest.
set "BUILD="
if defined FOUND (
  if exist "!FOUND!\backend\build.txt" (
    set /p BUILD=<"!FOUND!\backend\build.txt"
  )
)

echo ============================================================
echo   Campus AI Assistant - Launcher
echo ============================================================
echo   Script folder: %~dp0
if defined FOUND (
  echo   Project root : !FOUND!
) else (
  echo   Project root : NOT FOUND
)
if defined BUILD echo   Package build: !BUILD!
echo.

rem ---- Warn when the root was resolved from a parent folder ----
rem  A parent directory may contain an older copy of the project; the warning makes
rem  this selection explicit.
if defined WALKED (
  echo ************************************************************
  echo   [WARN] This script's own folder is NOT a project root.
  echo          The launcher walked UP and selected:
  echo              !FOUND!
  echo.
  echo          If that is an OLD copy of this project, you are about
  echo          to run outdated code and none of the recent fixes will
  echo          apply. To be safe:
  echo            1. Close all CampusAI windows.
  echo            2. Delete the folder shown above COMPLETELY.
  echo            3. Unzip the new package into a BRAND NEW path that
  echo               has no other copy of this project above it.
  echo            4. Double-click start-windows.bat inside the new
  echo               folder and confirm the "Package build" line above
  echo               matches the build named in the package manifest.
  echo ************************************************************
  echo.
  echo   Continuing in 5 seconds... press Ctrl+C to stop instead.
  timeout /t 5 /nobreak >nul
  echo.
)

if not defined FOUND (
  echo [ERROR] Could not find the project root.
  echo         Searched upward from: %~dp0
  echo.
  echo         The project folder must contain BOTH:
  echo             backend\main.py
  echo             frontend\index.html
  echo.
  echo         Put this .bat anywhere inside the project folder
  echo         and run it again.
  goto :end
)
set "ROOT=!FOUND!"

rem ---- 1. Find Python ----
rem  Probe candidates sequentially: inside a for block, "if not defined PY" expands
rem  before assignment and would ignore later candidates.
set "PY="
where python >nul 2>&1 && set "PY=python"
if not defined PY where py >nul 2>&1 && set "PY=py"
if not defined PY where python3 >nul 2>&1 && set "PY=python3"
if not defined PY (
  echo [ERROR] Python not found.
  echo.
  echo   This project needs Python 3.10 or newer.
  echo   Download: https://www.python.org/downloads/
  echo   IMPORTANT: tick "Add python.exe to PATH" during install.
  echo.
  echo   After installing, close this window and double-click
  echo   this file again.
  goto :end
)
rem NOTE: use %PY% inside the for /f command string; !PY! is not expanded there.
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do echo   Python      : %%v

rem ---- 2. Check / install backend dependencies ----
echo   Dependencies: checking...
rem The probe list must include every package imported at runtime.
rem  Optional packages (pandas / qdrant-client / piper-tts) are installed with the
rem  requirements but are not required by this probe.
rem  Keep this list updated when adding a required dependency.
!PY! -c "import fastapi, uvicorn, sqlalchemy, jwt, pydantic_settings, xlrd, openpyxl, httpx" >nul 2>&1
if errorlevel 1 (
  echo.
  echo   ------------------------------------------------------------
  echo   Backend dependencies are missing. Installing now...
  echo   This needs internet access and may take 1-3 minutes on the
  echo   first run. Please wait, do NOT close this window.
  echo   ------------------------------------------------------------
  echo.
  echo   [1/2] Trying Tsinghua mirror ^(fast in China^)...
  !PY! -m pip install --disable-pip-version-check -q -r "!ROOT!\backend\requirements.txt" -i https://pypi.tuna.tsinghua.edu.cn/simple
  if errorlevel 1 (
    echo.
    echo   Mirror failed. Trying the official PyPI source...
    !PY! -m pip install --disable-pip-version-check -q -r "!ROOT!\backend\requirements.txt"
  )
  echo.
  !PY! -c "import fastapi, uvicorn, sqlalchemy, jwt, pydantic_settings, xlrd, openpyxl, httpx" >nul 2>&1
  if errorlevel 1 (
    echo ------------------------------------------------------------
    echo [ERROR] Dependency installation failed.
    echo.
    echo   Please run this manually to see the full error:
    echo       cd /d "!ROOT!\backend"
    echo       !PY! -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
    echo.
    echo   Common causes:
    echo     - No internet access
    echo     - Python is too new/old for a package
    echo ------------------------------------------------------------
    goto :end
  )
  echo   [2/2] Dependencies installed successfully.
  echo.
)
echo   Dependencies: OK

rem ---- 3. Pick free ports ----
set "APIPORT=8000"
set "WEBPORT=5500"

:portcheck
netstat -ano | findstr /r /c:"LISTENING" | findstr /c:":!APIPORT! " >nul 2>&1
if not errorlevel 1 (
  set /a APIPORT+=1
  if !APIPORT! GTR 8020 goto :portfail
  goto :portcheck
)

:portcheck2
netstat -ano | findstr /r /c:"LISTENING" | findstr /c:":!WEBPORT! " >nul 2>&1
if not errorlevel 1 (
  set /a WEBPORT+=1
  if !WEBPORT! GTR 5520 goto :portfail
  goto :portcheck2
)

echo   Ports       : API !APIPORT! / WEB !WEBPORT!
echo.

rem ---- 4. Generate helper scripts ----
rem  Each helper changes to its own directory via %%~dp0, so the working directory
rem  is independent of the launch location.
set "BACKEND_RUN=!ROOT!\backend\_run_backend.bat"
set "FRONTEND_RUN=!ROOT!\frontend\_run_frontend.bat"

> "!BACKEND_RUN!" echo @echo off
>>"!BACKEND_RUN!" echo title CampusAI-Backend
>>"!BACKEND_RUN!" echo cd /d "%%~dp0"
>>"!BACKEND_RUN!" echo echo.  
>>"!BACKEND_RUN!" echo echo  Backend starting on port !APIPORT! ...
>>"!BACKEND_RUN!" echo echo  Keep this window OPEN. Close it to stop the server.
>>"!BACKEND_RUN!" echo echo.
>>"!BACKEND_RUN!" echo set CAMPUS_API_PORT=!APIPORT!
rem --reload restarts the backend when a .py file changes, so edits take effect
rem without restarting the window.
>>"!BACKEND_RUN!" echo !PY! -m uvicorn main:app --host 0.0.0.0 --port !APIPORT! --reload

> "!FRONTEND_RUN!" echo @echo off
>>"!FRONTEND_RUN!" echo title CampusAI-Frontend
>>"!FRONTEND_RUN!" echo cd /d "%%~dp0"
>>"!FRONTEND_RUN!" echo echo.
>>"!FRONTEND_RUN!" echo echo  Frontend starting on port !WEBPORT! ...
>>"!FRONTEND_RUN!" echo echo  Keep this window OPEN. Close it to stop the server.
>>"!FRONTEND_RUN!" echo echo.
rem Use the bundled static server (serve_nocache.py) instead of
rem `python -m http.server`: it sends Cache-Control: no-store for .html/.js/.css
rem so the browser always loads the current build, and it refuses to serve source
rem files such as .py and .env.
rem The helper changes to its own directory via %%~dp0 and defaults to the current
rem directory, so --dir is not passed.
if exist "!ROOT!\frontend\serve_nocache.py" (
  >>"!FRONTEND_RUN!" echo !PY! serve_nocache.py !WEBPORT! --bind 0.0.0.0
) else (
rem Fallback: static server without no-cache headers.
  >>"!FRONTEND_RUN!" echo !PY! -m http.server !WEBPORT! --bind 0.0.0.0
)

rem ---- 5. Start both services ----
echo [1/2] Starting BACKEND  on http://127.0.0.1:!APIPORT! ...
start "CampusAI-Backend" cmd /k "!BACKEND_RUN!"

echo       Waiting for the backend to be ready...
set /a WAIT=0
:waitapi
timeout /t 1 /nobreak >nul
set /a WAIT+=1
powershell -NoProfile -Command "try{(Invoke-WebRequest -Uri 'http://127.0.0.1:!APIPORT!/' -UseBasicParsing -TimeoutSec 2).StatusCode}catch{exit 1}" >nul 2>&1
if not errorlevel 1 goto :apiready
if !WAIT! LSS 25 goto :waitapi
echo       [WARN] Backend did not answer in !WAIT!s. Continuing anyway.
echo              Check the "CampusAI-Backend" window for errors.
goto :startweb

:apiready
echo       Backend is ready ^(took !WAIT!s^).

:startweb
echo [2/2] Starting FRONTEND on http://127.0.0.1:!WEBPORT! ...
start "CampusAI-Frontend" cmd /k "!FRONTEND_RUN!"
timeout /t 3 /nobreak >nul

rem ---- 6. Detect LAN IP for phone access ----
rem
rem  Each IPv4 is classified by its adapter heading (Wi-Fi preferred over Ethernet).
rem  Loopback (127.), APIPA (169.254.) and default virtual-adapter subnets
rem  (192.168.56. / 192.168.99. / 172.16-172.3) are excluded.
rem  Adapter type is matched by Wi-Fi markers ("Wi-Fi" / "WLAN" / "Wireless"),
rem  which remain ASCII on every Windows locale; other IPv4 adapters count as ETH.
rem  Default NIC_KIND is ETH so unrecognized headings are not dropped.
rem  This block must stay in sync with the copy under the launcher folder and with
rem  tools\test_lan_ip.py.
rem
rem  Parsing constraints:
rem    1) The findstr filter must include "WLAN" / "Wi-Fi" so localized Wi-Fi
rem       headings are not dropped before classification.
rem    2) Only adapter headings update NIC_KIND; property lines ending with a colon
rem       must not overwrite the current adapter type.
rem    3) Read the IP from %%b directly: for /f with delims=: consumes the colon,
rem       so re-splitting a rebuilt line would lose the address.
set "LANIP="
set "LANIP_WIFI="
set "LANIP_ETH="
set "NIC_KIND=ETH"
for /f "usebackq tokens=1,* delims=:" %%a in (`ipconfig ^| findstr /i /c:"adapter" /c:"IPv4" /c:"WLAN" /c:"Wi-Fi"`) do (
  rem %%b contains the text after the first colon.
  set "LINE=%%a"
  rem --- Adapter heading: updates NIC_KIND (WIFI for Wi-Fi markers, else ETH). ---
  echo !LINE! | findstr /i /c:"IPv4" >nul
  if errorlevel 1 (
    set "NIC_KIND=ETH"
    echo !LINE! | findstr /i /c:"Wi-Fi" /c:"WLAN" /c:"Wireless" >nul
    if not errorlevel 1 set "NIC_KIND=WIFI"
  )
  rem --- IPv4 line: read the IP from %%b, trim spaces, validate. ---
  echo !LINE! | findstr /i /c:"IPv4" >nul
  if not errorlevel 1 (
    set "CAND=%%b"
    set "CAND=!CAND: =!"
    if not "!CAND!"=="" (
      rem Exclude loopback and APIPA addresses.
      echo !CAND! | findstr /b /c:"127." /c:"169.254." >nul
      if errorlevel 1 (
        rem Exclude default virtual-adapter subnets.
        echo !CAND! | findstr /b /c:"192.168.56." /c:"192.168.99." /c:"172.16." /c:"172.17." /c:"172.18." /c:"172.19." /c:"172.2" /c:"172.3" >nul
        if errorlevel 1 (
          if "!NIC_KIND!"=="WIFI" if not defined LANIP_WIFI set "LANIP_WIFI=!CAND!"
          if "!NIC_KIND!"=="ETH"  if not defined LANIP_ETH  set "LANIP_ETH=!CAND!"
        )
      )
    )
  )
)
rem Prefer Wi-Fi; fall back to Ethernet.
if defined LANIP_WIFI set "LANIP=!LANIP_WIFI!"
if not defined LANIP if defined LANIP_ETH set "LANIP=!LANIP_ETH!"
rem Fallback when no classified address exists: take any non-loopback IPv4.
if not defined LANIP (
  for /f "tokens=2 delims=:" %%a in ('ipconfig ^| findstr /i /c:"IPv4"') do (
    if not defined LANIP (
      set "TMP=%%a"
      set "TMP=!TMP: =!"
      echo !TMP! | findstr /b /c:"127." >nul
      if errorlevel 1 if not "!TMP!"=="" set "LANIP=!TMP!"
    )
  )
)

echo.
echo ============================================================
echo   READY
echo ============================================================
echo   PC      : http://127.0.0.1:!WEBPORT!/login.html
echo   API docs: http://127.0.0.1:!APIPORT!/docs
echo   One-port: http://127.0.0.1:!APIPORT!/app/login.html
if defined LANIP (
  echo.
  echo   --- PHONE ^(connect to the SAME Wi-Fi^) ---
  echo   Recommended ^(one port, fewer moving parts^):
  echo            http://!LANIP!:!APIPORT!/app/login.html
  echo   Alternative ^(frontend port^):
  echo            http://!LANIP!:!WEBPORT!/login.html
  echo.
  echo   On the phone, open the link above and REGISTER / LOGIN there.
  echo   This PC's login page also shows a QR code ^(see "Scan login" tab^)
  echo   that you can scan with WeChat / QQ to open that page on your phone.
  echo.
  echo   Cannot open it on the phone? Run  check-lan.bat  for diagnostics.
)
echo ============================================================
echo.
echo   - Two windows were opened (backend / frontend).
echo     KEEP THEM OPEN while using the site.
echo   - Close those two windows to stop the servers.
echo.

rem ---- 7. LAN self-test ----
rem  Request /api/ping through LANIP from this machine to verify the selected adapter
rem  and port binding. A failure points to firewall rules or client isolation on the
rem  network. Test with LANIP, not 127.0.0.1: a server bound to 0.0.0.0 answers on
rem  loopback regardless of LAN reachability.
if defined LANIP (
  set "LANOK="
  for /f %%s in ('powershell -NoProfile -Command "try{(Invoke-WebRequest -Uri 'http://!LANIP!:!APIPORT!/api/ping' -UseBasicParsing -TimeoutSec 3).StatusCode}catch{exit 1}"') do set "LANOK=%%s"
  if not defined LANOK (
    echo [WARN] Self-test via !LANIP! FAILED.
    echo        Most likely the Windows Firewall is blocking inbound connections.
    echo        The phone will NOT be able to open the page until this is fixed.
    echo.
    echo        Option A ^(recommended^): run THIS in an ADMIN command prompt, once:
    echo            netsh advfirewall firewall add rule name="CampusAI API" dir=in action=allow protocol=TCP localport=!APIPORT!
    echo            netsh advfirewall firewall add rule name="CampusAI WEB" dir=in action=allow protocol=TCP localport=!WEBPORT!
    echo          ^(we do NOT do this automatically: it needs admin rights and would
    echo           pop a UAC prompt, which is worse than a copy-paste^)
    echo.
    echo        Option B: run  check-lan.bat  to see all detected adapters and IPs.
    echo                  If it picked a virtual adapter ^(VMware/VirtualBox/WSL^),
    echo                  just use the Wi-Fi IP it lists instead.
  ) else (
    echo [OK] LAN self-test passed: http://!LANIP!:!APIPORT!/api/ping
    echo.
    echo      CAREFUL: this test runs ON THIS PC, so it only proves the NIC choice
    echo      and the port binding are fine. It does NOT prove the PHONE can reach
    echo      us -- traffic from another device is a different path, and it is
    echo      blocked in two very common cases:
    echo        1^) Windows Firewall blocks inbound traffic for the python process.
    echo        2^) The Wi-Fi isolates clients from each other. Campus and guest
    echo           networks do this a lot: every device gets an IP, but devices
    echo           cannot talk to each other at all ^(no code change can fix this^).
    echo      So if the phone says "cannot open the page", it is one of those two
    echo      -- the QR code and the login logic are NOT the problem.
    echo.
    echo      Workaround that always works on an isolated network: turn ON the
    echo      phone's own hotspot and join it FROM this PC, then run this script
    echo      again ^(the phone is the router now, so it can reach us^).
    echo      Or skip scanning: log in with the account/password tab.
  )
)
echo.
rem ---- Open the browser at 127.0.0.1 ----
rem  127.0.0.1 always resolves locally and is independent of adapter selection.
rem  The QR code on the login page uses the LAN IP from /api/system/lan-ip, so it
rem  is not affected by this URL. Keep the PHONE banner above printing the LAN address.
rem  This block must stay in sync with the copy under the launcher folder.
echo Opening the browser at http://127.0.0.1:!WEBPORT!/login.html
echo   ^(the phone link is printed above; the QR code carries the LAN IP^)
start "" "http://127.0.0.1:!WEBPORT!/login.html"

goto :end

:portfail
echo [ERROR] Ports 8000-8020 / 5500-5520 are all in use.
echo         Close some programs and try again.

:end
echo.
echo ---- This window is paused so you can read the messages ----
pause
