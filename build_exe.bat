@echo off
rem Builds dist\GitViz.exe (single file, no console window)
cd /d "%~dp0"
.venv\Scripts\python -m pip install -q pyinstaller
.venv\Scripts\python -m PyInstaller --noconfirm --clean --onefile --windowed --name GitViz --icon assets\gitviz.ico --exclude-module PySide6.QtNetwork --exclude-module PySide6.QtQml --exclude-module PySide6.QtQuick --exclude-module PySide6.QtPdf --exclude-module PySide6.QtSvg --exclude-module tkinter main.py
