@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

if not exist ".env" (
    if exist ".env.example" (
        copy ".env.example" ".env" >nul
        echo [INFO] Created .env from .env.example.
        echo [ACTION REQUIRED] Open .env, paste your DISCORD_TOKEN, and run run.bat again.
        pause
        exit /b 1
    ) else (
        echo [ERROR] Missing .env file.
        pause
        exit /b 1
    )
)

where ffmpeg >nul 2>&1
if errorlevel 1 (
    echo [WARNING] ffmpeg was not found on PATH. Voice audio will not play without FFmpeg.
    echo Install it on Windows with: winget install Gyan.FFmpeg
    echo.
)

if not exist ".venv\Scripts\python.exe" (
    echo [INFO] Virtual environment not found. Creating .venv and installing dependencies...
    where py >nul 2>&1
    if not errorlevel 1 (
        py -3.12 -m venv .venv 2>nul || py -m venv .venv
    ) else (
        python -m venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment. Make sure Python 3.12 is installed.
        pause
        exit /b 1
    )
    ".venv\Scripts\python.exe" -m pip install --upgrade pip
    ".venv\Scripts\pip.exe" install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] Failed to install dependencies from requirements.txt.
        pause
        exit /b 1
    )
)

echo [INFO] Starting Discord Music Bot...
".venv\Scripts\python.exe" main.py
if errorlevel 1 (
    echo.
    echo [ERROR] Bot exited with an error. Check the output above or bot.log.
    pause
)
