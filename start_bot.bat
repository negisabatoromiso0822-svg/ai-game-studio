@echo off
chcp 65001 > nul
title AI Game Studio Discord Bot
cd /d "C:\Users\syou4\ai-game-studio"
echo ============================================
echo  AI Game Studio Discord Bot を起動します...
echo  停止したいときは Ctrl+C またはウィンドウを閉じてください
echo ============================================
".venv\Scripts\python.exe" main.py bot
echo.
echo Bot が終了しました。
pause
