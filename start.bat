@echo off
title 统一消息管理 - 服务窗口（关闭本窗口即停止服务）
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto run

echo [首次运行] 正在创建虚拟环境...
py -3 -m venv .venv 2>nul
if exist ".venv\Scripts\python.exe" goto install
python -m venv .venv
if not exist ".venv\Scripts\python.exe" goto nopython

:install
echo [首次运行] 正在安装依赖，可能需要一两分钟...
".venv\Scripts\python.exe" -m pip install --upgrade pip
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto pipfail

:run
if not exist ".env" copy ".env.example" ".env" >nul
echo.
echo 正在启动服务...
echo 访问地址：http://127.0.0.1:8000
echo 登录账号：demo / demo1234
echo 停止服务：关闭本窗口，或按 Ctrl+C
echo.
set UMM_OPEN_BROWSER=1
".venv\Scripts\python.exe" app.py
echo.
echo 服务已停止。
pause
exit /b 0

:nopython
echo 没有找到可用的 Python，请先安装 Python 3.10 或更高版本。
pause
exit /b 1

:pipfail
echo 依赖安装失败，请检查网络后重试。
pause
exit /b 1