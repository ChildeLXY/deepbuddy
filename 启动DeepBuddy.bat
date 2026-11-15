@echo off
chcp 65001 >nul
set "PYW=D:\本地部署大肥鱼环境\venv312\Scripts\pythonw.exe"
if not exist "%PYW%" set "PYW=pythonw.exe"
start "" "%PYW%" "%~dp0deepbuddy.py"
