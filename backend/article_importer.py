"""
文章批量导入与数据清洗引擎
支持从 MMTLS 原生协议直连抓取包、微信全量数据包、Excel (.xlsx)、JSON、CSV 等多源全量历史文章
智能批量去重并导入本地文章库，无缝对接现有批量下载、图文排版与视频制作功能。
"""

import os
import json
import csv
import time
import hashlib
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from backend.config import DATA_DIR, load_json, save_json, normalize_wechat_url, ACCOUNTS_FILE

ARTICLE_LIST_DIR = DATA_DIR / "article_lists"


def _article_list_path(fakeid: str) -> Path:
    """计算公众号文章列表持久化文件路径"""
    digest = hashlib.md5(fakeid.encode("utf-8")).hexdigest()
    return ARTICLE_LIST_DIR / f"{digest}.json"


def _parse_timestamp(val: Any) -> int:
    """尝试将各种格式的发布时间解析为秒级 Unix 时间戳"""
    if val is None or val == "":
        return 0
    # 纯数值或浮点
    if isinstance(val, (int, float)):
        ts = int(val)
        if ts > 100000000000:  # 毫秒戳转秒
            ts = ts // 1000
        return ts

    s = str(val).strip()
    if not s:
        return 0
    if s.isdigit():
        ts = int(s)
        if ts > 100000000000:
            ts = ts // 1000
        return ts

    # 尝试常见日期格式
    formats = [
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%d",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y/%m/%d",
        "%Y年%m月%d日 %H:%M:%S",
        "%Y年%m月%d日",
    ]
    for fmt in formats:
        try:
            dt = datetime.strptime(s, fmt)
            return int(dt.timestamp())
        except Exception:
            pass

    return 0


def _normalize_item(raw: Dict[str, Any], default_author: str = "") -> Optional[Dict[str, Any]]:
    """将来自不同导出源的单条记录标准化为系统的文章字典格式"""
    # 提取标题
    title = str(
        raw.get("title")
        or raw.get("标题")
        or raw.get("文章标题")
        or raw.get("name")
        or ""
    ).strip()
    if not title:
        return None

    # 提取链接
    link = str(
        raw.get("link")
        or raw.get("url")
        or raw.get("文章链接")
        or raw.get("链接")
        or raw.get("doc_url")
        or ""
    ).strip()
    if not link:
        return None

    # 规范化微信文章 URL
    link = normalize_wechat_url(link)

    # 提取发布时间
    update_time = _parse_timestamp(
        raw.get("update_time")
        or raw.get("publish_time")
        or raw.get("create_time")
        or raw.get("发布时间")
        or raw.get("时间")
        or raw.get("date")
        or raw.get("time")
    )

    # 封面图
    cover = str(
        raw.get("cover")
        or raw.get("pic_url")
        or raw.get("thumb_url")
        or raw.get("封面")
        or raw.get("封面图")
        or raw.get("封面链接")
        or ""
    ).strip()

    # 摘要
    digest = str(
        raw.get("digest")
        or raw.get("description")
        or raw.get("摘要")
        or raw.get("简介")
        or ""
    ).strip()

    # 作者/公众号
    author = str(
        raw.get("author")
        or raw.get("作者")
        or raw.get("公众号")
        or raw.get("account_name")
        or default_author
        or ""
    ).strip()

    # 文章 ID
    art_id = str(raw.get("id") or raw.get("article_id") or raw.get("mid") or "").strip()
    if not art_id:
        # 用链接中的关键段或哈希作为兜底 ID
        if "/s/" in link:
            art_id = link.split("/s/")[-1].split("?")[0].replace("/", "_")
        else:
            art_id = hashlib.md5(link.encode("utf-8")).hexdigest()[:16]

    # 提取阅读量、点赞数、在看数等数据指标
    def _parse_num(v: Any) -> int:
        if v is None or v == "":
            return 0
        try:
            if isinstance(v, (int, float)):
                return int(v)
            s_val = str(v).strip().lower()
            if "w" in s_val or "万" in s_val:
                s_num = s_val.replace("w", "").replace("万", "").replace("+", "").strip()
                return int(float(s_num) * 10000)
            if "k" in s_val:
                s_num = s_val.replace("k", "").replace("+", "").strip()
                return int(float(s_num) * 1000)
            digits = "".join(ch for ch in s_val if ch.isdigit())
            if digits:
                return int(digits)
        except Exception:
            pass
        return 0

    read_num = _parse_num(
        raw.get("read_num")
        or raw.get("阅读数")
        or raw.get("阅读")
        or raw.get("阅读量")
        or raw.get("reads")
        or raw.get("views")
    )
    like_num = _parse_num(
        raw.get("like_num")
        or raw.get("点赞数")
        or raw.get("点赞")
        or raw.get("likes")
    )
    looking_num = _parse_num(
        raw.get("looking_num")
        or raw.get("在看数")
        or raw.get("在看")
        or raw.get("looking")
    )

    raw_albums = raw.get("albums")
    albums: List[Dict[str, str]] = []
    if isinstance(raw_albums, list):
        seen_aid = set()
        for alb in raw_albums:
            if isinstance(alb, dict):
                aid = str(alb.get("id") or alb.get("album_id") or "").strip()
                atitle = str(alb.get("title") or "").strip()
                aurl = str(alb.get("url") or "").strip()
                if (aid or atitle) and (aid or atitle) not in seen_aid:
                    seen_aid.add(aid or atitle)
                    albums.append({"id": aid or atitle, "title": atitle or aid, "url": aurl})

    item = {
        "title": title,
        "link": link,
        "cover": cover,
        "digest": digest,
        "author": author,
        "update_time": update_time,
        "read_num": read_num,
        "like_num": like_num,
        "looking_num": looking_num,
        "is_original": bool(raw.get("is_original", True)),
        "item_show_type": int(raw.get("item_show_type", 0) or 0),
        "id": art_id,
    }
    if albums:
        item["albums"] = albums
    return item


def parse_articles_from_json(content: str) -> Tuple[List[Dict[str, Any]], str]:
    """解析 JSON 文本中的文章列表"""
    data = json.loads(content)
    detected_author = ""
    raw_list = []

    if isinstance(data, list):
        raw_list = data
    elif isinstance(data, dict):
        detected_author = data.get("account_name") or data.get("nickname") or data.get("name") or ""
        # 常见嵌套层
        for key in ("articles", "list", "data", "items", "rows"):
            if isinstance(data.get(key), list):
                raw_list = data[key]
                break

    articles = []
    for item in raw_list:
        if isinstance(item, dict):
            norm = _normalize_item(item, default_author=detected_author)
            if norm:
                articles.append(norm)

    return articles, detected_author


def parse_articles_from_excel(file_path: str) -> Tuple[List[Dict[str, Any]], str]:
    """使用 openpyxl 解析 Excel (.xlsx) 文件"""
    import openpyxl

    wb = openpyxl.load_workbook(file_path, data_only=True)
    sheet = wb.active
    rows = list(sheet.iter_rows(values_only=True))
    if not rows:
        return [], ""

    # 第一行为表头
    headers = [str(c or "").strip() for c in rows[0]]
    articles = []
    detected_author = ""

    for row in rows[1:]:
        if not any(row):
            continue
        row_dict = {}
        for h, val in zip(headers, row):
            if h and val is not None:
                row_dict[h] = val

        norm = _normalize_item(row_dict)
        if norm:
            if not detected_author and norm.get("author"):
                detected_author = norm["author"]
            articles.append(norm)

    return articles, detected_author


def parse_articles_from_csv(content_bytes: bytes) -> Tuple[List[Dict[str, Any]], str]:
    """解析 CSV 文件（自动探测 utf-8、utf-8-sig、gbk 等编码）"""
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gbk", "latin1"):
        try:
            text = content_bytes.decode(enc)
            break
        except Exception:
            continue

    if not text:
        return [], ""

    reader = csv.DictReader(text.splitlines())
    articles = []
    detected_author = ""

    for row in reader:
        norm = _normalize_item(row)
        if norm:
            if not detected_author and norm.get("author"):
                detected_author = norm["author"]
            articles.append(norm)

    return articles, detected_author


def auto_match_or_create_account(fakeid: str = "", author_name: str = "") -> Dict[str, Any]:
    """根据 fakeid 或作者昵称匹配现有账号，若无则自动注册新账号"""
    accounts = load_json(ACCOUNTS_FILE, [])
    
    # 1. 精确 fakeid 匹配
    if fakeid:
        for acc in accounts:
            if acc.get("fakeid") == fakeid:
                return acc

    # 2. 昵称匹配
    clean_author = author_name.strip()
    if clean_author:
        for acc in accounts:
            if acc.get("nickname", "").strip().lower() == clean_author.lower():
                return acc

    # 3. 都不存在，自动创建新账号
    if not fakeid:
        # 生成基于名称的确定性 fakeid
        name_for_id = clean_author or f"import_{int(time.time())}"
        fakeid = "IMP_" + hashlib.md5(name_for_id.encode("utf-8")).hexdigest()[:12]

    # 仅在 fakeid 可合法解码为微信官方纯数字 UIN 时生成 MP_WXS_<数字> bookId，
    # 避免再写入 MP_WXS_<hex> 之类的伪造 ID 导致微信读书接口静默返回空或报错 -2003
    real_book_id = ""
    if not str(fakeid).startswith("IMP_"):
        try:
            from backend.accounts import biz_to_book_id, is_valid_weread_book_id
            candidate_bid = biz_to_book_id(fakeid)
            if is_valid_weread_book_id(candidate_bid):
                real_book_id = candidate_bid
        except Exception:
            pass

    new_acc = {
        "fakeid": fakeid,
        "bookId": real_book_id,
        "nickname": clean_author or "导入的公众号",
        "alias": fakeid,
        "round_head_img": "",
        "signature": "从外部历史文章文件批量导入",
        "service_type": 1,
        "added_time": time.time(),
    }
    accounts.append(new_acc)
    save_json(ACCOUNTS_FILE, accounts)
    return new_acc


def import_articles_data(
    articles: List[Dict[str, Any]],
    target_fakeid: str = "",
    account_name: str = "",
) -> Dict[str, Any]:
    """将文章列表合并去重存入指定或自动匹配的公众号缓存中"""
    if not articles:
        return {"success": False, "message": "未解析到有效文章数据", "count": 0}

    # 确定目标账号
    author_candidate = account_name or (articles[0].get("author") if articles else "")
    acc = auto_match_or_create_account(fakeid=target_fakeid, author_name=author_candidate)
    final_fakeid = acc.get("fakeid")
    final_nickname = acc.get("nickname") or author_candidate or "未知公众号"

    # 读取现有文章缓存
    ARTICLE_LIST_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = _article_list_path(final_fakeid)
    existing_articles = []
    if cache_path.exists():
        try:
            old_data = json.loads(cache_path.read_text(encoding="utf-8"))
            existing_articles = old_data.get("articles") or []
        except Exception:
            existing_articles = []

    # 按链接规范化或标题进行合并去重
    #
    # 【去重键加固 · 2026-10-21】原来直接用 a["link"] 原文当去重键，导致同一篇文章只要
    # 链接尾部的跟踪参数不同（例如一个带 "?nwr_flag=1"、一个不带），就会被判定为两条，
    # 重复写入库中。这里改为提取"文章唯一标识"：
    #   1) 微信短链 https://mp.weixin.qq.com/s/<id> → 只取 <id>（忽略后面所有 "?" 参数，
    #      并把微信读书转义出的 "~" 统一回 "_"，两种形态视为同一篇）；
    #   2) 其它链接 → 用 normalize_wechat_url 归一化后的形态（已剔除 chksm/scene 等参数）；
    #   3) 完全没有链接时 → 退化为按标题去重。
    def _merge_key(a: Dict[str, Any]) -> str:
        link = (a.get("link") or "").strip()
        if link:
            norm = normalize_wechat_url(link)
            if "/s/" in norm:
                sid = norm.split("/s/", 1)[1].split("?")[0].strip("/")
                if sid:
                    return "s:" + sid.replace("~", "_")
            # 长链去重忽略 chksm 差异（仅用 __biz/mid/idx/sn 判重，保留完整 link 里的 chksm 防验证码）
            from urllib.parse import urlparse, parse_qs
            p = urlparse(norm)
            q = parse_qs(p.query)
            if q.get("__biz") and q.get("mid"):
                return f"l:{q['__biz'][0]}:{q['mid'][0]}:{(q.get('idx') or ['1'])[0]}"
            return "u:" + norm
        return "t:" + (a.get("title") or "").strip()

    def _merge_album_tags(dst: Dict[str, Any], src: Dict[str, Any]) -> None:
        """合并两篇文章记录的 albums 标签（按 id/title 去重）并补齐缺失的互动/元数据字段"""
        merged_albs: List[Dict[str, str]] = []
        seen_alb = set()
        for alb in (dst.get("albums") or []) + (src.get("albums") or []):
            if not isinstance(alb, dict):
                continue
            aid = str(alb.get("id") or alb.get("album_id") or alb.get("title") or "").strip()
            if not aid or aid in seen_alb:
                continue
            seen_alb.add(aid)
            merged_albs.append({
                "id": aid,
                "title": str(alb.get("title") or aid).strip(),
                "url": str(alb.get("url") or "").strip(),
            })
        if merged_albs:
            dst["albums"] = merged_albs
        # 保留已有文章中更有价值的字段（如微信读书的 reviewId / 阅读数 / 点赞数 / 封面 / 摘要 / 时间）
        for num_k in ("read_num", "like_num", "looking_num", "update_time"):
            if not dst.get(num_k) and src.get(num_k):
                dst[num_k] = src[num_k]
        for str_k in ("cover", "digest", "id"):
            if not dst.get(str_k) and src.get(str_k):
                dst[str_k] = src[str_k]

    # 先放入历史已有文章（保留原有 reviewId、阅读/点赞数据与短链），再合入新导入文章：
    # 微信读书同步的是短链 (/s/xxx)，合集接口返回的是长链 (?__biz=...&mid=...)，
    # 因此除链接去重外，同号内完全同标题的文章也会识别为同一篇并合并 albums 标签，避免列表出现重复条目。
    by_key: Dict[str, Dict[str, Any]] = {}
    by_title: Dict[str, Dict[str, Any]] = {}
    merged: List[Dict[str, Any]] = []

    for a in existing_articles:
        k = _merge_key(a)
        if k not in by_key:
            by_key[k] = a
            t_norm = (a.get("title") or "").strip().lower()
            if t_norm and t_norm not in by_title:
                by_title[t_norm] = a
            merged.append(a)

    for a in articles:
        if not a.get("author"):
            a["author"] = final_nickname
        k = _merge_key(a)
        t_norm = (a.get("title") or "").strip().lower()
        target_exist = by_key.get(k) or (by_title.get(t_norm) if t_norm else None)
        if target_exist is not None:
            _merge_album_tags(target_exist, a)
        else:
            by_key[k] = a
            if t_norm and t_norm not in by_title:
                by_title[t_norm] = a
            merged.append(a)

    # 按发布时间从新到旧排序
    merged.sort(key=lambda x: x.get("update_time") or 0, reverse=True)

    # 保存回本地缓存
    payload = {
        "fakeid": final_fakeid,
        "nickname": final_nickname,
        "done": True,
        "is_imported": True,
        "updated_at": time.time(),
        "count": len(merged),
        "articles": merged,
    }
    cache_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    return {
        "success": True,
        "count": len(merged),
        "new_added": len(merged) - len(existing_articles),
        "fakeid": final_fakeid,
        "nickname": final_nickname,
        "message": f"成功导入 {len(merged)} 篇历史文章（已存入公众号「{final_nickname}」）",
    }
