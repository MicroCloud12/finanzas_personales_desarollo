@echo off
REM Arranca Redis y el worker de Celery para desarrollo, cada uno en su propia ventana.
REM Doble clic y listo; para detenerlos cierra sus ventanas (o Ctrl+C en cada una).
REM Redis portable para Windows (Redis 5, de github.com/tporadowski/redis) vive en la carpeta "redis"
REM junto a este archivo; si no esta, el script ofrece descargarlo. Esa carpeta no se sube al repo.
setlocal
cd /d "%~dp0"

set "REDIS_DIR=%~dp0redis"
set "REDIS_EXE=%REDIS_DIR%\redis-server.exe"
set "REDIS_CLI=%REDIS_DIR%\redis-cli.exe"
set "REDIS_PUERTO=6379"
set "REDIS_ZIP_URL=https://github.com/tporadowski/redis/releases/download/v5.0.14.1/Redis-x64-5.0.14.1.zip"
set "CELERY_EXE=%~dp0virtual-enviroment\Scripts\celery.exe"

if not exist "%CELERY_EXE%" (
    echo No encuentro el entorno virtual: falta "%CELERY_EXE%".
    goto :fin_error
)

if exist "%REDIS_EXE%" goto :redis_ok

echo Redis no esta en esta maquina: no existe "%REDIS_EXE%".
echo Se puede descargar la version portable para Windows, unos 12 MB, desde:
echo    %REDIS_ZIP_URL%
echo.
choice /C SN /M "Descargar ahora? [S]i / [N]o"
if errorlevel 2 goto :sin_redis
echo Descargando y descomprimiendo en "%REDIS_DIR%"...
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$ErrorActionPreference='Stop'; $ProgressPreference='SilentlyContinue';" ^
  "[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;" ^
  "$dir='%REDIS_DIR%'; $zip=Join-Path $dir 'redis.zip';" ^
  "New-Item -ItemType Directory -Force $dir | Out-Null;" ^
  "Invoke-WebRequest -Uri '%REDIS_ZIP_URL%' -OutFile $zip;" ^
  "Expand-Archive -Path $zip -DestinationPath $dir -Force; Remove-Item $zip;" ^
  "$exe = Get-ChildItem $dir -Recurse -Filter redis-server.exe | Select-Object -First 1;" ^
  "if ($exe -and $exe.DirectoryName -ne $dir) { Move-Item (Join-Path $exe.DirectoryName '*') $dir -Force }"
if not exist "%REDIS_EXE%" (
    echo La descarga no dejo redis-server.exe en "%REDIS_DIR%". Revisa tu conexion e intenta de nuevo.
    goto :fin_error
)
echo Redis descargado.

:redis_ok
"%REDIS_CLI%" -p %REDIS_PUERTO% ping 2>nul | findstr /C:"PONG" >nul
if not errorlevel 1 (
    echo Redis ya estaba corriendo en el puerto %REDIS_PUERTO%.
    goto :celery
)
echo Arrancando Redis en el puerto %REDIS_PUERTO%...
start "Redis (desarrollo)" /D "%REDIS_DIR%" cmd /k ""%REDIS_EXE%" --port %REDIS_PUERTO% --save "" --appendonly no"
set /a intentos=0
:esperar_redis
"%REDIS_CLI%" -p %REDIS_PUERTO% ping 2>nul | findstr /C:"PONG" >nul
if not errorlevel 1 goto :redis_listo
set /a intentos+=1
if %intentos% geq 15 (
    echo Redis no respondio en 15 segundos. Revisa la ventana de Redis para ver el error.
    goto :fin_error
)
ping -n 2 127.0.0.1 >nul
goto :esperar_redis
:redis_listo
echo Redis listo.

:celery
echo Arrancando el worker de Celery...
start "Celery (desarrollo)" /D "%~dp0" cmd /k ""%CELERY_EXE%" -A config worker -l info -P gevent -c 4"
echo.
echo Listo: Redis y Celery corren cada uno en su ventana. Esta ventana se cierra sola en 5 segundos.
ping -n 6 127.0.0.1 >nul
exit /b 0

:sin_redis
echo Sin Redis no puede arrancar Celery. Cuando quieras, vuelve a correr este archivo y acepta la descarga.

:fin_error
echo.
pause
exit /b 1
