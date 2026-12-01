@echo off
REM Builds a MailDaan Windows installer with the project virtual environment.
REM   build-installer.bat              -> Standard installer (dist\MailDaan-Setup-<version>.exe)
REM   build-installer.bat -Variant offline -> Full Offline installer (dist\MailDaan-Setup-<version>-offline.zip)
setlocal
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0build-installer.ps1" %*
exit /b %ERRORLEVEL%
