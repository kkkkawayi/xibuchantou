@echo off
chcp 65001 >nul
echo LibTV × 西枢词元 一键配置
echo.
set "BASE=%LIBTV_XISHU_BASE%"
if "%BASE%"=="" set "BASE=https://api.xibuchantou.com/market/docs/libtv"
if "%BASE:~-1%"=="/" set "BASE=%BASE:~0,-1%"
set "LIBTV_XISHU_BASE=%BASE%"
powershell -NoProfile -ExecutionPolicy Bypass -Command "irm '%BASE%/setup.ps1' | iex"
echo.
pause
