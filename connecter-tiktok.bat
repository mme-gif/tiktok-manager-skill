@echo off
rem Lanceur Windows du skill tiktok-manager : configure l'app TikTok et connecte le compte.
chcp 65001 >nul
set PYTHONUTF8=1
set PYTHONIOENCODING=utf-8
cd /d "%~dp0"
title Connexion TikTok x Claude

set "PY="
where py >nul 2>&1 && set "PY=py -3"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo.
  echo  Python est introuvable. Installe-le depuis python.org en cochant "Add Python to PATH",
  echo  puis relance ce fichier.
  start "" https://www.python.org/downloads/
  pause
  exit /b 1
)

set "T=%PY% tiktok-manager\scripts\tiktok.py"
echo.
echo  ===============================================
echo     Connexion de ton compte TikTok a Claude
echo  ===============================================
echo.

if exist "%USERPROFILE%\.tiktok-manager\config.json" (
  choice /c ON /n /m " Une app TikTok est deja configuree. La remplacer ? [O/N] "
  if errorlevel 2 goto login
)

echo  Copie les identifiants depuis developers.tiktok.com ^> ton app ^> Credentials.
echo  (Clic droit dans cette fenetre pour coller.)
echo.
:askck
set "CK="
set /p "CK= Client key    : "
if "%CK%"=="" goto askck
:askcs
set "CS="
set /p "CS= Client secret : "
if "%CS%"=="" goto askcs
%T% setup --client-key "%CK%" --client-secret "%CS%"
set "CK="
set "CS="
if errorlevel 1 goto fail

:login
echo.
echo  Ton navigateur va s'ouvrir : connecte-toi a TikTok et clique sur "Autoriser".
echo.
%T% auth login
if errorlevel 1 goto fail
echo.
%T% doctor
echo.
echo  Termine ! Tu peux fermer cette fenetre et revenir dans Claude.
pause
exit /b 0

:missing
echo.
echo  Client key ou client secret vide. Relance le fichier.
pause
exit /b 1

:fail
echo.
echo  Une etape a echoue (voir le message ci-dessus). Relance le fichier apres correction.
pause
exit /b 1
