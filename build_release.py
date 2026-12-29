"""
博萃 · 微信公众号文章出版归档 — Windows 可执行文件一键打包脚本
基于 PyInstaller 将 Flask 后端、前端资源与必要依赖编译打包为便携式绿色运行包。
"""

import os
import sys
import shutil
import zipfile
from pathlib import Path

if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

import PyInstaller.__main__

def main():
    project_root = Path(__file__).resolve().parent
    dist_dir = project_root / "dist"
    build_dir = project_root / "build"
    app_name = "WeChat-Publisher"
    target_dist_folder = dist_dir / app_name

    print("=" * 60)
    print(f"  [*] 开始打包 {app_name} (Windows 绿色便携版)")
    print("=" * 60)

    # 释放 Windows 下可能残留的文件占用锁
    if sys.platform == "win32":
        try:
            import subprocess
            subprocess.run(["taskkill", "/F", "/IM", f"{app_name}.exe"], capture_output=True)
        except Exception:
            pass

    # 1. 准备参数
    # --onedir 模式对于桌面工具启动更快、防报毒更佳、便于管理数据与驱动
    datas = [
        (str(project_root / "frontend"), "frontend"),
    ]

    # 添加 certifi cacert.pem
    try:
        import certifi
        cacert = certifi.where()
        if os.path.exists(cacert):
            datas.append((cacert, "certifi"))
    except Exception:
        pass

    data_args = []
    for src, dst in datas:
        data_args.extend(["--add-data", f"{src};{dst}"])

    hidden_imports = [
        "jinja2",
        "werkzeug",
        "werkzeug.serving",
        "flask",
        "flask_cors",
        "requests",
        "cryptography",
        "openpyxl",
        "docx",
        "PIL",
        "markdownify",
        "bs4",
        "playwright",
        "backend",
        "backend.runtime",
        "backend.config",
        "backend.auth",
        "backend.accounts",
        "backend.articles",
        "backend.updater",
        "backend.wechat_credential",
        "backend.wechat_auth",
        "backend.wechat_album",
        "backend.account_pool",
        "backend.rss_scheduler",
        "backend.article_importer",
        "backend.downloader",
        "backend.own_export",
        "backend.own_export.brand",
        "backend.own_export.docx_engine",
        "backend.own_export.html_engine",
        "backend.own_export.image_engine",
        "backend.own_export.md_engine",
        "backend.own_export.pdf_engine",
        "backend.own_export.txt_engine",
        "backend.collection_export",
        "backend.collection_export.folder_export",
        "backend.wechat_client",
        "backend.wechat_client.cert_store",
        "backend.wechat_client.profile_ext",
        "backend.wechat_client.proxy_manager",
        "backend.wechat_client.intercept_proxy",
        "backend.wechat_client.sniffer_manager",
        "backend.weread_signer",
    ]

    hidden_args = []
    for h in hidden_imports:
        hidden_args.extend(["--hidden-import", h])

    icon_file = project_root / "logo.ico"
    if not icon_file.exists():
        raise FileNotFoundError(f"未找到应用图标文件: {icon_file}")

    cmd_args = [
        str(project_root / "app.py"),
        "--name", app_name,
        "--onedir",
        "--clean",
        "--noconfirm",
        "--console",  # 保留控制台以便用户查看服务运行状态与访问链接
        "--icon", str(icon_file),
    ] + data_args + hidden_args

    print(f"[*] 执行 PyInstaller 编译...")
    PyInstaller.__main__.run(cmd_args)

    print("\n[*] 正在准备免安装发行包外围文件...")

    # 2. 彻底清理任何第三方驱动或历史辅助二进制（确保 100% 纯自研环境，零外部作者痕迹）
    for remove_target in [
        target_dist_folder / "wechat-mmtls-driver.exe",
        target_dist_folder / "Keyhole-windows-x64.exe",
        target_dist_folder / "_internal" / "bin",
    ]:
        if remove_target.is_file():
            try:
                remove_target.unlink()
            except Exception:
                pass
        elif remove_target.is_dir():
            shutil.rmtree(remove_target, ignore_errors=True)

    # 3. 生成使用说明文本（包含作者 QQ、CSDN 博客、GitHub 等品牌认证信息）
    readme_txt = target_dist_folder / "使用说明.txt"
    readme_content = """============================================================
  博萃 · 微信公众号文章出版归档 (Windows 便携免安装版)
  软件作者：艺杯羹 (@yibeigen)
============================================================

【作者与官方主页】
- 软件作者：艺杯羹
- 联系 QQ ：3057454077
- CSDN 博客：https://blog.csdn.net/qq_46987323?spm=1000.2115.3001.5343
- GitHub 仓库：https://github.com/yibeigen/WeChat-Publisher
- 微信公众号：艺杯羹（微信搜一搜「艺杯羹」）
- 个人站点：https://yibeigen.cn/
- 定制开发 / 全量数据代采 / 工具二开：微信 peace-83（备注：博萃定制）

【快速使用】
1. 双击运行当前目录下的「WeChat-Publisher.exe」或「双击启动.bat」。
2. 程序启动后会自动在您的默认浏览器中打开管理后台：
   默认本地访问地址：http://127.0.0.1:5200
3. 保持控制台黑框在后台运行即可，需要退出时直接关闭控制台或按 Ctrl+C。

【软件授权与激活】
- 本工具为作者个人独立开发与维护，永久免费提供使用。
- 首次使用导出推文功能时需输入授权密钥。
- 激活码获取方式：微信扫码关注公众号【艺杯羹】，后台回复关键词「文章」即可免费获取激活密钥！

【核心功能】
- 微信公众号批量检索、收藏与历史文章列表浏览
- 出版级深度归档（支持导出 HTML / Markdown / TXT / Word / PDF）
- 文章合集批量归档与分类自动化整理
- 自研纯 Python 微信凭证嗅探与文章下载通道
- RSS 自动监控更新与云端调度同步

【文件结构】
- WeChat-Publisher.exe    : 主运行程序
- 双击启动.bat            : 便捷双击启动脚本
- 使用说明.txt            : 本使用指南与作者联系方式
- data/                   : 数据与配置目录（首次运行自动生成）
- data/articles_full/     : 抓取导出的文章本地存储目录

【常见问题】
1. 提示端口被占用？
   可以在命令行以 `WeChat-Publisher.exe --port 5300` 指定新端口启动。
2. 报毒拦截？
   本工具为纯本地开源离线工具，绝不上传私钥和用户凭证。
   若 Windows Defender 拦截，请点击「更多信息」→「仍要运行」。
3. 遇到问题或功能建议？
   欢迎通过 QQ（3057454077）、CSDN 博客或 GitHub Issues 与作者交流反馈！
"""
    readme_txt.write_text(readme_content, encoding="utf-8")
    print(f"  [+] 已生成: {readme_txt.name}")

    # 4. 创建便捷启动批处理（可选）
    start_bat = target_dist_folder / "双击启动.bat"
    start_bat.write_text("@echo off\r\ncd /d \"%~dp0\"\r\nstart WeChat-Publisher.exe\r\n", encoding="ansi")
    print(f"  [+] 已生成: {start_bat.name}")

    # 5. 打包前清理任何开发/测试残留的数据目录与日志文件
    data_in_dist = target_dist_folder / "data"
    if data_in_dist.exists():
        shutil.rmtree(data_in_dist, ignore_errors=True)
    for log_f in target_dist_folder.glob("*.log"):
        try:
            log_f.unlink()
        except Exception:
            pass

    # 6. 打包成 zip 压缩包（版本号从 backend/config.py 读取，与程序内一致）
    import re as _re
    _cfg = (project_root / "backend" / "config.py").read_text(encoding="utf-8")
    _m = _re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', _cfg)
    if not _m:
        raise RuntimeError("未能从 backend/config.py 读取 APP_VERSION")
    app_version = _m.group(1)
    zip_output = dist_dir / f"{app_name}-Windows-v{app_version}.zip"
    print(f"[*] 正在打包生成发布压缩包: {zip_output.name} ...")
    with zipfile.ZipFile(zip_output, "w", zipfile.ZIP_DEFLATED) as zf:
        for file in target_dist_folder.rglob("*"):
            if file.is_file():
                arcname = file.relative_to(dist_dir)
                zf.write(file, arcname)

    zip_size_mb = zip_output.stat().st_size / (1024 * 1024)
    print("=" * 60)
    print(f"  🎉 打包完成！")
    print(f"  📂 绿色程序目录: {target_dist_folder}")
    print(f"  📦 最终发布压缩包: {zip_output} ({zip_size_mb:.1f} MB)")
    print("=" * 60)

if __name__ == "__main__":
    main()
