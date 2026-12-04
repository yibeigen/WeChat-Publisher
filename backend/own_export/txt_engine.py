# -*- coding: utf-8 -*-
"""
纯文本导出引擎（WeChat-Publisher 自有实现）

BeautifulSoup 提取正文纯文本：剔除脚本样式与隐藏元素，保留段落结构，
供 AI 一键转写、全文检索等纯文本场景使用。
"""
import re
from bs4 import BeautifulSoup


def html_to_text(content_html: str) -> str:
    """HTML → 纯文本（保留段落与换行结构）"""
    if not content_html:
        return ""

    soup = BeautifulSoup(content_html, "lxml")

    # 移除不可见/无文本价值的标签
    for tag in soup(["script", "style", "iframe", "noscript", "svg", "button", "input", "form"]):
        tag.decompose()

    # 图片降级为 [图: alt] 占位，保留"此处有图"的语义信息
    for img in soup.find_all("img"):
        alt = (img.get("alt") or "").strip()
        img.replace_with(f"[图: {alt}]" if alt else "[图]")

    # 块级元素后补换行，保证段落边界清晰
    block_tags = ["p", "div", "section", "li", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "blockquote", "pre"]
    for tag in soup.find_all(block_tags):
        tag.append("\n")

    text = soup.get_text()

    # 规整空白：压缩连续空行、去除行尾空白
    lines = [ln.rstrip() for ln in text.splitlines()]
    text = "\n".join(lines)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
