@echo off
setlocal
set "factoryShell=%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe"
if exist "%ProgramFiles%\PowerShell\7\pwsh.exe" set "factoryShell=%ProgramFiles%\PowerShell\7\pwsh.exe"
start "TaleShelfSpeechFactory" /min "%factoryShell%" -NoLogo -NoProfile -NonInteractive -WindowStyle Hidden -ExecutionPolicy RemoteSigned -File "%~dp0launch.ps1"
exit /b %ERRORLEVEL%
