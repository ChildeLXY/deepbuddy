@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
set "ROOT=%~dp0"
set "PYW="

rem 1) 仓库内虚拟环境（推荐）
if exist "%ROOT%.venv\Scripts\pythonw.exe" set "PYW=%ROOT%.venv\Scripts\pythonw.exe"

rem 2) 作者本机历史环境
if not defined PYW if exist "D:\本地部署大肥鱼环境\venv312\Scripts\pythonw.exe" set "PYW=D:\本地部署大肥鱼环境\venv312\Scripts\pythonw.exe"

rem 3) 系统 PATH 里的 pythonw
if not defined PYW for /f "delims=" %%i in ('where pythonw.exe 2^>nul') do if not defined PYW set "PYW=%%i"

if not defined PYW (
    echo [DeepBuddy] 没找到 pythonw.exe。
    echo 请先安装 Python 3.12 并勾选 Add to PATH，
    echo 或在当前目录执行：py -3.12 -m venv .venv ^&^& .venv\Scripts\pip install -r requirements.txt
    pause
    exit /b 1
)

start "" "%PYW%" "%ROOT%deepbuddy.py"
endlocal
