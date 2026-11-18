@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0stop-llm.ps1" %*
