# -*- coding: utf-8 -*-
"""
微信公众号合集（appmsgalbum）免登录探测与全量分页解析引擎

核心能力（移植并适配自公开免凭证协议）：
  1. 识别合集链接（mp/appmsgalbum?...&album_id=...）与单篇推文链接（/s/...）；
  2. 从单篇推文 HTML 与公众号主页预览 HTML 自动探测关联的合集列表，并补全篇数；
  3. 4 层解析策略（DOM 静态解析 → 内嵌脚本 JSON → 正则兜底 → AJAX f=json 翻页）
     拉取单个或多个合集下的全部文章（兼容单篇 dict 返回、手动排序锚点等微信协议坑）。
"""

import html as html_module
import json
import logging
import re
import time
import urllib.parse
from typing import Any, Callable, Dict, List, Optional, Tuple

import requests
from bs4 import BeautifulSoup

from backend.config import normalize_wechat_url

logger = logging.getLogger(__name__)

WECHAT_ALBUM_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
}


def is_album_url(url: str) -> bool:
    """判断是否为微信公众号合集/专辑链接"""
    u = (url or "").strip()
    return bool(u and ("appmsgalbum" in u or "album_id=" in u))


def parse_album_url(url: str) -> Tuple[str, str]:
    """从合集 URL 中提取 (__biz, album_id)"""
    u = (url or "").strip()
    m_id = re.search(r"album_id=([0-9]+)", u)
    m_biz = re.search(r"__biz=([^&#\s]+)", u)
    album_id = m_id.group(1) if m_id else ""
    biz = urllib.parse.unquote(m_biz.group(1)) if m_biz else ""
    return biz, album_id


def build_album_url(biz: str, album_id: str) -> str:
    """拼装标准微信合集链接"""
    if biz:
        return f"https://mp.weixin.qq.com/mp/appmsgalbum?action=getalbum&__biz={biz}&album_id={album_id}#wechat_redirect"
    return f"https://mp.weixin.qq.com/mp/appmsgalbum?action=getalbum&album_id={album_id}#wechat_redirect"


def extract_wechat_urls(raw_input: Any) -> List[str]:
    """从多行文本或数组中容错提取所有微信推文/合集链接（去重保序）"""
    if isinstance(raw_input, str):
        lines = [line.strip() for line in raw_input.splitlines() if line.strip()]
    elif isinstance(raw_input, list):
        lines = [str(x).strip() for x in raw_input if str(x).strip()]
    else:
        return []

    extracted: List[str] = []
    for item in lines:
        found = re.findall(r"https?://mp\.weixin\.qq\.com/[^\s'\"<>]+", item)
        if found:
            for u in found:
                u = re.sub(r"[\)\]\>，。、;；]+$", "", u)
                if u and u not in extracted:
                    extracted.append(u)
        elif item.startswith(("http://", "https://")):
            if item not in extracted:
                extracted.append(item)
    return extracted


def _parse_int_ts(val: Any) -> int:
    """将各种形态的时间戳统一成秒级 Unix 整数"""
    if val is None or val == "":
        return 0
    try:
        if isinstance(val, (int, float)):
            ts = int(val)
            return ts // 1000 if ts > 100_000_000_000 else ts
        s = str(val).strip()
        if s.isdigit():
            ts = int(s)
            return ts // 1000 if ts > 100_000_000_000 else ts
    except Exception:
        pass
    return 0


def _extract_biz_and_author(html_text: str, url: str = "") -> Tuple[str, str]:
    """从微信文章或合集页 HTML 中提取 (__biz, 公众号昵称)"""
    biz = ""
    author = ""

    m_biz = (
        re.search(r'var\s+biz\s*=\s*["\']([^"\']+)["\']', html_text)
        or re.search(r"__biz=([^&#\"'\s]+)", url)
        or re.search(r"__biz=([^&#\"'\s]+)", html_text)
    )
    if m_biz:
        biz = urllib.parse.unquote(m_biz.group(1)).strip()

    m_nick = (
        re.search(r'var\s+nickname\s*=\s*htmlDecode\(["\']([^"\']+)["\']\)', html_text)
        or re.search(r'var\s+nickname\s*=\s*["\']([^"\']+)["\']', html_text)
        or re.search(r'id="js_name"[^>]*>\s*([^<]+?)\s*<', html_text)
        or re.search(r'class="[^"]*(?:album__author-name|wx_follow_nickname|profile_nickname)[^"]*"[^>]*>\s*([^<]+?)\s*<', html_text)
    )
    if m_nick:
        author = html_module.unescape(m_nick.group(1)).strip()

    return biz, author


def extract_albums_from_article_html(html_text: str, biz: str = "") -> List[Dict[str, Any]]:
    """从单篇微信文章 HTML 中提取该文章挂载的所有合集"""
    if not html_text:
        return []

    albums: List[Dict[str, Any]] = []
    seen: set = set()

    def _add(aid: str, title: str, href: str = "", count: int = 0):
        aid = str(aid or "").strip()
        if not aid or aid in seen:
            return
        seen.add(aid)
        clean_title = html_module.unescape(str(title or "")).strip()
        clean_title = re.sub(r"^收录于合集\s*[·:：]?\s*", "", clean_title).strip()
        clean_title = re.sub(r"^#|#$", "", clean_title).strip()
        if not clean_title:
            clean_title = f"合集_{aid[-6:]}"
        if len(clean_title) > 60:
            clean_title = clean_title[:60] + "..."
        clean_url = build_album_url(biz, aid) if biz else (href or build_album_url("", aid))
        albums.append({
            "album_id": aid,
            "title": clean_title,
            "url": clean_url,
            "article_count": int(count or 0),
        })

    soup = BeautifulSoup(html_text, "html.parser")

    # 1. DOM 中的合集挂载卡片 / 标签链接
    selectors = (
        "a[href*='appmsgalbum'], a[data-album-id], "
        ".article_album_container a, .album_item_link, "
        "#js_tags .article-tag__item, .album__label-title"
    )
    for node in soup.select(selectors):
        href = node.get("href") or node.get("data-link") or ""
        aid = node.get("data-album-id") or node.get("data-id") or ""
        if not aid and "album_id=" in href:
            m = re.search(r"album_id=([0-9]+)", href)
            if m:
                aid = m.group(1)
        if not aid:
            parent = node.find_parent(attrs={"data-album-id": True})
            if parent:
                aid = parent.get("data-album-id") or ""
        if aid:
            _add(aid, node.get_text(" ", strip=True), href=href)

    # 2. 内嵌脚本 appmsg_album_infos / album_info（微信新版文章页常把合集写在 JS 变量里）
    for block_m in re.finditer(
        r"appmsg_album_infos\s*[:=]\s*(\[[\s\S]*?\])",
        html_text,
    ):
        block = block_m.group(1)
        for obj_m in re.finditer(
            r"\{[^{}]*?id\s*:\s*['\"]?(\d+)['\"]?[^{}]*?title\s*:\s*['\"]([^'\"]+)['\"][^{}]*?\}",
            block,
        ):
            _add(obj_m.group(1), obj_m.group(2))
        for obj_m in re.finditer(
            r"\{[^{}]*?title\s*:\s*['\"]([^'\"]+)['\"][^{}]*?id\s*:\s*['\"]?(\d+)['\"]?[^{}]*?\}",
            block,
        ):
            _add(obj_m.group(2), obj_m.group(1))

    # 3. 兜底：页面中直接出现的 album_id + album_title
    for m in re.finditer(r"album_id\s*[:=]\s*['\"]?(\d{8,})['\"]?", html_text):
        aid = m.group(1)
        if aid not in seen:
            snippet = html_text[max(0, m.start() - 180):min(len(html_text), m.end() + 240)]
            tm = re.search(r"title\s*[:=]\s*['\"]([^'\"\\]{1,60})['\"]", snippet)
            _add(aid, tm.group(1) if tm else "")

    return albums


def extract_albums_from_home_html(html_text: str, biz: str = "") -> List[Dict[str, Any]]:
    """从微信公众号主页预览 HTML 中提取置顶合集（尽力探测，失败不影响主流程）"""
    if not html_text:
        return []
    albums: List[Dict[str, Any]] = []
    seen: set = set()
    soup = BeautifulSoup(html_text, "html.parser")

    for node in soup.select(".album__item, .js_album_item, a[data-album-id], a[href*='appmsgalbum']"):
        aid = node.get("data-album-id") or ""
        href = node.get("href") or node.get("data-link") or ""
        if not aid and "album_id=" in href:
            m = re.search(r"album_id=([0-9]+)", href)
            if m:
                aid = m.group(1)
        if not aid or aid in seen:
            continue
        seen.add(aid)
        title_node = node.select_one(".album__item-title, .title, .js_album_title")
        title = title_node.get_text(strip=True) if title_node else node.get_text(" ", strip=True)
        if len(title) > 60:
            title = title[:60] + "..."
        cnt = 0
        count_node = node.select_one(".album__item-count, .count")
        if count_node:
            cm = re.search(r"(\d+)", count_node.get_text())
            if cm:
                cnt = int(cm.group(1))
        albums.append({
            "album_id": str(aid),
            "title": title or f"合集_{aid[-6:]}",
            "url": build_album_url(biz, aid) if biz else href,
            "article_count": cnt,
        })
    return albums


def _enrich_album_meta(alb: Dict[str, Any], biz: str, session: requests.Session) -> None:
    """调用 f=json 接口补全合集真实标题与文章总数（静默容错）"""
    alb_url = (alb.get("url") or "").split("#")[0]
    aid = str(alb.get("album_id") or "")
    if "album_id=" not in alb_url and aid:
        alb_url = build_album_url(biz, aid).split("#")[0]
    if not alb_url:
        return

    sep = "&" if "?" in alb_url else "?"
    json_url = f"{alb_url}{sep}f=json"
    try:
        r = session.get(json_url, headers=WECHAT_ALBUM_HEADERS, timeout=8)
        if r.status_code != 200:
            return
        cnt = None
        real_title = ""
        try:
            j = r.json()
            base_info = (j.get("getalbum_resp") or {}).get("base_info") or {}
            cnt = base_info.get("article_count")
            real_title = (base_info.get("title") or "").strip()
        except Exception:
            pass
        if not cnt:
            m = re.search(r'"article_count"\s*:\s*"?(\d+)', r.text)
            if m:
                cnt = m.group(1)
        if cnt:
            alb["article_count"] = int(cnt)
        if real_title and (not alb.get("title") or alb["title"].startswith(("合集_", "专辑_", "专栏_"))):
            alb["title"] = html_module.unescape(real_title)
    except Exception:
        pass


def scan_albums(target_input: str) -> Dict[str, Any]:
    """免凭证探测单篇推文或合集链接关联的公众号合集。

    支持：
      - 直接传合集链接（appmsgalbum）：返回该合集信息 + 文章数；
      - 传单篇/多篇推文链接（/s/...）：从推文 HTML 与主页预览提取所有关联合集 + 补全篇数。
    """
    urls = extract_wechat_urls(target_input)
    if not urls:
        return {"success": False, "error": "未检测到有效的微信公众号链接", "albums": []}

    session = requests.Session()
    session.trust_env = False

    author = ""
    biz = ""
    albums: List[Dict[str, Any]] = []
    has_album_url = any(is_album_url(u) for u in urls)
    input_type = "album" if has_album_url else "single"

    # 探测最多前 5 条链接，避免用户一次粘贴几十条时阻塞过久
    for u in urls[:5]:
        if is_album_url(u):
            u_biz, aid = parse_album_url(u)
            if u_biz and not biz:
                biz = u_biz
            title = f"合集_{aid[-6:]}" if aid else "微信合集"
            try:
                resp = session.get(u, headers=WECHAT_ALBUM_HEADERS, timeout=10, allow_redirects=True)
                if resp.status_code == 200:
                    h_biz, h_author = _extract_biz_and_author(resp.text, str(resp.url))
                    if h_biz and not biz:
                        biz = h_biz
                    if h_author and not author:
                        author = h_author
                    soup = BeautifulSoup(resp.text, "html.parser")
                    t_node = soup.select_one(
                        "#js_tag_name, .album__header-title, .album__label-title, "
                        ".album__title, h1"
                    )
                    if t_node and t_node.get_text(strip=True):
                        title = t_node.get_text(strip=True)
            except Exception as e:
                logger.debug("[wechat_album.scan] 请求合集页异常: %s", e)

            if aid:
                albums.append({
                    "album_id": aid,
                    "title": title,
                    "url": u,
                    "article_count": 0,
                })
        else:
            try:
                resp = session.get(u, headers=WECHAT_ALBUM_HEADERS, timeout=10, allow_redirects=True)
                if resp.status_code != 200:
                    continue
                h_biz, h_author = _extract_biz_and_author(resp.text, str(resp.url))
                if h_biz and not biz:
                    biz = h_biz
                if h_author and not author:
                    author = h_author

                albums.extend(extract_albums_from_article_html(resp.text, biz or h_biz))
            except Exception as e:
                logger.debug("[wechat_album.scan] 请求推文页异常: %s", e)

    # 若拿到了 biz 且还没探到太多合集，顺便尽力探测主页置顶合集（失败静默）
    if biz and not has_album_url and len(albums) < 4:
        try:
            home_url = f"https://mp.weixin.qq.com/mp/profile_ext?action=home&__biz={biz}&scene=124#wechat_redirect"
            h_resp = session.get(home_url, headers=WECHAT_ALBUM_HEADERS, timeout=5)
            if h_resp.status_code == 200:
                albums.extend(extract_albums_from_home_html(h_resp.text, biz))
        except Exception:
            pass

    # 去重（上限 10 个）并补全篇数与真实标题
    deduped: List[Dict[str, Any]] = []
    seen_ids: set = set()
    for alb in albums:
        aid = str(alb.get("album_id") or "").strip()
        if not aid or aid in seen_ids:
            continue
        seen_ids.add(aid)
        deduped.append(alb)
    deduped = deduped[:10]

    for idx, alb in enumerate(deduped):
        if not alb.get("article_count") or alb.get("title", "").startswith(("合集_", "专辑_", "专栏_")):
            _enrich_album_meta(alb, biz, session)
            if idx < len(deduped) - 1:
                time.sleep(0.35)

    return {
        "success": True,
        "input_type": input_type,
        "biz": biz,
        "author": author or "微信公众号",
        "albums": deduped,
        "total": len(deduped),
    }


def _normalize_article_items(val: Any) -> List[Dict[str, Any]]:
    """兼容微信 article_list 在只剩 1 篇时返回单个 dict 而非 list 的坑"""
    if isinstance(val, list):
        return [it for it in val if isinstance(it, dict)]
    if isinstance(val, dict):
        if isinstance(val.get("list"), list):
            return [it for it in val["list"] if isinstance(it, dict)]
        if any(k in val for k in ("title", "url", "msgid", "msg_id")):
            return [val]
    return []


def _extract_articles_from_scripts(html_text: str) -> List[Dict[str, Any]]:
    """从合集页内嵌 JS 变量中提取文章列表"""
    results: List[Dict[str, Any]] = []
    candidates: List[Any] = []

    for pat in (
        r"window\.__INITIAL_STATE__\s*=\s*([\{\[][\s\S]*?);\s*</script>",
        r"var\s+album_article_list\s*=\s*(\[[\s\S]*?\])\s*;",
        r"var\s+albumList\s*=\s*(\[[\s\S]*?\])\s*;",
        r"var\s+articleList\s*=\s*(\[[\s\S]*?\])\s*;",
        r"['\"]articleList['\"]\s*:\s*(\[[\s\S]*?\])",
        r"['\"]appmsg_list['\"]\s*:\s*(\[[\s\S]*?\])",
    ):
        m = re.search(pat, html_text)
        if m:
            try:
                candidates.append(json.loads(m.group(1)))
            except Exception:
                continue

    for data in candidates:
        items = data.get("list", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
        for item in items:
            if not isinstance(item, dict):
                continue
            info = item.get("app_msg_ext_info") or item.get("appmsg_info") or item
            title = (info.get("title") or item.get("title") or "").strip()
            url = info.get("content_url") or info.get("url") or item.get("url") or item.get("link") or ""
            if url:
                url = html_module.unescape(url)
                if not url.startswith("http"):
                    url = "https://mp.weixin.qq.com" + url
            ts = _parse_int_ts(info.get("create_time") or item.get("create_time"))
            cover = info.get("cover_img_1_1") or info.get("cover") or item.get("cover") or ""
            if title and url.startswith("http"):
                results.append({"title": title, "link": url, "update_time": ts, "cover": cover})

    return results


def _fetch_album_pages_via_ajax(
    session: requests.Session,
    album_url: str,
    first_page_items: List[Dict[str, Any]],
    max_articles: int = 0,
) -> Tuple[List[Dict[str, Any]], str]:
    """微信 H5 合集页 AJAX 翻页加载（直接从首条起抓完整 JSON，含精确 create_time 与封面；兼容单篇 dict 返回）"""
    results: List[Dict[str, Any]] = []
    detected_title = ""

    parsed = urllib.parse.urlparse(album_url.split("#")[0])
    base_params = urllib.parse.parse_qs(parsed.query)
    params = {k: (v[-1] if isinstance(v, list) else v) for k, v in base_params.items()}
    params["action"] = "getalbum"
    params["f"] = "json"
    params["count"] = "100"
    # 首页不带 begin_msgid 直接拉第 1 条起的完整 JSON（拿到真实 create_time 与干净标题），
    # 之后每页按 next_msgid / 本页最后一条的 msgid 继续翻页；若首页返回空则回退用 DOM 首条锚点重试。
    params.pop("begin_msgid", None)
    params.pop("begin_itemidx", None)
    tried_fallback_anchor = False

    headers = dict(WECHAT_ALBUM_HEADERS)
    headers["Accept"] = "application/json, text/javascript, */*; q=0.01"
    headers["X-Requested-With"] = "XMLHttpRequest"
    headers["Referer"] = album_url

    seen_anchors: set = set()
    max_pages = 50

    for _page in range(1, max_pages + 1):
        if max_articles and len(first_page_items) + len(results) >= max_articles:
            break

        anchor_key = (params.get("begin_msgid", ""), params.get("begin_itemidx", ""))
        if _page > 1 and anchor_key in seen_anchors:
            break
        seen_anchors.add(anchor_key)

        page_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}?" + urllib.parse.urlencode(params)
        try:
            resp = session.get(page_url, headers=headers, timeout=15, allow_redirects=True)
            if resp.status_code != 200:
                break
            data: Dict[str, Any] = {}
            try:
                data = resp.json()
            except Exception:
                m = re.search(r"callback\((\{[\s\S]*\})\)", resp.text)
                if m:
                    try:
                        data = json.loads(m.group(1))
                    except Exception:
                        pass
            if not isinstance(data, dict) or not data:
                break

            base_resp = data.get("base_resp")
            if isinstance(base_resp, dict) and base_resp.get("ret") not in (0, None, ""):
                break

            getalbum_resp = data.get("getalbum_resp") if isinstance(data.get("getalbum_resp"), dict) else {}
            if not detected_title:
                bt = ((getalbum_resp.get("base_info") or {}).get("title") or "").strip()
                if bt:
                    detected_title = html_module.unescape(bt)

            raw_items: List[Dict[str, Any]] = []
            for container in (getalbum_resp, data):
                if raw_items:
                    break
                for key in ("article_list", "appmsg_list", "app_msg_list", "list", "msgList", "articles"):
                    if container.get(key) is not None:
                        raw_items = _normalize_article_items(container.get(key))
                        if raw_items:
                            break

            if not raw_items:
                if _page == 1 and not tried_fallback_anchor:
                    first_with_mid = next((it for it in first_page_items if it.get("_msg_id")), None)
                    if first_with_mid:
                        tried_fallback_anchor = True
                        params["begin_msgid"] = str(first_with_mid["_msg_id"])
                        params["begin_itemidx"] = str(first_with_mid.get("_item_idx") or "1")
                        continue
                break

            page_added = 0
            for item in raw_items:
                title = html_module.unescape(str(item.get("title") or item.get("msg_title") or "")).strip()
                url = (
                    item.get("url")
                    or item.get("link")
                    or item.get("content_url")
                    or item.get("msg_link")
                    or ""
                )
                if url:
                    url = html_module.unescape(url)
                    if not url.startswith("http"):
                        url = "https://mp.weixin.qq.com" + url
                ts = _parse_int_ts(
                    item.get("create_time")
                    or item.get("update_time")
                    or item.get("pub_time")
                    or item.get("publish_time")
                )
                cover = item.get("cover_img_1_1") or item.get("cover") or ""
                if title and url.startswith("http"):
                    results.append({
                        "title": title,
                        "link": url,
                        "update_time": ts,
                        "cover": cover,
                    })
                    page_added += 1

            if page_added == 0:
                break

            continue_flag = getalbum_resp.get(
                "continue_flag",
                getalbum_resp.get("can_msg_continue", data.get("continue_flag", 0)),
            )
            if continue_flag in (0, "0", False, None):
                break

            next_msgid = getalbum_resp.get("next_msgid") or getalbum_resp.get("next_begin_msgid") or data.get("next_msgid")
            next_itemidx = getalbum_resp.get("next_itemidx") or getalbum_resp.get("next_begin_itemidx") or data.get("next_itemidx")

            if next_msgid:
                params["begin_msgid"] = str(next_msgid)
            else:
                last_item = raw_items[-1]
                fb_id = last_item.get("msgid") or last_item.get("msg_id") or last_item.get("mid")
                if not fb_id:
                    break
                params["begin_msgid"] = str(fb_id)

            if next_itemidx:
                params["begin_itemidx"] = str(next_itemidx)
            else:
                last_item = raw_items[-1]
                fb_idx = last_item.get("itemidx") or last_item.get("msg_itemidx") or last_item.get("idx") or "1"
                params["begin_itemidx"] = str(fb_idx)

            time.sleep(0.5)
        except Exception as e:
            logger.warning("[wechat_album] AJAX 翻页异常: %s", e)
            break

    return results, detected_title


def fetch_album_articles(
    album_url: str,
    album_title: str = "",
    max_articles: int = 0,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """拉取单个微信公众号合集下的全部文章。

    返回：
      {
        "album_id": str,
        "title": str,
        "author": str,
        "biz": str,
        "url": str,
        "articles": [
          {"title", "link", "update_time", "cover", "author", "albums": [{"id", "title", "url"}]}
        ]
      }
    """
    biz, album_id = parse_album_url(album_url)
    title = album_title.strip() if album_title else ""
    author = ""

    session = requests.Session()
    session.trust_env = False

    if progress_cb:
        progress_cb(f"正在解析合集：{title or album_id or album_url[-12:]}")

    raw_articles: List[Dict[str, Any]] = []
    page_items: List[Dict[str, Any]] = []

    try:
        resp = session.get(album_url, headers=WECHAT_ALBUM_HEADERS, timeout=15, allow_redirects=True)
        if resp.status_code == 200:
            html_text = resp.text
            h_biz, h_author = _extract_biz_and_author(html_text, str(resp.url))
            if h_biz and not biz:
                biz = h_biz
            if h_author:
                author = h_author

            soup = BeautifulSoup(html_text, "html.parser")
            if not title:
                t_node = soup.select_one(
                    "#js_tag_name, .album__header-title, .album__label-title, "
                    ".album__title, h1"
                )
                if t_node and t_node.get_text(strip=True):
                    title = t_node.get_text(strip=True)

            # 第 1 层：DOM 静态列表解析
            items = soup.select(".album__list-item, .js_album_item, li[data-link], .album__item, [data-msgid]")
            for idx, item in enumerate(items, 1):
                url = item.get("data-link") or ""
                msg_id = item.get("data-msgid") or ""
                item_idx = item.get("data-itemidx") or item.get("data-idx") or "1"
                if not url.startswith("http"):
                    a_tag = item.select_one("a[href*='/s/'], a[href*='mp.weixin.qq.com']")
                    if a_tag:
                        url = a_tag.get("href") or ""
                url = html_module.unescape(url).strip()

                # 优先取 data-title 属性（干净无重复）；DOM .album__item-title 内含无障碍副本易把标题拼两遍
                art_title = (item.get("data-title") or "").strip()
                if not art_title:
                    t_el = item.select_one(".album__item-title, .js_title, .title, h3")
                    art_title = (t_el.get_text(strip=True) if t_el else "") or f"合集文章_{idx}"
                art_title = html_module.unescape(art_title).strip()
                # 防御性去重：若 DOM 文本恰好把同一标题拼了两遍（s + s），还原为单份
                if len(art_title) >= 8 and len(art_title) % 2 == 0:
                    half = len(art_title) // 2
                    if art_title[:half] == art_title[half:]:
                        art_title = art_title[:half]

                ts_raw = item.get("data-time") or item.get("data-create-time") or item.get("data-pub-time") or ""
                ts = _parse_int_ts(ts_raw)
                cover = (item.get("data-cover_img") or "").strip()
                if not cover:
                    img_el = item.select_one("img")
                    if img_el:
                        cover = img_el.get("data-src") or img_el.get("src") or ""

                if url.startswith("http"):
                    art: Dict[str, Any] = {
                        "title": art_title,
                        "link": url,
                        "update_time": ts,
                        "cover": cover,
                    }
                    if msg_id:
                        art["_msg_id"] = msg_id
                        art["_item_idx"] = item_idx or "1"
                    page_items.append(art)
                    raw_articles.append(art)
                    if max_articles and len(raw_articles) >= max_articles:
                        break

            # 第 2 层：脚本 JSON 提取
            for art in _extract_articles_from_scripts(html_text):
                raw_articles.append(art)
                if max_articles and len(raw_articles) >= max_articles:
                    break

            # 第 3 层：AJAX f=json 翻页拉取剩余全部文章
            if progress_cb and page_items:
                progress_cb(f"合集「{title or album_id}」首屏 {len(page_items)} 篇，正在翻页加载全部文章…")
            paged, json_title = _fetch_album_pages_via_ajax(session, album_url, page_items, max_articles=max_articles)
            if json_title and (not title or title.startswith(("合集_", "专辑_", "专栏_"))):
                title = json_title
            raw_articles.extend(paged)
    except Exception as e:
        logger.warning("[wechat_album.fetch] 抓取合集失败 (%s): %s", album_url, e)

    final_title = title or (f"合集_{album_id[-6:]}" if album_id else "微信合集")
    clean_album_url = build_album_url(biz, album_id) if (biz and album_id) else album_url
    album_tag = {
        "id": album_id or final_title,
        "title": final_title,
        "url": clean_album_url,
    }

    # 去重保序（按规范化 URL 去重；后续 AJAX 记录若带更完整的 update_time/cover/title 则回填补齐）
    unique: List[Dict[str, Any]] = []
    by_url: Dict[str, Dict[str, Any]] = {}
    for art in raw_articles:
        raw_link = (art.get("link") or "").strip()
        if not raw_link.startswith("http"):
            continue
        norm_link = normalize_wechat_url(raw_link)
        art_ts = _parse_int_ts(art.get("update_time"))
        art_cover = art.get("cover") or ""
        art_title = (art.get("title") or "").strip()
        if norm_link in by_url:
            exist = by_url[norm_link]
            if not exist.get("update_time") and art_ts:
                exist["update_time"] = art_ts
            if not exist.get("cover") and art_cover:
                exist["cover"] = art_cover
            if art_title and (not exist.get("title") or exist["title"].startswith("合集文章_")):
                exist["title"] = art_title
            continue
        entry = {
            "title": art_title or f"合集文章_{len(unique) + 1}",
            "link": norm_link,
            "cover": art_cover,
            "digest": "",
            "author": author or "微信公众号",
            "update_time": art_ts,
            "read_num": 0,
            "like_num": 0,
            "looking_num": 0,
            "is_original": True,
            "item_show_type": 0,
            "id": "",
            "albums": [album_tag],
        }
        by_url[norm_link] = entry
        unique.append(entry)
        if max_articles and len(unique) >= max_articles:
            break

    if progress_cb:
        progress_cb(f"合集「{final_title}」解析完成，共 {len(unique)} 篇")

    return {
        "album_id": album_id,
        "title": final_title,
        "author": author or "微信公众号",
        "biz": biz,
        "url": clean_album_url,
        "articles": unique,
    }
