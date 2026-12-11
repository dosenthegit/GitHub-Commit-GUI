@echo off
cd /d "%~dp0"
where py >nul 2>nul
if %errorlevel% equ 0 (
    py -3 github_commit_gui.py
) else (
    python github_commit_gui.py
)
if errorlevel 1 pause
