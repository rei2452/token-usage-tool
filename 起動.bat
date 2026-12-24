@echo off
chcp 65001 >nul
title TokenUsageTool
cd /d "%~dp0"
python -X utf8 run.py
if errorlevel 1 pause
