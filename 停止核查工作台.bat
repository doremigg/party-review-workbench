@echo off
chcp 65001 >nul
cd /d "%~dp0"
py stop.py
ping -n 3 127.0.0.1 >nul
