"""
文章下载核心模块
将微信公众号文章离线下载为 HTML + 图片/视频
从 wechat_mp_batch_downloader.py 重构而来
"""

import sys
import os
import re
import json
import shutil
import subprocess
import requests
import logging
from pathlib import Path
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qs, quote, unquote
from html import unescape
from html.parser import HTMLParser

from backend.config import (
    DEFAULT_HEADERS, get_proxies_dict, get_settings, report_proxy_status
)
# 自有导出引擎（WeChat-Publisher）：md/txt/html/pdf/docx 统一由它生成
from backend import own_export

logger = logging.getLogger(__name__)


MPVIDEO_RE = re.compile(r'(?:https?:)?//mpvideo\.qpic\.cn/[^"\'\s<>]+?\.mp4(?:\?[^"\'\s<>]+)?', re.I)


def sanitize(name: str, mx: int = 60) -> str:
    """清理文件名"""
    return re.sub(r'[\\/*?:"<>|]', "_", name.strip())[:mx].rstrip("_") or "article"


class HTMLToMarkdownParser(HTMLParser):
    """将 HTML 解析转换为符合 GitHub Flavored Markdown 规范的文本"""
    def __init__(self, media_map=None, title_to_skip=None):
        super().__init__()
        self.media_map = media_map or {}
        self.title_to_skip = (title_to_skip or "").strip().lower()
        self.pieces = []
        self.list_stack = []
        self.in_pre = False
        self.in_code = False
        self.in_blockquote = False
        self.blockquote_depth = 0
        self.in_table = False
        self.table_data = []
        self.current_row = []
        self.current_cell = []
        self.link_stack = []
        self.bold_depth = 0
        self.italic_depth = 0
        self.strike_depth = 0
        self.heading_level = 0
        self.heading_text = []

    def handle_starttag(self, tag, attrs):
        attr_dict = dict(attrs)
        tag = tag.lower()

        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            self.heading_level = int(tag[1])
            self.heading_text = []
        elif tag == 'p':
            self._ensure_newline(2)
        elif tag == 'br':
            self.pieces.append('\n')
        elif tag == 'hr':
            self._ensure_newline(2)
            self.pieces.append('---\n\n')
        elif tag in ('strong', 'b'):
            if self.bold_depth == 0:
                self.pieces.append('**')
            self.bold_depth += 1
        elif tag in ('em', 'i'):
            if self.italic_depth == 0:
                self.pieces.append('*')
            self.italic_depth += 1
        elif tag in ('del', 's', 'strike'):
            if self.strike_depth == 0:
                self.pieces.append('~~')
            self.strike_depth += 1
        elif tag == 'code':
            if not self.in_pre:
                self.in_code = True
                self.pieces.append('`')
        elif tag == 'pre':
            self._ensure_newline(2)
            self.in_pre = True
            lang = attr_dict.get('data-lang', '') or attr_dict.get('lang', '')
            self.pieces.append(f'```{lang}\n')
        elif tag == 'blockquote':
            self._ensure_newline(2)
            self.blockquote_depth += 1
            self.in_blockquote = True
            self.pieces.append('> ')
        elif tag == 'ul':
            self._ensure_newline(2 if not self.list_stack else 1)
            self.list_stack.append(('ul', 0))
        elif tag == 'ol':
            self._ensure_newline(2 if not self.list_stack else 1)
            self.list_stack.append(('ol', 0))
        elif tag == 'li':
            self._ensure_newline(1)
            indent = '  ' * (len(self.list_stack) - 1) if self.list_stack else ''
            if self.list_stack:
                ltype, count = self.list_stack[-1]
                if ltype == 'ol':
                    count += 1
                    self.list_stack[-1] = (ltype, count)
                    prefix = f'{indent}{count}. '
                else:
                    prefix = f'{indent}- '
            else:
                prefix = '- '
            self.pieces.append(prefix)
        elif tag == 'a':
            href = attr_dict.get('href', '').strip()
            if href and not href.startswith('javascript:') and href != '#':
                self.link_stack.append(href)
                self.pieces.append('[')
            else:
                self.link_stack.append(None)
        elif tag == 'img':
            src = attr_dict.get('src') or attr_dict.get('data-src') or ''
            if src:
                src = src.strip()
                local_src = self.media_map.get(src, src)
                alt = attr_dict.get('alt', '').strip() or attr_dict.get('data-title', '').strip()
                self._ensure_newline(2)
                self.pieces.append(f'![{alt}]({local_src})\n\n')
        elif tag == 'table':
            self._ensure_newline(2)
            self.in_table = True
            self.table_data = []
        elif tag == 'tr':
            if self.in_table:
                self.current_row = []
        elif tag in ('th', 'td'):
            if self.in_table:
                self.current_cell = []

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ('h1', 'h2', 'h3', 'h4', 'h5', 'h6'):
            level = self.heading_level or 1
            text = ''.join(self.heading_text).strip()
            if self.title_to_skip and text.lower() == self.title_to_skip and len(self.pieces) < 5:
                pass
            elif text:
                self._ensure_newline(2)
                self.pieces.append(f"{'#' * level} {text}\n\n")
            self.heading_level = 0
            self.heading_text = []
        elif tag == 'p':
            self._ensure_newline(2)
        elif tag in ('strong', 'b'):
            self.bold_depth = max(0, self.bold_depth - 1)
            if self.bold_depth == 0:
                self.pieces.append('**')
        elif tag in ('em', 'i'):
            self.italic_depth = max(0, self.italic_depth - 1)
            if self.italic_depth == 0:
                self.pieces.append('*')
        elif tag in ('del', 's', 'strike'):
            self.strike_depth = max(0, self.strike_depth - 1)
            if self.strike_depth == 0:
                self.pieces.append('~~')
        elif tag == 'code':
            if not self.in_pre:
                self.pieces.append('`')
                self.in_code = False
        elif tag == 'pre':
            self.pieces.append('\n```\n\n')
            self.in_pre = False
        elif tag == 'blockquote':
            self.blockquote_depth = max(0, self.blockquote_depth - 1)
            if self.blockquote_depth == 0:
                self.in_blockquote = False
            self._ensure_newline(2)
        elif tag in ('ul', 'ol'):
            if self.list_stack:
                self.list_stack.pop()
            self._ensure_newline(2)
        elif tag == 'li':
            self._ensure_newline(1)
        elif tag == 'a':
            if self.link_stack:
                href = self.link_stack.pop()
                if href:
                    self.pieces.append(f']({href})')
        elif tag == 'table':
            if self.in_table:
                self.in_table = False
                self._render_table()
                self._ensure_newline(2)
        elif tag == 'tr':
            if self.in_table and self.current_row is not None:
                self.table_data.append(self.current_row)
                self.current_row = []
        elif tag in ('th', 'td'):
            if self.in_table:
                cell_text = ''.join(self.current_cell).strip().replace('|', '\\|').replace('\n', ' ')
                self.current_row.append(cell_text)
                self.current_cell = []

    def handle_data(self, data):
        if self.in_table and self.current_cell is not None:
            self.current_cell.append(data)
            return
        if self.heading_level > 0:
            self.heading_text.append(data)
            return
        if self.in_pre:
            self.pieces.append(data)
            return

        clean_data = data
        if not self.in_code:
            clean_data = re.sub(r'[ \t]+', ' ', data)

        if self.in_blockquote:
            lines = clean_data.split('\n')
            clean_data = '\n> '.join(lines)

        self.pieces.append(clean_data)

    def _ensure_newline(self, count=1):
        trailing_newlines = 0
        idx = len(self.pieces) - 1
        while idx >= 0:
            text = self.pieces[idx]
            for ch in reversed(text):
                if ch == '\n':
                    trailing_newlines += 1
                elif ch in (' ', '\t', '\r'):
                    continue
                else:
                    idx = -1
                    break
            idx -= 1
        needed = count - trailing_newlines
        if needed > 0:
            self.pieces.append('\n' * needed)

    def _render_table(self):
        if not self.table_data:
            return
        col_count = max(len(row) for row in self.table_data)
        if col_count == 0:
            return
        for row in self.table_data:
            while len(row) < col_count:
                row.append('')

        header = self.table_data[0]
        rows = self.table_data[1:] if len(self.table_data) > 1 else []

        lines = []
        lines.append('| ' + ' | '.join(header) + ' |')
        lines.append('| ' + ' | '.join(['---'] * col_count) + ' |')
        for r in rows:
            lines.append('| ' + ' | '.join(r) + ' |')
        self.pieces.append('\n' + '\n'.join(lines) + '\n\n')

    def get_markdown(self):
        md = ''.join(self.pieces)
        md = unescape(md)
        raw_lines = md.split('\n')
        clean_lines = []
        in_code_block = False
        for line in raw_lines:
            if line.strip().startswith('```'):
                in_code_block = not in_code_block
                clean_lines.append(line.strip())
                continue
            if in_code_block:
                clean_lines.append(line)
            else:
                stripped = line.strip()
                if stripped:
                    if stripped.startswith('>'):
                        quote_content = stripped.lstrip('>').strip()
                        if quote_content:
                            clean_lines.append(f"> {quote_content}")
                    else:
                        leading_spaces = len(line) - len(line.lstrip(' '))
                        indent = ' ' * (leading_spaces if leading_spaces > 1 and stripped.startswith(('-', '*', '1.', '2.', '3.', '4.', '5.', '6.', '7.', '8.', '9.')) else 0)
                        clean_lines.append(indent + stripped)
                elif not clean_lines or clean_lines[-1] != "":
                    clean_lines.append("")
        return '\n'.join(clean_lines).strip()


def html_to_markdown(html_content: str, meta: dict = None, media_map: dict = None) -> str:
    """参考 qiye45/wechatDownload 风格，将文章 HTML 转换为标准美化 Markdown"""
    cleaned = re.sub(r'<script\b[^>]*>([\s\S]*?)</script>', '', html_content, flags=re.I)
    cleaned = re.sub(r'<style\b[^>]*>([\s\S]*?)</style>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<noscript\b[^>]*>([\s\S]*?)</noscript>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<svg\b[^>]*>([\s\S]*?)</svg>', '', cleaned, flags=re.I)
    cleaned = re.sub(r'<div\b[^>]*id="(?:js_pc_qr_code|js_profile_qrcode|js_tags_preview_toast)"[^>]*>[\s\S]*?</div>', '', cleaned, flags=re.I)

    title = (meta.get('title') if meta else '') or ''
    parser = HTMLToMarkdownParser(media_map=media_map, title_to_skip=title)
    parser.feed(cleaned)
    body_md = parser.get_markdown()

    header_parts = []
    if meta:
        cover = meta.get('cover_url') or meta.get('cover')
        if cover:
            local_cover = (media_map or {}).get(cover, cover)
            header_parts.append(f'![cover_image]({local_cover})\n\n')

        if title:
            header_parts.append(f'# {title}\n\n')

        author_info = []
        author = meta.get('author')
        account = meta.get('source') or meta.get('account')
        if author:
            author_info.append(f'作者：{author}')
        if account:
            author_info.append(f'公众号：{account}')
        if author_info:
            header_parts.append('  '.join(author_info) + '\n\n')

        date_info = []
        publish_time = meta.get('publish_time')
        if publish_time:
            try:
                if isinstance(publish_time, (int, float)):
                    dt = datetime.fromtimestamp(publish_time)
                    date_info.append(f"_{dt.strftime('%Y年%m月%d日 %H:%M')}_")
                elif isinstance(publish_time, str):
                    date_info.append(f"_{publish_time}_")
            except Exception:
                pass
        if date_info:
            header_parts.append(' '.join(date_info) + '\n\n')

        if header_parts:
            header_parts.append('---\n\n')

    return ''.join(header_parts) + body_md


def find_chromium_executable() -> str | None:
    """查找系统中可用的 Chrome / Edge / Chromium 可执行文件路径"""
    custom_path = os.environ.get("CHROME_PATH") or os.environ.get("CHROMIUM_PATH")
    if custom_path and Path(custom_path).exists():
        return custom_path

    candidates = []
    if sys.platform == "darwin":
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
            "/Applications/Chromium.app/Contents/MacOS/Chromium",
            "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
            os.path.expanduser("~/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
            os.path.expanduser("~/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
        ]
    elif sys.platform == "win32":
        for base in [os.environ.get("PROGRAMFILES"), os.environ.get("PROGRAMFILES(X86)"), os.environ.get("LOCALAPPDATA")]:
            if base:
                candidates.append(str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
                candidates.append(str(Path(base) / "Microsoft" / "Edge" / "Application" / "msedge.exe"))
    else:
        for name in ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge", "edge"]:
            found = shutil.which(name)
            if found:
                candidates.append(found)

    for p in candidates:
        if p and Path(p).exists() and (os.access(p, os.X_OK) if sys.platform != "win32" else True):
            return p
    return None


def export_html_to_pdf(html_path: Path, pdf_path: Path, title: str = "") -> bool:
    """使用 Headless Chrome 将 HTML 文件转换为 PDF"""
    chrome_exe = find_chromium_executable()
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
        str(html_path)
    ]

    try:
        res = subprocess.run(cmd, capture_output=True, timeout=60)
        return pdf_path.exists() and pdf_path.stat().st_size > 0
    except Exception:
        return False


def clean_html_to_text(html: str) -> str:
    """清理 HTML 并提取出纯文本，排除标签与非必要元素，用于 AI 快速转写"""
    # 先剥离 script 和 style 标签及其内部的内容，避免污染提取出的文本
    html = re.sub(r'<script\b[^>]*>([\s\S]*?)</script>', '', html, flags=re.I)
    html = re.sub(r'<style\b[^>]*>([\s\S]*?)</style>', '', html, flags=re.I)

    # 替换常见换行与段落标签为换行符
    text = re.sub(r'<(p|br|div|h1|h2|h3|h4|h5|h6|li|tr)[^>]*>', '\n', html)
    # 去除所有其他 HTML 标签
    text = re.sub(r'<[^>]+>', '', text)
    # 解码 HTML 实体
    text = unescape(text)
    # 按行拆分，过滤多余空白字符
    lines = [line.strip() for line in text.split('\n')]
    clean_lines = []
    for line in lines:
        if line:
            clean_lines.append(line)
        elif not clean_lines or clean_lines[-1] != "":
            clean_lines.append("")
    return '\n'.join(clean_lines).strip()


def try_extract_gallery_article(raw_html: str) -> str:
    """对于没有 js_content 但有 picture_page_info_list 的画廊/贴图文章，从 JS 变量中提取图片和文字重建 HTML"""
    pos = raw_html.find("picture_page_info_list")
    if pos == -1:
        return None

    # 提取 picture_page_info_list 数组的 JS 源码
    content = raw_html[pos:]
    brackets = 0
    list_str = ""
    started = False
    for char in content:
        if char == '[':
            brackets += 1
            started = True
        elif char == ']':
            brackets -= 1
            if started and brackets == 0:
                list_str += char
                break
        if started:
            list_str += char

    if not list_str:
        return None

    # 从数组中提取每个对象 block {}
    items = []
    item_brackets = 0
    current_item = ""
    item_started = False
    for char in list_str:
        if char == '{':
            if item_brackets == 0:
                item_started = True
            item_brackets += 1
        if item_started:
            current_item += char
        if char == '}':
            item_brackets -= 1
            if item_brackets == 0 and item_started:
                items.append(current_item)
                current_item = ""
                item_started = False

    img_urls = []
    for item in items:
        # 兼容单引号和双引号
        cdn_url_match = re.search(r'cdn_url\s*:\s*["\']([^"\']+)["\']', item)
        if cdn_url_match:
            url = cdn_url_match.group(1)
            # 解密可能存在的 JS 十六进制转义符与特殊编码
            url = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), url)
            url = url.replace('&amp;', '&')
            img_urls.append(url)

    # 提取描述文字 window.desc，使用支持转义引号的安全模式匹配 JS 字符串字面量
    desc_match = re.search(r'window\.desc\s*=\s*"((?:[^"\\]|\\.)*)"', raw_html, re.DOTALL)
    if not desc_match:
        desc_match = re.search(r'window\.desc\s*=\s*\'((?:[^\'\\]|\\.)*)\'', raw_html, re.DOTALL)

    desc_text = ""
    if desc_match:
        raw_desc = desc_match.group(1)
        # 解开转义字符，包含 \xXX, \uXXXX, 常见 JS 控制符
        desc_text = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), raw_desc)
        desc_text = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), desc_text)
        replacements = {
            '\\n': '\n',
            '\\t': '\t',
            '\\r': '\r',
            '\\"': '"',
            "\\'": "'",
            '\\\\': '\\'
        }
        for k, v in replacements.items():
            desc_text = desc_text.replace(k, v)

    if not img_urls and not desc_text:
        return None

    # 重建具有精美外观的画廊/贴图 HTML 正文
    html_parts = []
    html_parts.append('<div class="gallery-images" style="text-align: center; margin-bottom: 20px;">')
    for u in img_urls:
        html_parts.append(f'  <img src="{u}" style="max-width: 100%; height: auto; display: block; margin: 10px auto; border-radius: 8px; box-shadow: 0 4px 12px rgba(0,0,0,0.1);" />')
    html_parts.append('</div>')

    if desc_text:
        html_parts.append('<div class="gallery-desc" style="font-size: 16px; color: #333; line-height: 1.6; background: #f9f9f9; padding: 15px; border-radius: 8px; border-left: 4px solid #07c160; margin-top: 20px;">')
        paragraphs = [p.strip() for p in desc_text.split('\n') if p.strip()]
        for p in paragraphs:
            html_parts.append(f'  <p style="margin: 0 0 10px 0;">{p}</p>')
        html_parts.append('</div>')

    return '\n'.join(html_parts)



def get_ext(url: str) -> str:
    """从 URL 猜测文件扩展名"""
    qs = parse_qs(urlparse(url).query)
    if "wx_fmt" in qs:
        return qs["wx_fmt"][0][:10]
    fn = urlparse(url).path.rsplit("/", 1)[-1].split("?")[0]
    ext = fn.rsplit(".", 1)[-1] if "." in fn else ""
    return ext if 1 <= len(ext) <= 5 else "jpg"


def get_video_ext(url: str) -> str:
    path = urlparse(url).path
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return ext if ext in {"mp4", "m3u8", "mov"} else "mp4"


def normalize_url(url: str) -> str:
    url = (
        unescape(url)
        .replace("\\x26amp;", "&")
        .replace("\\u0026amp;", "&")
        .replace("\\u0026", "&")
        .replace("&amp;", "&")
        .strip()
    )
    if url.startswith("//"):
        return "https:" + url
    return url


def download_resource(url: str, path: Path) -> bool:
    """下载单个资源文件"""
    proxy_url = None
    try:
        proxies = get_proxies_dict()
        if proxies:
            proxy_url = proxies.get("http")
        r = requests.get(
            url,
            headers={
                "Referer": "https://mp.weixin.qq.com/",
                "User-Agent": DEFAULT_HEADERS["User-Agent"],
            },
            proxies=proxies,
            timeout=60,
            stream=True,
        )
        r.raise_for_status()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as f:
            for chunk in r.iter_content(8192):
                f.write(chunk)
        report_proxy_status(proxy_url, success=True)
        return True
    except Exception:
        report_proxy_status(proxy_url, success=False)
        return False


def find_mmbiz_urls(html: str) -> set:
    """查找微信图片 URL"""
    urls = set()
    dec = html.replace("&amp;", "&")
    for m in re.finditer(r'(?:https?:)?//(?:mmbiz|mpvideo)\.qpic\.cn/[^"\'\s<>]+', dec):
        u = m.group()
        if u.startswith("//"):
            u = "https:" + u
        elif not u.startswith("http"):
            u = "https://" + u
        urls.add(u)
    for m in re.finditer(r'%3A%2F%2Fmmbiz\.qpic\.cn%2F[^\'"\\s&%]+', html, re.I):
        d = unquote(m.group()).replace("&amp;", "&")
        if d.startswith("//"):
            d = "https:" + d
        elif not d.startswith("http"):
            d = "https://" + d
        urls.add(d)
    return urls


def replace_variants(html: str, orig: str, local: str) -> str:
    """替换 HTML 中的远程 URL 为本地路径"""
    out = html
    for v in {orig, orig.replace("&", "&amp;")}:
        out = out.replace(f'"{v}"', f'"{local}"')
        out = out.replace(f"'{v}'", f"'{local}'")
        out = out.replace(f"url({v})", f"url({local})")
        out = out.replace(f"url('{v}')", f"url('{local}')")
        out = out.replace(f'url("{v}")', f'url("{local}")')
    if orig.startswith("https:"):
        rel = orig.replace("https:", "", 1)
        out = out.replace(f'"{rel}"', f'"{local}"')
    enc_o = quote(orig, safe="")
    enc_l = quote(local, safe="")
    if enc_o != orig:
        out = out.replace(enc_o, enc_l)
    return out


def _extract_video_iframes(html: str) -> list:
    videos = []
    for match in re.finditer(r'<iframe\b[^>]*class="[^"]*video_iframe[^"]*"[^>]*>', html, re.I):
        iframe = match.group(0)
        vid_match = re.search(r'data-mpvid="([^"]+)"', iframe)
        src_match = re.search(r'data-src="([^"]+)"', iframe)
        cover_match = re.search(r'data-cover="([^"]+)"', iframe)
        if not vid_match and not src_match:
            continue
        vid = vid_match.group(1) if vid_match else ""
        videos.append({
            "vid": vid,
            "iframe": iframe,
            "src": normalize_url(src_match.group(1)) if src_match else "",
            "cover": unquote(cover_match.group(1)).replace("&amp;", "&") if cover_match else "",
            "start": match.start(),
            "end": match.end(),
        })
    return videos


def _extract_video_urls(html: str) -> list:
    decoded = unescape(html).replace("\\/", "/")
    urls = []
    for url in MPVIDEO_RE.findall(decoded):
        url = normalize_url(url).rstrip("\\")
        if url not in urls:
            urls.append(url)
    return urls


def _group_video_urls(urls: list) -> list:
    groups = []
    seen = {}
    for url in urls:
        path = urlparse(url).path
        key = re.sub(r'\.f\d+\.mp4$', '', path, flags=re.I)
        if key not in seen:
            seen[key] = []
            groups.append(seen[key])
        seen[key].append(url)
    return groups


def _choose_video_url(candidates: list) -> str:
    if not candidates:
        return ""
    for marker in (".f10004.", ".f10002.", ".f10104.", ".f10102."):
        for url in candidates:
            if marker in url:
                return url
    return candidates[0]


def strip_weread_template_junk(content_html: str) -> str:
    """【破图+乱码时间戳根治】清除微信读书正文页混进 js_content 的页面级模板元素。

    背景：微信读书 web/mp/content 返回的正文里带着微信文章页的"模板头"——
    账号头像图（导出后必变破图）、公众号名、作者、原始 10 位时间戳（如 1789226596）、
    "原文链接"锚点。这些信息与文章元数据重复，且头像图是惰性加载（无 src），
    导出的 HTML/MD 里就是用户看到的居中破图图标和乱码数字。"""
    if not content_html:
        return content_html
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(content_html, "html.parser")
        junk_selectors = [
            # 微信读书 mpa 模板头区块（装饰性 logo/头像图片集合）
            'section[data-mpa-md-key="article-header"]',
            # 微信文章页元信息条：作者/公众号名/发布时间/原文链接都在这个容器里
            "#meta_content",
            ".rich_media_meta",
            # 单独兜底：防止部分页面没有 meta_content 容器时元信息散落在正文里
            "#js_name",
            "#js_author_name",
            "#publish_time",
            "#activity-name",
            'a#js_source',
            ".original_link_primary",
        ]
        for selector in junk_selectors:
            try:
                for tag in soup.select(selector):
                    tag.decompose()
            except Exception:
                continue
        # "原文链接"文字锚点兜底：模板用纯文字锚点跳原文，正文里不存在
        # 合法的"仅含原文链接四个字"的链接，直接移除防漏网
        for a_tag in soup.find_all("a"):
            if (a_tag.get_text("", strip=True) or "") == "原文链接":
                a_tag.decompose()
        # 无可下载地址的 img 一并移除：src 与 data-src 都不是有效 URL 的图
        # 要么是惰性占位要么相对路径（本地化必失败），留在导出文件里 100% 破图。
        # 注意必须同时看 data-src：微信正文的图常常只有 data-src（懒加载），
        # 只看 src 会把待下载的正常图误删。
        for img in soup.find_all("img"):
            candidates = [(img.get("src") or "").strip(), (img.get("data-src") or "").strip()]
            has_downloadable = any(u.startswith(("http://", "https://", "data:", "media/")) for u in candidates if u)
            if not has_downloadable:
                img.decompose()
        return str(soup)
    except Exception:
        # 清洗失败不影响主流程，返回原内容
        return content_html


def extract_article_content(raw_html: str) -> str:
    marker = 'id="js_content"'
    marker_pos = raw_html.find(marker)
    if marker_pos < 0:
        gallery_html = try_extract_gallery_article(raw_html)
        return gallery_html or raw_html

    start_tag_begin = raw_html.rfind("<div", 0, marker_pos)
    start_tag_end = raw_html.find(">", marker_pos)
    if start_tag_begin < 0 or start_tag_end < 0:
        gallery_html = try_extract_gallery_article(raw_html)
        return gallery_html or raw_html

    end_candidates = [
        raw_html.find('id="js_tags_preview_toast"', start_tag_end),
        raw_html.find('id="js_article_bottom_bar"', start_tag_end),
        raw_html.find('id="js_pc_qr_code"', start_tag_end),
    ]
    end_candidates = [pos for pos in end_candidates if pos > start_tag_end]
    end = min(end_candidates) if end_candidates else len(raw_html)

    content = raw_html[start_tag_end + 1:end]
    last_close = content.rfind("</div>")
    if last_close >= 0:
        content = content[:last_close]
    if content.strip():
        return content

    gallery_html = try_extract_gallery_article(raw_html)
    return gallery_html or raw_html


def replace_video_iframe(html: str, video: dict, local: str) -> str:
    vid = video.get("vid", "")
    if video.get("iframe") and video["iframe"] in html:
        return html.replace(video["iframe"], local)
    if not vid:
        return html
    pattern = re.compile(
        r'<iframe\b(?=[^>]*class="[^"]*video_iframe[^"]*")(?=[^>]*data-mpvid="' + re.escape(vid) + r'")[^>]*>',
        re.I,
    )
    return pattern.sub(local, html)


_canonical_url_cache = {}


def clean_wechat_article_url(url: str) -> str:
    """清理公众号推文链接，规范化处理以去除引起风控识别的跟踪与环境参数"""
    if not url:
        return ""
    try:
        from urllib.parse import urlparse, parse_qs, urlencode, urlunparse
        parsed = urlparse(url)
        if "mp.weixin.qq.com" not in parsed.netloc:
            return url
        query = parse_qs(parsed.query)
        # 移除容易触发风控检查或重定向验证码的冗余参数
        # 注意：chksm 是微信长链校验摘要，绝对不能移除，否则 100% 触发 wappoc_appmsgcaptcha 验证码拦截
        drop_keys = {
            "scene", "subscene", "sessionid", "sharer_shareid",
            "sharer_sharetime", "key", "pass_ticket", "uin", "devicetype",
            "version", "x5", "src", "asc", "clicktime", "enterid", "rd2exitd",
            "item_show_type", "exportkey"
        }
        clean_q = {k: v for k, v in query.items() if k not in drop_keys}
        fragment = "" if parsed.fragment == "wechat_redirect" else parsed.fragment
        return urlunparse((
            parsed.scheme or "https",
            parsed.netloc,
            parsed.path,
            "",
            urlencode(clean_q, doseq=True, safe="=:/%"),
            fragment
        ))
    except Exception:
        return url


def resolve_canonical_short_url(url: str, review_id: str = "") -> str:
    """将微信长链接或 review_id 解析为免验证码风控的标准短链 (https://mp.weixin.qq.com/s/{short_id})

    【参数错误根治】微信读书 reviewId 尾段里的 "~" 实为短链 id 中 "_" 的转义
    （weread 内部分隔符方案），原样拼接必报"参数错误"。所有短链统一经
    normalize_wechat_short_id 还原后再返回。"""
    if not url:
        return ""
    if "/s/" in url and "__biz=" not in url:
        # 已经是短链形态：规范化尾段后返回（含 ~ 的旧链接就此修复）
        try:
            head, tail = url.rsplit("/s/", 1)
            fixed_tail = tail.replace("~", "_")
            return f"{head}/s/{fixed_tail}" if fixed_tail != tail else url
        except Exception:
            return url

    cache_key = f"{url}::{review_id}"
    if cache_key in _canonical_url_cache:
        return _canonical_url_cache[cache_key]

    # 1. 若 review_id 存在且包含下划线，提取其末尾的 short_id
    if review_id and "_" in review_id:
        sid = review_id.split("_")[-1].replace("~", "_")
        if len(sid) >= 15:
            res = f"https://mp.weixin.qq.com/s/{sid}"
            _canonical_url_cache[cache_key] = res
            return res

    # 2. 调用微信读书接口通过 URL 查询 reviewId
    try:
        from backend.account_pool import borrow_weread_session, get_weread_session
        acc_id, vid, tok, h = borrow_weread_session()
        s = get_weread_session()
        res = s.post("https://i.weread.qq.com/mp/getreviewid", json={"urls": [url]}, headers=h, timeout=6).json()
        for item in res.get("reviewIds", []):
            rid = item.get("reviewId", "")
            if rid and "_" in rid:
                sid = rid.split("_")[-1].replace("~", "_")
                if len(sid) >= 15:
                    resolved = f"https://mp.weixin.qq.com/s/{sid}"
                    _canonical_url_cache[cache_key] = resolved
                    return resolved
    except Exception as e:
        logger.debug(f"[ShortURL] 解析推文短链异常: {e}")

    _canonical_url_cache[cache_key] = url
    return url


def get_wechat_mobile_headers() -> dict:
    """生成真实的移动端微信客户端 (XWEB / MMWEBSDK) 请求头，避免触发桌面端反爬策略"""
    import random
    versions = [
        ("8.0.48.2580", "122.0.6261.119", "XWEB/1220133 MMWEBSDK/20240404"),
        ("8.0.49.2600", "126.0.6478.122", "XWEB/1260079 MMWEBSDK/20240501"),
        ("8.0.50.2620", "126.0.6478.182", "XWEB/1260121 MMWEBSDK/20240601"),
    ]
    ver, chrome_ver, mmweb = random.choice(versions)
    ua = (
        f"Mozilla/5.0 (Linux; Android 14; Mobile; SM-S9280 Build/UP1A.231005.007; wv) "
        f"AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/{chrome_ver} Mobile Safari/537.36 "
        f"{mmweb} MMWEBID/1000 MicroMessenger/{ver} NetType/WIFI Language/zh_CN ABI/arm64"
    )
    return {
        "User-Agent": ua,
        "X-Requested-With": "com.tencent.mm",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        "Accept-Encoding": "gzip, deflate",
        "Referer": "https://mp.weixin.qq.com/",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "same-origin",
        "Upgrade-Insecure-Requests": "1",
    }


def check_wechat_risk_control(html: str, final_url: str = "") -> tuple[bool, str]:
    """检测页面是否为微信风控页、验证码或异常拦截页，并返回具体原因"""
    if not html:
        return True, "页面内容为空"
    if 'wappoc_appmsgcaptcha' in (final_url or "") or 'wappoc_appmsgcaptcha' in html:
        return True, "微信验证码拦截 (wappoc_appmsgcaptcha)"
    if "当前环境异常，完成验证后即可继续访问" in html:
        return True, "当前环境异常，需完成安全验证"
    # 【页面缺少正文根治】"参数错误"空壳页：短链 id 无效/转义未还原时微信网关
    # 会返回 HTTP 200 + 该空壳页。旧逻辑把它当正常页放行，导致后续
    # "页面缺少正文或未能完整解析"报错，也错过了微信读书正文通道兜底。
    # 现在识别为风控拦截，让抓取流程平滑降级（review_id 直拉通道/无头浏览器）。
    if "参数错误" in html:
        return True, "微信返回参数错误页（短链无效）"
    if "未知错误，请稍后再试" in html:
        return True, "未知错误，请稍后再试"
    if "你暂无权限查看此页面内容" in html:
        return True, "你暂无权限查看此页面内容"
    if "操作频繁，请稍后再试" in html:
        return True, "操作频繁，请稍后再试"
    return False, ""


def fetch_via_weread_content(review_id: str) -> tuple[str, bool]:
    """【优先通道】通过微信读书官方接口获取文章全文 HTML (腾讯内网，完全规避公众号风控网关)"""
    if not review_id:
        return "", False
    try:
        from backend.account_pool import borrow_weread_session, get_weread_session
        acc_id, vid, tok, h = borrow_weread_session()
        s = get_weread_session()
        web_h = {
            "Cookie": h.get("Cookie", ""),
            "User-Agent": h.get("User-Agent", ""),
            "Referer": "https://weread.qq.com/",
            "Origin": "https://weread.qq.com",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
        resp = s.get(
            "https://weread.qq.com/web/mp/content",
            params={"reviewId": review_id},
            headers=web_h,
            timeout=15,
        )
        if resp.status_code == 200:
            html = resp.text
            if 'id="js_content"' in html or 'class="rich_media_content"' in html:
                return html, True
    except Exception as e:
        logger.debug(f"[WeRead Content] 通过 review_id={review_id} 拉取全文失败: {e}")
    return "", False


def fetch_via_headless_browser(url: str, proxy_url: str = None) -> tuple[str, str]:
    """【兜底通道】当直接 HTTP 请求遭遇风控时，启动无头 Chromium 模拟微信环境加载完整渲染页面"""
    try:
        from playwright.sync_api import sync_playwright
        from backend.runtime import launch_chromium
        headers = get_wechat_mobile_headers()
        ua = headers["User-Agent"]

        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-setuid-sandbox",
        ]
        proxy_config = None
        if proxy_url:
            proxy_config = {"server": proxy_url}

        with sync_playwright() as p:
            browser = launch_chromium(
                p.chromium,
                headless=True,
                args=launch_args,
                proxy=proxy_config,
            )
            try:
                context = browser.new_context(
                    user_agent=ua,
                    viewport={"width": 414, "height": 896},
                    extra_http_headers={"X-Requested-With": "com.tencent.mm"},
                )
                context.add_init_script("Object.defineProperty(navigator, 'webdriver', {get: () => undefined});")
                page = context.new_page()
                page.goto(url, wait_until="domcontentloaded", timeout=25000)

                # 等待正文元素渲染
                try:
                    page.wait_for_selector("#js_content, #js_article, .rich_media_content", timeout=8000)
                except Exception:
                    pass

                # 模拟轻度滚动以触发图片懒加载
                try:
                    page.evaluate("() => window.scrollTo(0, document.body.scrollHeight / 3)")
                    page.wait_for_timeout(600)
                except Exception:
                    pass

                html = page.content()
                is_risk, reason = check_wechat_risk_control(html, page.url)
                if is_risk:
                    return "", f"浏览器渲染仍被风控拦截: {reason}"
                return html, ""
            finally:
                browser.close()
    except Exception as exc:
        return "", f"浏览器兜底抓取异常: {str(exc)}"


def fetch_wechat_article_html(url: str, review_id: str = "") -> tuple[str, str, str]:
    """多级抗风控综合抓取策略 (短链规范化与映射机制)：
    1. 短链规范化转换 (通过 reviewId 或 WeRead 接口将长 __biz 链接映射为免验证码风控的标准短链)
    2. 高仿真移动端微信 HTTP 请求 (携带 X-Requested-With、现代移动端 UA、清洗追踪参数)
    3. WeRead Web 官方接口 (若有 reviewId，尝试拉取全文)
    4. 无头 Chromium 渲染兜底 (当且仅当命中验证码或环境异常时自动接管)

    返回: (raw_html, final_url, error_message)
    """
    clean_orig_url = clean_wechat_article_url(url)
    canonical_short_url = resolve_canonical_short_url(url, review_id=review_id)
    clean_short_url = clean_wechat_article_url(canonical_short_url)

    urls_to_try = []
    if clean_short_url:
        urls_to_try.append(clean_short_url)
    if clean_orig_url and clean_orig_url not in urls_to_try:
        urls_to_try.append(clean_orig_url)

    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None
    http_error = ""
    headers = get_wechat_mobile_headers()

    for target_url in urls_to_try:
        try:
            resp = requests.get(
                target_url,
                headers=headers,
                proxies=proxies,
                timeout=25,
                allow_redirects=True,
            )
            if resp.status_code == 200:
                try:
                    raw_html = resp.content.decode("utf-8")
                except UnicodeDecodeError:
                    try:
                        raw_html = resp.content.decode("gb18030", errors="replace")
                    except Exception:
                        raw_html = resp.content.decode("utf-8", errors="replace")

                final_url = resp.url if hasattr(resp, "url") else target_url
                is_risk, reason = check_wechat_risk_control(raw_html, final_url)
                if not is_risk:
                    report_proxy_status(proxy_url, success=True)
                    return raw_html, final_url, ""
                else:
                    http_error = reason
                    report_proxy_status(proxy_url, success=False)
            else:
                http_error = f"HTTP {resp.status_code}"
                report_proxy_status(proxy_url, success=False)
        except Exception as e:
            http_error = str(e)
            report_proxy_status(proxy_url, success=False)

    # 微信读书官方正文通道
    if review_id:
        html, ok = fetch_via_weread_content(review_id)
        if ok:
            return html, clean_orig_url, ""

    # 无头浏览器渲染兜底
    chosen_url = clean_short_url or clean_orig_url
    logger.info(f"[Fetcher] HTTP 请求受限 ({http_error})，启用无头浏览器仿真兜底: {chosen_url}")
    browser_html, browser_error = fetch_via_headless_browser(chosen_url, proxy_url=proxy_url)
    if browser_html:
        return browser_html, chosen_url, ""

    return "", clean_orig_url, http_error or browser_error or "抓取文章失败"


def _collect_article_files(art_dir: Path, meta: dict) -> dict:
    """
    收集某篇文章目录下已生成的各格式文件路径。

    目录命名规则：art_dir 名即 safe_title，正文文件都在目录内：
      - HTML: {safe_title}.html（图片已本地化的离线版）
      - TXT:  content.txt（纯文本提取）
      - MD:   metadata.json 里记录的 markdown_file（兜底用 glob 找）
      - PDF:  metadata.json 里记录的 pdf_file（兜底用 glob 找）
    """
    files = {}
    safe_name = art_dir.name

    html_path = art_dir / f"{safe_name}.html"
    if html_path.exists():
        files["html"] = str(html_path)

    txt_path = art_dir / "content.txt"
    if txt_path.exists():
        files["txt"] = str(txt_path)

    # Markdown：优先用 metadata 记录的文件名，找不到再 glob（兼容旧数据）
    md_file = meta.get("markdown_file")
    if md_file and (art_dir / md_file).exists():
        files["md"] = str(art_dir / md_file)
    else:
        mds = sorted(art_dir.glob("*.md"))
        if mds:
            files["md"] = str(mds[0])

    pdf_file = meta.get("pdf_file")
    if pdf_file and (art_dir / pdf_file).exists():
        files["pdf"] = str(art_dir / pdf_file)
    else:
        pdfs = sorted(art_dir.glob("*.pdf"))
        if pdfs:
            files["pdf"] = str(pdfs[0])

    # Word（docx）：优先用 metadata 记录的文件名，兜底 glob
    docx_file = meta.get("docx_file")
    if docx_file and (art_dir / docx_file).exists():
        files["docx"] = str(art_dir / docx_file)
    else:
        docxs = sorted(art_dir.glob("*.docx"))
        if docxs:
            files["docx"] = str(docxs[0])

    return files


def article_identity_key(url: str) -> str:
    """生成文章唯一标识（兼容短链 /s/<id> 与长链 /s?__biz=...&mid=...&idx=...）。

    【合集全下成同一篇根治】微信合集长链在 '?' 前全是 'https://mp.weixin.qq.com/s'，
    旧代码用 split('?')[0] 做缓存匹配导致合集第 2~N 篇 100% 命中第 1 篇缓存！
    """
    u = (url or "").strip()
    if not u:
        return ""
    if "/s/" in u:
        sid = u.split("/s/", 1)[1].split("?")[0].split("#")[0].strip("/")
        if sid:
            return "s:" + sid.replace("~", "_")
    from urllib.parse import urlparse, parse_qs
    p = urlparse(u)
    q = parse_qs(p.query)
    biz = (q.get("__biz") or [""])[0]
    mid = (q.get("mid") or [""])[0]
    idx = (q.get("idx") or ["1"])[0]
    if biz and mid:
        return f"l:{biz}:{mid}:{idx}"
    return u.split("?")[0].split("#")[0]


def _find_cached_article(out_dir: Path, clean_url: str, formats=None, image_mode: str = None):
    """
    在输出目录中查找与目标 URL 相同、且格式齐全的已下载文章。

    命中条件：
      1. 某个子目录的 metadata.json 中文章唯一标识与目标一致（兼容短链与 __biz+mid+idx 长链）；
      2. 调用方要求的 formats 都已有对应文件（formats=None 表示不挑剔，有记录即命中）；
      3. 【缩略图无图根治】配图模式一致：缓存里记录的 image_mode 必须与本次请求
         一致。否则用户先用「无图」下载过、再切「缩略图/原图」重新下载时会直接
         命中无图的旧缓存，怎么下载都没有图片。请求 none 时不校验（旧缓存
         有图也不算错）。旧缓存 metadata.json 没有 image_mode 字段时，凡请求
         thumbnail/original 一律视为未命中，强制重新下载补齐图片。

    命中则返回与 download_single_article 相同结构的成功结果（cached=True），
    未命中返回 None，由调用方继续走联网抓取流程。
    """
    try:
        sub_dirs = [d for d in out_dir.iterdir() if d.is_dir()]
    except OSError:
        return None

    # 使用文章唯一标识比较（绝不能用 split("?")[0]，否则所有长链都会坍缩成 /s）
    url_norm = article_identity_key(clean_url)
    if not url_norm:
        return None

    for d in sub_dirs:
        meta_path = d / "metadata.json"
        if not meta_path.exists():
            continue
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        meta_url = article_identity_key(meta.get("url") or "")
        if meta_url != url_norm:
            continue

        files = _collect_article_files(d, meta)

        # 指定了格式集合时，必须全部就位才算缓存命中，否则重新抓补齐
        if formats is not None:
            missing = [f for f in formats if f not in files]
            if missing:
                return None

        # 【缩略图无图根治】配图模式不一致时缓存失效，强制按新模式重新下载
        if image_mode in ("thumbnail", "original"):
            if meta.get("image_mode") != image_mode:
                logger.info("[Cache] 配图模式变更（缓存=%s 请求=%s），重新下载: %s",
                            meta.get("image_mode"), image_mode, d.name)
                return None

        return {
            "success": True,
            "title": meta.get("title") or d.name,
            "author": meta.get("author") or meta.get("source") or "",
            "path": str(d),
            "cover_url": meta.get("cover_url", ""),
            "digest": meta.get("digest", ""),
            "publish_time": meta.get("publish_time", 0),
            "has_markdown": "md" in files,
            "markdown_path": files.get("md", ""),
            "has_pdf": "pdf" in files,
            "pdf_path": files.get("pdf", ""),
            "files": files,
            "cached": True,
        }
    return None


def _emit_progress(progress_cb, stage: str, done: int = 0, total: int = 0, text: str = "") -> None:
    """向调用方汇报单篇下载的阶段进度（progress_cb 为 None 时静默跳过）。

    回调签名：progress_cb({"stage": str, "done": int, "total": int, "text": str})
    任何异常都吞掉——进度上报失败绝不能影响导出本身。
    """
    if not progress_cb:
        return
    try:
        progress_cb({"stage": stage, "done": int(done or 0), "total": int(total or 0), "text": text})
    except Exception:
        pass


def download_single_article(url: str, out_dir: Path, title_hint: str = "", _redirect_depth: int = 0, review_id: str = "",
                            formats=None, use_cache: bool = True, auto_save_images=None, image_mode=None, extra_meta: dict = None,
                            progress_cb=None) -> dict:
    """
    下载单篇文章 (具备三级抗风控抓取能力)

    Args:
        url: 文章 URL
        out_dir: 输出目录
        title_hint: 标题提示（可选）
        _redirect_depth: 内部参数，用于防止"阅读全文"跳转无限递归
        review_id: 微信读书文章 reviewId（可选，优先走免风控接口）
        formats: 需要生成的格式集合，如 {"md","html","txt","pdf","docx"}；None 表示按全局设置全量生成
        use_cache: 是否复用本地已下载的同链接文章（命中且格式齐全时直接返回，不再联网抓取）
        auto_save_images: 旧版配图开关（True=下载 / False=不下载；None=跟随全局），与新 image_mode 兼容
        image_mode: 配图模式三档 "thumbnail"缩略图 / "original"原图 / "none"无图；None=跟随全局设置
        progress_cb: 可选进度回调，签名 progress_cb({"stage","done","total","text"})；
                     阶段依次为 cached / fetch / fetched / images / videos / export / done

    Returns:
        dict: {"success": bool, "title": str, "path": str, "error": str,
               "files": {"md": 路径, "html": 路径, "txt": 路径, "pdf": 路径, "docx": 路径},
               "cached": 是否命中本地缓存}
    """
    MAX_REDIRECT_DEPTH = 3
    settings = get_settings()
    save_images = settings.get("auto_save_images", True)
    save_videos = settings.get("auto_save_videos", True)

    # ── 配图模式归一化 ──
    # 优先级：显式 image_mode > 旧版 auto_save_images > 全局设置
    # 归一化为三档：thumbnail（缩略图，下载后压缩）/ original（原图）/ none（无图，不下载）
    if image_mode in ("thumbnail", "original", "none"):
        eff_image_mode = image_mode
    elif auto_save_images is not None:
        eff_image_mode = "original" if auto_save_images else "none"
    else:
        eff_image_mode = "original" if save_images else "none"
    save_images = eff_image_mode != "none"

    clean_url = clean_wechat_article_url(url)

    # ── 本地缓存复用：同一篇文章已下载过且所需格式齐全时，直接返回已有文件，不再联网抓取 ──
    # 这是单篇重复下载"秒回"的关键，也避免了重复请求触发微信风控
    # 【缩略图无图根治】配图模式一并作为缓存有效性条件，切换模式后强制重新下载
    if use_cache:
        cached = _find_cached_article(Path(out_dir), clean_url, formats, image_mode=eff_image_mode)
        if cached:
            _emit_progress(progress_cb, "cached", text="命中本地缓存，直接复用")
            return cached

    safe_title = sanitize(title_hint) if title_hint else "article"
    art_dir = out_dir / safe_title
    media_dir = art_dir / "media"
    media_dir.mkdir(parents=True, exist_ok=True)

    proxies = get_proxies_dict()
    proxy_url = proxies.get("http") if proxies else None

    _emit_progress(progress_cb, "fetch", text="正在抓取文章正文…")
    raw_html, final_url, fetch_error = fetch_wechat_article_html(clean_url, review_id=review_id)
    if not raw_html:
        return {"success": False, "title": safe_title, "error": fetch_error or "获取页面失败", "is_permanent": False}
    _emit_progress(progress_cb, "fetched", text="正文抓取完成，正在解析内容…")

    # 检测是否为微信屏蔽、删除或出错页面（贴图画廊类型可能不含 js_content/js_article，但含有 picture_page_info_list）
    has_js_content = 'id="js_content"' in raw_html or 'id="js_article"' in raw_html or 'picture_page_info_list' in raw_html

    # 提取标题辅助判断
    title_tag_match = re.search(r'<title>([^<]*)</title>', raw_html, re.I)
    page_title_tag = title_tag_match.group(1).strip() if title_tag_match else ""

    is_error = False
    error_msg = ""
    is_permanent = False

    if not has_js_content:
        if any(kw in raw_html for kw in ["内容已被作者删除", "已被作者删除"]):
            is_error = True
            error_msg = "作者已删除"
            is_permanent = True
        elif any(kw in raw_html for kw in ["该内容暂时无法查看", "此内容因违规无法查看", "此内容无法查看"]):
            is_error = True
            error_msg = "内容已被微信屏蔽"
            is_permanent = True
        elif "链接已过期" in raw_html:
            is_error = True
            error_msg = "链接已过期"
            is_permanent = True
        elif "系统出错" in raw_html:
            is_error = True
            error_msg = "系统出错"
            is_permanent = False
        elif 'id="app"' in raw_html:
            is_error = True
            error_msg = "隐私保护，仅内部分享可见"
            is_permanent = True
        else:
            is_error = True
            error_msg = "页面缺少正文或未能完整解析"
            is_permanent = False

    if not is_error and any(kw in page_title_tag for kw in ["该内容暂时无法查看", "系统出错"]):
        is_error = True
        if "该内容暂时无法查看" in page_title_tag:
            error_msg = "内容已被微信屏蔽"
            is_permanent = True
        else:
            error_msg = "系统出错"
            is_permanent = False

    if is_error:
        report_proxy_status(proxy_url, success=False)
        return {"success": False, "title": safe_title, "error": error_msg, "is_permanent": is_permanent}

    # 检测"阅读全文"跳转类型文章（转载/分享文章，js_content 为空，原文 URL 在 js_share_source 的 data-url 中）
    share_source_match = re.search(r'data-url="([^"]+)"[^>]*id="js_share_source"', raw_html)
    if not share_source_match:
        share_source_match = re.search(r'id="js_share_source"[^>]*data-url="([^"]+)"', raw_html)
    if share_source_match:
        content_check = re.search(r'id="js_content"[^>]*>([\s\S]*?)</div>', raw_html)
        content_is_empty = not content_check or not content_check.group(1).strip()
        if content_is_empty and _redirect_depth < MAX_REDIRECT_DEPTH:
            original_url = unescape(share_source_match.group(1))
            original_url = clean_wechat_article_url(original_url)
            if art_dir.exists():
                shutil.rmtree(art_dir, ignore_errors=True)
            return download_single_article(
                original_url, out_dir, title_hint,
                _redirect_depth=_redirect_depth + 1,
                review_id=review_id,
                formats=formats,
                use_cache=use_cache,
                auto_save_images=auto_save_images,
                image_mode=image_mode,
                extra_meta=extra_meta,
                progress_cb=progress_cb,
            )

    # 提取封面 URL、描述和发布时间
    cover_url = ""
    cover_match = re.search(r'<meta\b[^>]*property="og:image"[^>]*content="([^"]*)"', raw_html)
    if not cover_match:
        cover_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:image"', raw_html)
    if cover_match:
        cover_url = normalize_url(cover_match.group(1))

    digest = ""
    digest_match = re.search(r'<meta\b[^>]*property="og:description"[^>]*content="([^"]*)"', raw_html)
    if not digest_match:
        digest_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:description"', raw_html)
    if digest_match:
        digest = unescape(digest_match.group(1)).strip()
        # 解开可能含有的 JS 十六进制转义符和 unicode 转义符，并替换控制字符
        digest = re.sub(r'\\x([0-9a-fA-F]{2})', lambda m: chr(int(m.group(1), 16)), digest)
        digest = re.sub(r'\\u([0-9a-fA-F]{4})', lambda m: chr(int(m.group(1), 16)), digest)
        replacements = {
            '\\n': '\n',
            '\\t': '\t',
            '\\r': '\r',
            '\\"': '"',
            "\\'": "'",
            '\\\\': '\\'
        }
        for k, v in replacements.items():
            digest = digest.replace(k, v)

    publish_time = 0
    # 提取微信文章中的发布时间戳 ct（忽略 0 等无效占位值）
    ct_match = re.search(r'\bct\s*=\s*["\']?(\d{9,13})["\']?', raw_html)
    if ct_match and int(ct_match.group(1)) > 0:
        ts_val = int(ct_match.group(1))
        publish_time = ts_val // 1000 if ts_val > 100_000_000_000 else ts_val
    else:
        pt_match = re.search(r'\bpublish_time\s*=\s*["\']?(\d{9,13})["\']?', raw_html)
        if pt_match and int(pt_match.group(1)) > 0:
            ts_val = int(pt_match.group(1))
            publish_time = ts_val // 1000 if ts_val > 100_000_000_000 else ts_val

    # HTML 未提取到发布时间时，优先采用列表透传的真实发布时间兜底，最后才回退当前时间
    if publish_time <= 0 and extra_meta and extra_meta.get("publish_time"):
        try:
            ext_ts = int(extra_meta.get("publish_time"))
            if ext_ts > 0:
                publish_time = ext_ts // 1000 if ext_ts > 100_000_000_000 else ext_ts
        except (TypeError, ValueError):
            pass
    if publish_time <= 0:
        publish_time = int(datetime.now(timezone.utc).timestamp())

    # 从 HTML 提取标题，增加多路 Fallback 兜底（属性顺序无关）
    page_title = ""
    title_match = re.search(r'<meta\b[^>]*property="og:title"[^>]*content="([^"]*)"', raw_html)
    if not title_match:
        title_match = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:title"', raw_html)
    if title_match:
        page_title = title_match.group(1).strip()
    if not page_title:
        title_match = re.search(r'window\.title\s*=\s*["\'](.*?)["\']', raw_html)
        if title_match:
            page_title = title_match.group(1).strip()
    if not page_title:
        title_match = re.search(r'<title>([^<]*)</title>', raw_html, re.I)
        if title_match:
            page_title = title_match.group(1).strip()

    if page_title:
        safe_title = sanitize(page_title)
        # 更新目录名，如果冲突则通过递增后缀消解
        new_art_dir = out_dir / safe_title
        if new_art_dir != art_dir:
            counter = 1
            while new_art_dir.exists() and new_art_dir != art_dir:
                new_art_dir = out_dir / f"{safe_title}_{counter}"
                counter += 1

            if new_art_dir != art_dir:
                art_dir.rename(new_art_dir)
                art_dir = new_art_dir
                media_dir = art_dir / "media"
                media_dir.mkdir(parents=True, exist_ok=True)

    # 提取正文区域
    # 【破图+乱码时间戳根治】提取后立即清除微信读书页面混入的模板头
    # （头像图/公众号名/原始时间戳/"原文链接"锚点），避免它们进入导出文件
    content_html = strip_weread_template_junk(extract_article_content(raw_html))
    video_iframes = _extract_video_iframes(raw_html)
    video_urls = _extract_video_urls(raw_html)

    # 下载图片
    url_map = {}
    if save_images:
        img_urls = set()

        # 优先下载封面图
        if cover_url:
            cover_ext = get_ext(cover_url) or "jpg"
            cover_filename = f"cover.{cover_ext}"
            if download_resource(cover_url, media_dir / cover_filename):
                url_map[cover_url] = f"media/{cover_filename}"

        # 仅在文章正文 content_html 内提取图片，避免下载外部页眉、页脚、微信小图标等多余资源
        for m in re.finditer(r'data-src="([^"]*mmbiz[^"]*)"', content_html):
            img_urls.add(normalize_url(m.group(1)))
        for m in re.finditer(r'src="([^"]*mmbiz[^"]*)"', content_html):
            img_urls.add(normalize_url(m.group(1)))

        video_covers = {normalize_url(v["cover"]) for v in video_iframes if v.get("cover")}
        img_urls = {u for u in img_urls if u not in video_covers}

        _img_total = len(img_urls)
        _emit_progress(progress_cb, "images", done=0, total=_img_total, text=f"正在下载图片 0/{_img_total}")
        for i, img_url in enumerate(img_urls, 1):
            if img_url in url_map:
                continue
            _emit_progress(progress_cb, "images", done=i, total=_img_total, text=f"正在下载图片 {i}/{_img_total}")
            ext = get_ext(img_url)
            fname = f"img_{i:03d}.{ext}"
            if download_resource(img_url, media_dir / fname):
                final_rel = f"media/{fname}"
                # 缩略图档：下载成功后就地压缩（等比限宽 + JPEG 优化），显著减小导出体积
                if eff_image_mode == "thumbnail":
                    try:
                        from backend.own_export.image_engine import compress_image_file
                        # 【缩略图破图根治】压缩会把 PNG 等格式转存为 JPG 并删除
                        # 原文件，必须用返回的"最终路径"更新引用，否则正文里
                        # 还指着已删除的旧文件名，导出后就是破图
                        final_path = compress_image_file(media_dir / fname)
                        final_rel = f"media/{final_path.name}"
                    except Exception:
                        pass
                url_map[img_url] = final_rel

    # 下载视频
    if save_videos:
        video_items = []
        used_video_urls = set()
        grouped_urls = _group_video_urls(video_urls)
        for idx, video in enumerate(video_iframes):
            candidates = grouped_urls[idx] if idx < len(grouped_urls) else []
            vid_url = _choose_video_url(candidates)
            if vid_url and vid_url not in used_video_urls:
                video_items.append({**video, "url": vid_url})
                used_video_urls.add(vid_url)

        if not video_items:
            for group in grouped_urls:
                vid_url = _choose_video_url(group)
                if vid_url not in used_video_urls:
                    video_items.append({"vid": "", "iframe": "", "src": "", "cover": "", "url": vid_url})
                    used_video_urls.add(vid_url)

        _vid_total = len(video_items)
        _emit_progress(progress_cb, "videos", done=0, total=_vid_total, text=f"正在下载视频 0/{_vid_total}")
        for i, video in enumerate(video_items, 1):
            vid_url = video["url"]
            _emit_progress(progress_cb, "videos", done=i, total=_vid_total, text=f"正在下载视频 {i}/{_vid_total}")
            ext = get_ext(vid_url) or "mp4"
            ext = get_video_ext(vid_url) if ext == "jpg" else ext
            fname = f"video_{i}.{ext}"
            if download_resource(vid_url, media_dir / fname):
                url_map[vid_url] = f"media/{fname}"
                if video.get("src"):
                    url_map[video["src"]] = f"media/{fname}"
                poster_attr = ""
                if save_images and video.get("cover"):
                    cover_ext = get_ext(video["cover"])
                    cover_name = f"video_cover_{i}.{cover_ext}"
                    if download_resource(video["cover"], media_dir / cover_name):
                        poster_attr = f' poster="media/{cover_name}"'
                        url_map[video["cover"]] = f"media/{cover_name}"
                url_map[f"__video_iframe__{video.get('vid', i)}"] = (
                    video,
                    f'<video controls src="media/{fname}"{poster_attr}></video>',
                )

    # 替换 URL
    localized = content_html
    for orig, local in url_map.items():
        if orig.startswith("__video_iframe__"):
            video, video_tag = local
            localized = replace_video_iframe(localized, video, video_tag)
        else:
            localized = replace_variants(localized, orig, local)
    # 同时处理 data-src -> src 替换
    localized = re.sub(r'data-src="([^"]*)"', r'src="\1"', localized)

    # 原始正文 HTML（data-src 已转为 src），供 data.json 存档使用
    raw_localized = content_html
    raw_localized = re.sub(r'data-src="([^"]*)"', r'src="\1"', raw_localized)

    # 提取公众号 source 名字
    source = ""
    nickname_match = re.search(r'\bnickname\s*=\s*["\']([^"\']+)["\']', raw_html)
    if nickname_match:
        source = unescape(nickname_match.group(1)).strip()
    if not source:
        nickname_match = re.search(r'class="profile_nickname"[^>]*>([^<]+)<', raw_html)
        if nickname_match:
            source = unescape(nickname_match.group(1)).strip()
    if not source:
        nickname_match = re.search(r'id="js_name"[^>]*>([^<]+)<', raw_html)
        if nickname_match:
            source = unescape(nickname_match.group(1)).strip()

    if not source or out_dir.name != "url_download":
        source = out_dir.name

    # 提取作者名字
    author = ""
    author_match = re.search(r'\bauthor\s*=\s*["\']([^"\']+)["\']', raw_html)
    if author_match:
        author = unescape(author_match.group(1)).strip()
    if not author:
        author_match = re.search(r'class="rich_media_meta rich_media_meta_text"[^>]*>([^<]+)<', raw_html)
        if author_match:
            author = unescape(author_match.group(1)).strip()

    new_json_data = {
        "source": source,
        "author": author,
        "title": page_title or safe_title,
        "url": url,
        "cover_url": cover_url,
        "publish_time": publish_time,
        "content": raw_localized,
        # 【合集导出适配】额外保存"图片已本地化为 media/ 相对路径"的正文版本：
        # 合集导出（backend/collection_export）从这里拿正文后可直接把 media/
        # 图片内嵌 base64，合并出单文件自包含的合集，无需联网抓图
        "content_localized": localized,
        # 【合集导出适配】URL → media/ 文件名映射也持久化，
        # 兼容旧版 data.json（只有远程 URL content）时做替换兜底
        "media_url_map": {k: v for k, v in url_map.items() if not k.startswith("__")}
    }
    (art_dir / "data.json").write_text(json.dumps(new_json_data, ensure_ascii=False, indent=2), encoding="utf-8")

    # ── 格式文件生成（WeChat-Publisher 自有导出引擎 backend/own_export/）──
    # md=markdownify 管线 / txt=BeautifulSoup 提取 / html=自有阅读排版
    # pdf=自有排版+浏览器渲染 / docx=出版级 Word 渲染器
    # 调用方 formats=None 时全部生成；否则只生成指定子集
    if formats is None:
        want_formats = None
    else:
        want_formats = {f for f in formats if f in own_export.SUPPORTED_FORMATS}

    export_meta = {
        "title": page_title or safe_title,
        "safe_title": safe_title,
        "author": author,
        "source": source,
        "publish_time": publish_time,
        "url": url,
    }
    if extra_meta:
        for k in ("read_num", "like_num", "looking_num", "comments_num"):
            if extra_meta.get(k):
                export_meta[k] = extra_meta[k]
                new_json_data[k] = extra_meta[k]
    _emit_progress(progress_cb, "export", text="正在生成导出文件…")
    try:
        # 用本地化后的正文 HTML（图片已替换为 media/ 相对路径，随目录离线可用）
        export_files = own_export.export_article_formats(
            content_html=localized,
            meta=export_meta,
            art_dir=art_dir,
            formats=want_formats,
        )
    except Exception as e:
        print(f"[download_single_article] own_export 生成异常: {e}", flush=True)
        export_files = {}

    # 保存元数据
    meta = {
        "title": safe_title,
        "url": url,
        "time": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "publish_time": publish_time,
        "cover_url": cover_url,
        "digest": digest,
        "source": source,
        "author": author,
        "resources_count": len(url_map),
        "videos_count": len(video_iframes),
        "leftover_urls": len(find_mmbiz_urls(localized)),
        "has_clean_text": True,
        "clean_text_file": "content.txt",
        "has_markdown": "md" in export_files,
        "markdown_file": f"{safe_title}.md" if "md" in export_files else "",
        "has_pdf": "pdf" in export_files,
        "pdf_file": f"{safe_title}.pdf" if "pdf" in export_files else "",
        "has_docx": "docx" in export_files,
        "docx_file": f"{safe_title}.docx" if "docx" in export_files else "",
        "has_html": "html" in export_files,
        "image_mode": eff_image_mode,
        "export_engine": "own_export (WeChat-Publisher)",
    }
    (art_dir / "metadata.json").write_text(
        json.dumps(meta, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    _emit_progress(progress_cb, "done", text="导出完成")
    return {
        "success": True,
        "title": safe_title,
        "author": author or source,
        "path": str(art_dir),
        "resources": len(url_map),
        "cover_url": cover_url,
        "digest": digest,
        "publish_time": publish_time,
        "has_markdown": meta["has_markdown"],
        "markdown_path": export_files.get("md", ""),
        "has_pdf": meta["has_pdf"],
        "pdf_path": export_files.get("pdf", ""),
        "has_docx": meta["has_docx"],
        "docx_path": export_files.get("docx", ""),
        # 各格式文件的绝对路径（只包含本次实际生成的），供接口层直接定位文件
        "files": export_files,
        "cached": False,
    }
