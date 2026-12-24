@echo off
rem Builds the Rust version and puts GlassDock.exe in the main folder, next to "Start GlassDock.pyw".
rem Needs Rust from https://rustup.rs and nothing else:
rem     rustup toolchain install stable-x86_64-pc-windows-gnu --profile minimal
setlocal
cd /d "%~dp0"
set "PATH=%USERPROFILE%\.cargo\bin;%PATH%"
where cargo >nul 2>&1 || (echo Rust is not installed. Get it from https://rustup.rs & exit /b 1)
rem Rust brings its own linker for Windows; use it even when another, older one is installed.
for /f "delims=" %%s in ('rustc --print sysroot') do set "TOOLS=%%s\lib\rustlib\x86_64-pc-windows-gnu\bin\self-contained"
if exist "%TOOLS%" set "PATH=%TOOLS%;%PATH%"
rem Without this, the program would carry the name of your user folder.
set "RUSTFLAGS=--remap-path-prefix=%USERPROFILE%=~"
cargo build --release || exit /b 1
rem A running dock keeps its file in use: move it aside (Windows allows that), and the next start uses the new one.
del /q "..\GlassDock.old.exe" >nul 2>&1
if exist "..\GlassDock.exe" move /y "..\GlassDock.exe" "..\GlassDock.old.exe" >nul
copy /y "target\release\GlassDock.exe" "..\GlassDock.exe" >nul || exit /b 1
del /q "..\GlassDock.old.exe" >nul 2>&1
echo Built GlassDock.exe. Double-click it to start the dock, or to restart it.
