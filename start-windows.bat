@echo off
rem ============================================================
rem  Campus AI Assistant - One-click launcher
rem
rem  Goal: works on ANY computer with Python installed, at ANY
rem  folder location, with NO manual editing.
rem
rem  What it does:
rem    1. Auto-detects the project root by walking up.
rem    2. Checks Python (python / py / python3).
rem    3. Checks backend deps; if missing -> installs them
rem       AUTOMATICALLY (with a China pip mirror + retry).
rem    4. Picks free ports if 8000 / 5500 are occupied.
rem    5. Starts backend and frontend, opens the browser,
rem       prints a LAN address for phones.
rem
rem  This .bat is pure ASCII on purpose: a .bat containing
rem  non-ASCII text can crash when the file encoding does not
rem  match the console code page ("double-click and it closes").
rem ============================================================
setlocal enabledelayedexpansion
title Campus AI Assistant

rem ---- 0. Locate project root ----
rem
rem Root selection rules (order matters):
rem   1) If this script's own folder qualifies, use it and never walk up.
rem      This is the normal case: the bat sits in the unzipped package.
rem   2) Otherwise walk up at most 4 levels and report the chosen path loudly,
rem      so a wrong pick is visible at a glance.
rem   3) Always read backend\build.txt from the chosen tree and print the tag.
rem      The tag identifies which copy is actually running.
rem
rem Nearest-first matters: a parent folder may also look like a valid project
rem root (a new package unzipped inside or next to an older copy). Walking up
rem first can bind to a stale tree while the new files are never used.
rem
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
rem backend\build.txt is written by the packaging script and is the single
rem source for the running build. Printing it next to the root path makes a
rem stale-folder selection visible at a glance.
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

rem ---- Warning when the launcher had to walk up ----
rem A parent folder that also qualifies means the selected tree may be an older
rem copy. Print the choice and the recovery steps so it cannot be missed.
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
rem  Probe the three candidates one by one instead of using for+if:
rem  inside a for block, "if not defined PY" is expanded early and
rem  always sees the initial empty value, so the LAST successful
rem  candidate would overwrite the earlier ones. Sequential is safe.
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
rem  NOTE: inside the for /f command string use %PY% -- !PY! does not expand there.
for /f "delims=" %%v in ('%PY% --version 2^>^&1') do echo   Python      : %%v

rem ---- 2. Check / install backend dependencies ----
echo   Dependencies: checking...
rem  The probe list must cover every package imported at runtime, not only the
rem  web stack. A missing import that is absent from this list makes the check
rem  pass, so the installer is skipped and the error only appears later (for
rem  example on Excel import). Keep this list in sync with requirements.txt.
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
rem  Each helper cds into its OWN folder via %%~dp0, so the
rem  working directory is always correct regardless of where the
rem  user launched this file from.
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
rem --reload: restart the backend when a .py file is saved, so edits take effect
rem without closing the window. Without it, a long-running process keeps serving
rem the previous code and the UI appears unchanged.
>>"!BACKEND_RUN!" echo !PY! -m uvicorn main:app --host 0.0.0.0 --port !APIPORT! --reload

> "!FRONTEND_RUN!" echo @echo off
>>"!FRONTEND_RUN!" echo title CampusAI-Frontend
>>"!FRONTEND_RUN!" echo cd /d "%%~dp0"
>>"!FRONTEND_RUN!" echo echo.
>>"!FRONTEND_RUN!" echo echo  Frontend starting on port !WEBPORT! ...
>>"!FRONTEND_RUN!" echo echo  Keep this window OPEN. Close it to stop the server.
>>"!FRONTEND_RUN!" echo echo.
rem Use the bundled static server instead of `python -m http.server`.
rem http.server sends no Cache-Control, so the browser may keep a cached
rem login.html / *.js and show an older build tag even after the package was
rem replaced. (The ?v= suffix cannot help when the HTML itself is cached.)
rem serve_nocache.py sends no-store for .html/.js/.css and refuses to serve
rem source files such as .py/.env.
rem
rem Do not pass --dir "%%~dp0" here: %%~dp0 already ends with a backslash, and
rem cmd treats backslash-quote as an escaped quote, so the argument keeps a
rem literal quote character. The cd /d "%%~dp0" above already puts the process
rem in this folder, and serve_nocache.py defaults to --dir ".".
if exist "!ROOT!\frontend\serve_nocache.py" (
  >>"!FRONTEND_RUN!" echo !PY! serve_nocache.py !WEBPORT! --bind 0.0.0.0
) else (
  rem Fallback: still works, just without the no-cache headers.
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
rem Requirements for this block:
rem   - A virtual adapter's IPv4 (VMware / VirtualBox / WSL / Hyper-V) is
rem     reachable only from this PC, so it must never be offered to the phone.
rem   - Wi-Fi is preferred over Ethernet: on campus/hotspot setups the phone is
rem     almost always on Wi-Fi, while an Ethernet cable may be unplugged or on
rem     another network.
rem   - The file must stay pure ASCII.
rem
rem Method: classify each IPv4 by its adapter heading, then prefer WIFI over ETH.
rem   1) Tag the IPv4 line that follows an adapter heading as WIFI or ETH.
rem   2) Drop loopback (127.), APIPA (169.254.) and the default subnets of
rem      virtual NICs (192.168.56. / 192.168.99. / 172.16-172.3).
rem
rem Virtual adapters are matched by subnet, not by name: names vary across
rem locales and vendors ("VMware Network Adapter VMnet1", "vEthernet (WSL)"),
rem while the subnet is stable.
rem
rem ASCII constraint: Windows prints adapter headings in the system language, so
rem Chinese Windows shows "<localized> WLAN". Matching that localized word would
rem put non-ASCII bytes in this .bat and cmd would garble them. The block matches
rem the Wi-Fi markers "Wi-Fi" / "WLAN" / "Wireless" instead: Windows prints those
rem in Latin script on every locale. Any other heading carrying an IPv4 is
rem treated as Ethernet. NIC_KIND defaults to ETH so an unrecognized heading
rem still yields a usable candidate.
rem
rem This logic must stay in sync with tools\test_lan_ip.py, which unit-tests it
rem against simulated ipconfig output. Change one, change the other.
rem
rem TRAP 1: the findstr filter decides which lines are visible. If it only lets
rem   through "adapter" and "IPv4", the Chinese Wi-Fi heading ("<cn> WLAN:")
rem   contains neither word and is dropped before classification, so Wi-Fi is
rem   never tagged and "Wi-Fi first" silently stops working. "WLAN" / "Wi-Fi"
rem   must therefore be part of the filter.
rem TRAP 2: do not classify by "line ends with a colon". Property lines such as
rem   "Connection-specific DNS Suffix  . :" also end with a colon and would
rem   overwrite the Wi-Fi tag before the IPv4 line arrives. Only a real heading
rem   sets NIC_KIND.
rem
rem TRAP 3: for /f with delims=: consumes the delimiter. Rebuilding a line from
rem   %%a and %%b and splitting it again therefore finds no colon, leaves the
rem   candidate empty, and produces a URL such as http://:5500/login.html.
rem   Read the IP inside the SAME for /f from %%b, which holds everything after
rem   the first colon. Do not rebuild and re-split the line.
set "LANIP="
set "LANIP_WIFI="
set "LANIP_ETH="
set "NIC_KIND=ETH"
for /f "usebackq tokens=1,* delims=:" %%a in (`ipconfig ^| findstr /i /c:"adapter" /c:"IPv4" /c:"WLAN" /c:"Wi-Fi"`) do (
  rem %%b holds everything AFTER the first colon; for /f consumes the colon
  rem itself. Read the IP from %%b here instead of rebuilding a string and
  rem splitting it again (see TRAP 3 above).
  set "LINE=%%a"
  rem --- Adapter heading? We only reach here for adapter headings, Wi-Fi markers
  rem     and IPv4 lines, so "not an IPv4 line" is a good enough test. ---
  echo !LINE! | findstr /i /c:"IPv4" >nul
  if errorlevel 1 (
    set "NIC_KIND=ETH"
    echo !LINE! | findstr /i /c:"Wi-Fi" /c:"WLAN" /c:"Wireless" >nul
    if not errorlevel 1 set "NIC_KIND=WIFI"
  )
  rem --- IPv4 line? The IP lives in %%b; strip spaces then validate. ---
  echo !LINE! | findstr /i /c:"IPv4" >nul
  if not errorlevel 1 (
    set "CAND=%%b"
    set "CAND=!CAND: =!"
    if not "!CAND!"=="" (
      rem loopback / APIPA: never useful for a phone
      echo !CAND! | findstr /b /c:"127." /c:"169.254." >nul
      if errorlevel 1 (
        rem default subnets of virtual NICs: never useful either
        echo !CAND! | findstr /b /c:"192.168.56." /c:"192.168.99." /c:"172.16." /c:"172.17." /c:"172.18." /c:"172.19." /c:"172.2" /c:"172.3" >nul
        if errorlevel 1 (
          if "!NIC_KIND!"=="WIFI" if not defined LANIP_WIFI set "LANIP_WIFI=!CAND!"
          if "!NIC_KIND!"=="ETH"  if not defined LANIP_ETH  set "LANIP_ETH=!CAND!"
        )
      )
    )
  )
)
rem Wi-Fi first, Ethernet as fallback
if defined LANIP_WIFI set "LANIP=!LANIP_WIFI!"
if not defined LANIP if defined LANIP_ETH set "LANIP=!LANIP_ETH!"
rem If both buckets came up empty (e.g. only virtual adapters exist), fall back to
rem any non-loopback IPv4. Printing an address the user can recognise is better
rem than printing nothing.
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
rem
rem Purpose: when a phone cannot open the page, three causes look identical from
rem the phone:
rem   (a) the script picked the wrong NIC
rem   (b) Windows Firewall is blocking inbound traffic
rem   (c) the phone is not on the same network
rem Fetching the LAN IP from this machine rules out (a) immediately: if the local
rem machine can reach it, the NIC choice and the bind are both fine, so the
rem remaining suspects are the firewall or the phone.
rem
rem Test with LANIP, never with 127.0.0.1: when a server binds 0.0.0.0,
rem 127.0.0.1 always answers, so testing with it verifies nothing.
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
    echo          ^(not done automatically: it needs admin rights and would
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
rem ---- Open the browser on 127.0.0.1, NOT the LAN address ----
rem
rem 127.0.0.1 always resolves on this machine and never depends on which NIC the
rem LAN-IP helper selected. Opening http://LANIP:PORT would fail to load when the
rem helper picked a virtual adapter (VMware / VirtualBox / WSL).
rem
rem The QR code does not depend on this choice: the login page asks the backend
rem (/api/system/lan-ip) for this machine's LAN IP and encodes that. If the LAN IP
rem cannot be detected, the page falls back to the page address and says so in the
rem scan pane, instead of showing a silently useless QR.
rem
rem A phone that reports "cannot open the page" has a network problem (firewall,
rem or client isolation on the Wi-Fi), not a URL problem. The LAN self-test banner
rem above covers the workaround.
rem
rem The "PHONE" banner below must keep printing the LAN address -- that is what
rem users type on their phone. Keep the two consistent.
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
