# -*- coding: utf-8 -*-
"""
collection_export.folder_export：合集导出器（总合集 + 分篇独立文章）

结构逻辑 1:1 对齐 E:\\Tools\\Web\\下载各个平台 的 ZipExporter（后端 Python 实现，
支持单文件合集 + 分篇独立文章 + 图片本地化 + 目录索引清单），以文件夹形式输出：

    【{作者}】文章合集_{YYYY-MM-DD}/
    ├── 00_目录与索引清单.md                      （全量目录索引）
    ├── 合并总文档/                               （每种勾选格式一份合并合集）
    │   ├── 【合并合集】{作者}_微信公众号_文章合集.md
    │   ├── 【合并合集】{作者}_微信公众号_离线网页电子书.html
    │   ├── 【合并合集】{作者}_微信公众号_排版打印.pdf        （>80 篇自动分卷）
    │   ├── 【合并合集】{作者}_微信公众号_Word文档.docx       （>80 篇自动分卷）
    │   └── 【合并合集】{作者}_微信公众号_纯文本语料.txt
    ├── 单篇独立文章_Markdown/01_标题.md ...       （勾选 md 时生成）
    ├── 单篇独立文章_HTML/01_标题.html ...         （勾选 html 时生成）
    ├── 单篇独立文章_PDF/01_标题.pdf ...           （勾选 pdf 且 ≤20 篇时生成）
    ├── 单篇独立文章_Word/01_标题.docx ...         （勾选 docx 时生成）
    ├── 单篇独立文章_TXT/01_标题.txt ...           （勾选 txt 时生成）
    ├── images/                                   （共享图片目录 art_N_img_M.ext）
    └── 【{作者}】微信公众号文章合集.xlsx          （文章清单表）

图片引用统一为 ../images/...（所有文档都在一级子目录内），整个文件夹
可随意拷贝、完全离线阅读。图片从各篇 media/ 目录复制改名，零联网。

【例外：导出后 HTML 会被改成"图片内嵌"的自包含版本】
原因：用户经常直接在 ZIP 压缩包里双击 HTML 打开（不解压），或把 HTML 单独拷到别处，
这时 ../images/ 目录并不存在 → 满屏裂图，且微信原文图片没有 alt，浏览器会把
title="null" 显示出来，看起来像"图片全丢了"。所以 HTML 写盘前会把本地图片
替换成 base64 数据 URI（见 _inline_images_into_html），单文件自包含、怎么打开都能看图。
Markdown / Word 仍走 ../images/ 相对引用（它们能正常解析、不需要内嵌）；
PDF 在渲染前也会临时内嵌（见 _render_pdf 的注释：打印临时 HTML 落在 save_dir 根目录，
../images/ 会解析到父目录导致裂图，故渲染时同样要内嵌）。
"""
import base64
import json
import re
import shutil
import time
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from backend.own_export.brand import BRAND_OFFICIAL_ACCOUNT, BRAND_FOOTER_NOTE, BRAND_DISCLAIMER

# 与 ZipExporter 一致的常量
_CURATOR = f"微信公众号【{BRAND_OFFICIAL_ACCOUNT}】"
# PDF/DOCX 智能分卷：篇数超过阈值时每 100 篇拆一卷（防渲染内存溢出）
_VOLUME_CHUNK = 100
_VOLUME_THRESHOLD = 80
# 单篇独立 PDF 上限：超过则只在合并总文档提供（防止数千次浏览器启停），与 ZipExporter 一致
_SINGLE_PDF_MAX = 20

_IMG_EXT_RE = re.compile(r"\.(jpg|jpeg|png|gif|webp|bmp)$", re.IGNORECASE)


def _sanitize_title(name: str, max_len: int = 45) -> str:
    """单篇文件名净化：替换 Windows 非法字符并限长（与 ZipExporter 的 clean_title 规则一致）"""
    return re.sub(r'[\\/:*?"<>|]', "_", name or "").strip()[:max_len] or "文章"


def _prepare_articles(art_dirs: List[Path]) -> List[Dict]:
    """把逐篇下载目录装配成导出所需的文章数据列表"""
    articles = []
    for d in art_dirs:
        try:
            meta = json.loads((d / "metadata.json").read_text(encoding="utf-8"))
        except Exception:
            meta = {}
        try:
            data = json.loads((d / "data.json").read_text(encoding="utf-8"))
        except Exception:
            data = {}

        # 正文优先取本地化版本（media/ 相对路径），旧数据用原版兜底
        content_html = data.get("content_localized") or data.get("content") or ""
        if not content_html:
            continue

        pub = str(meta.get("publish_time") or "")
        if pub.isdigit() and len(pub) == 10:
            try:
                pub = datetime.fromtimestamp(int(pub)).strftime("%Y-%m-%d %H:%M")
            except Exception:
                pass

        articles.append({
            "title": meta.get("title") or d.name,
            "author": meta.get("author") or meta.get("source") or "",
            "create_time": pub,
            "url": meta.get("url") or "",
            "digest": meta.get("digest") or "",
            "is_original": bool(meta.get("is_original", True)),
            "content_html": content_html,
            "media_dir": d / "media",
            "media_root": d,
        })
    return articles


def _localize_images(articles: List[Dict], images_dir: Path) -> None:
    """把各篇 media/ 里的图片复制进共享 images/ 目录并改写正文引用。

    命名与 ZipExporter 体系一致：art_{篇序号}_img_{图序号}.{扩展名}。
    所有导出文档都位于一级子目录内，引用统一为 ../images/...。"""
    images_dir.mkdir(parents=True, exist_ok=True)
    for i, art in enumerate(articles, 1):
        html = art["content_html"]
        if not html:
            continue
        # 按出现顺序收集本篇引用的本地图片（去重）
        seen: Dict[str, str] = {}
        for m in re.finditer(r'src="(media/[^"]+)"', html):
            rel = m.group(1)
            if rel in seen:
                continue
            src_file = art["media_root"] / rel
            if not src_file.exists() or not _IMG_EXT_RE.search(src_file.suffix):
                continue
            n = len(seen) + 1
            seen[rel] = f"art_{i}_img_{n}{src_file.suffix.lower()}"
        if not seen:
            continue
        for rel, fname in seen.items():
            try:
                shutil.copyfile(art["media_root"] / rel, images_dir / fname)
            except Exception:
                continue
            html = html.replace(rel, f"../images/{fname}")
        art["content_html"] = html

    # 统一生成合集版 Markdown（图片已带 ../images/ 引用）
    for art in articles:
        try:
            import markdownify
            md = markdownify.markdownify(art["content_html"], heading_style="ATX", code_language="python")
            art["_md"] = re.sub(r"\n{4,}", "\n\n", md).strip()
        except Exception:
            art["_md"] = ""


def _inline_images_into_html(html_text: str, images_dir: Path) -> str:
    """把 HTML 里的 ../images/xxx 引用就地替换成 base64 数据 URI，让单个 HTML 文件自包含。

    为什么需要：用户常直接在 ZIP 压缩包里双击 HTML 打开（不解压），或把 HTML 单独拷到别处。
    这时 ../images/ 目录并不存在 → 满屏裂图；又因为微信原文图片没有 alt 只有 title="null"，
    浏览器会把 "null" 文本渲染出来，看起来像"图片全丢了"。
    内嵌成 data:image/...;base64,... 之后，这一个 HTML 文件怎么打开都能看到图。

    实现要点：
      1. 找不到的图片保留原引用（不破坏文档，宁可裂那一张也不整篇受影响）；
      2. 同一张图被引用多次只读一次盘（cache），大合集能省不少 IO；
      3. mime 用「带点」的 suffix 查表，避免 PNG/WEBP 被误标成 image/jpeg。
    """
    if not html_text or not images_dir.is_dir():
        return html_text
    # 注意键必须带点：用 src_file.suffix.lower()（形如 ".jpg"）来查，否则查不到会回退成 jpeg
    mime_map = {".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp"}
    cache: Dict[str, str] = {}

    def _rep(m):
        name = m.group(1)
        fp = images_dir / name
        if not fp.exists():
            return m.group(0)  # 找不到就保留原引用，不破坏文档
        if name not in cache:
            mime = mime_map.get(fp.suffix.lower(), "image/jpeg")
            b64 = base64.b64encode(fp.read_bytes()).decode("ascii")
            cache[name] = f"data:{mime};base64,{b64}"
        return cache[name]

    # 匹配 ../images/xxx 形态（_localize_images 已把正文引用统一改写成这个前缀）；
    # 前缀用可选匹配，兼容个别历史文档可能残留的裸 images/xxx 写法。
    return re.sub(r"(?:\.\./)?images/([\w\-.]+\.(?:jpg|jpeg|png|gif|webp|bmp))",
                  _rep, html_text, flags=re.IGNORECASE)


def _strip_dup_title(content: str, title: str) -> str:
    """剔除正文头部与文章标题重复的行（合集/单篇导出通用）"""
    lines = content.split("\n")
    idx = 0
    while idx < len(lines):
        line = lines[idx].strip()
        if not line:
            idx += 1
            continue
        no_hash = re.sub(r"^#+\s*", "", line).strip()
        if no_hash.lower() == title.strip().lower() or line.startswith(title):
            idx += 1
            continue
        break
    return "\n".join(lines[idx:]).strip()


def _chunk_volumes(articles: List[Dict]):
    """篇数超过阈值时按 100 篇分卷（对齐 ZipExporter/桌面端防内存溢出策略）"""
    if len(articles) <= _VOLUME_THRESHOLD:
        return [(None, articles)]
    vols = []
    for v in range(0, len(articles), _VOLUME_CHUNK):
        chunk = articles[v:v + _VOLUME_CHUNK]
        tag = f"第{v // _VOLUME_CHUNK + 1:02d}卷 ({v + 1}-{v + len(chunk)}篇)"
        vols.append((tag, chunk))
    return vols


# ============================================================================
# 合并总文档：Markdown（合集 yaml 风格） / TXT / 索引清单
# ============================================================================
def _build_merged_markdown(articles: List[Dict], out_path: Path, author: str) -> None:
    doc_title = f"【{author}文章合集】" if "公众号" in author else f"【{author}公众号合集】"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    md = f"# {doc_title}\n\n"
    md += f"> **博主/来源**：{author} (微信公众号)  \n"
    md += f"> **排版整理**：{_CURATOR}  \n"
    md += f"> **导出时间**：{now_str}  \n"
    md += f"> **文章总数**：共计 {len(articles)} 篇  \n"
    md += f"> **本地图片资源**：配图已完整保存在 `images/` 目录中，支持完全断网离线阅读  \n\n---\n\n"
    md += "## 📚 目录导航 (Table of Contents)\n\n"
    for i, art in enumerate(articles, 1):
        md += f"- [{i}. {art['title']}](#art-{i}) `({art['create_time']})`\n"
    md += "\n---\n\n"

    for i, art in enumerate(articles, 1):
        md += f'<a id="art-{i}"></a>\n\n'
        md += f"## {i}. {art['title']}\n\n"
        md += "```yaml\n"
        md += f'title: "{art["title"].replace(chr(34), chr(92) + chr(34))}"\n'
        md += f'author: "{author}"\n'
        md += f'date: "{art["create_time"]}"\n'
        md += f'url: "{art["url"]}"\n'
        md += f'curator: "{_CURATOR}"\n'
        md += "```\n\n"
        md += _strip_dup_title(art.get("_md") or "", art["title"]) + "\n\n"
        md += f"> *{BRAND_FOOTER_NOTE}*\n\n"
        md += "\n---\n\n"

    out_path.write_text(md, encoding="utf-8")


def _build_merged_txt(articles: List[Dict], out_path: Path, author: str) -> None:
    lines = [
        f"【{author}】微信公众号文章合集",
        f"文章总数：共计 {len(articles)} 篇",
        f"导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
        "=" * 58,
        "",
    ]
    for i, art in enumerate(articles, 1):
        lines.append("-" * 58)
        lines.append(f"第 {i} 篇：{art['title']}")
        lines.append(f"发布日期：{art['create_time']} | 原文链接：{art['url']}")
        lines.append("-" * 58)
        lines.append("")
        body = re.sub(r"!\[.*?\]\(.*?\)", "", art.get("_md") or "")
        body = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", body)
        body = re.sub(r"[#*`_>]", "", body)
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        lines.append(body)
        lines.append("")
        lines.append("")
    out_path.write_text("\n".join(lines), encoding="utf-8")


def _build_manifest(articles: List[Dict], out_path: Path, author: str, image_mode: str) -> None:
    """00_目录与索引清单.md（对齐 ZipExporter 的索引格式）"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if image_mode == "none":
        img_mode_desc = "🌐 在线 CDN 链接 (未下载配图)"
    elif image_mode == "original":
        img_mode_desc = "🖼️ 高清原图本地化存储 (images/ 目录 · 体积较大加载慢)"
    else:
        img_mode_desc = "⚡ 极速轻量压缩图本地化存储 (images/ 目录 · 体积减小 85%+ 秒开省内存)"

    lines = [
        f"# 📚 【{author}公众号合集】文章归档索引清单",
        "",
        f"> **排版整理**：{_CURATOR}  ",
        "> **来源平台**：微信公众号  ",
        f"> **文章总数**：{len(articles)} 篇  ",
        f"> **打包时间**：{now_str}  ",
        f"> **免责声明**：{BRAND_DISCLAIMER}  ",
        f"> **图片模式**：{img_mode_desc}  ",
        "",
        "---",
        "",
        "## 📑 文章全量目录",
        "",
    ]
    for idx, art in enumerate(articles, 1):
        lines.append(f"{idx}. **{art['title']}**")
        if art["create_time"]:
            lines.append(f"   - 发布时间: `{art['create_time']}`")
        if art["url"]:
            lines.append(f"   - 原文链接: [{art['url']}]({art['url']})")
    out_path.write_text("\n".join(lines), encoding="utf-8")


# ============================================================================
# 合并总文档：HTML 电子书 / PDF 打印版（侧边栏模板）
# ============================================================================
def _esc(s) -> str:
    import html as _html
    return _html.escape(str(s or ""))


def _build_premium_html(articles: List[Dict], author: str, is_pdf: bool = False, volume_tag: str = "") -> str:
    """合集离线电子书 / PDF 打印版模板（侧边栏 + 目录搜索 + 明暗主题）"""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    vol_suffix = f" - {_esc(volume_tag)}" if volume_tag else ""
    cover_title = (f"【{_esc(author)}文章合集】" if "公众号" in author else f"【{_esc(author)}公众号合集】") + vol_suffix
    cover_sub = f"共 {len(articles)} 篇文章{' · ' + _esc(volume_tag) if volume_tag else ''} · 微信公众号"

    toc_items = "".join(
        f'<a href="#art-{i}" class="toc-link" onclick="highlightToc(this)">'
        f'<span class="toc-num">{i:02d}</span>'
        f'<span class="toc-text">{_esc(a["title"])}</span></a>'
        for i, a in enumerate(articles, 1)
    )

    sections = ""
    for i, art in enumerate(articles, 1):
        link_html = f'<span>🔗 <a href="{_esc(art["url"])}" target="_blank" rel="noopener">查看原文</a></span>' if art["url"] else ""
        sections += f"""
        <article id="art-{i}" class="article-card">
            <header class="article-header">
                <div class="article-meta-badge">微信公众号 · 第 {i} 篇</div>
                <h2 class="article-title">{_esc(art['title'])}</h2>
                <div class="article-meta">
                    <span>👤 {_esc(author)}</span>
                    <span>🕒 {_esc(art['create_time'] or '未知时间')}</span>
                    {link_html}
                </div>
            </header>
            <div class="article-content markdown-body">
                {art['content_html'] or '<p style="color:#ef4444;">正文内容为空或抓取异常</p>'}
            </div>
            <div class="article-footer-watermark">
                <span>{_esc(BRAND_FOOTER_NOTE)}</span>
            </div>
        </article>
        """

    print_css = ""
    sidebar_html = ""
    if is_pdf:
        print_css = """
        @page { size: A4; margin: 16mm 14mm 16mm 14mm; }
        @media print {
            body { height: auto !important; overflow: visible !important; display: block !important; background: #ffffff !important; color: #1e293b !important; }
            .cover-card { page-break-after: always; min-height: 85vh; display: flex; flex-direction: column; justify-content: center; align-items: center; text-align: center; border: none; box-shadow: none; padding: 40px 20px; }
            .cover-card h1 { font-size: 24pt; color: #0f172a; margin-bottom: 16px; }
            .article-card { page-break-before: always; page-break-after: always; box-shadow: none; border: none; padding: 20px 0; }
            .article-header { border-bottom: 2px solid #e2e8f0; padding-bottom: 12px; margin-bottom: 20px; }
            .article-title { font-size: 18pt; color: #0f172a; line-height: 1.35; margin-bottom: 8px; }
            .markdown-body img { max-width: 88% !important; height: auto !important; margin: 16px auto !important; display: block !important; border-radius: 6px !important; box-shadow: 0 2px 6px rgba(0,0,0,0.08) !important; }
            .markdown-body p { margin-bottom: 12px; text-align: justify; line-height: 1.75; }
        }
        """
    else:
        sidebar_html = f"""
    <div id="sidebar">
        <div class="sidebar-header">
            <div>
                <div class="author-title">{_esc(author)}</div>
                <div class="author-sub">{cover_sub}</div>
                <div class="sidebar-brand-tag">📖 公众号：{_esc(BRAND_OFFICIAL_ACCOUNT)}</div>
            </div>
            <button class="theme-toggle-btn" onclick="toggleTheme()">
                <span id="themeIcon">🌙 暗黑</span>
            </button>
        </div>
        <div class="search-box">
            <input type="text" id="searchInput" placeholder="搜索目录..." oninput="filterToc()">
        </div>
        <div class="toc-list" id="tocList">
            {toc_items}
        </div>
    </div>"""

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="referrer" content="no-referrer">
    <title>{cover_title} - {_esc(BRAND_OFFICIAL_ACCOUNT)} 离线电子书</title>
    <style>
        :root[data-theme="light"] {{
            --bg-base: #f8fafc; --sidebar-bg: #f1f5f9; --card-bg: #ffffff; --card-border: #e2e8f0;
            --text-main: #0f172a; --text-secondary: #334155; --text-muted: #64748b;
            --accent: #0284c7; --accent-subtle: rgba(2, 132, 199, 0.08);
            --code-bg: #f1f5f9; --code-border: #e2e8f0;
            --shadow-card: 0 4px 16px rgba(0, 0, 0, 0.04), 0 1px 3px rgba(0, 0, 0, 0.03);
            --cover-gradient: linear-gradient(145deg, #ffffff, #f8fafc);
        }}
        :root[data-theme="dark"] {{
            --bg-base: #0b0f19; --sidebar-bg: #111827; --card-bg: #182234; --card-border: rgba(255, 255, 255, 0.08);
            --text-main: #f8fafc; --text-secondary: #cbd5e1; --text-muted: #94a3b8;
            --accent: #38bdf8; --accent-subtle: rgba(56, 189, 248, 0.15);
            --code-bg: #0b1120; --code-border: #1e293b;
            --shadow-card: 0 10px 25px -5px rgba(0, 0, 0, 0.5);
            --cover-gradient: linear-gradient(145deg, #182234, #111827);
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
            background-color: var(--bg-base); color: var(--text-main);
            display: flex; height: 100vh; overflow: hidden; line-height: 1.75;
        }}
        #sidebar {{ width: 330px; background: var(--sidebar-bg); border-right: 1px solid var(--card-border); display: flex; flex-direction: column; flex-shrink: 0; z-index: 10; }}
        .sidebar-header {{ padding: 18px 20px; border-bottom: 1px solid var(--card-border); display: flex; align-items: center; justify-content: space-between; }}
        .author-title {{ font-size: 1.05rem; font-weight: 800; color: var(--text-main); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
        .author-sub {{ font-size: 0.78rem; color: var(--text-muted); margin-top: 2px; }}
        .theme-toggle-btn {{ background: var(--card-bg); border: 1px solid var(--card-border); color: var(--text-main); padding: 6px 10px; border-radius: 6px; font-size: 0.76rem; font-weight: 600; cursor: pointer; }}
        .search-box {{ padding: 12px 18px; border-bottom: 1px solid var(--card-border); }}
        .search-box input {{ width: 100%; padding: 8px 12px; background: var(--card-bg); border: 1px solid var(--card-border); border-radius: 8px; color: var(--text-main); font-size: 0.84rem; outline: none; }}
        .toc-list {{ flex: 1; overflow-y: auto; padding: 10px; }}
        .toc-link {{ display: flex; align-items: center; padding: 8px 12px; color: var(--text-secondary); text-decoration: none; font-size: 0.85rem; border-radius: 6px; margin-bottom: 3px; }}
        .toc-link:hover, .toc-link.active {{ background: var(--accent-subtle); color: var(--accent); font-weight: 600; }}
        .toc-num {{ font-size: 0.75rem; font-family: Consolas, monospace; opacity: 0.6; margin-right: 8px; min-width: 22px; }}
        .toc-text {{ white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }}
        #main {{ flex: 1; overflow-y: auto; padding: 40px 48px; scroll-behavior: smooth; }}
        .main-container {{ max-width: 860px; margin: 0 auto; }}
        .cover-card {{ background: var(--cover-gradient); border: 1px solid var(--card-border); border-radius: 14px; padding: 36px 40px; margin-bottom: 36px; box-shadow: var(--shadow-card); }}
        .cover-card h1 {{ font-size: 1.85rem; font-weight: 800; margin-bottom: 12px; color: var(--text-main); }}
        .article-card {{ background: var(--card-bg); border: 1px solid var(--card-border); border-radius: 14px; padding: 36px 40px; margin-bottom: 36px; box-shadow: var(--shadow-card); }}
        .article-meta-badge {{ display: inline-block; font-size: 0.76rem; font-weight: 700; padding: 3px 10px; background: var(--accent-subtle); color: var(--accent); border-radius: 6px; margin-bottom: 12px; }}
        .article-title {{ font-size: 1.55rem; font-weight: 800; line-height: 1.35; margin-bottom: 12px; color: var(--text-main); }}
        .article-meta {{ display: flex; gap: 16px; font-size: 0.84rem; color: var(--text-muted); padding-bottom: 16px; border-bottom: 1px solid var(--card-border); margin-bottom: 24px; flex-wrap: wrap; }}
        .article-meta a {{ color: var(--accent); text-decoration: none; }}
        .markdown-body {{ font-size: 1.02rem; line-height: 1.8; color: var(--text-secondary); overflow-wrap: break-word; word-break: break-word; overflow-x: hidden; }}
        .markdown-body section, .markdown-body div, .markdown-body p, .markdown-body figure {{ max-width: 100% !important; box-sizing: border-box; }}
        .markdown-body a {{ color: var(--accent); text-decoration: none; overflow-wrap: anywhere; word-break: break-word; }}
        .markdown-body p {{ margin-bottom: 16px; }}
        .markdown-body h1, .markdown-body h2, .markdown-body h3 {{ color: var(--text-main); font-weight: 700; margin-top: 28px; margin-bottom: 14px; }}
        .markdown-body h2 {{ font-size: 1.35rem; border-bottom: 1px solid var(--card-border); padding-bottom: 6px; }}
        .markdown-body h3 {{ font-size: 1.15rem; }}
        .markdown-body code {{ background: var(--code-bg); border: 1px solid var(--code-border); padding: 2px 6px; border-radius: 4px; font-family: Consolas, monospace; font-size: 0.9em; color: #e11d48; }}
        .markdown-body pre {{ max-width: 100%; background: var(--code-bg); border: 1px solid var(--code-border); padding: 16px 20px; border-radius: 8px; overflow-x: auto; margin-bottom: 18px; }}
        .markdown-body pre code {{ background: none; border: none; padding: 0; color: var(--text-main); }}
        .markdown-body img {{ max-width: 100% !important; height: auto !important; border-radius: 8px; margin: 16px auto; display: block; box-shadow: 0 2px 8px rgba(0,0,0,0.06); }}
        .markdown-body blockquote {{ border-left: 4px solid var(--accent); padding: 8px 16px; background: var(--accent-subtle); border-radius: 0 8px 8px 0; color: var(--text-secondary); margin-bottom: 16px; }}
        .article-footer-watermark {{ margin-top: 24px; padding-top: 12px; border-top: 1px dashed var(--card-border); font-size: 0.85rem; color: var(--text-muted); text-align: center; font-style: italic; }}
        .disclaimer-badge {{ margin-top: 12px; padding: 10px 14px; background: var(--accent-subtle); border-left: 3px solid var(--accent); border-radius: 4px; font-size: 0.82rem; color: var(--text-secondary); line-height: 1.5; text-align: left; }}
        .sidebar-brand-tag {{ font-size: 0.78rem; color: var(--accent); background: var(--accent-subtle); padding: 2px 6px; border-radius: 4px; display: inline-block; margin-top: 4px; font-weight: 500; }}
        @media (max-width: 768px) {{ body {{ flex-direction: column; }} }}
        {print_css}
    </style>
</head>
<body>
    {sidebar_html}
    <div id="main">
        <div class="main-container">
            <div class="cover-card">
                <h1>{cover_title}</h1>
                <p style="color: var(--text-muted); margin-bottom: 12px; font-size: 0.95rem;">
                    排版整理：{_CURATOR} · 导出时间：{now_str} · 文章总数：共计 {len(articles)} 篇
                </p>
                <div class="disclaimer-badge">
                    【免责声明】本文档内容均摘取自公开网络免费内容，排版整理：【微信公众号：{_esc(BRAND_OFFICIAL_ACCOUNT)}】。仅供个人离线学习、学术研究与知识归档使用，严禁用于任何商业营利用途。原文知识产权归原作者及原发布平台所有。
                </div>
            </div>
            {sections}
        </div>
    </div>
    <script>
        function initTheme() {{
            const saved = localStorage.getItem('bd_doc_theme') || 'light';
            document.documentElement.setAttribute('data-theme', saved);
            updateThemeBtn(saved);
        }}
        function toggleTheme() {{
            const current = document.documentElement.getAttribute('data-theme') || 'light';
            const next = current === 'dark' ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', next);
            localStorage.setItem('bd_doc_theme', next);
            updateThemeBtn(next);
        }}
        function updateThemeBtn(theme) {{
            const btnText = document.getElementById('themeIcon');
            if (btnText) btnText.innerText = theme === 'dark' ? '☀️ 浅色' : '🌙 暗黑';
        }}
        function filterToc() {{
            const val = document.getElementById('searchInput').value.toLowerCase();
            document.querySelectorAll('.toc-link').forEach(link => {{
                const text = link.querySelector('.toc-text').innerText.toLowerCase();
                link.style.display = text.includes(val) ? 'flex' : 'none';
            }});
        }}
        function highlightToc(el) {{
            document.querySelectorAll('.toc-link').forEach(l => l.classList.remove('active'));
            el.classList.add('active');
        }}
        initTheme();
    </script>
</body>
</html>"""


def _render_pdf(html_text: str, pdf_path: Path, work_dir: Path) -> bool:
    """把打印版 HTML 渲染为 PDF（借 own_export/pdf_engine 的系统浏览器通道）

    关键坑（导致 PDF 里图片全是裂图）：
      打印用的临时 HTML 写在 work_dir 根目录（work_dir = save_dir），
      但文档里的图片引用是 ../images/xxx —— 相对这个临时文件要往上找一级，
      结果指向 save_dir 的父目录（如 .../艺杯羹/images），那里根本没有图片，
      Chrome 加载失败 → PDF 里只剩下"图片"裂图占位。
      所以渲染前先把图片内嵌成 base64，让打印版 HTML 自包含，与落盘位置无关。
    """
    from backend.own_export.pdf_engine import render_html_to_pdf
    tmp_html = work_dir / f"_print_{int(time.time() * 1000)}.html"
    try:
        # work_dir/"images" 即共享图片目录（save_dir/images），内嵌后不再依赖相对路径
        html_text = _inline_images_into_html(html_text, work_dir / "images")
        tmp_html.write_text(html_text, encoding="utf-8")
        return render_html_to_pdf(tmp_html, pdf_path)
    finally:
        try:
            if tmp_html.exists():
                tmp_html.unlink()
        except Exception:
            pass


# ============================================================================
# 单篇独立文章（对齐 ZipExporter 的单篇模板与命名）
# ============================================================================
def _build_single_html(art: Dict, idx: int, now_str: str, author: str) -> str:
    """单篇高颜值独立 HTML（复刻 ZipExporter._generate_single_html）"""
    safe_title = _esc(art["title"])
    safe_author = _esc(art["author"] or author)
    safe_time = _esc(art["create_time"] or "")
    safe_url = _esc(art["url"])
    # 剔除正文头部重复的标题
    content = art["content_html"] or ""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(content, "lxml")
        for top_h in soup.find_all(["h1", "h2", "h3"]):
            if top_h.text.strip().lower() == art["title"].strip().lower():
                top_h.decompose()
                break
        content = soup.body.decode_contents() if soup.body else str(soup)
    except Exception:
        pass

    return f"""<!DOCTYPE html>
<html lang="zh-CN" data-theme="light">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <meta name="referrer" content="no-referrer">
    <title>{safe_title} - {safe_author}</title>
    <style>
        :root[data-theme="light"] {{
            --bg-base: #f8fafc; --bg-surface: #ffffff; --text-primary: #0f172a; --text-secondary: #475569;
            --text-muted: #94a3b8; --border-color: #e2e8f0; --accent-color: #0284c7; --code-bg: #f1f5f9;
        }}
        :root[data-theme="dark"] {{
            --bg-base: #0b0f19; --bg-surface: #182234; --text-primary: #f8fafc; --text-secondary: #cbd5e1;
            --text-muted: #94a3b8; --border-color: rgba(255, 255, 255, 0.08); --accent-color: #38bdf8; --code-bg: #0b1120;
        }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
            background-color: var(--bg-base); color: var(--text-primary); line-height: 1.75; padding: 30px 16px;
        }}
        .article-container {{
            max-width: 840px; margin: 0 auto; background: var(--bg-surface); border: 1px solid var(--border-color);
            border-radius: 14px; padding: 40px; box-shadow: 0 4px 16px rgba(0,0,0,0.04);
        }}
        .top-bar {{ display: flex; justify-content: space-between; align-items: center; margin-bottom: 14px; }}
        .badge {{ display: inline-block; background: rgba(2, 132, 199, 0.1); color: var(--accent-color); padding: 3px 10px; border-radius: 6px; font-size: 0.8rem; font-weight: 700; }}
        .theme-btn {{ background: var(--bg-base); border: 1px solid var(--border-color); color: var(--text-primary); padding: 4px 10px; border-radius: 6px; font-size: 0.76rem; font-weight: 600; cursor: pointer; }}
        h1.title {{ font-size: 1.8rem; font-weight: 800; line-height: 1.35; margin-bottom: 16px; color: var(--text-primary); }}
        .meta-bar {{ display: flex; flex-wrap: wrap; gap: 16px; padding-bottom: 18px; margin-bottom: 24px; border-bottom: 1px solid var(--border-color); font-size: 0.85rem; color: var(--text-secondary); }}
        .meta-bar a {{ color: var(--accent-color); text-decoration: none; }}
        .markdown-body {{ overflow-wrap: break-word; word-break: break-word; overflow-x: hidden; }}
        .markdown-body section, .markdown-body div, .markdown-body p, .markdown-body figure {{ max-width: 100% !important; box-sizing: border-box; }}
        .markdown-body a {{ color: var(--accent-color); text-decoration: none; overflow-wrap: anywhere; word-break: break-word; }}
        .markdown-body p {{ margin-bottom: 16px; font-size: 1.02rem; }}
        .markdown-body h2 {{ font-size: 1.35rem; margin: 28px 0 14px; border-bottom: 1px solid var(--border-color); padding-bottom: 6px; }}
        .markdown-body h3 {{ font-size: 1.15rem; margin: 20px 0 10px; }}
        .markdown-body code {{ background: var(--code-bg); padding: 2px 6px; border-radius: 4px; font-family: Consolas, monospace; font-size: 0.9em; color: #e11d48; }}
        .markdown-body pre {{ max-width: 100%; background: var(--code-bg); border: 1px solid var(--border-color); padding: 16px 20px; border-radius: 8px; overflow-x: auto; margin-bottom: 18px; }}
        .markdown-body pre code {{ background: none; padding: 0; color: var(--text-primary); border: none; }}
        .markdown-body img {{ max-width: 100% !important; height: auto !important; border-radius: 8px; margin: 16px auto; display: block; }}
        .markdown-body blockquote {{ border-left: 4px solid var(--accent-color); padding: 8px 16px; background: rgba(2, 132, 199, 0.05); color: var(--text-secondary); margin-bottom: 16px; border-radius: 0 6px 6px 0; }}
        .footer-note {{ margin-top: 40px; padding-top: 16px; border-top: 1px solid var(--border-color); font-size: 0.78rem; color: var(--text-muted); text-align: center; }}
    </style>
</head>
<body>
    <div class="article-container">
        <div class="top-bar">
            <div class="badge">第 {idx} 篇 · 微信公众号</div>
            <button class="theme-btn" onclick="toggleTheme()"><span id="themeText">🌙 暗黑</span></button>
        </div>
        <h1 class="title">{safe_title}</h1>
        <div class="meta-bar">
            <span>📰 <strong>原文：</strong>微信公众号 · {safe_author}{' · ' + safe_time if safe_time else ''}</span>
            {f'<span>🔗 <strong>原文链接：</strong><a href="{safe_url}" target="_blank" rel="noopener">{safe_url}</a></span>' if safe_url else ''}
        </div>
        <div class="markdown-body">
            {content}
        </div>
        <div class="footer-note">
            {_esc(BRAND_FOOTER_NOTE)} · 打包时间 {now_str}
        </div>
    </div>
    <script>
        function initTheme() {{
            const saved = localStorage.getItem('bd_single_theme') || 'light';
            document.documentElement.setAttribute('data-theme', saved);
            document.getElementById('themeText').innerText = saved === 'dark' ? '☀️ 浅色' : '🌙 暗黑';
        }}
        function toggleTheme() {{
            const cur = document.documentElement.getAttribute('data-theme') || 'light';
            const next = cur === 'dark' ? 'light' : 'dark';
            document.documentElement.setAttribute('data-theme', next);
            localStorage.setItem('bd_single_theme', next);
            document.getElementById('themeText').innerText = next === 'dark' ? '☀️ 浅色' : '🌙 暗黑';
        }}
        initTheme();
    </script>
</body>
</html>
"""


def _build_single_pdf_html(art: Dict, idx: int, now_str: str, author: str) -> str:
    """单篇独立 PDF 打印版 HTML（复刻 ZipExporter._generate_single_pdf_html）"""
    safe_title = _esc(art["title"])
    safe_author = _esc(art["author"] or author)
    safe_time = _esc(art["create_time"] or "")
    safe_url = _esc(art["url"])
    content = art["content_html"] or ""
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(content, "lxml")
        for top_h in soup.find_all(["h1", "h2", "h3"]):
            if top_h.text.strip().lower() == art["title"].strip().lower():
                top_h.decompose()
                break
        content = soup.body.decode_contents() if soup.body else str(soup)
    except Exception:
        pass

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
    <meta charset="UTF-8">
    <meta name="referrer" content="no-referrer">
    <title>{safe_title}</title>
    <style>
        @page {{ size: A4; margin: 20mm 15mm 20mm 15mm; }}
        * {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, "PingFang SC", "Microsoft YaHei", sans-serif;
            color: #1e293b; background: #ffffff; font-size: 11pt; line-height: 1.7; padding: 10px 20px;
        }}
        .header {{ border-bottom: 2px solid #e2e8f0; padding-bottom: 14px; margin-bottom: 20px; }}
        .badge {{ display: inline-block; font-size: 8.5pt; color: #0284c7; background: #e0f2fe; padding: 2px 8px; border-radius: 4px; margin-bottom: 8px; font-weight: 600; }}
        h1 {{ font-size: 19pt; color: #0f172a; line-height: 1.35; margin-bottom: 8px; }}
        .meta {{ font-size: 9pt; color: #64748b; display: flex; gap: 16px; flex-wrap: wrap; }}
        .markdown-body p {{ margin-bottom: 12px; text-align: justify; }}
        .markdown-body h2 {{ font-size: 14pt; margin-top: 18px; margin-bottom: 8px; color: #1e293b; }}
        .markdown-body h3 {{ font-size: 12pt; margin-top: 14px; margin-bottom: 6px; color: #334155; }}
        .markdown-body code {{ background: #f1f5f9; padding: 2px 4px; border-radius: 3px; font-family: Consolas, monospace; font-size: 9.5pt; color: #e11d48; }}
        .markdown-body pre {{ background: #f8fafc; border: 1px solid #e2e8f0; padding: 12px; border-radius: 6px; margin-bottom: 12px; font-family: Consolas, monospace; font-size: 9pt; white-space: pre-wrap; word-break: break-all; }}
        .markdown-body img {{ max-width: 90%; display: block; margin: 12px auto; border-radius: 4px; }}
        .markdown-body blockquote {{ border-left: 3px solid #0284c7; padding: 6px 12px; background: #f8fafc; color: #475569; margin-bottom: 12px; }}
        .footer {{ margin-top: 40px; padding-top: 12px; border-top: 1px dashed #cbd5e1; font-size: 8.5pt; color: #94a3b8; text-align: center; }}
    </style>
</head>
<body>
    <div class="header">
        <div class="badge">第 {idx} 篇 · 微信公众号</div>
        <h1>{safe_title}</h1>
        <div class="meta">
            <span>📰 <strong>原文：</strong>微信公众号 · {safe_author}{' · ' + safe_time if safe_time else ''}</span>
            {f'<span>🔗 <strong>原文链接：</strong><a href="{safe_url}" style="color:#0284c7;">{safe_url}</a></span>' if safe_url else ''}
        </div>
    </div>
    <div class="markdown-body">
        {content}
    </div>
    <div class="footer">
        {_esc(BRAND_FOOTER_NOTE)} · 打包时间 {now_str}
    </div>
</body>
</html>
"""


def _build_single_docx(art: Dict, idx: int, out_path: Path, author: str, save_dir: Path) -> bool:
    """单篇独立 Word（复刻 ZipExporter._generate_single_docx：标题 + 原文信息 + 正文渲染）"""
    from docx import Document
    from docx.shared import Inches, Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn

    doc = Document()
    try:
        normal = doc.styles["Normal"]
        normal.font.name = "Microsoft YaHei"
        normal.font.size = Pt(10.5)
        normal._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Microsoft YaHei")
    except Exception:
        pass

    def _add(text, size=10.5, bold=False, color=(30, 41, 59), align=None, before=0, after=6, mono=False, italic=False):
        p = doc.add_paragraph()
        if align is not None:
            p.alignment = align
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        r = p.add_run(text)
        r.font.name = "Consolas" if mono else "Microsoft YaHei"
        r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Consolas" if mono else "Microsoft YaHei")
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.italic = italic
        r.font.color.rgb = RGBColor(*color)
        return p

    _add(_clean_docx_text(f"{idx}. {art['title']}"), size=16, bold=True, color=(15, 23, 42), before=8, after=8)
    _add(_clean_docx_text(f"作者：{art['author'] or author}   |   发布时间：{art['create_time'] or '未知'}   |   来源：微信公众号"),
         size=9, color=(100, 116, 139), after=4)
    _add(_clean_docx_text(f"原文链接：{art['url']}"), size=9, color=(2, 132, 199), after=16)
    _render_markdown_body(doc, art, author, save_dir, _add)
    try:
        doc.save(str(out_path))
        return True
    except Exception as e:
        print(f"[collection_export] 单篇 Word 保存失败: {e}", flush=True)
        return False


def _clean_docx_text(s: str) -> str:
    """清除 Word 不支持的控制字符（与桌面端 cleanTextForDocx 一致）"""
    return re.sub(r"[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]", "", s or "").strip()


def _render_markdown_body(doc, art: Dict, author: str, save_dir: Path, _add) -> None:
    """把单篇 Markdown 渲染进 Word 文档（图片从 ../images/ 解析真实内嵌）"""
    from docx.shared import Inches, Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    import io

    img_re = re.compile(r"!\[(.*?)\]\((.*?)\)")
    in_code = False
    code_lines: List[str] = []

    for line in (art.get("_md") or "").replace("\r\n", "\n").split("\n"):
        trimmed = line.strip()
        if trimmed.startswith("```"):
            if in_code:
                if code_lines:
                    _add("\n".join(code_lines), size=9, color=(51, 65, 85), mono=True, before=6, after=6)
                code_lines = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_lines.append(line)
            continue
        if not trimmed:
            continue

        m = img_re.search(trimmed)
        if m:
            alt, src = m.group(1), m.group(2)
            # 解析合集内相对路径的本地图片（单篇文档在一级子目录，引用 ../images/）
            local = None
            if src.startswith("../images/"):
                local = save_dir / src.replace("../", "")
            elif src.startswith("./images/") or src.startswith("images/"):
                local = save_dir / src.lstrip("./")
            inserted = False
            if local and local.exists():
                try:
                    raw = local.read_bytes()
                    if len(raw) > 200:
                        blob = raw
                        if raw[:4] == b"RIFF" and b"WEBP" in raw[:16]:
                            try:
                                from PIL import Image
                                buf = io.BytesIO()
                                Image.open(io.BytesIO(raw)).save(buf, format="PNG")
                                blob = buf.getvalue()
                            except Exception:
                                pass
                        width_in = 5.2
                        try:
                            from PIL import Image
                            w, _h = Image.open(io.BytesIO(blob)).size
                            width_in = 500 / 96 if w > 500 else max(1.0, w / 96)
                        except Exception:
                            pass
                        p = doc.add_paragraph()
                        p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                        p.paragraph_format.space_before = Pt(8)
                        p.paragraph_format.space_after = Pt(4)
                        p.add_run().add_picture(io.BytesIO(blob), width=Inches(width_in))
                        if alt and alt not in ("图片", "img"):
                            _add(f"▲ {alt}", size=8.5, color=(148, 163, 184),
                                 align=WD_ALIGN_PARAGRAPH.CENTER, after=6)
                        inserted = True
                except Exception:
                    pass
            if not inserted and alt and alt != "图片":
                _add(f"[图片: {alt}]", size=9, color=(148, 163, 184),
                     align=WD_ALIGN_PARAGRAPH.CENTER, before=4, after=4)
            continue

        if trimmed.startswith("### "):
            _add(_clean_docx_text(trimmed[4:]), size=12, bold=True, color=(51, 65, 85), before=9, after=4)
        elif trimmed.startswith("## "):
            _add(_clean_docx_text(trimmed[3:]), size=14, bold=True, color=(30, 41, 59), before=10, after=5)
        elif trimmed.startswith("# "):
            _add(_clean_docx_text(trimmed[2:]), size=16, bold=True, color=(15, 23, 42), before=11, after=5)
        elif trimmed.startswith("> "):
            _add(_clean_docx_text(trimmed[2:]), size=10, color=(100, 116, 139), before=3, after=3, italic=True)
        else:
            _add(_clean_docx_text(trimmed), after=5)


def _build_merged_docx_file(articles: List[Dict], docx_path: Path, author: str, save_dir: Path, volume_tag: str = "") -> bool:
    """合并 Word：封面 + 逐篇渲染 + 分页（与桌面端 generateSingleDocxFile 同构）"""
    from docx import Document
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn

    doc = Document()
    try:
        normal = doc.styles["Normal"]
        normal.font.name = "Microsoft YaHei"
        normal.font.size = Pt(10.5)
        normal._element.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Microsoft YaHei")
    except Exception:
        pass

    def _add(text, size=10.5, bold=False, color=(30, 41, 59), align=None, before=0, after=6, mono=False, italic=False):
        p = doc.add_paragraph()
        if align is not None:
            p.alignment = align
        p.paragraph_format.space_before = Pt(before)
        p.paragraph_format.space_after = Pt(after)
        r = p.add_run(text)
        r.font.name = "Consolas" if mono else "Microsoft YaHei"
        r._r.get_or_add_rPr().get_or_add_rFonts().set(qn("w:eastAsia"), "Consolas" if mono else "Microsoft YaHei")
        r.font.size = Pt(size)
        r.font.bold = bold
        r.font.italic = italic
        r.font.color.rgb = RGBColor(*color)
        return p

    vol_suffix = f" - {volume_tag}" if volume_tag else ""
    _add(f"【{author}】微信公众号文章合集{vol_suffix}", size=22, bold=True, color=(15, 23, 42),
         align=WD_ALIGN_PARAGRAPH.CENTER, before=24, after=12)
    _add(f"文章总数：共计 {len(articles)} 篇   |   整理排版：{_CURATOR}   |   导出时间：{datetime.now().strftime('%Y-%m-%d %H:%M:%S')}",
         size=9.5, color=(100, 116, 139), align=WD_ALIGN_PARAGRAPH.CENTER, after=12)
    _add("【免责声明】本文档内容均摘取自公开网络免费内容，仅供个人学习交流与知识归档使用，严禁用于任何商业营利用途。原文知识产权归原作者所有。",
         size=9, color=(100, 116, 139), align=WD_ALIGN_PARAGRAPH.CENTER, after=24)
    doc.add_page_break()

    for i, art in enumerate(articles, 1):
        _add(_clean_docx_text(f"{i}. {art['title']}"), size=16, bold=True, color=(15, 23, 42), before=20, after=8)
        _add(_clean_docx_text(f"作者：{art['author'] or author}   |   发布时间：{art['create_time'] or '未知'}   |   来源：微信公众号"),
             size=9, color=(100, 116, 139), after=4)
        _add(_clean_docx_text(f"原文链接：{art['url']}"), size=9, color=(2, 132, 199), after=16)
        _render_markdown_body(doc, art, author, save_dir, _add)
        if i < len(articles):
            doc.add_page_break()

    try:
        doc.save(str(docx_path))
        return docx_path.exists()
    except Exception as e:
        print(f"[collection_export] DOCX 保存失败: {e}", flush=True)
        return False


# ============================================================================
# 对外入口
# ============================================================================
def _next_single_start(save_dir: Path) -> int:
    """算出「单篇独立文章」本次导出应使用的起始序号。

    导出文件夹按「仅日期」命名，同一天多次导出会复用同一个文件夹；
    这里扫描该文件夹下所有 `单篇独立文章_*` 子目录里的文件名（形如 `01_标题.html`），
    取已用过的最大序号 + 1 作为起始序号，从而避免再次出现 01、01 这种重复编号。
    文件夹为空（或扫描失败）时返回 1，即首次导出仍从 01 开始。
    """
    max_idx = 0
    try:
        for sub in save_dir.glob("单篇独立文章_*"):
            if not sub.is_dir():
                continue
            for f in sub.iterdir():
                m = re.match(r"^(\d+)_", f.name)  # 文件名前缀的数字，如 01_标题.md
                if m:
                    max_idx = max(max_idx, int(m.group(1)))
    except Exception:
        pass  # 扫描异常就退回从 1 开始，不影响正常导出
    return max_idx + 1


def _format_single_stem(art: Dict, idx: int, naming_mode: str, used_stems: set) -> str:
    """按命名模式生成单篇导出文件名主干，并对重名自动追加 _2/_3 防覆盖。

    naming_mode:
      - date_title:  YYYY-MM-DD_标题（无有效日期时平滑退回 NN_标题）
      - index_title: NN_标题
      - title:       标题
    """
    clean_title = _sanitize_title(art.get("title") or "")
    mode = (naming_mode or "date_title").strip().lower()
    if mode == "date_title":
        ct_str = str(art.get("create_time") or "").strip()
        m_date = re.match(r"^(\d{4}-\d{2}-\d{2})", ct_str)
        base = f"{m_date.group(1)}_{clean_title}" if m_date else f"{idx:02d}_{clean_title}"
    elif mode == "title":
        base = clean_title
    else:
        base = f"{idx:02d}_{clean_title}"

    stem = base
    dup = 2
    while stem.lower() in used_stems:
        stem = f"{base}_{dup}"
        dup += 1
    used_stems.add(stem.lower())
    return stem


def export_collection_folder(
    art_dirs: List[Path],
    formats: Optional[List[str]] = None,
    base_dir: Optional[Path] = None,
    author_name: str = "微信公众号",
    image_mode: str = "thumbnail",
    naming_mode: str = "date_title",
) -> Dict[str, str]:
    """把逐篇文章目录导出为「总合集 + 分篇独立文章」合集文件夹。

    :param art_dirs: 逐篇文章目录（含 metadata.json + data.json + media/）
    :param formats: 勾选的格式（md/html/txt/docx/pdf/xlsx）；每种格式都会生成
                    合并总文档 + 对应的单篇独立文章目录（MD 单篇始终提供）
    :param base_dir: 输出根目录（合集文件夹建在其下）
    :param author_name: 公众号名
    :param image_mode: none 时不复制图片
    :return: {格式: 绝对路径}，分卷以 pdf_vol2 / docx_vol2 等键返回；
             另含特殊键 `_folder` = 导出文件夹绝对路径（供整包 ZIP 下载定位）
    """
    want = {f for f in (formats or ["md", "html", "txt", "docx", "pdf", "xlsx"]) if f}
    articles = _prepare_articles(art_dirs)
    if not articles:
        return {}

    # 导出文件夹沿用「仅日期」命名（恢复之前的样式）：如 【作者】文章合集_2026-10-18。
    stamp = datetime.now().strftime("%Y-%m-%d")
    save_dir = Path(base_dir) / f"【{author_name}】文章合集_{stamp}"

    # 【同一天重复导出：先清空再重建】文件夹是「仅日期」命名，同一天导出多次会落到同一个目录。
    # 若直接复用，上一轮的产物会残留下来，后果有三个：
    #   1) 上一轮勾过、本轮没勾的格式目录还在（如 单篇独立文章_Word / _TXT）；
    #   2) 单篇文件序号重复（02_xxx 出现多次），看着像导了两遍；
    #   3) 共享 images/ 里同名不同扩展名的图片越堆越多（art_1_img_1.jpeg + .jpg）。
    # 所以每次导出前把当天文件夹整个删掉重建，保证目录里只有「本轮」的产物，干净且可预期。
    if save_dir.exists():
        shutil.rmtree(save_dir, ignore_errors=True)
    save_dir.mkdir(parents=True, exist_ok=True)

    # 单篇独立文章的起始序号：文件夹刚重建过，正常情况下从 1 开始；
    # 保留 _next_single_start 是为了兼容「文件夹被外部补写过文件」的意外情况，避免重号。
    start_idx = _next_single_start(save_dir)

    # 共享图片目录 + 正文图片引用改写（none 无图模式跳过）
    if image_mode != "none":
        _localize_images(articles, save_dir / "images")
    else:
        for art in articles:
            try:
                import markdownify
                md = markdownify.markdownify(art["content_html"], heading_style="ATX", code_language="python")
                art["_md"] = re.sub(r"\n{4,}", "\n\n", md).strip()
            except Exception:
                art["_md"] = ""

    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    merged_dir = save_dir / "合并总文档"
    merged_dir.mkdir(parents=True, exist_ok=True)
    files: Dict[str, str] = {}

    # ── 1. 合并总文档（勾选的每种格式一份）──
    if "md" in want or True:  # MD 合集始终提供（单篇知识库的合集形态）
        try:
            p = merged_dir / f"【合并合集】{author_name}_微信公众号_文章合集.md"
            _build_merged_markdown(articles, p, author_name)
            files["md"] = str(p)
        except Exception as e:
            print(f"[collection_export] MD 合集失败: {e}", flush=True)
    if "html" in want:
        try:
            p = merged_dir / f"【合并合集】{author_name}_微信公众号_离线网页电子书.html"
            # 先构建字符串，再把 ../images/ 引用内嵌成 base64，让这个 HTML 自包含
            html_text = _build_premium_html(articles, author_name, is_pdf=False)
            p.write_text(_inline_images_into_html(html_text, save_dir / "images"), encoding="utf-8")
            files["html"] = str(p)
        except Exception as e:
            print(f"[collection_export] HTML 合集失败: {e}", flush=True)
    if "pdf" in want:
        try:
            for v_idx, (tag, chunk) in enumerate(_chunk_volumes(articles), 1):
                name = (f"【合并合集】{author_name}_微信公众号_排版打印.pdf" if not tag
                        else f"【合并合集】{author_name}_微信公众号_排版打印_{tag}.pdf")
                p = merged_dir / name
                if _render_pdf(_build_premium_html(chunk, author_name, is_pdf=True, volume_tag=tag or ""), p, save_dir):
                    files["pdf" if v_idx == 1 else f"pdf_vol{v_idx}"] = str(p)
        except Exception as e:
            print(f"[collection_export] PDF 合集失败: {e}", flush=True)
    if "docx" in want:
        try:
            for v_idx, (tag, chunk) in enumerate(_chunk_volumes(articles), 1):
                name = (f"【合并合集】{author_name}_微信公众号_Word文档.docx" if not tag
                        else f"【合并合集】{author_name}_微信公众号_Word文档_{tag}.docx")
                p = merged_dir / name
                if _build_merged_docx_file(chunk, p, author_name, save_dir, volume_tag=tag or ""):
                    files["docx" if v_idx == 1 else f"docx_vol{v_idx}"] = str(p)
        except Exception as e:
            print(f"[collection_export] DOCX 合集失败: {e}", flush=True)
    if "txt" in want:
        try:
            p = merged_dir / f"【合并合集】{author_name}_微信公众号_纯文本语料.txt"
            _build_merged_txt(articles, p, author_name)
            files["txt"] = str(p)
        except Exception as e:
            print(f"[collection_export] TXT 合集失败: {e}", flush=True)

    # ── 2. 单篇独立文章（勾选了对应格式才生成；命名 NN_标题.格式）──
    def _single_dir(label: str) -> Path:
        d = save_dir / f"单篇独立文章_{label}"
        d.mkdir(parents=True, exist_ok=True)
        return d

    if "md" in want:
        try:
            d = _single_dir("Markdown")
            used_stems = set()
            for i, art in enumerate(articles, start_idx):
                stem = _format_single_stem(art, i, naming_mode, used_stems)
                # 单篇头部对齐 ZipExporter：标题 -> 原文 -> 原文链接 -> 正文
                orig_parts = ["微信公众号", art["author"] or author_name]
                if art["create_time"]:
                    orig_parts.append(art["create_time"])
                body = _strip_dup_title(art.get("_md") or "", art["title"])
                content = (f"# {art['title']}\n\n"
                           f"**原文**：{'  ·  '.join(orig_parts)}\n\n"
                           + (f"**原文链接**：{art['url']}\n\n" if art["url"] else "")
                           + "---\n\n"
                           + body + f"\n\n> *{BRAND_FOOTER_NOTE}*\n")
                (d / f"{stem}.md").write_text(content, encoding="utf-8")
        except Exception as e:
            print(f"[collection_export] 单篇 Markdown 失败: {e}", flush=True)

    if "html" in want:
        try:
            d = _single_dir("HTML")
            used_stems = set()
            for i, art in enumerate(articles, start_idx):
                stem = _format_single_stem(art, i, naming_mode, used_stems)
                # 单篇 HTML 同样内嵌图片，保证从 ZIP 里不解压直接双击也能看图
                html_text = _build_single_html(art, i, now_str, author_name)
                (d / f"{stem}.html").write_text(
                    _inline_images_into_html(html_text, save_dir / "images"), encoding="utf-8")
        except Exception as e:
            print(f"[collection_export] 单篇 HTML 失败: {e}", flush=True)

    if "pdf" in want and len(articles) <= _SINGLE_PDF_MAX:
        # 与 ZipExporter 一致：篇数较多时只在合并总文档提供，避免数千次浏览器启停
        try:
            d = _single_dir("PDF")
            used_stems = set()
            for i, art in enumerate(articles, start_idx):
                stem = _format_single_stem(art, i, naming_mode, used_stems)
                _render_pdf(_build_single_pdf_html(art, i, now_str, author_name),
                            d / f"{stem}.pdf", save_dir)
        except Exception as e:
            print(f"[collection_export] 单篇 PDF 失败: {e}", flush=True)
    elif "pdf" in want:
        print(f"[collection_export] 篇数较多（{len(articles)} 篇），单篇独立 PDF 已省略，"
              f"全量排版见【合并总文档】", flush=True)

    if "docx" in want:
        try:
            d = _single_dir("Word")
            used_stems = set()
            for i, art in enumerate(articles, start_idx):
                stem = _format_single_stem(art, i, naming_mode, used_stems)
                _build_single_docx(art, i, d / f"{stem}.docx", author_name, save_dir)
        except Exception as e:
            print(f"[collection_export] 单篇 Word 失败: {e}", flush=True)

    if "txt" in want:
        try:
            d = _single_dir("TXT")
            used_stems = set()
            for i, art in enumerate(articles, start_idx):
                stem = _format_single_stem(art, i, naming_mode, used_stems)
                time_line = f"发布时间：{art['create_time']}\n" if art["create_time"] else ""
                body = _strip_dup_title(art.get("_md") or "", art["title"])
                content = (f"标题：{art['title']}\n作者：{art['author'] or author_name}\n"
                           f"{time_line}原文链接：{art['url']}\n\n" + body + f"\n\n[{BRAND_FOOTER_NOTE}]\n")
                (d / f"{stem}.txt").write_text(content, encoding="utf-8")
        except Exception as e:
            print(f"[collection_export] 单篇 TXT 失败: {e}", flush=True)

    # ── 3. 目录索引清单 + xlsx 清单表 ──
    try:
        _build_manifest(articles, save_dir / "00_目录与索引清单.md", author_name, image_mode)
    except Exception as e:
        print(f"[collection_export] 索引清单失败: {e}", flush=True)
    if "xlsx" in want:
        try:
            p = _build_xlsx(articles, save_dir, author_name)
            if p:
                files["xlsx"] = str(p)
        except Exception as e:
            print(f"[collection_export] XLSX 失败: {e}", flush=True)

    # ── 4. 附带导出文件夹自身路径（特殊键 `_folder`，以 _ 开头因此不会与任何导出格式冲突）──
    # 用途：调用方（后台导出任务）需要知道产物落在哪个文件夹，才能提供
    # 「分篇 ZIP / 整个合集文件夹 ZIP」这类整包下载；前端渲染合集下载链接时会剔除该键。
    files["_folder"] = str(save_dir)

    return files


def _build_xlsx(articles: List[Dict], save_dir: Path, author: str) -> Optional[Path]:
    """文章清单表（序号/标题/发布时间/抓取状态/是否原创/摘要/原文链接）"""
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Font
    except ImportError:
        print("[collection_export] 未安装 openpyxl，跳过 xlsx", flush=True)
        return None
    wb = Workbook()
    ws = wb.active
    ws.title = "文章清单"
    headers = ["序号", "文章标题", "发布时间", "抓取状态", "是否原创", "文章摘要", "原文链接"]
    bold = Font(bold=True)
    for col, h in enumerate(headers, 1):
        ws.cell(row=1, column=col, value=h).font = bold
    for i, art in enumerate(articles, 1):
        ws.cell(row=i + 1, column=1, value=i)
        ws.cell(row=i + 1, column=2, value=art["title"])
        ws.cell(row=i + 1, column=3, value=art["create_time"])
        ws.cell(row=i + 1, column=4, value="成功")
        ws.cell(row=i + 1, column=5, value="原创" if art["is_original"] else "非原创")
        ws.cell(row=i + 1, column=6, value=art["digest"])
        ws.cell(row=i + 1, column=7, value=art["url"])
    for col, w in enumerate([6, 45, 18, 10, 10, 50, 60], 1):
        ws.column_dimensions[ws.cell(row=1, column=col).column_letter].width = w
    out = save_dir / f"【{author}】微信公众号文章合集.xlsx"
    wb.save(str(out))
    return out
