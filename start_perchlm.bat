@echo off
cd /d "%~dp0"
echo [PerchLM] Checking Python environment...
python -c "import PySide6, psutil, pypdf" 2>nul
if errorlevel 1 (
    echo [PerchLM] Installing runtime dependencies via Tsinghua mirror...
    pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple --default-timeout=180
)
echo [PerchLM] Launching desktop UI...
python run.py
if errorlevel 1 (
    echo.
    echo [PerchLM] Launch failed. Please check the error above.
    pause
)
