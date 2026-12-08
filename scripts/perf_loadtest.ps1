# NFR-05 压测一键脚本：起临时实例（临时库，不碰演示库）→ 跑压测 → 停实例清库。
#
# 用法（项目根目录）：
#   .\scripts\perf_loadtest.ps1
#   .\scripts\perf_loadtest.ps1 -Port 8040
#
# 退出码 0 = 三条 SLO 达标；1 = 有越线项或异常断开。

param(
    [int]$Port = 8032
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    Write-Output "没找到虚拟环境：$py，先在项目根跑一次安装。"
    exit 1
}

$dbTmp = Join-Path $env:TEMP "umm_perf_$Port.db"
Remove-Item $dbTmp -ErrorAction SilentlyContinue

# 临时实例环境：mock 模式、临时库、允许未签名回调（压测要走原始 webhook 入口），
# 关掉自动滴答和钉钉长连接，避免背景流量干扰压测读数。
$env:UMM_HOST = "127.0.0.1"
$env:UMM_PORT = "$Port"
$env:UMM_DB_PATH = $dbTmp
$env:UMM_MODE = "mock"
$env:UMM_OPEN_BROWSER = "0"
$env:UMM_ALLOW_UNSIGNED_WEBHOOK = "1"
$env:UMM_AUTO_PUSH = "0"
$env:UMM_DINGTALK_STREAM = "0"

$proc = $null
try {
    $proc = Start-Process -FilePath $py -ArgumentList "app.py" -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput (Join-Path $env:TEMP "perf.out") `
        -RedirectStandardError (Join-Path $env:TEMP "perf.err")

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
        Get-Content (Join-Path $env:TEMP "perf.err") -Tail 20 -ErrorAction SilentlyContinue
        exit 1
    }
    Write-Output "实例就绪：http://127.0.0.1:$Port（库 $dbTmp）`n"

    & $py scripts\perf_loadtest.py --base "http://127.0.0.1:$Port"
    $code = $LASTEXITCODE
    exit $code
}
finally {
    if ($proc -and -not $proc.HasExited) { Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue }
    Remove-Item $dbTmp -ErrorAction SilentlyContinue
    Remove-Item Env:\UMM_DB_PATH, Env:\UMM_PORT, Env:\UMM_HOST, Env:\UMM_OPEN_BROWSER, `
        Env:\UMM_MODE, Env:\UMM_ALLOW_UNSIGNED_WEBHOOK, Env:\UMM_AUTO_PUSH, `
        Env:\UMM_DINGTALK_STREAM -ErrorAction SilentlyContinue
}
