@echo off
setlocal
for %%I in ("%~dp0..") do set "HOME_DIR=%%~fI"
if exist "%HOME_DIR%\lib\legado-cli.jar" (
  set "LIB_DIR=%HOME_DIR%\lib"
) else (
  set "LIB_DIR=%HOME_DIR%\build\install\legado-cli\lib"
)
if not exist "%LIB_DIR%\legado-cli.jar" (
  echo legado-cli.jar not found. Reinstall from a release archive. 1>&2
  exit /b 2
)
if defined LEGADO_JAVA (
  set "JAVA_BIN=%LEGADO_JAVA:"=%"
) else if defined LEGADO_JDK (
  set "JAVA_BIN=%LEGADO_JDK:"=%\bin\java.exe"
) else if defined JAVA_HOME (
  set "JAVA_BIN=%JAVA_HOME:"=%\bin\java.exe"
) else (
  set "JAVA_BIN=java"
)
"%JAVA_BIN%" -Djava.net.useSystemProxies=true -Dfile.encoding=UTF-8 -Dstdout.encoding=UTF-8 -Dstderr.encoding=UTF-8 -Dlegado.home="%HOME_DIR%" -Djava.security.manager=allow -Xmx512m -javaagent:"%LIB_DIR%\legado-cli.jar" -cp "%LIB_DIR%\*" legado.MainKt %*
exit /b %ERRORLEVEL%
