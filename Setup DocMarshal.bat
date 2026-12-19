@echo off
setlocal
set PYTHONPATH=
set VIRTUAL_ENV=
cd /d "%~dp0"

echo Setting up DocMarshal...
python -m venv .venv
if errorlevel 1 goto :error

".venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto :error

".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto :error

if exist "%ProgramFiles%\Tesseract-OCR\tesseract.exe" goto :ocr_ready
if exist "%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe" goto :ocr_ready
choice /C YN /N /M "Install optional Tesseract OCR with Windows Package Manager? [Y/N] "
if errorlevel 2 goto :ocr_ready
winget install --id UB-Mannheim.TesseractOCR --exact
if errorlevel 1 echo OCR was skipped. Searchable PDFs remain available.

:ocr_ready
".venv\Scripts\python.exe" install_desktop_shortcut.py
if errorlevel 1 goto :error

echo.
echo DocMarshal setup completed successfully.
echo Double-click "Launch DocMarshal.bat" or the DocMarshal desktop shortcut to start.
pause
exit /b 0

:error
echo.
echo DocMarshal setup failed. Leave this window open for the error details.
pause
exit /b 1
