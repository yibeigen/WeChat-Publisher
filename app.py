#!/usr/bin/env python3
"""
微信公众号文章下载管理工具 — 桌面端应用
Flask 后端 + Web 前端

启动方式：
    python3 app.py              # 默认启动（浏览器模式）
    python3 app.py --port 5100  # 指定端口
"""

import os
import sys

if sys.platform == 'win32':
    try:
        sys.stdout.reconfigure(encoding='utf-8', errors='replace')
        sys.stderr.reconfigure(encoding='utf-8', errors='replace')
    except Exception:
        pass

def ensure_virtualenv():
    """检测当前是否运行在虚拟环境 venv312 中。
    如果不是，并且检测到本地存在 venv312，则自动使用 venv312 的 python 解释器重载当前脚本！
    """
    if getattr(sys, 'frozen', False):
        return
    project_root = os.path.dirname(os.path.abspath(__file__))
    if sys.platform == 'win32':
        venv_python = os.path.join(project_root, 'venv312', 'Scripts', 'python.exe')
    else:
        venv_python = os.path.join(project_root, 'venv312', 'bin', 'python')
    if os.path.exists(venv_python):
        current_exe = os.path.abspath(sys.executable)
        target_exe = os.path.abspath(venv_python)
        if current_exe != target_exe:
            print(f"[Env Auto-Switch] 检测到虚拟环境，正在自动切换至: {venv_python}", flush=True)
            args = [venv_python] + sys.argv
            os.execv(venv_python, args)

ensure_virtualenv()

import argparse
import webbrowser
import threading
from pathlib import Path


from flask import Flask, send_from_directory
from flask_cors import CORS

from backend.runtime import configure_runtime, resource_dir

configure_runtime()

from backend.config import ensure_dirs
from backend.auth import auth_bp
from backend.accounts import accounts_bp
from backend.articles import articles_bp
from backend.updater import updater_bp
from backend.wechat_credential import wechat_credential_bp

# ── Flask 应用 ────────────────────────────────────────────
# 注意：本项目已精简为「微信公众号文章出版归档」工具，
# 只注册与微信公众号相关的后端蓝图，其余模块不再挂载。
static_folder_path = resource_dir() / "frontend"

app = Flask(
    __name__,
    static_folder=str(static_folder_path),
    static_url_path="",
)
CORS(app)

# 注册微信公众号相关蓝图
app.register_blueprint(auth_bp)      # 微信读书扫码登录
app.register_blueprint(accounts_bp)  # 公众号搜索、收藏、管理
app.register_blueprint(articles_bp)  # 文章列表、批量下载、RSS Feed
app.register_blueprint(updater_bp)   # 版本更新检查
app.register_blueprint(wechat_credential_bp)  # 微信客户端凭证嗅探（全量通道）


# 账号池旧数据迁移
from backend.account_pool import migrate_legacy_config
migrate_legacy_config()

# 启动 RSS 自动抓取调度器
from backend.rss_scheduler import rss_scheduler
rss_scheduler.start()



# ── 前端路由 ──────────────────────────────────────────────

@app.route("/favicon.ico")
def favicon():
    ico_path = Path(app.static_folder) / "assets" / "favicon.ico"
    if ico_path.exists():
        return send_from_directory(str(ico_path.parent), "favicon.ico", mimetype="image/vnd.microsoft.icon")
    return ("", 204)

@app.route("/")
def serve_index():
    """SPA 主页面
    注意：index.html 必须禁止缓存——它引用 JS/CSS 的 ?v=版本戳，
    若浏览器缓存旧 HTML，就会持续加载旧 JS，导致"改了代码界面没变"
    """
    resp = send_from_directory(app.static_folder, "index.html")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


@app.route("/<path:path>")
def serve_static(path):
    """静态文件"""
    file_path = Path(app.static_folder) / path
    if file_path.exists():
        return send_from_directory(app.static_folder, path)
    # SPA fallback（同样禁止缓存，理由同上）
    resp = send_from_directory(app.static_folder, "index.html")
    resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
    return resp


# ── 应用设置 API ──────────────────────────────────────────

@app.route("/api/settings", methods=["GET"])
def get_settings():
    from backend.config import get_settings as _get
    from flask import jsonify
    return jsonify(_get())


@app.route("/api/settings", methods=["POST"])
def save_settings():
    from backend.config import get_settings as _get, save_settings as _save
    from flask import request, jsonify
    data = request.get_json() or {}
    settings = _get()
    settings.update(data)
    _save(settings)
    return jsonify({"message": "设置已保存"})


# ── 启动 ──────────────────────────────────────────────────

def open_browser(port: int):
    """延迟 1 秒后打开浏览器"""
    import time
    time.sleep(1)
    webbrowser.open(f"http://localhost:{port}")


def main():
    parser = argparse.ArgumentParser(description="博萃 · 微信公众号文章出版归档")
    parser.add_argument("--port", type=int, default=5200, help="服务端口 (默认 5200)")
    parser.add_argument("--host", type=str, default="127.0.0.1", help="监听地址")
    parser.add_argument("--no-browser", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--debug", action="store_true", help="调试模式")
    args = parser.parse_args()

    ensure_dirs()

    print()
    print("=" * 56)
    print("  📚 博萃 · 微信公众号文章出版归档")
    print(f"  🌐 http://{args.host}:{args.port}")
    print("-" * 56)
    print("  👨‍💻 作者：艺杯羹 (@yibeigen)")
    print("  ⭐ GitHub：https://github.com/yibeigen/WeChat-Publisher")
    print("  💬 个人微信：peace-83　｜　公众号：艺杯羹（回复「文章」获取密钥）")
    print("  🛠️ 定制开发 / 全量数据代采 / 工具二开：微信 peace-83（备注：博萃定制）")
    print("-" * 56)
    print("  如果觉得好用，欢迎去 GitHub 点个 Star 支持一下 ^_^")
    print("=" * 56)
    print()

    if not args.no_browser:
        threading.Thread(target=open_browser, args=(args.port,), daemon=True).start()

    # 【结构清理】原本这里包着 try/finally 关停 mitm_proxy（视频号代理），
    # 现在代理相关死代码已整体移除，只剩纯正的 app.run 启动服务
    app.run(
        host=args.host,
        port=args.port,
        debug=args.debug,
        threaded=True,
    )



if __name__ == "__main__":
    main()
