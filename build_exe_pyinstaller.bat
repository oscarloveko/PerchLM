@echo off
cd /d "%~dp0"
echo [1/3] Installing PyInstaller (Tsinghua mirror)...
pip install pyinstaller -i https://pypi.tuna.tsinghua.edu.cn/simple --default-timeout=180
if errorlevel 1 (
    echo Failed to install PyInstaller.
    pause
    exit /b 1
)
echo [2/3] Building PerchLM.exe (GUI + --mcp-server mode)...
python -m PyInstaller --noconfirm --clean PerchLM.spec
if errorlevel 1 (
    echo Build failed. Please check the error above.
    pause
    exit /b 1
)
rem 从 Downloads 等低完整性目录构建时，给它 Medium 标签，避免启动时报 Could not create temporary directory
icacls "%~dp0dist\PerchLM.exe" /setintegritylevel M >nul 2>nul
echo [3/3] Done! Executable is ready at: %~dp0dist\PerchLM.exe
explorer "%~dp0dist"
pause
