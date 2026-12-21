"""
公众号管理模块
搜索、收藏、管理公众号列表
完全使用微信读书官方检索与元数据接口实现
"""

import re
import html
import time
import base64
import logging
import urllib.parse
import requests as req
from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

from backend.config import (
    ACCOUNTS_FILE, CONFIG_FILE, load_json, save_json,
    get_proxies_dict, get_default_wechat_ua
)
from backend.account_pool import borrow_weread_session, account_pool, get_weread_session

accounts_bp = Blueprint("accounts", __name__, url_prefix="/api/accounts")


def _is_valid_biz(val: str) -> bool:
    """校验 __biz 是否能 Base64 解码为纯数字 UIN（过滤掉 JS 模板串 ${window.biz} 等脏值）"""
    if not val:
        return False
    raw = urllib.parse.unquote(str(val)).strip()
    if any(ch in raw for ch in ("$", "{", "}", " ", "\"", "'")):
        return False
    missing_padding = len(raw) % 4
    if missing_padding:
        raw += "=" * (4 - missing_padding)
    try:
        decoded = base64.b64decode(raw).decode("utf-8", errors="ignore").strip()
        return decoded.isdigit() and len(decoded) >= 5
    except Exception:
        return False


def is_valid_weread_book_id(book_id: str) -> bool:
    """校验微信读书公众号 bookId 是否为合法的 MP_WXS_<纯数字> 格式"""
    return bool(re.match(r"^MP_WXS_\d+$", str(book_id or "").strip()))


def biz_to_book_id(fakeid_or_biz: str) -> str:
    """将微信 Base64 __biz / fakeid 转换为微信读书官方 bookId (MP_WXS_{uin})"""
    if not fakeid_or_biz:
        return ""
    fid = str(fakeid_or_biz).strip()
    if is_valid_weread_book_id(fid):
        return fid
    if fid.startswith("MP_"):
        return fid
    raw = urllib.parse.unquote(fid).strip()
    missing_padding = len(raw) % 4
    if missing_padding:
        raw += '=' * (4 - missing_padding)
    try:
        decoded = base64.b64decode(raw).decode('utf-8', errors='ignore').strip()
        if decoded.isdigit():
            return f"MP_WXS_{decoded}"
    except Exception:
        pass
    if fid.isdigit():
        return f"MP_WXS_{fid}"
    return fid


def book_id_to_biz(book_id: str) -> str:
    """将微信读书 MP_WXS_{uin} 转换回 Base64 __biz"""
    if not book_id:
        return ""
    bid = str(book_id).strip()
    if bid.startswith("MP_WXS_"):
        uin = bid[len("MP_WXS_"):]
        if uin.isdigit():
            return base64.b64encode(uin.encode("utf-8")).decode("ascii")
    return bid


def _load_accounts() -> list:
    """加载已收藏的公众号列表"""
    raw_accounts = load_json(ACCOUNTS_FILE, [])
    if not isinstance(raw_accounts, list):
        return []
    # 保证每条账号都有标准化 bookId
    updated = False
    for a in raw_accounts:
        if isinstance(a, dict):
            fid = a.get("fakeid", "")
            if not a.get("bookId"):
                a["bookId"] = biz_to_book_id(fid)
                updated = True
    if updated:
        save_json(ACCOUNTS_FILE, raw_accounts)
    return raw_accounts


def _save_accounts(accounts: list):
    """保存公众号列表"""
    save_json(ACCOUNTS_FILE, accounts)


@accounts_bp.route("", methods=["GET"])
def list_accounts():
    """获取已收藏的公众号列表"""
    accounts = _load_accounts()
    return jsonify({"accounts": accounts, "total": len(accounts)})


@accounts_bp.route("/add-direct", methods=["POST"])
def add_account_direct():
    """直接登记公众号归档档案（完全独立于微信读书，支持文章链接自动解析真实 fakeid / biz）"""
    data = request.get_json() or {}
    nickname = str(data.get("nickname", "")).strip()
    fakeid = str(data.get("fakeid", "")).strip()
    signature = str(data.get("signature", "")).strip()

    raw_input = nickname or fakeid
    if not raw_input:
        return jsonify({"error": "请输入公众号名称、微信号或任意一篇文章链接"}), 400

    avatar = ""
    # 若用户输入的是文章 URL，自动解析提取微信官方真实的 __biz / nickname / 头像
    if raw_input.startswith("http://") or raw_input.startswith("https://"):
        try:
            import requests, re, urllib.parse
            parsed = urllib.parse.urlparse(raw_input)
            qs = urllib.parse.parse_qs(parsed.query)
            cand_biz = qs.get("__biz", [""])[0]
            extracted_biz = cand_biz if _is_valid_biz(cand_biz) else ""
            r = requests.get(raw_input, headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36 MicroMessenger/7.0.20.1781(0x6700143B) NetType/WIFI MiniProgramEnv/Windows WindowsWechat/WMPF WindowsWechat(0x6309092b) XWEB/11581"
            }, timeout=8)
            if not extracted_biz:
                for pat in (
                    r'var\s+biz\s*=\s*"([^"]+)"',
                    r"var\s+biz\s*=\s*'([^']+)'",
                    r'__biz=([A-Za-z0-9+/=]{10,})',
                ):
                    for m_biz in re.finditer(pat, r.text):
                        if _is_valid_biz(m_biz.group(1)):
                            extracted_biz = m_biz.group(1).strip()
                            break
                    if extracted_biz:
                        break
            # 优先从 meta 标签或标准 profile_nickname 提取真实公众号名称
            candidates = [
                re.search(r'<meta\s+property=["\']og:article:author["\']\s+content=["\']([^"\']+)["\']', r.text, re.I),
                re.search(r'<meta\s+name=["\']author["\']\s+content=["\']([^"\']+)["\']', r.text, re.I),
                re.search(r'var\s+nickname\s*=\s*htmlDecode\([\'"]([^\'"]+)[\'"]\)', r.text),
                re.search(r'var\s+nickname\s*=\s*[\'"]([^\'"]+)[\'"]', r.text),
                re.search(r'id=["\']js_name["\'][^>]*>([\s\S]*?)<', r.text),
                re.search(r'<strong[^>]*class="profile_nickname"[^>]*>([\s\S]*?)</strong>', r.text),
            ]
            extracted_name = ""
            for m in candidates:
                if m:
                    val = html.unescape(m.group(1)).strip()
                    if val and "miniprogram" not in val.lower() and val not in ("undefined", "null"):
                        extracted_name = val
                        break
            m_avatar = re.search(r'var\s+round_head_img\s*=\s*"([^"]+)"', r.text)
            avatar = m_avatar.group(1).strip() if m_avatar else ""

            if extracted_biz:
                fakeid = extracted_biz
            if extracted_name:
                nickname = extracted_name
        except Exception as e:
            print(f"[add_account_direct] 解析文章 URL 异常: {e}", flush=True)

    from backend.article_importer import auto_match_or_create_account
    acc = auto_match_or_create_account(fakeid=fakeid, author_name=nickname)
    if avatar:
        acc["round_head_img"] = avatar
    if signature and not acc.get("signature"):
        acc["signature"] = signature

    accounts = _load_accounts()
    for idx, item in enumerate(accounts):
        if item.get("fakeid") == acc.get("fakeid"):
            accounts[idx] = acc
            _save_accounts(accounts)
            break

    msg = f"公众号「{acc.get('nickname')}」已成功建立本地直连档案"
    if fakeid and not str(fakeid).startswith("IMP_"):
        msg += f"（已精准识别官方唯一标识 fakeid: {fakeid}）"
    return jsonify({"success": True, "account": acc, "message": msg})


@accounts_bp.route("/search", methods=["POST"])
def search_accounts():
    """
    搜索公众号：
    1. 若输入为文章 URL 或 biz，通过解析/WeRead接口直达提取；
    2. 若输入为公众号名称/关键字，通过微信读书官方公众号专属检索 (scope=2) 提取。
    """
    data = request.get_json() or {}
    keyword = data.get("keyword", "").strip()
    if not keyword:
        return jsonify({"error": "请输入搜索关键字或公众号文章链接"}), 400

    try:
        acc_id, vid, token, headers = borrow_weread_session()
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 401

    results = []
    seen_ids = set()

    s = get_weread_session()

    # ── 模式 1：链接 / biz 解析 ──────────────────────────
    if keyword.startswith("http://") or keyword.startswith("https://") or keyword.startswith("biz:"):
        clean_url = keyword.replace("biz:", "").strip()
        book_id = None
        fakeid = None

        # 尝试从 URL 中直接提取 __biz
        parsed = urllib.parse.urlparse(clean_url)
        qs = urllib.parse.parse_qs(parsed.query)
        if qs.get("__biz") and qs.get("__biz")[0]:
            fakeid = qs.get("__biz")[0].strip()
            book_id = biz_to_book_id(fakeid)

        # 若未从 URL 提取到，调用微信读书 /mp/getreviewid
        if not book_id:
            try:
                res = s.post(
                    "https://i.weread.qq.com/mp/getreviewid",
                    json={"urls": [clean_url]},
                    headers=headers,
                    timeout=10,
                ).json()
                book_id = res.get("bookId")
                if not book_id and res.get("reviewIds"):
                    book_id = res["reviewIds"][0].get("bookId")
            except Exception:
                pass

        # 若仍未得到，尝试请求文章网页源码提取 __biz
        if not book_id:
            try:
                page_resp = req.get(clean_url, headers={"User-Agent": get_default_wechat_ua()}, timeout=10)
                m = (re.search(r'__biz=([A-Za-z0-9+/=]{10,})', page_resp.text) or
                     re.search(r'var\s+biz\s*=\s*"([A-Za-z0-9+/=]{10,})"', page_resp.text))
                if m:
                    fakeid = m.group(1).strip()
                    book_id = biz_to_book_id(fakeid)
            except Exception:
                pass

        if not book_id:
            return jsonify({"error": "未能从该链接解析出微信公众号信息，请确认链接是否有效"}), 400

        # 获取该公众号详情元数据
        try:
            info_resp = s.get(f"https://i.weread.qq.com/book/info?bookId={book_id}", headers=headers, timeout=10).json()
            title = info_resp.get("title") or "微信公众号"
            cover = info_resp.get("cover") or ""
            intro = info_resp.get("intro") or ""
            author = info_resp.get("author") or "公众号"
            fid = fakeid or book_id_to_biz(book_id) or book_id
            return jsonify({
                "results": [{
                    "fakeid": fid,
                    "bookId": book_id,
                    "nickname": title,
                    "alias": fid,
                    "round_head_img": cover,
                    "signature": intro,
                    "service_type": 1,
                }]
            })
        except Exception as e:
            return jsonify({"error": f"获取公众号元数据失败: {e}"}), 500

    # ── 模式 2：名称关键字搜索 (微信读书官方 scope=2 检索) ──
    try:
        encoded_kw = urllib.parse.quote(keyword)
        url_mp = f"https://i.weread.qq.com/store/search?keyword={encoded_kw}&scope=2&v=2&count=20"
        
        # 智能重试循环 (支持 401 自动续期与 499 精确错误分类)
        resp = None
        for attempt in range(3):
            resp = s.get(url_mp, headers=headers, timeout=10)
            if resp.status_code == 200:
                account_pool.report(acc_id, is_success=True)
                break
            elif resp.status_code == 401:
                account_pool.report(acc_id, status_code=401)
                acc_id, vid, token, headers = borrow_weread_session()
            elif resp.status_code == 499:
                err_json = {}
                try:
                    err_json = resp.json()
                except Exception:
                    pass
                err_c = err_json.get("errcode")
                err_m = str(err_json.get("errmsg") or "")
                if err_c in (-2012, -2010):
                    account_pool.report(acc_id, status_code=401, ret=err_c, error_msg=err_m)
                    acc_id, vid, token, headers = borrow_weread_session()
                elif err_c == -2041 or "-2041" in resp.text:
                    from backend.weread_signer import activate_terminal_session
                    activated = activate_terminal_session(headers, session=s)
                    if not activated:
                        account_pool.report(acc_id, status_code=499, ret=-2041, error_msg=f"微信读书需安全激活 (-2041)：{err_m or '请在手机微信读书 App 中阅读任意公众号文章后重试'}")
                        break
                    r_retry = s.get(url_mp, headers=headers, timeout=10)
                    if r_retry.status_code == 200:
                        resp = r_retry
                        account_pool.report(acc_id, is_success=True)
                        break
                    account_pool.report(acc_id, status_code=499, ret=-2041, error_msg=f"微信读书需安全激活 (-2041)：{err_m or '请在手机微信读书 App 中阅读任意公众号文章后重试'}")
                    resp = r_retry
                    break
                elif err_c == -2014 or "-2014" in resp.text:
                    account_pool.report(acc_id, status_code=499, ret=-2014, error_msg=f"微信读书服务端频率限流 (-2014 {err_m or '请求频率过高'})")
                    acc_id, vid, token, headers = borrow_weread_session()
                elif err_c == -2003:
                    break
                else:
                    account_pool.report(acc_id, status_code=499, ret=err_c, error_msg=f"微信读书接口返回 499 (errcode={err_c}, errmsg={err_m or '无'})")
                    break
            else:
                break

        if resp and resp.status_code == 200:
            books = resp.json().get("books", [])
            for b in books:
                b_info = b.get("bookInfo", {})
                b_id = b_info.get("bookId", "")
                if not b_id or b_id in seen_ids:
                    continue
                seen_ids.add(b_id)
                fid = book_id_to_biz(b_id) or b_id
                results.append({
                    "fakeid": fid,
                    "bookId": b_id,
                    "nickname": b_info.get("title", ""),
                    "alias": fid,
                    "round_head_img": b_info.get("cover", ""),
                    "signature": b_info.get("intro", ""),
                    "service_type": 1,
                })

        # 若 scope=2 无结果，拉取通用搜索作为补充
        if not results:
            url_gen = f"https://i.weread.qq.com/store/search?keyword={encoded_kw}&v=2&count=20"
            resp_gen = s.get(url_gen, headers=headers, timeout=10)
            if resp_gen.status_code == 200:
                for b in resp_gen.json().get("books", []):
                    b_info = b.get("bookInfo", {})
                    b_id = b_info.get("bookId", "")
                    is_mp = b_id.startswith("MP_") or b_info.get("type") == 3 or b_info.get("author") == "公众号"
                    if is_mp and b_id not in seen_ids:
                        seen_ids.add(b_id)
                        fid = book_id_to_biz(b_id) or b_id
                        results.append({
                            "fakeid": fid,
                            "bookId": b_id,
                            "nickname": b_info.get("title", ""),
                            "alias": fid,
                            "round_head_img": b_info.get("cover", ""),
                            "signature": b_info.get("intro", ""),
                            "service_type": 1,
                        })

        return jsonify({"results": results, "total": len(results)})

    except Exception as e:
        return jsonify({"error": f"搜索公众号失败: {str(e)}"}), 500


@accounts_bp.route("", methods=["POST"])
def add_account():
    """收藏/添加公众号"""
    data = request.get_json() or {}
    fakeid = data.get("fakeid", "").strip()
    book_id = data.get("bookId", "").strip() or biz_to_book_id(fakeid)
    nickname = data.get("nickname", "").strip()

    if not fakeid and not book_id:
        return jsonify({"error": "缺少公众号标识 (fakeid 或 bookId)"}), 400
    if not nickname:
        return jsonify({"error": "缺少公众号名称"}), 400

    if not fakeid:
        fakeid = book_id_to_biz(book_id) or book_id

    accounts = _load_accounts()

    # 查重：避免重复添加
    for a in accounts:
        if a.get("fakeid") == fakeid or (book_id and a.get("bookId") == book_id):
            return jsonify({"message": "该公众号已在收藏列表中", "account": a})

    new_account = {
        "fakeid": fakeid,
        "bookId": book_id,
        "nickname": nickname,
        "alias": data.get("alias", fakeid),
        "round_head_img": data.get("round_head_img", ""),
        "signature": data.get("signature", ""),
        "service_type": data.get("service_type", 1),
        "added_time": time.time(),
    }

    accounts.insert(0, new_account)
    _save_accounts(accounts)

    return jsonify({"message": "添加成功", "account": new_account})


@accounts_bp.route("/<path:fakeid>", methods=["DELETE"])
def remove_account(fakeid):
    """取消收藏公众号并彻底清理本地缓存"""
    raw_fid = urllib.parse.unquote(fakeid).strip()
    accounts = _load_accounts()
    target_book_id = biz_to_book_id(raw_fid)

    accounts = [
        a for a in accounts
        if a.get("fakeid") != raw_fid
        and a.get("fakeid") != fakeid
        and a.get("bookId") != target_book_id
        and a.get("bookId") != raw_fid
    ]

    _save_accounts(accounts)

    # 同时清理本地文章列表缓存
    try:
        from backend.articles import _article_list_path
        for fid in (raw_fid, fakeid, target_book_id):
            if fid:
                cache_file = _article_list_path(fid)
                if cache_file.exists():
                    cache_file.unlink(missing_ok=True)
    except Exception as e:
        print(f"[remove_account] 清理文章列表缓存失败: {e}", flush=True)

    return jsonify({"success": True, "message": "已成功删除公众号并清理本地归档"})


@accounts_bp.route("/<fakeid>", methods=["PUT"])
def update_account(fakeid):
    """更新公众号备注信息"""
    data = request.get_json() or {}
    accounts = _load_accounts()
    target_book_id = biz_to_book_id(fakeid)

    target = None
    for a in accounts:
        if a.get("fakeid") == fakeid or a.get("bookId") == target_book_id:
            target = a
            break

    if not target:
        return jsonify({"error": "未找到该公众号"}), 404

    if "nickname" in data:
        target["nickname"] = data["nickname"]
    if "signature" in data:
        target["signature"] = data["signature"]

    _save_accounts(accounts)
    return jsonify({"message": "更新成功", "account": target})


@accounts_bp.route("/user-mps", methods=["GET"])
def get_user_subscribed_mps():
    """获取当前登录微信读书用户已关注/书架中的公众号列表 (同步 weread_web 多源聚合与 shelf/sync)"""
    try:
        acc_id, vid, token, headers = borrow_weread_session()
    except RuntimeError as e:
        return jsonify({"error": str(e)}), 401

    s = get_weread_session()
    mps = []
    seen_ids = set()

    def _safe_get(u):
        nonlocal acc_id, headers
        try:
            r = s.get(u, headers=headers, timeout=8)
            if r.status_code == 401:
                account_pool.report(acc_id, status_code=401)
                acc_id, vid, token, headers = borrow_weread_session()
                r = s.get(u, headers=headers, timeout=8)
            elif r.status_code == 499 and "-2041" in r.text:
                from backend.weread_signer import activate_terminal_session
                activate_terminal_session(headers, session=s)
                r = s.get(u, headers=headers, timeout=8)
            return r if r.status_code == 200 else None
        except Exception as ex:
            logger.debug("[user-mps] 请求 %s 异常: %s", u, ex)
            return None

    # 1. 微信读书官方 /mp/list (listType=0, 1) 必须带 synckey=0
    for lt in (0, 1):
        r = _safe_get(f"https://i.weread.qq.com/mp/list?listType={lt}&count=50&synckey=0")
        if r:
            items = r.json().get("lists", []) or r.json().get("items", []) or []
            for it in items:
                b_info = it.get("bookInfo", it)
                bid = b_info.get("bookId") or it.get("bookId") or ""
                if not bid or bid in seen_ids:
                    continue
                seen_ids.add(bid)
                title = it.get("account") or b_info.get("title") or it.get("title") or ""
                cover = it.get("mpavatar") or it.get("thumbUrl") or b_info.get("cover") or ""
                intro = it.get("title", "")
                fid = book_id_to_biz(bid) or bid
                mps.append({
                    "fakeid": fid,
                    "bookId": bid,
                    "nickname": title,
                    "alias": fid,
                    "round_head_img": cover,
                    "signature": f"最新：{intro}" if intro and intro != title else "",
                    "service_type": 1,
                })

    # 2. 从官方书架接口 /shelf/sync?synckey=0 补充已加入书架的公众号
    r_shelf = _safe_get("https://i.weread.qq.com/shelf/sync?synckey=0")
    if r_shelf:
        for b in r_shelf.json().get("books", []):
            bid = b.get("bookId", "")
            if (bid.startswith("MP_") or "MP_WXS" in bid) and bid not in seen_ids:
                seen_ids.add(bid)
                title = b.get("title", "")
                cover = b.get("cover", "")
                intro = b.get("intro", "")
                fid = book_id_to_biz(bid) or bid
                mps.append({
                    "fakeid": fid,
                    "bookId": bid,
                    "nickname": title,
                    "alias": fid,
                    "round_head_img": cover,
                    "signature": intro,
                    "service_type": 1,
                })

    # 3. /subscription/books 补充
    r_sub = _safe_get("https://i.weread.qq.com/subscription/books?count=50")
    if r_sub:
        for b in r_sub.json().get("books", []) or r_sub.json().get("data", []):
            b_info = b.get("bookInfo", b)
            bid = b_info.get("bookId", "")
            title = b_info.get("title", "")
            if bid and (bid.startswith("MP_") or "MP_WXS" in bid) and bid not in seen_ids:
                seen_ids.add(bid)
                fid = book_id_to_biz(bid) or bid
                mps.append({
                    "fakeid": fid,
                    "bookId": bid,
                    "nickname": title,
                    "alias": fid,
                    "round_head_img": b_info.get("cover", ""),
                    "signature": b_info.get("intro", ""),
                    "service_type": 1,
                })

    return jsonify({"mps": mps, "total": len(mps)})


# ── RSS 订阅路由保持向后兼容 ──────────────────────────

@accounts_bp.route("/<fakeid>/rss-subscribe", methods=["POST"])
def rss_subscribe(fakeid):
    from backend.rss_scheduler import rss_scheduler
    data = request.get_json(silent=True) or {}
    interval = data.get("interval_minutes", 60)
    target = next((a for a in _load_accounts() if a.get("fakeid") == fakeid or a.get("bookId") == fakeid), None)
    if not target:
        return jsonify({"error": "添加订阅失败，请确认公众号已收藏"}), 400
    sub = rss_scheduler.subscribe(
        fakeid=target.get("fakeid") or fakeid,
        nickname=target.get("nickname") or fakeid,
        interval_minutes=interval,
    )
    return jsonify({"message": "已启用 RSS 自动抓取", "subscription": sub})


@accounts_bp.route("/<fakeid>/rss-subscribe", methods=["DELETE"])
def rss_unsubscribe(fakeid):
    from backend.rss_scheduler import rss_scheduler
    ok = rss_scheduler.unsubscribe(fakeid)
    if not ok:
        return jsonify({"error": "未找到该订阅"}), 404
    return jsonify({"message": "已停用 RSS 自动抓取"})


@accounts_bp.route("/rss-subscriptions", methods=["GET"])
def rss_subscriptions():
    from backend.rss_scheduler import rss_scheduler
    return jsonify({"subscriptions": rss_scheduler.get_subscriptions()})


@accounts_bp.route("/<fakeid>/rss-force-upload", methods=["POST"])
def rss_force_upload(fakeid):
    from backend.rss_scheduler import rss_scheduler
    target = next((a for a in _load_accounts() if a.get("fakeid") == fakeid or a.get("bookId") == fakeid), None)
    nickname = (target.get("nickname") if target else None) or fakeid
    res = rss_scheduler.force_upload_all(nickname)
    return jsonify(res)


@accounts_bp.route("/rss-upload-log", methods=["GET"])
def rss_upload_log():
    from backend.rss_scheduler import rss_scheduler
    account = request.args.get("account")
    limit = request.args.get("limit", 30, type=int)
    return jsonify({"logs": rss_scheduler.get_upload_log(limit=limit, account=account)})
