# -*- coding: utf-8 -*-
"""
HTML 离线导出引擎（WeChat-Publisher 自有实现）

单篇响应式离线页面：阅读排版、图片自适应、代码块样式、页脚品牌水印。
图片使用文章目录内的本地相对路径（media/...），HTML 文件随目录拷贝即可离线阅读。
"""
import html as html_lib
from datetime import datetime
from pathlib import Path

from .brand import BRAND_FOOTER_NOTE


def _format_publish_time(value) -> str:
    """把发布时间统一格式化为 'YYYY-MM-DD HH:MM'。

    【乱码时间戳根治】publish_time 在元数据里是 10 位 Unix 秒级时间戳
    （如 1771166368），模板此前直接 str() 输出，导出页面的文章头就显示成
    "艺杯羹 ·1789226596 · 原文链接"这种乱码数字。这里统一转成正常日期，
    非 10 位时间戳的值原样返回（已是字符串日期的不受影响）。"""
    text = str(value or "").strip()
    if text.isdigit() and len(text) == 10:
        try:
            return datetime.fromtimestamp(int(text)).strftime("%Y-%m-%d %H:%M")
        except Exception:
            return text
    return text

# 阅读型排版样式（浅色为主，跟随系统暗色偏好）
_PAGE_CSS = """
:root { --ink:#1f2937; --ink-2:#475569; --ink-3:#94a3b8; --accent:#2563eb;
        --bg:#ffffff; --card:#f8fafc; --border:#e5e7eb; }
@media (prefers-color-scheme: dark) {
  :root { --ink:#e2e8f0; --ink-2:#94a3b8; --ink-3:#64748b; --bg:#0f172a;
          --card:#1e293b; --border:#334155; }
}
* { box-sizing: border-box; }
body {
  margin: 0; padding: 24px 16px 48px; background: var(--bg); color: var(--ink);
  font-family: -apple-system, "PingFang SC", "Microsoft YaHei", "Noto Sans CJK SC", sans-serif;
  line-height: 1.85; font-size: 16px; word-break: break-word;
}
main { max-width: 720px; margin: 0 auto; }
h1.doc-title { font-size: 24px; line-height: 1.4; margin: 0 0 10px; }
.doc-meta { color: var(--ink-3); font-size: 13px; margin-bottom: 18px; }
.doc-meta a { color: var(--accent); text-decoration: none; }
hr.doc-divider { border: none; border-top: 1px solid var(--border); margin: 0 0 22px; }
#content img { max-width: 100%; height: auto; display: block; margin: 14px auto; border-radius: 6px; }
#content h1, #content h2, #content h3, #content h4 { line-height: 1.5; margin: 22px 0 10px; }
#content p { margin: 10px 0; }
#content blockquote {
  margin: 14px 0; padding: 10px 16px; background: var(--card);
  border-left: 4px solid var(--accent); color: var(--ink-2); border-radius: 0 6px 6px 0;
}
#content pre {
  background: var(--card); border: 1px solid var(--border); border-radius: 8px;
  padding: 12px 14px; overflow-x: auto; font-size: 13.5px; line-height: 1.6;
}
#content code { font-family: "SF Mono", Consolas, Menlo, monospace; background: var(--card); border-radius: 4px; padding: 1px 5px; font-size: 0.9em; }
#content pre code { background: none; padding: 0; }
#content table { width: 100%; border-collapse: collapse; margin: 14px 0; font-size: 14px; }
#content th, #content td { border: 1px solid var(--border); padding: 8px 10px; text-align: left; }
#content th { background: var(--card); font-weight: 600; }
#content video { max-width: 100%; border-radius: 6px; }
.doc-footer { margin-top: 40px; padding-top: 14px; border-top: 1px solid var(--border);
  color: var(--ink-3); font-size: 12px; text-align: center; }
"""


def build_article_html(title: str, meta: dict, content_html: str) -> str:
    """构建单篇离线 HTML 全文。

    :param title: 文章标题
    :param meta: {"author","source","publish_time","url"}（publish_time 为时间戳或字符串）
    :param content_html: 正文 HTML（图片已本地化）
    """
    meta_parts = []
    if meta.get("author"):
        meta_parts.append(html_lib.escape(str(meta["author"])))
    if meta.get("source"):
        meta_parts.append(html_lib.escape(str(meta["source"])))
    if meta.get("publish_time"):
        # 时间戳统一格式化为可读日期，不再输出原始 10 位数字
        meta_parts.append(html_lib.escape(_format_publish_time(meta["publish_time"])))
    meta_html = " · ".join(meta_parts)
    if meta.get("url"):
        meta_html += f' · <a href="{html_lib.escape(str(meta["url"]))}" target="_blank" rel="noopener">原文链接</a>'

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{html_lib.escape(title)}</title>
<style>{_PAGE_CSS}</style>
</head>
<body>
<main>
  <h1 class="doc-title">{html_lib.escape(title)}</h1>
  <div class="doc-meta">{meta_html}</div>
  <hr class="doc-divider">
  <div id="js_content">
{content_html}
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
