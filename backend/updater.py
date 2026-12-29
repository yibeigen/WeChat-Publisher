"""
版本检查与更新模块
通过 GitHub Releases API 检查新版本，支持下载更新包到本地
"""

import os
import re
import sys
import html
import json
import time
import platform
import threading
import subprocess
from urllib.parse import urlparse
import requests
from pathlib import Path
from flask import Blueprint, jsonify, request

from backend.config import APP_VERSION, app_dir, get_proxies_dict

updater_bp = Blueprint('updater', __name__)

# 更新检查指向本项目自己的仓库（WeChat-Publisher）
GITHUB_REPO = "yibeigen/WeChat-Publisher"
GITHUB_REPO_URL = f"https://github.com/{GITHUB_REPO}"
GITHUB_RELEASES_URL = f"{GITHUB_REPO_URL}/releases"
GITHUB_API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"

# 检查结果缓存（内存 + 本地文件，30 分钟），避免重启/刷新频繁触发 GitHub API 403/429 限频
_CHECK_CACHE_TTL = 1800
_check_cache = {"ts": 0.0, "payload": None}
_check_lock = threading.Lock()

# 下载域名白名单，防止任意 URL 下载或重定向滥用
_ALLOWED_DOWNLOAD_HOSTS = (
    "github.com",
    "objects.githubusercontent.com",
    "github-releases.githubusercontent.com",
    "release-assets.githubusercontent.com",
)

# 下载状态（进程内单例）
_download_state = {
    "status": "idle",      # idle / downloading / done / error
    "progress": 0,         # 0-100
    "total_size": 0,
    "downloaded": 0,
    "save_path": "",
    "error": "",
}
_download_lock = threading.Lock()


def _compare_versions(current: str, latest: str) -> bool:
    """返回 True 如果 latest 比 current 更新"""
    try:
        cur_parts = [int(x) for x in current.strip().lstrip("v").split('.')]
        lat_parts = [int(x) for x in latest.strip().lstrip("v").split('.')]
        # 补齐长度以实现鲁棒的语义化版本号对比
        max_len = max(len(cur_parts), len(lat_parts))
        cur_parts += [0] * (max_len - len(cur_parts))
        lat_parts += [0] * (max_len - len(lat_parts))
        return lat_parts > cur_parts
    except (ValueError, AttributeError):
        return False


def _get_platform_keyword() -> str:
    """根据当前平台返回对应的 asset 文件名关键词"""
    if sys.platform == "darwin":
        return "macOS"
    elif sys.platform == "win32":
        return "Windows"
    else:
        return "Linux"


def _get_variant_keyword() -> str:
    """根据是否内置浏览器返回 Full / Lite"""
    from backend.runtime import bundled_browsers_available
    return "Full" if bundled_browsers_available() else "Lite"


def _get_arch_keyword() -> str:
    """macOS 需要区分芯片架构，避免 Intel 机器下载到 arm64 的安装包。

    Windows / Linux 只有一个通用包，返回空字符串表示不参与匹配。
    """
    if sys.platform != "darwin":
        return ""
    # 注意：在 Apple Silicon 上通过 Rosetta 运行 Python 时，
    # machine() 可能返回 x86_64，这时下载 x86_64 包反而与当前运行环境一致。
    return "arm64" if platform.machine().lower() in ("arm64", "aarch64") else "x86_64"


def _is_installed_windows() -> bool:
    """判断当前 Windows 程序是否为 Inno Setup 安装版（同目录存在 unins000.exe）"""
    if sys.platform != "win32":
        return False
    try:
        return (app_dir() / "unins000.exe").is_file()
    except Exception:
        return False


def _pick_asset(assets: list, platform_kw: str, variant_kw: str, arch_kw: str) -> tuple[str, int, str]:
    """从 Release 资产里挑出最合适当前平台的那个包，返回 (下载地址, 文件大小, 文件名)。

    打分规则（分数高者胜出）：
        - Windows：兼容 WeChat-Publisher-Setup-*.exe 与 WeChat-Publisher-Windows-Setup-*.exe，
          优先推荐 .exe 安装包（+5），其次包含 Windows 关键词的 .zip 便携包（+1）；
        - macOS / Linux：必须包含平台关键词，变体（Lite/Full）+4，架构 +2，zip +1。
    """
    best_url, best_size, best_name, best_score = "", 0, "", -1
    is_win = platform_kw.lower() == "windows"

    for asset in assets:
        name = str(asset.get("name", "") or "")
        name_l = name.lower()

        if is_win:
            if "macos" in name_l or "linux" in name_l or name_l.endswith(".dmg"):
                continue
            is_setup_exe = name_l.endswith(".exe") and "setup" in name_l
            is_win_named = "windows" in name_l
            if not (is_setup_exe or is_win_named):
                continue

            score = 0
            if is_setup_exe:
                score += 5
            if is_win_named:
                score += 1
            if name_l.endswith(".zip"):
                score += 1
        else:
            if platform_kw not in name:
                continue

            score = 0
            if variant_kw in name:
                score += 4
            if arch_kw and arch_kw in name:
                score += 2
            if name_l.endswith(".zip"):
                score += 1

        if score > best_score:
            best_score = score
            best_url = asset.get("browser_download_url", "")
            best_size = int(asset.get("size", 0) or 0)
            best_name = name

    return best_url, best_size, best_name


def _is_allowed_download_url(url: str) -> bool:
    """仅允许从 GitHub 官方 Release 域名通过 HTTPS 下载"""
    try:
        parsed = urlparse(str(url or "").strip())
        host = (parsed.hostname or "").lower()
        return parsed.scheme == "https" and any(
            host == h or host.endswith("." + h) for h in _ALLOWED_DOWNLOAD_HOSTS
        )
    except Exception:
        return False


def _sanitize_filename(url: str) -> str:
    """从 URL 安全提取文件名，防止路径穿越"""
    raw = Path(urlparse(url).path).name or "update.zip"
    clean = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw).strip(" .")
    return clean or "update.zip"


def _updates_dir() -> Path:
    """更新包下载目录"""
    d = app_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _cache_file() -> Path:
    return _updates_dir() / "_check_cache.json"


def _load_disk_cache() -> tuple[float, dict | None]:
    try:
        p = _cache_file()
        if not p.is_file():
            return 0.0, None
        data = json.loads(p.read_text(encoding="utf-8"))
        ts = float(data.get("ts", 0) or 0)
        payload = data.get("payload")
        if isinstance(payload, dict) and payload.get("latest_version"):
            return ts, payload
    except Exception:
        pass
    return 0.0, None


def _save_disk_cache(ts: float, payload: dict) -> None:
    try:
        _cache_file().write_text(
            json.dumps({"ts": ts, "payload": payload}, ensure_ascii=False),
            encoding="utf-8",
        )
    except Exception:
        pass


def _parse_size_text(size_text: str) -> int:
    """把 GitHub expanded_assets 里的 '44.6 MB' 转为字节数（估算）"""
    m = re.search(r"([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB)", size_text or "", re.I)
    if not m:
        return 0
    val = float(m.group(1))
    unit = m.group(2).upper()
    mult = {"B": 1, "KB": 1024, "MB": 1024 ** 2, "GB": 1024 ** 3}.get(unit, 1)
    return int(val * mult)


def _fetch_assets_from_expanded_html(raw_tag: str, proxies: dict | None) -> list[dict]:
    """不走 REST API，直接抓取 GitHub releases/expanded_assets/<tag> 片段解析真实安装包列表"""
    url = f"{GITHUB_RELEASES_URL}/expanded_assets/{raw_tag}"
    try:
        resp = requests.get(
            url,
            timeout=10,
            proxies=proxies,
            headers={"User-Agent": f"wechat-mp-tools/{APP_VERSION}"},
        )
        if resp.status_code != 200:
            return []
        text = resp.text or ""
        assets = []
        seen = set()
        # 按 <li> 分段抓取每个资产的下载链接与体积
        blocks = re.split(r"<li\b[^>]*>", text)
        for block in blocks:
            m = re.search(
                r'href="(/[^"]+/releases/download/[^"]+)"',
                block,
            )
            if not m:
                continue
            rel_path = html.unescape(m.group(1))
            if rel_path in seen:
                continue
            seen.add(rel_path)
            name = Path(urlparse(rel_path).path).name
            if not name:
                continue
            size_m = re.search(r">([0-9]+(?:\.[0-9]+)?\s*(?:B|KB|MB|GB))<", block, re.I)
            size_bytes = _parse_size_text(size_m.group(1)) if size_m else 0
            assets.append({
                "name": name,
                "size": size_bytes,
                "browser_download_url": f"https://github.com{rel_path}",
            })
        return assets
    except Exception:
        return []


def _enrich_payload(payload: dict) -> dict:
    """补充当前客户端平台与安装形态信息（不缓存，每次实时返回）"""
    return {
        **payload,
        "current_version": APP_VERSION,
        "platform": _get_platform_keyword(),
        "is_installed": _is_installed_windows(),
        "has_update": _compare_versions(APP_VERSION, str(payload.get("latest_version", "") or "")),
    }


@updater_bp.route('/api/version/info', methods=['GET'])
def version_info():
    """本地版本信息（不请求 GitHub，瞬时返回）"""
    return jsonify({
        "current_version": APP_VERSION,
        "platform": _get_platform_keyword(),
        "is_installed": _is_installed_windows(),
        "repo_url": GITHUB_REPO_URL,
        "releases_url": GITHUB_RELEASES_URL,
    })


def _fallback_latest_from_redirect(proxies: dict | None) -> dict | None:
    """GitHub API 被限流 (403/429) 时的兜底：
    1) 访问 releases/latest 解析 302 Location 拿到最新 tag；
    2) 访问 expanded_assets/<tag> 网页接口（不吃 REST API 限流）解析真实安装包。
    """
    try:
        resp = requests.get(
            f"{GITHUB_RELEASES_URL}/latest",
            timeout=8,
            allow_redirects=False,
            proxies=proxies,
            headers={"User-Agent": f"wechat-mp-tools/{APP_VERSION}"},
        )
        loc = resp.headers.get("Location", "")
        m = re.search(r"/releases/tag/([^/?#]+)", loc)
        if not m:
            return None
        raw_tag = m.group(1).strip()
        tag = raw_tag.lstrip("v").strip()

        assets = _fetch_assets_from_expanded_html(raw_tag, proxies)
        platform_kw = _get_platform_keyword()
        variant_kw = _get_variant_keyword()
        arch_kw = _get_arch_keyword()
        download_url, asset_size, asset_name = _pick_asset(
            assets, platform_kw, variant_kw, arch_kw
        )

        notes = (
            "（GitHub API 当前限流，已自动获取到安装包，可直接点击下方「下载更新包」；完整更新日志请点击「前往 GitHub ↗」查看。）"
            if download_url
            else "（GitHub API 当前限流，仅获取到最新版本号，请点击「前往 GitHub ↗」查看更新日志并下载安装包。）"
        )
        return {
            "has_update": _compare_versions(APP_VERSION, tag),
            "current_version": APP_VERSION,
            "latest_version": tag,
            "release_url": loc if loc.startswith("http") else f"https://github.com{loc}",
            "releases_url": GITHUB_RELEASES_URL,
            "download_url": download_url,
            "asset_name": asset_name,
            "asset_size": asset_size,
            "release_notes": notes,
            "published_at": "",
            "fallback": True,
        }
    except Exception:
        return None


@updater_bp.route('/api/version/check', methods=['GET'])
def check_update():
    """检查是否有新版本（默认 30 分钟内存+文件缓存，传 ?force=1 可强制刷新）"""
    force = request.args.get("force", "").strip().lower() in ("1", "true", "yes")
    now = time.time()

    if not force:
        with _check_lock:
            cached = _check_cache.get("payload")
            cached_ts = _check_cache.get("ts", 0.0)
            if not cached:
                cached_ts, cached = _load_disk_cache()
                if cached:
                    _check_cache["ts"] = cached_ts
                    _check_cache["payload"] = cached
            if cached and (now - cached_ts) < _CHECK_CACHE_TTL:
                return jsonify({**_enrich_payload(cached), "cached": True})

    proxies = get_proxies_dict()
    try:
        headers = {
            "Accept": "application/vnd.github.v3+json",
            "User-Agent": f"wechat-mp-tools/{APP_VERSION}"
        }
        resp = requests.get(GITHUB_API_URL, timeout=10, headers=headers, proxies=proxies)
        if resp.status_code in (403, 429):
            fallback = _fallback_latest_from_redirect(proxies)
            if fallback:
                with _check_lock:
                    _check_cache["ts"] = now
                    _check_cache["payload"] = fallback
                    _save_disk_cache(now, fallback)
                return jsonify({**_enrich_payload(fallback), "cached": False})
        resp.raise_for_status()
        data = resp.json()

        tag = data.get("tag_name", "").lstrip("v").strip()
        has_update = _compare_versions(APP_VERSION, tag)

        # 匹配当前平台的下载链接（Windows 优先 Setup.exe，macOS 按 变体 + 架构 打分）
        platform_kw = _get_platform_keyword()
        variant_kw = _get_variant_keyword()
        arch_kw = _get_arch_keyword()
        download_url, asset_size, asset_name = _pick_asset(
            data.get("assets", []), platform_kw, variant_kw, arch_kw
        )

        payload = {
            "has_update": has_update,
            "current_version": APP_VERSION,
            "latest_version": tag,
            "release_url": data.get("html_url", "") or GITHUB_RELEASES_URL,
            "releases_url": GITHUB_RELEASES_URL,
            "download_url": download_url,
            "asset_name": asset_name,
            "asset_size": asset_size,
            "release_notes": data.get("body", ""),
            "published_at": data.get("published_at", ""),
        }
        with _check_lock:
            _check_cache["ts"] = now
            _check_cache["payload"] = payload
            _save_disk_cache(now, payload)

        return jsonify({**_enrich_payload(payload), "cached": False})

    except requests.RequestException as e:
        error_msg = f"检查更新失败：{str(e)}"
        if e.response is not None:
            if e.response.status_code in (403, 429):
                error_msg = "GitHub API 访问过于频繁或被限流 (403/429)，请稍后再试或直接打开 GitHub Release 页面查看。"
            elif e.response.status_code == 404:
                error_msg = "暂未找到已发布的 Release 版本。"

        return jsonify({
            "has_update": False,
            "current_version": APP_VERSION,
            "latest_version": APP_VERSION,
            "releases_url": GITHUB_RELEASES_URL,
            "error": error_msg,
        })


@updater_bp.route('/api/version/download', methods=['POST'])
def start_download():
    """开始下载更新包（仅允许 GitHub 官方 HTTPS 下载地址）"""
    global _download_state

    with _download_lock:
        if _download_state["status"] == "downloading":
            return jsonify({"error": "已有下载任务进行中"}), 400

    body = request.get_json() or {}
    url = str(body.get("url", "")).strip()
    if not url:
        return jsonify({"error": "缺少下载地址"}), 400
    if not _is_allowed_download_url(url):
        return jsonify({"error": "仅允许从 GitHub 官方 Release 域名下载更新包"}), 400

    filename = _sanitize_filename(url)
    save_path = str(_updates_dir() / filename)

    with _download_lock:
        _download_state = {
            "status": "downloading",
            "progress": 0,
            "total_size": 0,
            "downloaded": 0,
            "save_path": save_path,
            "error": "",
        }

    def _do_download():
        global _download_state
        try:
            resp = requests.get(url, stream=True, timeout=300, proxies=get_proxies_dict())
            resp.raise_for_status()
            total = int(resp.headers.get("content-length", 0))

            with _download_lock:
                _download_state["total_size"] = total

            downloaded = 0
            with open(save_path, "wb") as f:
                for chunk in resp.iter_content(chunk_size=8192):
                    if chunk:
                        f.write(chunk)
                        downloaded += len(chunk)
                        pct = int(downloaded * 100 / total) if total else 0
                        with _download_lock:
                            _download_state["downloaded"] = downloaded
                            _download_state["progress"] = pct

            with _download_lock:
                _download_state["status"] = "done"
                _download_state["progress"] = 100

        except Exception as e:
            with _download_lock:
                _download_state["status"] = "error"
                _download_state["error"] = str(e)

    threading.Thread(target=_do_download, daemon=True).start()
    return jsonify({"success": True, "save_path": save_path})


@updater_bp.route('/api/version/download-progress', methods=['GET'])
def download_progress():
    """获取下载进度"""
    with _download_lock:
        return jsonify(dict(_download_state))


@updater_bp.route('/api/version/open-update-folder', methods=['POST'])
def open_update_folder():
    """打开更新包所在目录"""
    folder = str(_updates_dir())

    # 如果有已下载的文件，打开文件所在目录
    with _download_lock:
        save_path = _download_state.get("save_path", "")

    if save_path and os.path.isfile(save_path):
        folder = os.path.dirname(save_path)

    if sys.platform == "darwin":
        subprocess.run(["open", folder], check=False)
    elif sys.platform == "win32":
        os.startfile(folder)
    else:
        subprocess.run(["xdg-open", folder], check=False)

    return jsonify({"success": True, "path": folder})


@updater_bp.route('/api/version/launch-installer', methods=['POST'])
def launch_installer():
    """启动刚刚下载到 updates/ 目录下的 Windows 安装包（.exe）"""
    if sys.platform != "win32":
        return jsonify({"error": "仅支持在 Windows 下直接运行安装包"}), 400

    with _download_lock:
        status = _download_state.get("status", "")
        save_path = _download_state.get("save_path", "")

    if status != "done" or not save_path:
        return jsonify({"error": "尚未完成安装包下载"}), 400

    try:
        updates_root = _updates_dir().resolve()
        target = Path(save_path).resolve()
        if updates_root not in target.parents or not target.is_file() or target.suffix.lower() != ".exe":
            return jsonify({"error": "安装包路径校验未通过，请打开更新文件夹手动安装"}), 400
    except Exception:
        return jsonify({"error": "安装包路径校验失败"}), 400

    is_installed = _is_installed_windows()
    try:
        creationflags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen([str(target)], close_fds=True, creationflags=creationflags)
    except Exception as e:
        return jsonify({"error": f"启动安装包失败：{e}"}), 500

    # 安装版升级时短暂延迟后优雅退出，避免旧进程占用 WeChat-Publisher.exe 导致覆盖失败
    will_exit = bool(is_installed and getattr(sys, "frozen", False))
    if will_exit:
        def _exit_later():
            time.sleep(1.0)
            os._exit(0)
        threading.Thread(target=_exit_later, daemon=True).start()

    return jsonify({
        "success": True,
        "launched": target.name,
        "is_installed": is_installed,
        "will_exit": will_exit,
    })
