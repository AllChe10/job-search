@echo off
cd /d "%~dp0"
"%LOCALAPPDATA%\Python\bin\python.exe" search.py >> digest.log 2>&1
