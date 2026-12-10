@echo off
cd /d "%~dp0"
python -m pip install -r requirements.txt pyinstaller
python -m PyInstaller --noconfirm --onefile --noconsole --name BzzBzz --icon icon.ico ^
  --add-data "icon.ico;." --add-data "icon512.png;." ^
  --collect-all pyrnnoise --collect-all audiolab --collect-all soxr ^
  --hidden-import pyrnnoise --hidden-import audiolab bzz.py

if not exist "dist\portable" mkdir "dist\portable"
copy /y "dist\BzzBzz.exe" "dist\portable\BzzBzz.exe" >nul
echo portable > "dist\portable\portable.flag"
powershell -NoProfile -Command "Compress-Archive -Path 'dist\portable\*' -DestinationPath 'dist\BzzBzz-Portable-Windows.zip' -Force"

where iscc >nul 2>nul
if %errorlevel%==0 (
  iscc installer.iss
)

echo.
echo Done:
echo   dist\BzzBzz.exe
echo   dist\BzzBzz-Portable-Windows.zip
if exist "dist\BzzBzz-Setup.exe" echo   dist\BzzBzz-Setup.exe
pause
