@echo off
chcp 65001 >nul
cd /d "%~dp0"
title 党委组织员核查工作台
py run.py
pause
