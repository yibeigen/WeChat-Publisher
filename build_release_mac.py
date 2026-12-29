"""
博萃 · 微信公众号文章出版归档 — macOS 打包脚本

作用：
    在 macOS 机器上，把 Flask 后端 + 前端静态资源 + Python 依赖，
    用 PyInstaller 打成一个标准的 macOS 应用（WeChat-Publisher.app），
    再额外生成「zip 压缩包」和「dmg 安装镜像」两种分发格式。

为什么必须单独写一个 mac 脚本：
    PyInstaller 不支持跨平台编译——Windows 上只能产出 .exe，
    macOS 的 .app 一定要在 macOS 上构建。所以本脚本会在开头检查系统，
    如果在 Windows 上直接运行，会提示改用 GitHub Actions 云端构建。

用法（在 macOS 终端里）：
    python3 -m pip install -r requirements.txt pyinstaller
    python3 build_release_mac.py

产物（dist 目录下）：
    WeChat-Publisher.app
    WeChat-Publisher-macOS-Lite-<架构>-v<版本>.zip
    WeChat-Publisher-macOS-Lite-<架构>-v<版本>.dmg
    使用说明-Mac.txt
"""

import os
import re
import platform
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# 基础常量：应用名、包标识符
# ---------------------------------------------------------------------------
APP_NAME = "WeChat-Publisher"                       # 可执行文件名 / .app 名
BUNDLE_ID = "com.yibeigen.wechatpublisher"          # macOS 应用唯一标识符
APP_DISPLAY_NAME = "博萃 · 微信公众号文章出版归档"      # 出现在访达/程序坞里的中文名
MIN_MACOS_VERSION = "11.0"                          # 最低支持 macOS 11 (Big Sur)


def ensure_macos() -> None:
    """确认当前系统是 macOS；不是就直接退出，避免生成一个跑不起来的包。"""
    if sys.platform != "darwin":
        print("=" * 60)
        print("  [x] 当前系统不是 macOS，无法产出可用的 .app")
        print("  [i] PyInstaller 不能跨平台编译：macOS 包必须在 macOS 上构建。")
        print("  [i] 请在 macOS 电脑上运行本脚本，或使用仓库里的")
        print("      GitHub Actions 工作流（.github/workflows/build-macos.yml）云端构建。")
        print("=" * 60)
        sys.exit(1)


def read_app_version(project_root: Path) -> str:
    """从 backend/config.py 里读取 APP_VERSION，保证安装包版本号与程序内一致。

    这样做的原因：版本号只维护一处，避免 zip 文件名、Info.plist、
    以及程序内「检查更新」三处版本各写一遍、互相不一致。
    """
    config_text = (project_root / "backend" / "config.py").read_text(encoding="utf-8")
    match = re.search(r'APP_VERSION\s*=\s*["\']([^"\']+)["\']', config_text)
    if not match:
        raise RuntimeError("未能从 backend/config.py 读取 APP_VERSION")
    return match.group(1)


def detect_arch() -> str:
    """返回当前构建机架构，用于区分 Apple Silicon 与 Intel 安装包。"""
    machine = platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


def build_icns(project_root: Path, build_dir: Path):
    """把项目里的 logo.ico 转成 macOS 需要的 .icns 图标。

    macOS 不认 .ico，只认 .icns。转换流程：
        1. 用 Pillow 把 ico 转成一组不同尺寸的 png（含 @2x 高清倍数）；
        2. 用系统自带命令 iconutil 把这组 png 合成一个 .icns 文件。
    如果项目里没有 logo.ico，就返回 None，让 PyInstaller 使用默认图标（不影响打包）。
    """
    ico_path = project_root / "logo.ico"
    if not ico_path.exists():
        print("  [!] 未找到 logo.ico，将使用 PyInstaller 默认图标")
        return None

    try:
        from PIL import Image
    except Exception as exc:
        print(f"  [!] 未安装 Pillow，跳过图标转换: {exc}")
        return None

    iconset_dir = build_dir / "AppIcon.iconset"
    shutil.rmtree(iconset_dir, ignore_errors=True)
    iconset_dir.mkdir(parents=True, exist_ok=True)

    # 源图统一转成 RGBA，避免透明通道丢失导致图标出现黑底
    source = Image.open(ico_path).convert("RGBA")

    # macOS 图标规范要求这些尺寸；每个尺寸再额外生成 2 倍图（Retina 屏用）
    for size in (16, 32, 128, 256, 512):
        source.resize((size, size), Image.LANCZOS).save(iconset_dir / f"icon_{size}x{size}.png")
        source.resize((size * 2, size * 2), Image.LANCZOS).save(
            iconset_dir / f"icon_{size}x{size}@2x.png"
        )

    icns_path = build_dir / "AppIcon.icns"
    subprocess.run(
        ["iconutil", "-c", "icns", str(iconset_dir), "-o", str(icns_path)],
        check=True,
    )
    print(f"  [+] 已生成图标: {icns_path.name}")
    return icns_path


def write_stdout_hook(build_dir: Path) -> Path:
    """生成一个 PyInstaller 运行时钩子，防止「窗口模式」下 print 崩溃。

    背景：macOS 的 .app 通过访达双击启动时没有终端窗口，
    此时 sys.stdout / sys.stderr 可能是 None。
    程序里大量 print(...) 日志一旦写入 None 就会直接抛异常退出，
    所以在程序真正运行前，把空的输出流兜底到 /dev/null。
    """
    hook_path = build_dir / "mac_stdout_hook.py"
    hook_path.write_text(
        "import os\n"
        "import sys\n"
        "\n"
        "# .app 从访达启动时没有终端，输出流可能为 None；兜底到 /dev/null\n"
        "if sys.stdout is None or sys.stderr is None:\n"
        "    _null = open(os.devnull, 'w', encoding='utf-8', errors='ignore')\n"
        "    if sys.stdout is None:\n"
        "        sys.stdout = _null\n"
        "    if sys.stderr is None:\n"
        "        sys.stderr = _null\n",
        encoding="utf-8",
    )
    return hook_path


def patch_info_plist(app_bundle: Path, version: str) -> None:
    """改写 .app 内部的 Info.plist（应用的「身份证」）。

    主要做四件事：
        1. 写入真实版本号（程序内检查更新、访达「显示简介」都会读它）；
        2. 设置中文显示名；
        3. 锁定最低系统版本，避免老系统装了打不开；
        4. 声明支持高分屏，防止界面发虚。
    """
    plist_path = app_bundle / "Contents" / "Info.plist"
    with plist_path.open("rb") as f:
        info = plistlib.load(f)

    info["CFBundleIdentifier"] = BUNDLE_ID
    info["CFBundleName"] = APP_NAME
    info["CFBundleDisplayName"] = APP_DISPLAY_NAME
    info["CFBundleShortVersionString"] = version   # 面向用户的版本号，例如 1.0.2
    info["CFBundleVersion"] = version              # 构建号，这里与版本号保持一致
    info["LSMinimumSystemVersion"] = MIN_MACOS_VERSION
    info["NSHighResolutionCapable"] = True
    info["LSApplicationCategoryType"] = "public.app-category.productivity"

    with plist_path.open("wb") as f:
        plistlib.dump(info, f)


def adhoc_codesign(app_bundle: Path) -> None:
    """对 .app 做 ad-hoc 签名（签名标识用 "-"）。

    为什么必须签：
        Apple Silicon 的 macOS 要求所有可执行文件至少有 ad-hoc 签名，
        否则双击会直接被系统拒绝。我们不是 Apple 开发者，没有正式证书，
        所以用免费的 ad-hoc 签名——它能保证程序能启动，
        但无法通过 Gatekeeper 的「已验证开发者」检查（首次需右键打开）。
    """
    subprocess.run(
        ["codesign", "--force", "--deep", "--sign", "-", str(app_bundle)],
        check=True,
    )
    # 签名后立刻校验，防止包内某个二进制没签上导致运行时闪退
    subprocess.run(
        ["codesign", "--verify", "--deep", "--strict", str(app_bundle)],
        check=True,
    )
    print("  [+] ad-hoc 签名完成并通过校验")


def make_zip(app_bundle: Path, zip_path: Path) -> None:
    """用 ditto 打包 zip。

    为什么不用 Python 的 zipfile：
        zipfile 会丢掉符号链接、文件权限和扩展属性，
        解压后的 .app 可能无法启动；ditto 是 macOS 自带工具，
        能完整保留这些信息（--sequesterRsrc 保留资源分支，--keepParent 保留 .app 外层目录）。
    """
    if zip_path.exists():
        zip_path.unlink()
    subprocess.run(
        ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app_bundle), str(zip_path)],
        check=True,
    )
    print(f"  [+] 已生成 zip: {zip_path.name}")


def make_dmg(app_bundle: Path, dmg_path: Path, staging_dir: Path, readme_path: Path) -> None:
    """把 .app 打成 dmg 安装镜像（打开后把应用拖进 Applications 即可安装）。

    做法：先准备一个「安装舞台」目录，里面放 应用本体 + 使用说明 + Applications 快捷方式，
    再用 hdiutil 把这个目录压成压缩格式(UDZO)的 dmg。
    """
    shutil.rmtree(staging_dir, ignore_errors=True)
    staging_dir.mkdir(parents=True, exist_ok=True)

    # ditto 复制可以保留 .app 内部的符号链接与权限
    subprocess.run(["ditto", str(app_bundle), str(staging_dir / app_bundle.name)], check=True)
    shutil.copy2(readme_path, staging_dir / readme_path.name)

    # 指向 /Applications 的符号链接，用户打开 dmg 后可以直接把 app 拖过去
    applications_link = staging_dir / "Applications"
    if not applications_link.exists():
        os.symlink("/Applications", applications_link)

    if dmg_path.exists():
        dmg_path.unlink()

    subprocess.run(
        [
            "hdiutil", "create",
            "-volname", "WeChat-Publisher",
            "-srcfolder", str(staging_dir),
            "-ov", "-format", "UDZO",
            str(dmg_path),
        ],
        check=True,
    )
    print(f"  [+] 已生成 dmg: {dmg_path.name}")


def write_readme(dist_dir: Path) -> Path:
    """生成 macOS 专用的使用说明（随 zip/dmg 一起分发）。"""
    readme_path = dist_dir / "使用说明-Mac.txt"
    content = """============================================================
  博萃 · 微信公众号文章出版归档 (macOS 版)
  软件作者：艺杯羹 (@yibeigen)
============================================================

【作者与官方主页】
- 软件作者：艺杯羹
- 联系 QQ ：3057454077
- CSDN 博客：https://blog.csdn.net/qq_46987323
- GitHub 仓库：https://github.com/yibeigen/WeChat-Publisher
- 微信公众号：艺杯羹（微信搜一搜「艺杯羹」）
- 个人站点：https://yibeigen.cn/
- 定制开发 / 全量数据代采 / 工具二开：微信 peace-83（备注：博萃定制）

【安装步骤】
1. 双击打开 dmg 镜像，把「WeChat-Publisher.app」拖进「应用程序」文件夹。
   （也可以直接解压 zip，把 app 拖进「应用程序」）
2. 首次启动：在「应用程序」里右键点击 app → 选择「打开」→ 再点一次「打开」。
   原因：本软件未购买 Apple 开发者证书，属于未签名应用，
   系统会拦截「双击直接打开」，右键打开一次后就会被记住。

【如果提示「已损坏，无法打开」】
打开「终端」，执行下面这行命令清除系统隔离标记即可：
    xattr -cr /Applications/WeChat-Publisher.app

【启动与访问】
1. 启动后程序会自动用默认浏览器打开管理后台：
   http://127.0.0.1:5200
2. 如果浏览器没有自动打开，手动访问上面的地址即可。
3. 程序没有主窗口，退出方式：右键点击程序坞（Dock）里的图标 → 退出。
   也可以用「活动监视器」结束 WeChat-Publisher 进程。

【修改端口】
如果 5200 端口被占用，可在终端这样启动：
    /Applications/WeChat-Publisher.app/Contents/MacOS/WeChat-Publisher --port 5300

【数据保存在哪里】
    ~/Library/Application Support/WeChat MP Tools
其中包括配置、账号信息、日志以及导出的文章。卸载应用不会删除该目录。

【导出 PDF 的额外要求】
PDF 导出依赖系统里已安装的浏览器（无头模式调用），请确保安装了：
    - Google Chrome，或
    - Microsoft Edge
未安装时其它格式（HTML / Markdown / TXT / Word）不受影响。

【软件授权与激活】
- 本工具由作者独立开发，永久免费使用。
- 首次使用导出功能需要输入授权密钥。
- 获取方式：微信关注公众号「艺杯羹」，后台回复关键词「文章」即可免费获取。

【核心功能】
- 微信公众号批量检索、收藏与历史文章列表浏览
- 出版级深度归档（HTML / Markdown / TXT / Word / PDF）
- 文章合集批量归档与分类整理
- RSS 自动监控更新与云端调度同步

【常见问题】
1. 双击没反应 / 一闪而过？
   请按上面的「右键 → 打开」方式启动；仍失败时用终端运行
   /Applications/WeChat-Publisher.app/Contents/MacOS/WeChat-Publisher
   查看报错信息，并查看数据目录下的 wechat_mp_tools.log。
2. Apple Silicon 与 Intel 芯片怎么选？
   下载文件名里 arm64 的包给 M 系列芯片（M1/M2/M3/M4），
   x86_64 的包给 Intel 芯片；下载错了会无法启动。
3. 遇到问题或功能建议？
   欢迎通过 QQ（3057454077）、CSDN 博客或 GitHub Issues 反馈。
"""
    readme_path.write_text(content, encoding="utf-8")
    print(f"  [+] 已生成: {readme_path.name}")
    return readme_path


def main() -> None:
    ensure_macos()

    project_root = Path(__file__).resolve().parent
    dist_dir = project_root / "dist"
    build_dir = project_root / "build"
    app_bundle = dist_dir / f"{APP_NAME}.app"

    version = read_app_version(project_root)
    arch = detect_arch()

    print("=" * 60)
    print(f"  [*] 开始打包 {APP_NAME} (macOS {arch} / v{version})")
    print("=" * 60)

    # 0. 检查关键源码/资源是否存在，缺失时给出明确提示（而不是让 PyInstaller 报一堆天书）
    for required in ("app.py", "backend", "frontend"):
        if not (project_root / required).exists():
            raise SystemExit(f"[x] 缺少必要文件/目录: {required}")

    build_dir.mkdir(parents=True, exist_ok=True)

    # 1. 准备 PyInstaller 参数
    import PyInstaller.__main__

    # --add-data 把前端静态资源和证书打包进应用内部；
    # macOS 上的分隔符是冒号 ":"（Windows 是分号 ";"）
    datas = [(str(project_root / "frontend"), "frontend")]

    # 带上 certifi 的根证书，避免某些网络环境下 HTTPS 证书校验失败
    try:
        import certifi
        cacert = certifi.where()
        if os.path.exists(cacert):
            datas.append((cacert, "certifi"))
    except Exception:
        pass

    data_args = []
    for src, dst in datas:
        data_args.extend(["--add-data", f"{src}:{dst}"])

    # 这些模块是「运行时才被 import」或「动态引用」的，PyInstaller 静态分析可能漏掉，
    # 显式声明可以避免打包后出现 ModuleNotFoundError。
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
        "playwright.sync_api",
        "certifi",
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
        # 下面三个模块只在「抓包/代理」相关的函数内部被导入，
        # 属于运行时才用到，显式声明可避免打包后 ImportError
        "backend.wechat_client.proxy_manager",
        "backend.wechat_client.intercept_proxy",
        "backend.wechat_client.sniffer_manager",
        "backend.weread_signer",
    ]
    hidden_args = []
    for module in hidden_imports:
        hidden_args.extend(["--hidden-import", module])

    icon_path = build_icns(project_root, build_dir)
    stdout_hook = write_stdout_hook(build_dir)

    cmd_args = [
        str(project_root / "app.py"),
        "--name", APP_NAME,
        "--onedir",       # 目录模式：启动快、便于排查问题（内部就是 .app 包）
        "--windowed",     # 生成没有终端窗口的 .app（双击即用）
        "--clean",        # 清理上次构建缓存，避免旧文件混入
        "--noconfirm",    # 覆盖已有产物时不再交互提问
        "--osx-bundle-identifier", BUNDLE_ID,
        "--runtime-hook", str(stdout_hook),
        # 排除用不到的 GUI 库，减小体积（本项目只有浏览器界面，没有桌面窗口）
        "--exclude-module", "tkinter",
        # 说明：playwright 的 Chromium 浏览器不打包（体积几百 MB），
        # 运行时通过 backend/runtime.py 的 launch_chromium 调用系统 Chrome/Edge
    ] + data_args + hidden_args

    if icon_path:
        cmd_args.extend(["--icon", str(icon_path)])

    print("[*] 执行 PyInstaller 编译（首次会比较慢，请耐心等待）...")
    PyInstaller.__main__.run(cmd_args)

    if not app_bundle.exists():
        raise SystemExit(f"[x] 构建失败：未找到 {app_bundle}")

    # 2. 清理可能被打包进去的开发残留（本地 data 目录、日志、缓存）
    for leftover in (
        app_bundle / "Contents" / "MacOS" / "data",
        app_bundle / "Contents" / "Frameworks" / "data",
    ):
        if leftover.exists():
            shutil.rmtree(leftover, ignore_errors=True)
    for log_file in app_bundle.rglob("*.log"):
        try:
            log_file.unlink()
        except Exception:
            pass
    for cache_dir in app_bundle.rglob("__pycache__"):
        shutil.rmtree(cache_dir, ignore_errors=True)

    # 3. 改写 Info.plist（版本号、中文名、最低系统版本等）
    patch_info_plist(app_bundle, version)
    print("  [+] Info.plist 已更新")

    # 4. 重新签名（因为上一步修改了包内容，原签名已失效）
    adhoc_codesign(app_bundle)

    # 5. 生成使用说明、zip、dmg
    readme_path = write_readme(dist_dir)

    base_name = f"{APP_NAME}-macOS-Lite-{arch}-v{version}"
    zip_path = dist_dir / f"{base_name}.zip"
    dmg_path = dist_dir / f"{base_name}.dmg"

    make_zip(app_bundle, zip_path)
    make_dmg(app_bundle, dmg_path, build_dir / "dmg-staging", readme_path)

    # 6. 输出结果
    print("=" * 60)
    print("  🎉 macOS 打包完成！")
    print(f"  📂 应用程序: {app_bundle}")
    print(f"  📦 zip 压缩包: {zip_path} ({zip_path.stat().st_size / 1024 / 1024:.1f} MB)")
    print(f"  💿 dmg 安装镜像: {dmg_path} ({dmg_path.stat().st_size / 1024 / 1024:.1f} MB)")
    print("=" * 60)
    print("  提示：本包为 ad-hoc 签名，首次打开请右键 → 打开；")
    print("       若提示「已损坏」，执行 xattr -cr <app 路径> 即可。")
    print("=" * 60)


if __name__ == "__main__":
    main()
