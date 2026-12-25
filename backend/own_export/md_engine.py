# -*- coding: utf-8 -*-
"""
Markdown 导出引擎（WeChat-Publisher 自有实现）

核心管线与本项目主仓库 backend/app/cleaners/html_cleaner.py 保持一致：
BeautifulSoup 清洗 → 图片懒加载修复 → markdownify 转 Markdown → 格式规整。
"""
import re
from bs4 import BeautifulSoup
import markdownify


def clean_and_to_markdown(content_html: str) -> tuple:
    """清洗文章正文 HTML 并转换为 Markdown。

    :param content_html: 文章正文 HTML 片段（图片已本地化为相对路径 media/xxx）
    :return: (cleaned_html, markdown_text)
    """
    if not content_html:
        return "", ""

    soup = BeautifulSoup(content_html, "lxml")

    # 1. 移除无用标签（脚本、样式、iframe、隐藏表单等）
    for tag in soup(["script", "style", "iframe", "noscript", "svg", "button", "input", "form"]):
        tag.decompose()

    # 2. 移除微信文章常见的广告 / 二维码 / 分享组件容器
    ad_selectors = [
        "#js_pc_qr_code", "#js_bottom_share_area", ".rich_media_area_extra",
        "#js_sponsor_ad_area", ".rich_media_tool", "#js_toobar3",
        "#js_profile_qrcode", "#js_like_btn", "#js_view_source",
        ".reward_area", ".qr_code_pc_outer", ".share_dialog",
    ]
    for selector in ad_selectors:
        for tag in soup.select(selector):
            tag.decompose()

    # 3. 修复懒加载图片：统一 data-src -> src，补全协议，剥离冗余属性
    image_urls = []
    for img in soup.find_all("img"):
        src = (
            img.get("data-src")
            or img.get("data-original-src")
            or img.get("data-actualsrc")
            or img.get("src")
            or ""
        ).strip()
        if src:
            if src.startswith("//"):
                src = "https:" + src
            img["src"] = src
            image_urls.append(src)
            # 只保留渲染必需的属性；微信编辑器会把 JS 的 null 写进 title，
            # markdownify 会转成 ![alt](url "null") 破坏下游图片识别，必须剥掉
            for attr in list(img.attrs):
                if attr not in ["src", "alt", "title", "width", "height"]:
                    del img[attr]
            if (img.get("title") or "").strip().lower() == "null":
                del img["title"]
        else:
            img.decompose()

    # 4. 清除隐藏内联样式（微信反爬的 visibility:hidden / opacity:0）
    for tag in soup.find_all(True):
        if tag.get("style"):
            style = tag["style"]
            new_style = re.sub(r'visibility\s*:\s*hidden\s*;?', '', style, flags=re.I)
            new_style = re.sub(r'opacity\s*:\s*0\s*;?', '', new_style, flags=re.I)
            if not new_style.strip():
                del tag["style"]
            else:
                tag["style"] = new_style.strip()

    # 5. 提取 body 内部片段并转为 Markdown
    cleaned_html = soup.body.decode_contents().strip() if soup.body else str(soup).strip()

    md_content = markdownify.markdownify(
        cleaned_html,
        heading_style="ATX",
        code_language="python",
    )

    # 6. 格式规整：压缩 3 个以上连续空行
    md_content = re.sub(r"\n{3,}", "\n\n", md_content).strip()

    return cleaned_html, md_content


def html_to_markdown(content_html: str, meta: dict = None, media_map: dict = None) -> str:
    """对外主入口：HTML → Markdown（带元数据头）。

    meta: {"title", "author", "source", "cover_url", "publish_time"}
    media_map: 原 URL -> 本地相对路径（由下载器构建；本地化已在 HTML 内完成，这里仅用于封面）
    """
    meta = meta or {}
    _, md_text = clean_and_to_markdown(content_html)

    lines = []
    title = meta.get("title") or "未命名文章"
    safe_title = title.replace('"', '\\"')

    # 1. 结构化 YAML Frontmatter（适配 Obsidian / 静态博客 / 数字出版）
    frontmatter = ["---", f'title: "{safe_title}"']
    if meta.get("author"):
        frontmatter.append(f'author: "{meta["author"]}"')
    if meta.get("source"):
        frontmatter.append(f'source: "{meta["source"]}"')
    
    formatted_date = ""
    if meta.get("publish_time"):
        pt = meta["publish_time"]
        try:
            if isinstance(pt, (int, float)) and pt > 100000000:
                import datetime
                formatted_date = datetime.datetime.fromtimestamp(pt).strftime("%Y-%m-%d %H:%M")
            else:
                formatted_date = str(pt)
        except Exception:
            formatted_date = str(pt)
        if formatted_date:
            frontmatter.append(f'date: "{formatted_date}"')

    if meta.get("read_num"):
        frontmatter.append(f'reads: {meta["read_num"]}')
    if meta.get("like_num"):
        frontmatter.append(f'likes: {meta["like_num"]}')
    if meta.get("looking_num"):
        frontmatter.append(f'lookings: {meta["looking_num"]}')
    frontmatter.append("---\n")
    lines.extend(frontmatter)

    # 2. 文章一级标题与引文信息栏
    lines.append(f"# {title}\n")

    info_parts = []
    if meta.get("author"):
        info_parts.append(meta["author"])
    if meta.get("source") and meta.get("source") != meta.get("author"):
        info_parts.append(meta["source"])
    if formatted_date:
        info_parts.append(formatted_date)
    elif meta.get("publish_time") and str(meta["publish_time"]) != "0":
        info_parts.append(str(meta["publish_time"]))
    if meta.get("read_num"):
        r_val = meta["read_num"]
        r_str = f"{r_val / 10000:.1f}万" if r_val >= 10000 else str(r_val)
        info_parts.append(f"阅读 {r_str}")
    if meta.get("like_num"):
        l_val = meta["like_num"]
        l_str = f"{l_val / 10000:.1f}万" if l_val >= 10000 else str(l_val)
        info_parts.append(f"点赞 {l_str}")
    if meta.get("looking_num"):
        k_val = meta["looking_num"]
        k_str = f"{k_val / 10000:.1f}万" if k_val >= 10000 else str(k_val)
        info_parts.append(f"在看 {k_str}")
    if meta.get("url"):
        info_parts.append(f"[原文链接]({meta['url']})")
    elif meta.get("source") and str(meta["source"]).startswith("http"):
        info_parts.append(f"[原文链接]({meta['source']})")

    if info_parts:
        lines.append(f"> 归档信息：{' · '.join(info_parts)}\n")
    if meta.get("cover_url"):
        lines.append(f"![封面]({meta['cover_url']})\n")

    lines.append(md_text)
    return "\n".join(lines).strip() + "\n"
