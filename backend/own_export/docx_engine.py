# -*- coding: utf-8 -*-
"""
Word (.docx) 导出引擎（WeChat-Publisher 自有实现）

渲染管线移植自主仓库 backend/app/exporters/docx_exporter.py：
出版级字阶、代码框、Callout 引用框、Markdown 表格原生化、中文字体严密对齐。
适配为"单篇同步导出"：输入 Markdown 文本 + 文章目录（本地图片），输出 .docx 文件。
"""
import io
import re
import html
from pathlib import Path
from typing import Optional, Dict, List

from docx import Document
from docx.shared import Inches, Pt, RGBColor
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.enum.table import WD_TABLE_ALIGNMENT
from docx.oxml import parse_xml, OxmlElement  # noqa: F401 (OxmlElement 供后续扩展)
from docx.oxml.ns import nsdecls, qn

from .brand import BRAND_OFFICIAL_ACCOUNT, BRAND_FOOTER_NOTE

# ---------------------------------------------------------------------------
# 低级排版工具（表格边框 / 底色 / 内边距 / 字体）
# ---------------------------------------------------------------------------

def set_cell_background(cell, fill_hex: str):
    """设置单元格背景颜色"""
    tcPr = cell._tc.get_or_add_tcPr()
    shd = parse_xml(f'<w:shd {nsdecls("w")} w:fill="{fill_hex}"/>')
    tcPr.append(shd)


def set_cell_margins(cell, top=120, bottom=120, left=160, right=160):
    """设置单元格内边距 (1 pt = 20 dxa)"""
    tcPr = cell._tc.get_or_add_tcPr()
    tcMar = parse_xml(
        f'<w:tcMar {nsdecls("w")}>'
        f'<w:top w:w="{top}" w:type="dxa"/>'
        f'<w:bottom w:w="{bottom}" w:type="dxa"/>'
        f'<w:left w:w="{left}" w:type="dxa"/>'
        f'<w:right w:w="{right}" w:type="dxa"/>'
        f'</w:tcMar>'
    )
    tcPr.append(tcMar)


def set_table_borders(table, color="CBD5E1"):
    """标准浅灰细表格边框"""
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="6" w:space="0" w:color="{color}"/>'
        f'<w:bottom w:val="single" w:sz="8" w:space="0" w:color="{color}"/>'
        f'<w:left w:val="none"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideH w:val="single" w:sz="4" w:space="0" w:color="{color}"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def set_callout_borders(table, border_color="3B82F6"):
    """Callout 引用框：左侧品牌蓝粗边线，其余边框隐藏"""
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="none"/>'
        f'<w:bottom w:val="none"/>'
        f'<w:left w:val="single" w:sz="24" w:space="0" w:color="{border_color}"/>'
        f'<w:right w:val="none"/>'
        f'<w:insideH w:val="none"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def set_codebox_borders(table, border_color="E2E8F0"):
    """代码块四周浅灰细边框"""
    tblPr = table._tbl.tblPr
    borders = parse_xml(
        f'<w:tblBorders {nsdecls("w")}>'
        f'<w:top w:val="single" w:sz="4" w:space="0" w:color="{color_safe(border_color)}"/>'
        f'<w:bottom w:val="single" w:sz="4" w:space="0" w:color="{color_safe(border_color)}"/>'
        f'<w:left w:val="single" w:sz="4" w:space="0" w:color="{color_safe(border_color)}"/>'
        f'<w:right w:val="single" w:sz="4" w:space="0" w:color="{color_safe(border_color)}"/>'
        f'<w:insideH w:val="none"/>'
        f'<w:insideV w:val="none"/>'
        f'</w:tblBorders>'
    )
    tblPr.append(borders)


def color_safe(c: str) -> str:
    """防止颜色值被污染（保持 6 位 hex）"""
    return (c or "E2E8F0").lstrip("#")


def format_run(
    r,
    font_name="Microsoft YaHei",
    font_size=Pt(10.5),
    color=RGBColor(30, 41, 59),
    bold=False,
    italic=False,
    strike=False,
    underline=False
):
    """为 Run 设置字体（同时绑定西文与东亚中文字体，解决中文粗细不均、大小不一）"""
    r.font.name = font_name
    r._r.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'), font_name)
    r.font.size = font_size
    r.font.color.rgb = color
    r.bold = bold
    r.italic = italic
    if strike:
        r.font.strike = True
    if underline:
        r.font.underline = True


# ---------------------------------------------------------------------------
# Markdown 文本预处理与行内样式解析
# ---------------------------------------------------------------------------

_XML_ILLEGAL_RE = re.compile(r'[\x00-\x08\x0B\x0C\x0E-\x1F\x7F]')


def clean_xml_text(text: str) -> str:
    """清除 Word/XML 不支持的 ASCII 控制字符，防止 python-docx 写入时抛 ValueError"""
    if not text:
        return ""
    return _XML_ILLEGAL_RE.sub("", text)


def sanitize_markdown_text(text: str) -> str:
    """预处理并清洗 Markdown/HTML 杂质与转义实体"""
    if not text:
        return ""
    t = clean_xml_text(html.unescape(text))
    t = re.sub(r'\(javascript:[^\)]*\)', '', t, flags=re.IGNORECASE)
    # 移除泄露在普通文本里的未闭合图片 Markdown（会由图片渲染器单独处理）
    t = re.sub(r'!\[(?P<alt>.*?)\]\(\s*(?P<src>[^\s\)"]+)(?:\s+(?:"[^"]*"|\'[^\']*\'))?\s*\)', '', t)
    t = re.sub(r'<br\s*/?>', '\n', t, flags=re.IGNORECASE)
    t = re.sub(r'</?(?:b|strong)>', '**', t, flags=re.IGNORECASE)
    t = re.sub(r'</?(?:i|em)>', '*', t, flags=re.IGNORECASE)
    t = re.sub(r'</?(?:del|s|strike)>', '~~', t, flags=re.IGNORECASE)
    t = re.sub(r'</?code>', '`', t, flags=re.IGNORECASE)
    t = re.sub(r'</?u>', '', t, flags=re.IGNORECASE)
    t = re.sub(r'</?mark>', '', t, flags=re.IGNORECASE)
    t = re.sub(r'</?(?:div|p|span|font|section|article)[^>]*>', '', t, flags=re.IGNORECASE)
    t = re.sub(r'\\([\\`\*_{}\[\]\(\)#\+\-\.!~|])', r'\1', t)
    # 处理孤立未闭合的 **
    if t.count("**") % 2 != 0:
        if t.startswith("**") and t.count("**") == 1:
            t = t[2:]
        elif t.endswith("**") and t.count("**") == 1:
            t = t[:-2]
        else:
            t = t.replace("**", "")
    if t.strip() in ["@目录", "[TOC]", "目录", "[toc]"]:
        return ""
    return t


def add_inline_markdown_runs(
    paragraph,
    text: str,
    default_font_size=Pt(10.5),
    default_color=RGBColor(30, 41, 59),
    is_bold=False,
    is_italic=False
):
    """行内样式分词：**粗体**、*斜体*、***粗斜体***、`代码`、~~删除线~~、[文本](链接)"""
    clean_text = sanitize_markdown_text(text)
    if not clean_text:
        return

    pattern = re.compile(
        r'(`(?P<code>[^`]+)`)'
        r'|(\*\*\*(?P<bold_italic>[^\*]+)\*\*\*)'
        r'|(___(?P<bold_italic2>[^_]+)___)'
        r'|(\*\*(?P<bold>[^\*]+)\*\*)'
        r'|(__(?P<bold2>[^_]+)__)'
        r'|(\*(?P<italic>[^\*]+)\*)'
        r'|(_(?P<italic2>[^_]+)_)'
        r'|(~~(?P<strike>[^~]+)~~)'
        r'|(\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^\)]+)\))'
    )

    last_idx = 0
    for m in pattern.finditer(clean_text):
        start, end = m.span()
        if start > last_idx:
            plain = clean_text[last_idx:start]
            r = paragraph.add_run(plain)
            format_run(r, font_size=default_font_size, color=default_color, bold=is_bold, italic=is_italic)

        if m.group("code"):
            code_sz = max(default_font_size - Pt(0.5), Pt(9))
            r = paragraph.add_run(m.group("code"))
            format_run(r, font_name="Consolas", font_size=code_sz, color=RGBColor(190, 18, 60), bold=is_bold)
        elif m.group("bold_italic") or m.group("bold_italic2"):
            bi_str = m.group("bold_italic") or m.group("bold_italic2")
            r = paragraph.add_run(bi_str)
            format_run(r, font_size=default_font_size, color=RGBColor(15, 23, 42), bold=True, italic=True)
        elif m.group("bold") or m.group("bold2"):
            b_str = m.group("bold") or m.group("bold2")
            r = paragraph.add_run(b_str)
            format_run(r, font_size=default_font_size, color=RGBColor(15, 23, 42), bold=True, italic=is_italic)
        elif m.group("italic") or m.group("italic2"):
            i_str = m.group("italic") or m.group("italic2")
            r = paragraph.add_run(i_str)
            format_run(r, font_size=default_font_size, color=default_color, bold=is_bold, italic=True)
        elif m.group("strike"):
            r = paragraph.add_run(m.group("strike"))
            format_run(r, font_size=default_font_size, color=RGBColor(148, 163, 184), bold=is_bold, italic=is_italic, strike=True)
        elif m.group("link_text"):
            lt = m.group("link_text")
            lu = m.group("link_url")
            if lu.startswith("#"):
                r = paragraph.add_run(lt)
                format_run(r, font_size=default_font_size, color=default_color, bold=is_bold, italic=is_italic)
            else:
                r = paragraph.add_run(lt if lt == lu else f"{lt} ({lu})")
                format_run(r, font_size=default_font_size, color=RGBColor(2, 132, 199), bold=is_bold, italic=is_italic)

        last_idx = end

    if last_idx < len(clean_text):
        r = paragraph.add_run(clean_text[last_idx:])
        format_run(r, font_size=default_font_size, color=default_color, bold=is_bold, italic=is_italic)


# ---------------------------------------------------------------------------
# 块级元素渲染器（引用框 / 代码框 / 表格）
# ---------------------------------------------------------------------------

def render_callout_box(doc: Document, quote_lines: List[str]):
    """Callout 引用框（左侧品牌蓝粗边线 + 淡蓝灰底纹）"""
    if not quote_lines:
        return
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_callout_borders(table, border_color="3B82F6")

    cell = table.cell(0, 0)
    set_cell_background(cell, "F8FAFC")
    set_cell_margins(cell, top=140, bottom=140, left=200, right=180)

    for idx, q_line in enumerate(quote_lines):
        p = cell.paragraphs[0] if idx == 0 else cell.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(3) if idx < len(quote_lines) - 1 else Pt(0)
        p.paragraph_format.line_spacing = 1.3
        add_inline_markdown_runs(p, q_line.strip(), default_font_size=Pt(9.5), default_color=RGBColor(71, 85, 105))

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(4)


def render_code_box(doc: Document, code_text: str):
    """独立代码容器块（Consolas 等宽 + 浅灰底纹）"""
    table = doc.add_table(rows=1, cols=1)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_codebox_borders(table, border_color="E2E8F0")

    cell = table.cell(0, 0)
    set_cell_background(cell, "F8FAFC")
    set_cell_margins(cell, top=140, bottom=140, left=180, right=180)

    p = cell.paragraphs[0]
    p.paragraph_format.space_before = Pt(0)
    p.paragraph_format.space_after = Pt(0)
    p.paragraph_format.line_spacing = 1.18
    r = p.add_run(clean_xml_text(code_text))
    format_run(r, font_name="Consolas", font_size=Pt(9.0), color=RGBColor(30, 41, 59))

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(6)


def render_markdown_table(doc: Document, table_lines: List[str]):
    """Markdown 表格 → 原生 Word 表格（表头灰底加粗 + 隔行斑马线）"""
    rows_data = []
    for line in table_lines:
        line_str = line.strip().strip('|')
        if not line_str or re.match(r'^[\s\-:|]+$', line_str):
            continue
        rows_data.append([c.strip() for c in line_str.split('|')])

    if not rows_data:
        return

    num_cols = max(len(r) for r in rows_data)
    table = doc.add_table(rows=len(rows_data), cols=num_cols)
    table.alignment = WD_TABLE_ALIGNMENT.CENTER
    set_table_borders(table, "CBD5E1")

    for row_idx, row in enumerate(rows_data):
        for col_idx, cell_text in enumerate(row):
            if col_idx >= num_cols:
                continue
            cell = table.cell(row_idx, col_idx)
            set_cell_margins(cell, top=100, bottom=100, left=140, right=140)

            p = cell.paragraphs[0]
            p.paragraph_format.space_before = Pt(0)
            p.paragraph_format.space_after = Pt(0)
            p.paragraph_format.line_spacing = 1.15

            if row_idx == 0:
                set_cell_background(cell, "F1F5F9")
                add_inline_markdown_runs(p, cell_text, default_font_size=Pt(9.5), default_color=RGBColor(15, 23, 42), is_bold=True)
            else:
                set_cell_background(cell, "F8FAFC" if row_idx % 2 == 0 else "FFFFFF")
                add_inline_markdown_runs(p, cell_text, default_font_size=Pt(9.5), default_color=RGBColor(51, 65, 85))

    spacer = doc.add_paragraph()
    spacer.paragraph_format.space_before = Pt(0)
    spacer.paragraph_format.space_after = Pt(6)


# ---------------------------------------------------------------------------
# 图片字节解析（本地 media/ 相对路径 + WebP 兼容）
# ---------------------------------------------------------------------------

_IMG_MD_RE = re.compile(
    r'!\[(?P<alt>.*?)\]\(\s*(?P<src>[^\s\)"]+)(?:\s+(?:"[^"]*"|\'[^\']*\'))?\s*\)'
)


def load_image_bytes(src: str, base_dir: Path) -> Optional[bytes]:
    """解析 Markdown 中的图片地址并返回字节。

    支持两类地址：
      - 本地相对路径（media/img_001.jpg），相对文章目录解析；
      - file:// 之外不做网络请求（导出期间绝不联网，保证速度与稳定）。
    WebP 字节自动经 PIL 转 PNG（python-docx 不支持 WebP）。
    """
    src = (src or "").strip()
    if not src or re.match(r'^https?://', src, re.I):
        # 在线图片：不联网下载（字节映射由调用方预取传入）
        return None

    # 本地相对路径
    candidate = (base_dir / src).resolve()
    if not candidate.exists():
        # 兼容带 ./ 前缀或子目录写法
        candidate = (base_dir / Path(src).name).resolve()
    if not candidate.exists():
        return None
    try:
        raw = candidate.read_bytes()
    except Exception:
        return None

    # WebP → PNG 兼容转换
    if raw[:4] == b'RIFF' and b'WEBP' in raw[:16]:
        try:
            from PIL import Image
            im = Image.open(io.BytesIO(raw))
            buf = io.BytesIO()
            im.save(buf, format="PNG")
            return buf.getvalue()
        except Exception:
            return None
    return raw


# ---------------------------------------------------------------------------
# 单篇渲染主入口
# ---------------------------------------------------------------------------

def setup_document_styles(doc: Document):
    """全局 Word 样式：页边距、页脚水印、Normal 中文字体锁定"""
    try:
        for section in doc.sections:
            section.top_margin = Inches(1.0)
            section.bottom_margin = Inches(1.0)
            section.left_margin = Inches(1.1)
            section.right_margin = Inches(1.1)

            footer = section.footer
            footer_p = footer.paragraphs[0] if footer.paragraphs else footer.add_paragraph()
            footer_p.text = f"📖 微信公众号【{BRAND_OFFICIAL_ACCOUNT}】整理排版 · 仅供个人离线学习交流"
            footer_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            if footer_p.runs:
                format_run(footer_p.runs[0], font_size=Pt(8.5), color=RGBColor(148, 163, 184), italic=True)

        style_normal = doc.styles['Normal']
        font = style_normal.font
        font.name = 'Microsoft YaHei'
        font.size = Pt(10.5)
        font.color.rgb = RGBColor(30, 41, 59)
        style_normal._element.get_or_add_rPr().get_or_add_rFonts().set(qn('w:eastAsia'), 'Microsoft YaHei')
    except Exception:
        pass


def append_article_content_to_docx(
    doc: Document,
    meta: dict,
    content_markdown: str,
    base_dir: Path,
):
    """逐篇渲染排版（大标题 → 元数据栏 → 正文逐行解析引擎 → 页脚）。

    meta: {"title", "author", "source", "publish_time", "url"}
    base_dir: 文章目录（用于解析 media/ 相对路径图片）
    """
    title = clean_xml_text(meta.get("title") or "未命名文章")

    # 1. 文章大标题（18pt 加粗深蓝）
    h_p = doc.add_paragraph()
    h_p.paragraph_format.space_before = Pt(16)
    h_p.paragraph_format.space_after = Pt(6)
    h_r = h_p.add_run(title)
    format_run(h_r, font_size=Pt(18), color=RGBColor(15, 23, 42), bold=True)

    # 2. 原文说明栏（作者/来源/时间）—— 缺失项自动跳过，不出现"未知时间"
    orig_parts = [meta.get("author") or "", meta.get("source") or ""]
    if meta.get("publish_time") and str(meta["publish_time"]).strip():
        orig_parts.append(str(meta["publish_time"]).strip())
    orig_parts = [p for p in orig_parts if p]
    if orig_parts:
        orig_p = doc.add_paragraph()
        orig_p.paragraph_format.space_before = Pt(0)
        orig_p.paragraph_format.space_after = Pt(2)
        prefix = orig_p.add_run("📰 原文：")
        format_run(prefix, font_size=Pt(9), color=RGBColor(100, 116, 139), bold=True)
        val = orig_p.add_run("  ·  ".join(orig_parts))
        format_run(val, font_size=Pt(9), color=RGBColor(71, 85, 105))

    # 3. 原文链接
    if meta.get("url"):
        link_p = doc.add_paragraph()
        link_p.paragraph_format.space_before = Pt(0)
        link_p.paragraph_format.space_after = Pt(8)
        link_prefix = link_p.add_run("🔗 原文链接：")
        format_run(link_prefix, font_size=Pt(9), color=RGBColor(100, 116, 139), bold=True)
        link_val = link_p.add_run(meta["url"])
        format_run(link_val, font_size=Pt(9), color=RGBColor(2, 132, 199))

    # 装饰分割线
    div_p = doc.add_paragraph()
    div_p.paragraph_format.space_before = Pt(0)
    div_p.paragraph_format.space_after = Pt(12)
    div_r = div_p.add_run("―" * 45)
    format_run(div_r, font_size=Pt(8), color=RGBColor(226, 232, 240))

    # 4. 正文逐行解析引擎
    lines = (content_markdown or "").replace("\r\n", "\n").split("\n")

    # 剔除正文头部重复的标题 / 孤立时间行 / 作者行
    clean_title_str = title.strip().lower()
    start_idx = 0
    while start_idx < len(lines):
        line_clean = lines[start_idx].strip()
        if not line_clean:
            start_idx += 1
            continue
        line_no_hash = re.sub(r'^#+\s*', '', line_clean).strip().lower()
        if line_no_hash == clean_title_str or line_clean.startswith(title):
            start_idx += 1
            continue
        pt = str(meta.get("publish_time") or "")
        if pt and (line_clean == pt or (pt in line_clean and len(line_clean) < 30)):
            start_idx += 1
            continue
        if line_clean.startswith(("作者：", "作者:", "来源：", "来源:")) and len(line_clean) < 40:
            start_idx += 1
            continue
        break
    lines = lines[start_idx:]

    in_code_block = False
    code_buffer: List[str] = []
    quote_buffer: List[str] = []
    table_buffer: List[str] = []

    def flush_quote():
        nonlocal quote_buffer
        if quote_buffer:
            render_callout_box(doc, quote_buffer)
            quote_buffer = []

    def flush_table():
        nonlocal table_buffer
        if table_buffer:
            render_markdown_table(doc, table_buffer)
            table_buffer = []

    # 预处理：合并孤立的项目符号行（跳过空行找内容）
    processed_lines = []
    i = 0
    while i < len(lines):
        curr = lines[i].strip()
        if curr in ["•", "●", "·", "▪", "▫", "-", "*", "+"]:
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1
            if j < len(lines):
                next_l = lines[j].strip()
                if next_l and not next_l.startswith(("#", "```", ">", "|")):
                    processed_lines.append(f"• {next_l}")
                    i = j + 1
                    continue
        processed_lines.append(lines[i])
        i += 1

    for line in processed_lines:
        stripped = line.strip()

        # 文末互动 / 版权等阻断信号：直接结束渲染
        if stripped in ["分享：", "喜欢", "赠金点", "赞赏"] or \
           re.match(r'^(?:阅读[┊|]|收藏\s*\(|.*┊打印|Copyright ©|顶\(\d+\))', stripped):
            break

        # 1. 代码块
        if stripped.startswith("```"):
            flush_quote()
            flush_table()
            if in_code_block:
                code_text = "\n".join(code_buffer)
                if code_text.strip():
                    render_code_box(doc, code_text)
                code_buffer = []
                in_code_block = False
            else:
                in_code_block = True
            continue
        if in_code_block:
            code_buffer.append(line)
            continue

        # 2. 引用块
        if stripped.startswith(">"):
            flush_table()
            content_in_quote = re.sub(r'^>\s?', '', stripped)
            if content_in_quote:
                quote_buffer.append(content_in_quote)
            continue
        else:
            flush_quote()

        # 3. 表格
        if stripped.startswith("|") and ("|" in stripped[1:] or stripped.endswith("|")):
            table_buffer.append(stripped)
            continue
        else:
            flush_table()

        if not stripped:
            continue

        # 4. 图片（本地相对路径优先；在线图片绝不联网，降级为占位说明）
        img_match = _IMG_MD_RE.search(stripped)
        if not img_match:
            img_match = re.search(r'<img[^>]+src=["\'](?P<src>[^"\']+)["\'](?:[^>]*alt=["\'](?P<alt>[^"\']*)["\'])?', stripped, re.I)

        if img_match:
            flush_quote()
            flush_table()
            alt = (img_match.group("alt") or "").strip()
            src = img_match.group("src").strip()

            raw_bytes = load_image_bytes(src, base_dir)
            inserted = False
            if raw_bytes and len(raw_bytes) > 100:
                try:
                    img_bio = io.BytesIO(raw_bytes)
                    img_p = doc.add_paragraph()
                    img_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                    img_p.paragraph_format.space_before = Pt(8)
                    img_p.paragraph_format.space_after = Pt(2)
                    img_run = img_p.add_run()
                    img_run.add_picture(img_bio, width=Inches(5.5))
                    inserted = True
                except Exception:
                    inserted = False

            if not inserted:
                # 绝不把丑陋的 ![alt](url) 原始语法暴露进 Word
                clean_alt = alt if alt and not alt.startswith("http") else "插图"
                fallback_p = doc.add_paragraph()
                fallback_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                fallback_p.paragraph_format.space_before = Pt(4)
                fallback_p.paragraph_format.space_after = Pt(4)
                f_run = fallback_p.add_run(f"🖼️ [{clean_alt}]")
                format_run(f_run, font_size=Pt(9), color=RGBColor(148, 163, 184), italic=True)
            elif alt and len(alt) < 50 and not alt.startswith("http"):
                cap_p = doc.add_paragraph()
                cap_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                cap_p.paragraph_format.space_after = Pt(6)
                cap_r = cap_p.add_run(f"▲ {alt}")
                format_run(cap_r, font_size=Pt(8.5), color=RGBColor(148, 163, 184), italic=True)
            continue

        # 5. 分割线
        if re.match(r'^(?:-{3,}|\*{3,}|_{3,})$', stripped):
            sep_p = doc.add_paragraph()
            sep_p.paragraph_format.space_before = Pt(6)
            sep_p.paragraph_format.space_after = Pt(8)
            sep_r = sep_p.add_run("――――――――――――――――――――――――――――――――――――――――――")
            format_run(sep_r, font_size=Pt(8), color=RGBColor(226, 232, 240))
            continue

        # 6. 各级标题（字号阶梯）
        h_match = re.match(r'^(#{1,6})\s+(.*)', stripped)
        if h_match:
            hashes, h_text = h_match.group(1), h_match.group(2)
            h_text = re.sub(r'\s+#+$', '', h_text).strip()
            level = len(hashes)

            h = doc.add_paragraph()
            if level == 1:
                h.paragraph_format.space_before = Pt(14)
                h.paragraph_format.space_after = Pt(4)
                add_inline_markdown_runs(h, h_text, default_font_size=Pt(16), default_color=RGBColor(15, 23, 42), is_bold=True)
            elif level == 2:
                h.paragraph_format.space_before = Pt(12)
                h.paragraph_format.space_after = Pt(4)
                add_inline_markdown_runs(h, h_text, default_font_size=Pt(14), default_color=RGBColor(30, 41, 59), is_bold=True)
            elif level == 3:
                h.paragraph_format.space_before = Pt(9)
                h.paragraph_format.space_after = Pt(3)
                add_inline_markdown_runs(h, h_text, default_font_size=Pt(12), default_color=RGBColor(51, 65, 85), is_bold=True)
            elif level == 4:
                h.paragraph_format.space_before = Pt(6)
                h.paragraph_format.space_after = Pt(2)
                add_inline_markdown_runs(h, h_text, default_font_size=Pt(11), default_color=RGBColor(71, 85, 105), is_bold=True)
            else:
                h.paragraph_format.space_before = Pt(5)
                h.paragraph_format.space_after = Pt(2)
                add_inline_markdown_runs(h, h_text, default_font_size=Pt(10.5), default_color=RGBColor(100, 116, 139), is_bold=True)
            continue

        # 7. 列表项
        ul_match = re.match(r'^(?:[•●·▪▫\-\*\+])\s+(.*)', stripped)
        if ul_match:
            item_text = ul_match.group(1)
            leading_spaces = len(line) - len(line.lstrip())
            indent_level = min(leading_spaces // 2, 4)

            lp = doc.add_paragraph()
            lp.paragraph_format.left_indent = Inches(0.22 * (indent_level + 1))
            lp.paragraph_format.space_before = Pt(0)
            lp.paragraph_format.space_after = Pt(2.5)
            lp.paragraph_format.line_spacing = 1.3
            bullet_r = lp.add_run("• ")
            format_run(bullet_r, font_size=Pt(10.5), color=RGBColor(37, 99, 235), bold=True)
            add_inline_markdown_runs(lp, item_text, default_font_size=Pt(10.5), default_color=RGBColor(30, 41, 59))
            continue

        ol_match = re.match(r'^(\(?\d+[\.\、\)]|\([一二三四五六七八九十]+\)|[①②③④⑤⑥⑦⑧⑨⑩])\s*(.*)', stripped)
        if ol_match:
            num_prefix = ol_match.group(1)
            item_text = ol_match.group(2)
            leading_spaces = len(line) - len(line.lstrip())
            indent_level = min(leading_spaces // 2, 4)

            lp = doc.add_paragraph()
            lp.paragraph_format.left_indent = Inches(0.24 * (indent_level + 1))
            lp.paragraph_format.space_before = Pt(0)
            lp.paragraph_format.space_after = Pt(2.5)
            lp.paragraph_format.line_spacing = 1.3
            num_r = lp.add_run(f"{num_prefix} ")
            format_run(num_r, font_size=Pt(10.5), color=RGBColor(37, 99, 235), bold=True)
            add_inline_markdown_runs(lp, item_text, default_font_size=Pt(10.5), default_color=RGBColor(30, 41, 59))
            continue

        # 8. 普通正文段落（10.5pt，行距 1.35）
        p = doc.add_paragraph()
        p.paragraph_format.space_before = Pt(0)
        p.paragraph_format.space_after = Pt(4.5)
        p.paragraph_format.line_spacing = 1.35
        add_inline_markdown_runs(p, stripped, default_font_size=Pt(10.5), default_color=RGBColor(30, 41, 59))

    # 收尾未闭合 buffer
    flush_quote()
    flush_table()

    # 页脚水印
    end_p = doc.add_paragraph()
    end_p.paragraph_format.space_before = Pt(16)
    end_p.paragraph_format.space_after = Pt(8)
    end_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    end_r = end_p.add_run(BRAND_FOOTER_NOTE)
    format_run(end_r, font_size=Pt(8.5), color=RGBColor(148, 163, 184), italic=True)


def markdown_to_docx(content_markdown: str, meta: dict, base_dir: Path, out_path: Path) -> bool:
    """单篇 Markdown → DOCX 文件。

    :param content_markdown: 文章 Markdown 全文
    :param meta: {"title","author","source","publish_time","url"}
    :param base_dir: 文章目录（解析 media/ 本地图片）
    :param out_path: 输出 .docx 绝对路径
    :return: 是否成功
    """
    try:
        doc = Document()
        setup_document_styles(doc)
        append_article_content_to_docx(doc, meta, content_markdown, base_dir)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        doc.save(str(out_path))
        return out_path.exists() and out_path.stat().st_size > 0
    except Exception as e:
        import logging
        logging.getLogger(__name__).warning("[own_export.docx] 渲染失败: %s", e, exc_info=True)
        print(f"[own_export.docx] 渲染失败: {e}", flush=True)
        return False
