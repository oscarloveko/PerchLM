# PerchLM Windows 单文件 EXE 打包脚本（PyInstaller 版）
# 运行前提：Windows 10/11 x64 + Python 3.11+ + pip install -r requirements.txt

$ErrorActionPreference = "Stop"

Write-Host "[1/4] 校验便携后端文件完整性..." -ForegroundColor Cyan
if (-not (Test-Path ".\vendor\llama-server.exe")) {
    Write-Warning "未检测到 vendor\llama-server.exe，打包后可在设置中指定自定义后端路径。"
}

Write-Host "[2/4] 执行核心与扩展单元测试..." -ForegroundColor Cyan
python -m unittest discover -s tests -v

Write-Host "[3/4] 使用 PyInstaller 构建单个 PerchLM.exe（GUI + MCP 服务模式）..." -ForegroundColor Cyan
python -m PyInstaller --noconfirm --clean PerchLM.spec

Write-Host "[4/4] 生成发布包 SHA256 校验值..." -ForegroundColor Cyan
try {
    # 从 Downloads 等低完整性目录构建时，给 exe 设 Medium 标签，避免启动时报无法创建临时目录
    icacls .\dist\PerchLM.exe /setintegritylevel M | Out-Null
} catch {
    Write-Warning "未能设置文件的 Medium 完整性标签（不影响普通目录中的运行）"
}
Get-FileHash .\dist\PerchLM.exe -Algorithm SHA256 | Format-List
Write-Host "打包完成：.\dist\PerchLM.exe（本地界面默认启动，加 --mcp-server 进入 stdio MCP 模式）" -ForegroundColor Green
