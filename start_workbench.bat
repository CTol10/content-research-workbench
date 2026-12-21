@echo off
setlocal
cd /d "%~dp0"
set "WORKBENCH_URL=http://127.0.0.1:8765"

rem 已在运行且确认是舆情工作台（/api/health 存在）→ 直接打开
powershell.exe -NoProfile -Command "try { if ((Invoke-WebRequest -UseBasicParsing $env:WORKBENCH_URL/healthz -TimeoutSec 2).StatusCode -eq 200) { exit 0 } } catch {}; exit 1"
if not errorlevel 1 (
    start "" "%WORKBENCH_URL%"
    exit /b 0
)

rem 端口被其他服务占用（例如旧版 CLI 复核页）→ 明确提示，避免误连旧数据
powershell.exe -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing $env:WORKBENCH_URL -TimeoutSec 2 | Out-Null; exit 0 } catch {}; exit 1"
if not errorlevel 1 (
    echo Port 8765 is occupied by ANOTHER service (likely the legacy CLI review page
    echo bound to output/m8-trial/analysis.sqlite). Close that process first:
    echo   1. Run: taskkill /F /PID ^(the python process listening on 8765^)
    echo   2. Then run this script again.
    pause
    exit /b 1
)

python --version >nul 2>&1
if errorlevel 1 (
    echo Python was not found. Install Python and add it to PATH.
    pause
    exit /b 1
)

start "" /b powershell.exe -NoProfile -Command "for ($i = 0; $i -lt 60; $i++) { try { if ((Invoke-WebRequest -UseBasicParsing $env:WORKBENCH_URL/healthz -TimeoutSec 2).StatusCode -eq 200) { Start-Process $env:WORKBENCH_URL; break } } catch {}; Start-Sleep -Seconds 1 }"
echo Starting the research workbench (python -m workbench)...
python -m workbench --port 8765
if errorlevel 1 (
    echo Workbench failed to start. See the error above.
    pause
    exit /b 1
)
