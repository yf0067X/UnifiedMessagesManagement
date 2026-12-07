# 一键把本机 8000 端口暴露到公网，给企业微信回调、评审远程访问用。
#
# 用法（在本机 PowerShell 里跑）：
#   .\scripts\tunnel.ps1 -Provider tunnelmole
#   .\scripts\tunnel.ps1 -Provider localtunnel
#   .\scripts\tunnel.ps1 -Provider cpolar -Token 你的authtoken
#
# 为什么三个都留着：
#   - tunnelmole：不用注册，跑完拿到 https 地址。2026-12-07 实测是唯一能让
#     企业微信后台「接收消息」保存成功、并且真收到企业微信消息的一条（见
#     docs/企业微信接入指南.md 3.1 节）。脚本会自动先起 scripts/ipv6_relay.py，
#     因为 Node 17+ 把 localhost 解析到 ::1 而 Flask 只听 127.0.0.1。
#   - localtunnel：不用注册，命令一跑就有 https 地址；但国内网络下实测常常
#     握手成功、转发 503（2026-12-07 本机基本不可用），只适合临时试；
#   - cpolar：国内节点，免费版给随机二级域名 + https，稳定性够用；缺点是
#     要先在 https://www.cpolar.com 注册拿 authtoken（要手机号，必须本人操作）。
#
# 脚本只负责把地址拿到并打印出来，不会自己改 .env，也不会动企业微信后台。

param(
    [ValidateSet("tunnelmole", "localtunnel", "cpolar")]
    [string]$Provider = "cpolar",

    # cpolar 账号后台「验证」页复制来的 authtoken
    [string]$Token = "",

    # 要暴露的本地端口
    [int]$Port = 8000,

    # 给 cpolar 的隧道名，留空用随机
    [string]$Subdomain = ""
)

$ErrorActionPreference = "Stop"

function Wait-Health {
    param([int]$Port, [int]$TimeoutSeconds = 30)
    $deadline = (Get-Date).AddSeconds($TimeoutSeconds)
    while ((Get-Date) -lt $deadline) {
        try {
            $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/healthz" -TimeoutSec 3
            if ($r.status -eq "ok") { return $true }
        } catch { }
        Start-Sleep 1
    }
    return $false
}

if (-not (Wait-Health -Port $Port)) {
    Write-Output "本地 http://127.0.0.1:$Port 没起来，先双击 start.bat 再回来跑这个脚本。"
    exit 1
}
Write-Output "本地服务正常：http://127.0.0.1:$Port"

switch ($Provider) {
    "tunnelmole" {
        $npx = (Get-Command npx -ErrorAction SilentlyContinue).Source
        if (-not $npx) {
            Write-Output "没找到 npx，装 Node.js 或改用 -Provider cpolar。"
            exit 1
        }

        # tunnelmole 走 localhost，Node 17+ 会优先解析成 ::1，而 Flask 只监听
        # 127.0.0.1，所以必须先补一个 IPv6 -> IPv4 的中继，否则公网一侧一直 503。
        $py = Join-Path $PSScriptRoot "..\.venv\Scripts\python.exe"
        if (-not (Test-Path $py)) { $py = (Get-Command python -ErrorAction SilentlyContinue).Source }
        if (-not $py) { Write-Output "没找到 python，中继起不来。"; exit 1 }
        $relayLog = Join-Path $env:TEMP "umm-relay.out"
        $relay = Start-Process -FilePath $py -ArgumentList (Join-Path $PSScriptRoot "ipv6_relay.py"), "--port", "$Port" `
            -RedirectStandardOutput $relayLog -PassThru -WindowStyle Hidden
        Start-Sleep 2
        Write-Output "IPv6 中继已起：进程 $($relay.Id)，日志 $relayLog"

        $log = Join-Path $env:TEMP "umm-tm.out"
        Remove-Item $log -ErrorAction SilentlyContinue
        $p = Start-Process -FilePath $npx -ArgumentList "--yes", "tunnelmole", "$Port" `
            -RedirectStandardOutput $log -PassThru -WindowStyle Hidden
        $line = $null
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep 1
            $line = Get-Content $log -ErrorAction SilentlyContinue | Select-String -Pattern "https://\S+\.tunnelmole\.net" | Select-Object -First 1
            if ($line) { break }
        }
        if (-not $line) {
            Write-Output "没拿到地址，日志末尾："
            Get-Content $log -ErrorAction SilentlyContinue | Select-Object -Last 10
            exit 1
        }
        $url = (($line.Line | Select-String -Pattern "https://\S+" -AllMatches).Matches.Value | Select-Object -First 1)
        Write-Output "公网地址：$url"
        Write-Output "企业微信「接收消息」回调地址填：$url/webhook/wecom"
        Write-Output "进程：中继 $($relay.Id) / 隧道 $($p.Id)。域名随机，重开会变，改了要同步更新企业微信后台。"
    }

    "localtunnel" {
        $npx = (Get-Command npx -ErrorAction SilentlyContinue).Source
        if (-not $npx) {
            Write-Output "没找到 npx，装 Node.js 或改用 -Provider cpolar。"
            exit 1
        }
        $log = Join-Path $env:TEMP "umm-lt.out"
        Remove-Item $log -ErrorAction SilentlyContinue
        # --local-host 127.0.0.1 千万不能省：默认会去连 localhost，可能解析到 ::1，
        # 而 Flask 只监听 IPv4，结果就是公网一直 503。
        $p = Start-Process -FilePath $npx -ArgumentList "--yes", "localtunnel", "--port", "$Port", "--local-host", "127.0.0.1" `
            -RedirectStandardOutput $log -PassThru -WindowStyle Hidden
        $line = $null
        for ($i = 0; $i -lt 30; $i++) {
            Start-Sleep 1
            $line = Get-Content $log -ErrorAction SilentlyContinue | Select-String -Pattern "https://" | Select-Object -First 1
            if ($line) { break }
        }
        if (-not $line) { Write-Output "没拿到地址，进程 $($p.Id)，手动看日志 $log"; exit 1 }
        $url = ($line.Line -split "\s+")[-1]
        Write-Output "公网地址：$url"
        Write-Output "进程 $($p.Id)。注意：这个域名每次重启都会变。"
    }

    "cpolar" {
        $dir = Join-Path $env:LOCALAPPDATA "cpolar"
        $exe = Join-Path $dir "cpolar.exe"
        if (-not (Test-Path $exe)) {
            Write-Output "第一次运行，正在下载 cpolar 客户端..."
            New-Item -ItemType Directory -Force -Path $dir | Out-Null
            $zip = Join-Path $env:TEMP "cpolar.zip"
            Invoke-WebRequest -Uri "https://www.cpolar.com/static/downloads/cpolar-stable-windows-amd64.zip" -OutFile $zip -TimeoutSec 120
            Expand-Archive -Path $zip -DestinationPath $dir -Force
            Remove-Item $zip -ErrorAction SilentlyContinue
        }
        if (-not (Test-Path $exe)) { Write-Output "客户端没解压成功，去 https://www.cpolar.com/download 手动下载。"; exit 1 }

        if ($Token) { & $exe authtoken $Token | Out-String | Write-Output }

        $log = Join-Path $env:TEMP "umm-cpolar.out"
        Remove-Item $log -ErrorAction SilentlyContinue
        $cpArgs = @("http", "$Port", "-log", "stdout")
        if ($Subdomain) { $cpArgs += "-subdomain=$Subdomain" }
        $p = Start-Process -FilePath $exe -ArgumentList $cpArgs -RedirectStandardOutput $log -PassThru -WindowStyle Hidden

        $line = $null
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep 1
            $line = Get-Content $log -ErrorAction SilentlyContinue | Select-String -Pattern "https://\S+\.cpolar\.(top|cn|io)" | Select-Object -First 1
            if ($line) { break }
        }
        if (-not $line) {
            Write-Output "没拿到 cpolar 地址，日志末尾："
            Get-Content $log -ErrorAction SilentlyContinue | Select-Object -Last 10
            exit 1
        }
        $url = (($line.Line | Select-String -Pattern "https://\S+" -AllMatches).Matches.Value | Select-Object -First 1)
        Write-Output "公网地址：$url"
        Write-Output "企业微信「接收消息」回调地址填：$url/webhook/wecom"
        Write-Output "进程 $($p.Id)。免费版域名也是随机的，重开会变。"
    }
}