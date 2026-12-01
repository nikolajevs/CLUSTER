@echo off
setlocal
set R=%~dp0
rem Head's Wi-Fi address. The router's DHCP may hand out another one after a reboot (01.12.2026:
rem .132 -> .133): the usb role reads it from the phone over adb into head.ip, the tun-* roles use that.
set HEAD=192.168.8.132
set KEY=%R%redmi_key
set SSH=%SystemRoot%\System32\OpenSSH\ssh.exe
set LOG=%R%cluster-logs
if not exist "%LOG%" mkdir "%LOG%"
set ADB=%R%platform-tools\adb.exe
set PHONE=twkbfuaauomfa6cy
if "%1"=="usb" goto usb

:loop
rem Role switches written by monitor-pc.py (cluster roles from the head's dashboard):
rem   roles\<role>.off  -> role paused;   llama-server runs only if roles\llm.on exists
if exist "%R%roles\%1.off" goto wait
if "%1"=="llm" if not exist "%R%roles\llm.on" goto wait
if exist "%R%head.ip" set /p HEAD=<"%R%head.ip"
echo [%date% %time%] start %1>> "%LOG%\%1.log"
if "%1"=="rpc-cpu"  "%R%llama-win\ggml-rpc-server.exe" -H 127.0.0.1 -p 50110 -t 8 -c >> "%LOG%\%1.log" 2>&1
if "%1"=="rpc-cuda" "%R%llama-win-cuda\ggml-rpc-server.exe" -H 127.0.0.1 -p 50111 -c >> "%LOG%\%1.log" 2>&1
if "%1"=="tun-cpu"  "%SSH%" -N -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ExitOnForwardFailure=yes -i "%KEY%" -p 8022 -R 127.0.0.1:50110:127.0.0.1:50110 u@%HEAD% >> "%LOG%\%1.log" 2>&1
if "%1"=="tun-cuda" "%SSH%" -N -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ExitOnForwardFailure=yes -i "%KEY%" -p 8022 -R 127.0.0.1:50111:127.0.0.1:50111 u@%HEAD% >> "%LOG%\%1.log" 2>&1
if "%1"=="mon"      "C:\Python314\python.exe" "%R%monitor-pc.py" >> "%LOG%\%1.log" 2>&1
if "%1"=="tun-mon"  "%SSH%" -N -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ExitOnForwardFailure=yes -i "%KEY%" -p 8022 -R 127.0.0.1:9091:127.0.0.1:9090 u@%HEAD% >> "%LOG%\%1.log" 2>&1
if not "%1"=="llm" goto nollm
set /p LLMARGS=<"%R%llm.args"
"%R%llama-win-cuda\llama-server.exe" %LLMARGS% >> "%LOG%\%1.log" 2>&1
:nollm
if "%1"=="tun-llm"  "%SSH%" -N -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=10 -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o ExitOnForwardFailure=yes -i "%KEY%" -p 8022 -R 127.0.0.1:8081:127.0.0.1:8080 u@%HEAD% >> "%LOG%\%1.log" 2>&1
echo [%date% %time%] exit %1 rc=%errorlevel%>> "%LOG%\%1.log"
:wait
timeout /t 10 /nobreak > nul
goto loop

rem usb: keep adb reverse ports to the head over USB (head --rpc 127.0.0.1:50120 = CUDA, :50121 = CPU,
rem 9092 = this PC's monitor agent). The head's start-head.sh uses USB when it is up, else the Wi-Fi tunnels.
rem Checks every 10 s; logs only when it (re)creates a forward or the phone goes missing.
:usb
echo [%date% %time%] start usb>> "%LOG%\usb.log"
set USBSTATE=
set TC=0
:usbloop
if exist "%R%roles\usb.off" goto usbwait
"%ADB%" -s %PHONE% get-state 2>nul | findstr /x device >nul
if errorlevel 1 (
  if not "%USBSTATE%"=="off" echo [%date% %time%] phone not on adb>> "%LOG%\usb.log"
  set USBSTATE=off
  goto usbwait
)
if not "%USBSTATE%"=="on" call :headip
set USBSTATE=on
rem Termux killed without a reboot (MIUI): Termux:Boot will not fire, so open Termux; its ~/.bashrc
rem runs ensure-head.sh, which restarts sshd, the monitor and llama-server. Checked every ~60 s,
rem together with the head's Wi-Fi address.
set /a TC+=1
if %TC% geq 6 (
  set TC=0
  "%ADB%" -s %PHONE% shell pidof com.termux >nul 2>&1 || ("%ADB%" -s %PHONE% shell am start -n com.termux/.app.TermuxActivity >nul 2>&1 & echo [%date% %time%] termux not running - started it>> "%LOG%\usb.log")
  call :headip
)
"%ADB%" -s %PHONE% reverse --list 2>nul | findstr /c:"tcp:50120 tcp:50111" >nul || ("%ADB%" -s %PHONE% reverse tcp:50120 tcp:50111 >nul 2>&1 & echo [%date% %time%] reverse 50120-^>50111>> "%LOG%\usb.log")
"%ADB%" -s %PHONE% reverse --list 2>nul | findstr /c:"tcp:50121 tcp:50110" >nul || ("%ADB%" -s %PHONE% reverse tcp:50121 tcp:50110 >nul 2>&1 & echo [%date% %time%] reverse 50121-^>50110>> "%LOG%\usb.log")
"%ADB%" -s %PHONE% reverse --list 2>nul | findstr /c:"tcp:9092 tcp:9090" >nul || ("%ADB%" -s %PHONE% reverse tcp:9092 tcp:9090 >nul 2>&1 & echo [%date% %time%] reverse 9092-^>9090>> "%LOG%\usb.log")
:usbwait
timeout /t 10 /nobreak > nul
goto usbloop

rem The head's Wi-Fi IPv4 from adb -> head.ip, which the tun-* roles read before every ssh. Logs a change.
:headip
set NEWIP=
for /f "tokens=4" %%a in ('""%ADB%" -s %PHONE% shell ip -4 -o addr show wlan0"') do for /f "delims=/" %%b in ("%%a") do set NEWIP=%%b
if not defined NEWIP goto :eof
echo %NEWIP%| findstr /r "^[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*\.[0-9][0-9]*$" >nul || goto :eof
set OLDIP=
if exist "%R%head.ip" set /p OLDIP=<"%R%head.ip"
if "%NEWIP%"=="%OLDIP%" goto :eof
>"%R%head.ip" echo %NEWIP%
echo [%date% %time%] head ip %OLDIP% -^> %NEWIP%>> "%LOG%\usb.log"
goto :eof
