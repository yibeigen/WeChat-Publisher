# -*- coding: utf-8 -*-
"""
PDF 导出引擎（WeChat-Publisher 自有实现）

排版思路与主仓库 pdf_exporter.py 一致：先用自带阅读排版样式生成打印友好的
HTML，再调用系统 Edge/Chrome 无头浏览器渲染为 PDF。
相对路径图片（media/...）随 HTML 文件一起被浏览器加载，无需 Base64 内嵌。
"""
import os
import shutil
import subprocess
from pathlib import Path
from typing import Optional

from .html_engine import build_article_html


def find_system_browser() -> Optional[str]:
    """查找系统中可用的 Chromium 内核浏览器（优先 Edge，其次 Chrome）"""
    candidates = [
        "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\Edge\Application\msedge.exe"),
        r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
        shutil.which("msedge"),
        shutil.which("chrome"),
        shutil.which("google-chrome"),
        shutil.which("chromium"),
        shutil.which("chromium-browser"),
    ]
    for c in candidates:
        if c and Path(c).exists():
            return str(Path(c).resolve())
    return None


# 打印专用样式：A4 边距、纯白去卡片阴影、避免分页截断图片/标题
_PRINT_CSS = """
@page { margin: 15mm 12mm; size: A4; }
body { padding: 0 !important; background: #fff !important; color: rgba(0,0,0,0.9) !important; }
main.wx-article { max-width: 100% !important; padding: 0 !important; margin: 0 auto !important; border-radius: 0 !important; box-shadow: none !important; background: #fff !important; }
img, video { page-break-inside: avoid; break-inside: avoid; }
h1, h2, h3, h4, h5, h6 { page-break-after: avoid; break-after: avoid; }
pre, blockquote, table { page-break-inside: avoid; break-inside: avoid; }
"""


def render_html_to_pdf(html_path: Path, pdf_path: Path, timeout: int = 90) -> bool:
    """调用系统浏览器无头模式把 HTML 渲染为 PDF"""
    chrome_exe = find_system_browser()
    if not chrome_exe:
        return False

    html_path = html_path.resolve()
    pdf_path = pdf_path.resolve()
    pdf_path.parent.mkdir(parents=True, exist_ok=True)

    cmd = [
        chrome_exe,
        "--headless",
        "--disable-gpu",
        "--no-pdf-header-footer",
        "--run-all-compositor-stages-before-draw",
        f"--print-to-pdf={str(pdf_path)}",
        str(html_path),
    ]
    try:
        subprocess.run(cmd, capture_output=True, timeout=timeout)
        return pdf_path.exists() and pdf_path.stat().st_size > 0
    except Exception:
        return False


def save_article_pdf(title: str, meta: dict, content_html: str, out_path: Path) -> bool:
    """单篇 HTML → PDF（先落打印版 HTML 临时文件，再渲染，最后清理）"""
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        # 打印版 HTML：与离线 HTML 同目录保存，保证 media/ 相对路径图片可用
        print_html_path = out_path.with_suffix(".print.html")
        page_html = build_article_html(title, meta, content_html)
        # 在 </head> 前注入打印样式
        page_html = page_html.replace("</head>", f"<style>{_PRINT_CSS}</style></head>")
        print_html_path.write_text(page_html, encoding="utf-8")

        ok = render_html_to_pdf(print_html_path, out_path)

        # 渲染完成后清理打印中间文件
        try:
            if print_html_path.exists():
                print_html_path.unlink()
        except Exception:
            pass
        return ok
    except Exception:
        return False
