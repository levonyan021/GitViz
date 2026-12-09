@echo off
rem Run from source (needs Python). For the standalone app use dist\GitViz.exe
cd /d "%~dp0"
if not exist .venv (python -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt)
start "" .venv\Scripts\pythonw.exe main.py %*
