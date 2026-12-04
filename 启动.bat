@echo off
title 微信公众号文章归档工具
rem ====================================================
rem  一键启动：双击本文件即可运行
rem ====================================================
rem 先切换到本文件所在目录，保证 venv312 与 data 等相对路径都能找到
cd /d "%~dp0"
rem 优先用项目自带 venv312 的 python：系统 PATH 里没装 python 时，直接写 python 会报"不是内部或外部命令"，这正是之前一闪而过的原因
set "PYEXE=venv312\Scripts\python.exe"
if not exist "%PYEXE%" set "PYEXE=python"
rem app.py 自带虚拟环境自动检测；启动约 1 秒后浏览器自动打开，默认端口 5200
"%PYEXE%" app.py
echo.
echo 服务已停止。若上方有红色报错，请截图发给 AI 排查。
pause
