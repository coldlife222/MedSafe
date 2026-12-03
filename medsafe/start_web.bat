@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
set "PYEXE="

rem 自动寻找可用 Python：系统 python → py 启动器 → DeepSeek 自带 → 豆包自带
python -c "import sys" >nul 2>nul && set "PYEXE=python"

if not defined PYEXE (
    py -c "import sys" >nul 2>nul && set "PYEXE=py"
)

set "C1=C:\Users\zzjzz\AppData\Local\Programs\DeepSeek Harness\resources\runtime\primary-runtime\dependencies\python\python.exe"
if not defined PYEXE (
    if exist "!C1!" (
        "!C1!" -c "import sys" >nul 2>nul && set "PYEXE=!C1!"
    )
)

set "C2=C:\Users\zzjzz\AppData\Local\Doubao\User Data\sandbox_runtime\bases\fa694f517e5995233c80a9a8db5212c2\python\python.exe"
if not defined PYEXE (
    if exist "!C2!" (
        "!C2!" -c "import sys" >nul 2>nul && set "PYEXE=!C2!"
    )
)

if not defined PYEXE (
    echo [MedSafe] 未找到可用 Python，请安装 Python，或直接双击 dist\MedSafe.exe。
    pause
    exit /b 1
)

if /i "%~1"=="detect" (
    echo 选择解释器：!PYEXE!
    exit /b 0
)

echo 使用 Python：!PYEXE!
echo 本窗口即 MedSafe 服务窗口，浏览器会自动打开；关闭本窗口或按 Ctrl+C 停止。
"!PYEXE!" "web\serve.py" 8000
pause