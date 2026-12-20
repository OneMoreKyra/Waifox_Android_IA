@echo off
set JAVA_HOME=C:\Program Files\Java\jdk-21.0.10
set PATH=%JAVA_HOME%\bin;%PATH%
cd /d "%~dp0"
if exist "gradle-dist\gradle-8.7\bin\gradle.bat" (
    call "gradle-dist\gradle-8.7\bin\gradle.bat" %*
) else (
    echo Gradle 8.7 not found. Please run build from Android Studio or download Gradle 8.7.
    exit /b 1
)
