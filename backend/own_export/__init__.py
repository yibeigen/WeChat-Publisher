# -*- coding: utf-8 -*-
"""
own_export：WeChat-Publisher 自有导出引擎统一入口

将单篇文章的正文 HTML 一次性转换为各格式文件（引擎实现源自本项目主仓库
backend/app/exporters/ 与 cleaners/，适配为同步逐篇调用）：

  - Markdown  (md_engine,  markdownify 管线)
  - 纯文本    (txt_engine, BeautifulSoup 提取)
  - 离线 HTML (html_engine, 自有阅读排版模板)
  - PDF       (pdf_engine,  自有排版模板 + 系统浏览器无头渲染)
  - Word      (docx_engine, 出版级 DOCX 渲染器)
"""
from pathlib import Path
from typing import Dict, List, Optional, Set

from .brand import BRAND_OFFICIAL_ACCOUNT  # noqa: F401
from . import md_engine, txt_engine, html_engine, pdf_engine, docx_engine

# 支持的导出格式集合
SUPPORTED_FORMATS = {"md", "html", "txt", "pdf", "docx"}


def export_article_formats(
    content_html: str,
    meta: dict,
    art_dir: Path,
    formats: Optional[Set[str]] = None,
) -> Dict[str, str]:
    """将单篇文章正文转换为指定格式的文件。

    :param content_html: 正文 HTML（图片已本地化为 media/ 相对路径）
    :param meta: {"title","author","source","publish_time","url"}
    :param art_dir: 文章输出目录（HTML/图片所在位置，也是各格式文件的落盘处）
    :param formats: 需要生成的格式集合；None 表示全部生成
    :return: {"md": 绝对路径, "html": ..., "txt": ..., "pdf": ..., "docx": ...}（仅含成功项）
    """
    safe_title = meta.get("safe_title") or "article"
    want = set(formats) if formats else set(SUPPORTED_FORMATS)
    files: Dict[str, str] = {}

    # ── Markdown：markdownify 管线（html→md 转换内部会做清洗）──
    if "md" in want:
        try:
            md_text = md_engine.html_to_markdown(content_html, meta=meta)
            p = art_dir / f"{safe_title}.md"
            p.write_text(md_text, encoding="utf-8")
            if p.exists() and p.stat().st_size > 0:
                files["md"] = str(p)
        except Exception:
            pass

    # ── 纯文本 ──
    if "txt" in want:
        try:
            text = txt_engine.html_to_text(content_html)
            p = art_dir / "content.txt"
            p.write_text(text, encoding="utf-8")
            if p.exists() and p.stat().st_size > 0:
                files["txt"] = str(p)
        except Exception:
            pass

    # ── 离线 HTML（自有排版模板）──
    if "html" in want:
        try:
            p = art_dir / f"{safe_title}.html"
            if html_engine.save_article_html(meta.get("title") or safe_title, meta, content_html, p):
                files["html"] = str(p)
        except Exception:
            pass

    # ── PDF（自有排版模板 + 浏览器渲染；依赖 HTML 内容而非文件）──
    if "pdf" in want:
        try:
            p = art_dir / f"{safe_title}.pdf"
            if pdf_engine.save_article_pdf(meta.get("title") or safe_title, meta, content_html, p):
                files["pdf"] = str(p)
        except Exception:
            pass

    # ── Word（出版级 DOCX 渲染器；吃 Markdown 文本）──
    if "docx" in want:
        try:
            # 复用上面已生成的 Markdown（避免重复转换）；没有则现场转一次
            md_text = files.get("md")
            if md_text:
                md_content = Path(md_text).read_text(encoding="utf-8")
            else:
                md_content = md_engine.html_to_markdown(content_html, meta=meta)
            p = art_dir / f"{safe_title}.docx"
            if docx_engine.markdown_to_docx(md_content, meta, art_dir, p):
                files["docx"] = str(p)
        except Exception:
            pass

    return files
