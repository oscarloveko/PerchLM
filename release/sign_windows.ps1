# 模块 6：Windows 代码签名脚本（OV/EV 证书 + RFC3161 时间戳）
# 状态：待验证（需在持有合法 Windows 代码签名证书的构建机上实测）

param(
    [Parameter(Mandatory=$true)][string]$TargetExe,
    [string]$PfxPath = "",
    [string]$PfxPassword = "",
    [string]$TimestampUrl = "http://timestamp.digicert.com"
)

if (-not $PfxPath -or -not (Test-Path $PfxPath)) {
    Write-Warning "=================================================================="
    Write-Warning "未提供代码签名证书（.pfx），当前产物为【未签名版本】。"
    Write-Warning "请在发布说明中如实提示用户：首次运行可能触发 Windows SmartScreen 警告，"
    Write-Warning "切勿尝试绕过或欺骗安全机制。"
    Write-Warning "=================================================================="
    Get-FileHash $TargetExe -Algorithm SHA256 | Format-List
    exit 0
}

Write-Host "[Windows] 正在使用 signtool 对 $TargetExe 执行数字签名与时间戳封装..."
signtool sign /fd SHA256 /f $PfxPath /p $PfxPassword /tr $TimestampUrl /td SHA256 $TargetExe
signtool verify /pa /v $TargetExe
