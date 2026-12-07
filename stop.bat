@echo off
title 停止统一消息管理
set PS=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe
"%PS%" -NoProfile -ExecutionPolicy Bypass -Command "$c = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue; if (-not $c) { Write-Host '服务当前没有在运行（8000 端口空闲）'; exit 0 }; $c | ForEach-Object { Stop-Process -Id $_.OwningProcess -Force }; Write-Host '服务已停止'"