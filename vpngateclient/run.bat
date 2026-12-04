@echo off
chcp 65001 >nul
title VPN Gate 住宅节点客户端

echo ========================================================
echo  🌐 VPN Gate 住宅高匿节点聚合客户端 (Desktop ^& CLI)
echo ========================================================
echo.

net session >nul 2>&1
if %errorLevel% == 0 (
    echo [权限] 当前已具备系统管理员权限 (Administrator)
) else (
    echo [提示] 当前以普通用户权限运行。
    echo        TUN 全局接管模式需要管理员权限，建议右键【以管理员身份运行】。
)
echo.

python main.py %*

if %ERRORLEVEL% NEQ 0 (
    echo.
    echo [提示] 运行退出，按任意键关闭...
    pause >nul
)
