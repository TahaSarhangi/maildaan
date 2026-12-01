@echo off
REM Build the MailDaan Windows release (one-folder distribution + ZIP).
REM Uses the project virtual environment so that no unrelated packages from
REM a global Python installation can ever be packaged.
setlocal
cd /d "%~dp0"
set "PY=%~dp0.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [ERROR] The project virtual environment was not found at .venv\.
    echo         Create it with: python -m venv .venv ^&^& .venv\Scripts\python.exe -m pip install -r requirements-build.txt
    goto :error
)

echo [1/3] Installing build requirements...
"%PY%" -m pip install -r requirements-build.txt || goto :error

echo [2/3] Running PyInstaller...
"%PY%" -m PyInstaller --noconfirm --clean maildaan.spec || goto :error

"%PY%" -c "import config; print(config.APP_VERSION)" > "%TEMP%\maildaan-version.txt" 2>nul
set /p VERSION=<"%TEMP%\maildaan-version.txt"

echo [3/3] Creating release ZIP...
powershell -NoProfile -Command "Compress-Archive -Path 'dist\MailDaan' -DestinationPath 'dist\MailDaan-%VERSION%.zip' -Force" || goto :error

echo.
echo Build complete: dist\MailDaan\MailDaan.exe
echo Release ZIP:    dist\MailDaan-%VERSION%.zip
echo Installers:     .\build-installer.ps1 (Standard) and .\build-installer.ps1 -Variant offline (Full Offline)
exit /b 0

:error
echo Build failed.
exit /b 1
