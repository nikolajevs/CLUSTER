@echo off
setlocal
set R=%~dp0
set HEAD=192.168.8.132
set KEY=%R%redmi_key
set SSH=%SystemRoot%\System32\OpenSSH\ssh.exe
set LOG=%R%cluster-logs
if not exist "%LOG%" mkdir "%LOG%"

:loop
rem Role switches written by monitor-pc.py (cluster roles from the head's dashboard):
rem   roles\<role>.off  -> role paused;   llama-server runs only if roles\llm.on exists
if exist "%R%roles\%1.off" goto wait
if "%1"=="llm" if not exist "%R%roles\llm.on" goto wait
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
