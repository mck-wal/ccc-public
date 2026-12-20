@echo off
setlocal
set "CCC_UNINSTALL_ENTRY=%~dp0Uninstall-CCC.ps1"
cd /d "%TEMP%"
start "CCC Uninstall" "%SystemRoot%\System32\WindowsPowerShell\v1.0\powershell.exe" -NoProfile -Command "try { $ErrorActionPreference='Stop'; & $env:CCC_UNINSTALL_ENTRY -InteractiveShell } catch { Write-Host ('CCC uninstall did not run: ' + $_.Exception.Message); [void](Read-Host 'Press Enter to close'); exit 1 }"
exit /b %ERRORLEVEL%
