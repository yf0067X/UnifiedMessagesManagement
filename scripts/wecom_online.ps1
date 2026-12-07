# 让企业微信真实消息随时能收：一条命令起「IPv6 中继 + 内网穿透」，打印回调地址。
#
# 为什么需要它：企业微信没有钉钉 Stream 那种长连接，真实回调必须有一个公网地址。
# 免费隧道的域名每次重启都会变，所以每次开机/换网都要跑一次这个脚本，然后把
# 打印出来的地址粘到企微后台「接收消息 → 编辑 → URL → 保存」（保存时企业微信
# 会立刻发起 echostr 校验，能保存成功就说明这条链路是通的）。
#
# 用法（项目根目录）：
#   .\scripts\wecom_online.ps1              # 起隧道并打印地址
#   .\scripts\wecom_online.ps1 -Restart     # 先杀掉旧隧道再起
#   .\scripts\wecom_online.ps1 -Status      # 只看当前状态，不动进程
#
# 退出码 0 = 公网地址可用；非 0 = 没起来，看打印的日志路径。

param(
    [int]$Port = 8000,
    [switch]$Restart,
    [switch]$Status
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$urlFile = Join-Path $root "data\public_url.txt"

function Get-TunnelUrl([switch]$LogOnly) {
    # 从隧道日志里捞最新的一条 https 地址；日志由 npx 写，重启后会追加，所以取最后一条
    $log = Join-Path $env:TEMP "umm-tm-online.out"
    if (Test-Path $log) {
        $m = Get-Content $log -ErrorAction SilentlyContinue |
            Select-String -Pattern "https://[a-z0-9]+-ip-[0-9-]+\.tunnelmole\.net" |
            Select-Object -Last 1
        if ($m) { return ($m.Matches[0].Value) }
    }
    if ($LogOnly) { return $null }
    # 日志被清过（或隧道是手工起的），退回上次记下的地址
    if (Test-Path $urlFile) {
        $saved = (Get-Content $urlFile -ErrorAction SilentlyContinue | Select-Object -First 1)
        if ($saved -match "^https://") { return $saved.Trim() }
    }
    return $null
}

function Test-Public([string]$url) {
    try {
        $r = Invoke-RestMethod "$url/healthz" -TimeoutSec 12
        return ($r.status -eq "ok")
    } catch { return $false }
}

$relayAlive = [bool](Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "ipv6_relay" })
$tunnelProc = Get-CimInstance Win32_Process -Filter "Name='node.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.CommandLine -match "tunnelmole" }
$url = Get-TunnelUrl

if ($Status) {
    $listeners = (Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue | Measure-Object).Count
    Write-Output "本地 :$Port      $listeners 个监听"
    Write-Output "IPv6 中继：      $(if ($relayAlive) { '在跑' } else { '没起' })"
    Write-Output "隧道进程：      $(if ($tunnelProc) { "$($tunnelProc.ProcessId -join ',')" } else { '没起' })"
    Write-Output "公网地址：      $(if ($url) { $url } else { '无' })"
    if ($url) { Write-Output "公网可达：      $(if (Test-Public $url) { '是' } else { '否（可能需要重开隧道）' })" }
    Write-Output "回调地址：      $(if ($url) { "$url/webhook/wecom" } else { '-' })"
    exit 0
}

if ($Restart) {
    foreach ($p in $tunnelProc) { Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue }
    Get-CimInstance Win32_Process -Filter "Name='python.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -match "ipv6_relay" } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
    Start-Sleep 2
    $tunnelProc = $null
    $relayAlive = $false
    Remove-Item (Join-Path $env:TEMP "umm-tm-online.out") -ErrorAction SilentlyContinue
    $url = $null
}

# 1) 本地服务得活着
try {
    $h = Invoke-RestMethod "http://127.0.0.1:$Port/healthz" -TimeoutSec 5
    if ($h.status -ne "ok") { throw "healthz 返回 $($h.status)" }
} catch {
    Write-Output "本地 127.0.0.1:$Port 没起来，先双击 start.bat。"
    exit 1
}
Write-Output "本地服务正常：http://127.0.0.1:$Port"

# 2) IPv6 中继：Node 17+ 把 localhost 解析成 ::1，而 Flask 只听 127.0.0.1，
#    少了这一层，隧道建得起来但公网侧永远 503。
if (-not $relayAlive) {
    $py = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
    $relay = Start-Process -FilePath $py -ArgumentList (Join-Path $root "scripts\ipv6_relay.py"), "--port", "$Port" `
        -PassThru -WindowStyle Hidden -RedirectStandardOutput (Join-Path $env:TEMP "umm-relay-online.out") `
        -RedirectStandardError (Join-Path $env:TEMP "umm-relay-online.err")
    Start-Sleep 2
    Write-Output "IPv6 中继已起：PID $($relay.Id)"
} else {
    Write-Output "IPv6 中继已在跑"
}

# 3) 隧道
if (-not $url -or -not $tunnelProc) {
    # Get-Command npx 在有些环境只回 npx.ps1（PowerShell 脚本），Start-Process 不能直接跑，
    # 会报「%1 不是有效的 Win32 应用程序」。优先取 npx.cmd 这个可执行垫片。
    $npx = (Get-Command npx.cmd -ErrorAction SilentlyContinue).Source
    if (-not $npx) { $npx = (Get-Command npx -ErrorAction SilentlyContinue).Source }
    if (-not $npx) { Write-Output "没找到 npx，装 Node.js 后重试。"; exit 1 }
    $log = Join-Path $env:TEMP "umm-tm-online.out"
    Remove-Item $log -ErrorAction SilentlyContinue
    $tm = Start-Process -FilePath $npx -ArgumentList "--yes", "tunnelmole", "$Port" `
        -PassThru -WindowStyle Hidden -RedirectStandardOutput $log `
        -RedirectStandardError (Join-Path $env:TEMP "umm-tm-online.err")
    for ($i = 0; $i -lt 40; $i++) {
        Start-Sleep 1
        # 刚清了日志，这段时间只信隧道自己打印的新地址；存档文件里是上一次的旧域名，
        # 拿它当命中会把过期 URL 再写一遍。
        $url = Get-TunnelUrl -LogOnly
        if ($url) { break }
    }
    if (-not $url) { $url = Get-TunnelUrl }
    if (-not $url) {
        Write-Output "没拿到公网地址，日志：$log"
        Get-Content $log -Tail 8 -ErrorAction SilentlyContinue
        exit 1
    }
    Write-Output "隧道已起：PID $($tm.Id)"
}

# 4) 从本机验证这条地址真的通（企业微信侧能否访问，由后台保存那一步决定）
$ok = Test-Public $url
Write-Output "公网可达：$(if ($ok) { '是' } else { '否' })（$url/healthz）"

New-Item -ItemType Directory -Force -Path (Split-Path $urlFile) | Out-Null
$url | Set-Content $urlFile -Encoding utf8

Write-Output ""
Write-Output "回调地址：$url/webhook/wecom"
Write-Output "已记录到：$urlFile"
Write-Output ""
Write-Output "接下来在企微后台（应用管理 → 统一消息管理 → 接收消息 → 查看 → 编辑）："
Write-Output "  URL 填上面那个回调地址 → 保存。保存成功即代表企业微信已经打通到本机。"
Write-Output "  Token / EncodingAESKey 保持与 .env 里的 WECOM_TOKEN / WECOM_ENCODING_AES_KEY 一致。"

if (-not $ok) { exit 1 }
exit 0