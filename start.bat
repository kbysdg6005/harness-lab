@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
if not exist .venv (
  echo 初回セットアップ中...
  py -3 -m venv .venv || (echo Python 3.11 以上を入れてください & pause & exit /b 1)
)
rem 毎回 requirements.txt に合わせる（入っていれば数秒で終わる）
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || (echo ライブラリのインストールに失敗しました & pause & exit /b 1)
if not exist .env (
  copy .env.example .env >nul
  echo .env に LLM_API_KEY を書いて保存し、もう一度 start.bat を実行してください
  notepad .env
  exit /b 0
)
.venv\Scripts\python app.py
pause
