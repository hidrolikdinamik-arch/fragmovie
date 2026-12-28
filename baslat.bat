@echo off
chcp 65001 >nul
title CS2 Fragmovie
cd /d "%~dp0"
.venv\Scripts\python.exe -m fragmovie.web
pause
