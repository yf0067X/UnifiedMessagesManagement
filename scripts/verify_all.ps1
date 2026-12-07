# 一键体检：单测 → 端到端验收 → 安全自检 → 企微加密回调自检。
#
# 关键点是「不碰演示库」：端到端与安全自检都打一个临时实例（8031 + %TEMP% 下的临时库），
# 演示库里的数据一条都不动。跑完自动把临时实例停掉、临时库删掉。
#
# 用法（项目根目录）：
#   .\scripts\verify_all.ps1
#   .\scripts\verify_all.ps1 -Port 8040     # 换端口（8031 被占时用）
#
# 退出码 0 = 全绿；非 0 = 有环节没过。

param(
    [int]$Port = 8031
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Output "没找到虚拟环境：$py，先在项目根跑一次安装。"
    exit 1
}

$dbTmp = Join-Path $env:TEMP "umm_verify_$Port.db"
Remove-Item $dbTmp -ErrorAction SilentlyContinue

$failures = @()

Write-Output "===== 1/4 单元测试 ====="
$unit = & $py -m unittest discover -s tests 2>&1
$unitText = $unit -join "`n"
$unit | Select-Object -Last 3 | ForEach-Object { Write-Output $_ }
if ($unitText -notmatch "\bOK\b") { $failures += "单元测试" }

Write-Output "`n===== 2/4 起临时实例（端口 $Port，临时库） ====="
$env:UMM_HOST = "127.0.0.1"
$env:UMM_PORT = "$Port"
$env:UMM_DB_PATH = $dbTmp
# 这套验收跑的是模拟模式的口径（未签名回调闸门、未接入平台返回码都按 mock 断言）。
# 显式钉住，别让 .env 里改成 real 之后整轮验收跟着红——真实模式要验的是平台连通性，
# 不在这套离线脚本的能力范围内。
$env:UMM_MODE = "mock"
$env:UMM_OPEN_BROWSER = "0"
$proc = Start-Process -FilePath $py -ArgumentList "app.py" -PassThru -WindowStyle Hidden `
    -RedirectStandardOutput (Join-Path $env:TEMP "verify.out") -RedirectStandardError (Join-Path $env:TEMP "verify.err")

try {
    $ok = $false
    for ($i = 0; $i -lt 20; $i++) {
        Start-Sleep 1
        try {
            $h = Invoke-RestMethod "http://127.0.0.1:$Port/healthz" -TimeoutSec 2
            if ($h.status -eq "ok") { $ok = $true; break }
        } catch { }
    }
    if (-not $ok) {
        Write-Output "临时实例没起来，日志："
        Get-Content (Join-Path $env:TEMP "verify.err") -Tail 20 -ErrorAction SilentlyContinue
        exit 1
    }
    Write-Output "实例就绪：http://127.0.0.1:$Port（库 $dbTmp）"

    Write-Output "`n===== 3/4 端到端验收 ====="
    $acc = & $py scripts\acceptance_check.py --base "http://127.0.0.1:$Port" 2>&1
    $acc | Select-Object -Last 4 | ForEach-Object { Write-Output $_ }
    if ($acc -match "失败 [1-9]") { $failures += "端到端验收" }

    Write-Output "`n===== 4/4 安全自检 + 企微回调自检 ====="
    $sec = & $py scripts\security_check.py --base "http://127.0.0.1:$Port" 2>&1
    $sec | Select-Object -Last 4 | ForEach-Object { Write-Output $_ }
    if ($sec -match "失败 [1-9]") { $failures += "安全自检" }

    $wec = & $py scripts\wecom_callback_selftest.py --base "http://127.0.0.1:$Port" 2>&1
    $wec | Select-Object -Last 6 | ForEach-Object { Write-Output $_ }
    if ($wec -match "不通过|失败") { $failures += "企微回调自检" }
}
finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item $dbTmp -ErrorAction SilentlyContinue
    Remove-Item Env:\UMM_DB_PATH, Env:\UMM_PORT, Env:\UMM_HOST, Env:\UMM_OPEN_BROWSER, Env:\UMM_MODE -ErrorAction SilentlyContinue
}

Write-Output "`n" + ("=" * 50)
if ($failures.Count -eq 0) {
    Write-Output "体检结果：全部通过。演示库未被触碰。"
    exit 0
} else {
    Write-Output ("体检结果：未通过 -> " + ($failures -join "、"))
    exit 1
}