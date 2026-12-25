# -*- coding: utf-8 -*-
"""
HTML 离线导出引擎（WeChat-Publisher 自有实现）

高保真还原微信公众号官方阅读排版：
  - 正文容器为 #js_content（修复此前 CSS 选择器错写成 #content 导致全部样式失效、大图右侧溢出的 Bug）
  - 677px 官方阅读列宽居中 + 柔和灰底白纸阅读卡（打印/PDF 自动转为纯白无边框）
  - 强制约束所有图片/嵌套 section/长 URL 不得超出正文列宽
  - 自动去重作者与来源、格式化 10 位 Unix 时间戳、剔除正文残留 <script>
"""
import html as html_lib
import re
from datetime import datetime
from pathlib import Path

from .brand import BRAND_FOOTER_NOTE


def _format_publish_time(value) -> str:
    """把发布时间统一格式化为 'YYYY-MM-DD HH:MM'。"""
    text = str(value or "").strip()
    if not text or text == "0":
        return ""
    if text.isdigit() and len(text) == 10:
        try:
            return datetime.fromtimestamp(int(text)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return text
    return text


def _strip_scripts(content_html: str) -> str:
    """剔除正文 HTML 里残留的 <script> 标签，防止离线打开时执行无关脚本"""
    if not content_html:
        return ""
    return re.sub(r"<script\b[^>]*>[\s\S]*?</script>", "", content_html, flags=re.IGNORECASE).strip()


# 微信公众号官方阅读排版样式（浅色为主，跟随系统暗色偏好）
_PAGE_CSS = """
:root {
  --ink: rgba(0, 0, 0, 0.9);
  --ink-2: rgba(0, 0, 0, 0.6);
  --ink-3: rgba(0, 0, 0, 0.4);
  --wx-link: #576b95;
  --wx-green: #07c160;
  --page-bg: #f5f5f5;
  --paper-bg: #ffffff;
  --card: #f7f7f7;
  --border: #e7e7e7;
}
@media (prefers-color-scheme: dark) {
  :root {
    --ink: rgba(255, 255, 255, 0.88);
    --ink-2: rgba(255, 255, 255, 0.62);
    --ink-3: rgba(255, 255, 255, 0.42);
    --wx-link: #7d90a9;
    --page-bg: #111111;
    --paper-bg: #191919;
    --card: #242424;
    --border: #2c2c2c;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; overflow-x: hidden; }
body {
  padding: 28px 16px 56px;
  background: var(--page-bg);
  color: var(--ink);
  font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  line-height: 1.75;
  font-size: 16px;
  word-wrap: break-word;
  overflow-wrap: break-word;
}
main.wx-article {
  width: 100%;
  max-width: 677px;
  margin: 0 auto;
  padding: 36px 32px 48px;
  background: var(--paper-bg);
  border-radius: 6px;
  box-shadow: 0 1px 4px rgba(0, 0, 0, 0.05);
}
h1.doc-title {
  font-size: 22px;
  font-weight: 700;
  line-height: 1.4;
  margin: 0 0 12px;
  color: var(--ink);
  letter-spacing: 0.02em;
}
.doc-meta {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px 12px;
  color: var(--ink-3);
  font-size: 14px;
  line-height: 1.5;
  margin-bottom: 22px;
}
.doc-meta .meta-author { color: var(--ink-2); }
.doc-meta .meta-source,
.doc-meta a { color: var(--wx-link); text-decoration: none; }
.doc-meta a:hover { text-decoration: underline; }
hr.doc-divider { border: none; border-top: 1px solid var(--border); margin: 0 0 22px; }

/* 核心修复：精确匹配 #js_content（兼容 #content） */
#js_content, #content {
  visibility: visible !important;
  opacity: 1 !important;
  width: 100%;
  max-width: 100%;
  overflow-x: hidden;
  font-size: 16px;
  line-height: 1.75;
  letter-spacing: 0.034em;
  color: var(--ink);
  text-align: justify;
  word-wrap: break-word;
  overflow-wrap: break-word;
}
#js_content section,
#js_content div,
#js_content figure,
#js_content p,
#js_content blockquote,
#content section,
#content div,
#content figure,
#content p,
#content blockquote {
  max-width: 100% !important;
  box-sizing: border-box;
}
#js_content img, #content img {
  max-width: 100% !important;
  height: auto !important;
  vertical-align: middle;
}
#js_content img.rich_pages, #js_content img.wxw-img,
#content img.rich_pages, #content img.wxw-img {
  border-radius: 4px;
}
#js_content p, #content p {
  min-height: 1em;
  margin-top: 0;
  margin-bottom: 0;
  overflow-wrap: break-word;
  word-break: break-word;
}
#js_content a, #content a {
  color: var(--wx-link);
  text-decoration: none;
  overflow-wrap: anywhere;
  word-break: break-word;
}
#js_content h1, #js_content h2, #js_content h3, #js_content h4,
#content h1, #content h2, #content h3, #content h4 {
  line-height: 1.5;
  margin: 20px 0 10px;
}
#js_content blockquote, #content blockquote {
  margin: 14px 0;
  padding: 10px 16px;
  background: var(--card);
  border-left: 4px solid var(--wx-green);
  color: var(--ink-2);
  border-radius: 0 4px 4px 0;
}
#js_content pre, #content pre {
  max-width: 100%;
  background: var(--card);
  border: 1px solid var(--border);
  border-radius: 6px;
  padding: 12px 14px;
  overflow-x: auto;
  font-size: 13.5px;
  line-height: 1.6;
  text-align: left;
}
#js_content code, #content code {
  font-family: "SF Mono", Consolas, Menlo, monospace;
  background: var(--card);
  border-radius: 4px;
  padding: 1px 5px;
  font-size: 0.9em;
}
#js_content pre code, #content pre code { background: none; padding: 0; }
#js_content table, #content table {
  width: 100%;
  max-width: 100%;
  border-collapse: collapse;
  margin: 14px 0;
  font-size: 14px;
}
#js_content th, #js_content td,
#content th, #content td {
  border: 1px solid var(--border);
  padding: 8px 10px;
  text-align: left;
}
#js_content th, #content th { background: var(--card); font-weight: 600; }
#js_content video, #js_content iframe,
#content video, #content iframe {
  max-width: 100% !important;
  border-radius: 6px;
}
.doc-footer {
  margin-top: 38px;
  padding-top: 16px;
  border-top: 1px solid var(--border);
  color: var(--ink-3);
  font-size: 12px;
  text-align: center;
}
@media (max-width: 720px) {
  body { padding: 0; background: var(--paper-bg); }
  main.wx-article { padding: 22px 16px 36px; border-radius: 0; box-shadow: none; }
}
"""


def build_article_html(title: str, meta: dict, content_html: str) -> str:
    """构建单篇高保真微信官方风格离线 HTML 全文。

    :param title: 文章标题
    :param meta: {"author","source","publish_time","url"}（publish_time 为时间戳或字符串）
    :param content_html: 正文 HTML（图片已本地化）
    """
    author = str(meta.get("author") or "").strip()
    source = str(meta.get("source") or "").strip()
    pub_time = _format_publish_time(meta.get("publish_time"))

    meta_items = []
    if author:
        meta_items.append(f'<span class="meta-author">{html_lib.escape(author)}</span>')
    # 作者与公众号名称相同时去重，避免出现 "艺杯羹 · 艺杯羹"
    if source and source != author:
        meta_items.append(f'<span class="meta-source">{html_lib.escape(source)}</span>')
    if pub_time:
        meta_items.append(f'<span class="meta-time">{html_lib.escape(pub_time)}</span>')
    if meta.get("url"):
        meta_items.append(
            f'<a href="{html_lib.escape(str(meta["url"]))}" target="_blank" rel="noopener">阅读原文</a>'
        )
    meta_html = "".join(meta_items)

    clean_content = _strip_scripts(content_html)

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html_lib.escape(title)}</title>
<style>{_PAGE_CSS}</style>
</head>
<body>
<main class="wx-article">
  <h1 class="doc-title">{html_lib.escape(title)}</h1>
  <div class="doc-meta">{meta_html}</div>
  <hr class="doc-divider">
  <div id="js_content">
{clean_content}
  </div>
  <div class="doc-footer">{html_lib.escape(BRAND_FOOTER_NOTE)}</div>
</main>
</body>
</html>
"""


def save_article_html(title: str, meta: dict, content_html: str, out_path: Path) -> bool:
    """生成单篇离线 HTML 文件，返回是否成功"""
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(build_article_html(title, meta, content_html), encoding="utf-8")
        return out_path.exists() and out_path.stat().st_size > 0
    except Exception:
        return False
