"""
文章获取与管理模块
获取文章列表、搜索文章、管理下载任务
"""

import os
import sys
import subprocess
import json
import time
import re
import urllib.parse
import uuid
import threading
import requests as req
import shutil
import logging
from flask import Blueprint, jsonify, request, Response
from datetime import datetime
from pathlib import Path

# 模块级日志器：下方多处 except 分支会调用 logger.debug 记录异常详情
logger = logging.getLogger(__name__)

from backend.config import (
    CONFIG_FILE, BASE_URL, DEFAULT_HEADERS, OUTPUT_DIR, DATA_DIR,
    DOWNLOAD_HISTORY_FILE,
    load_json, save_json, get_settings, get_proxies_dict, report_proxy_status,
    normalize_wechat_url, get_default_wechat_ua
)
from backend.account_pool import borrow_session, borrow_weread_session, account_pool, get_weread_session
from backend.accounts import biz_to_book_id, is_valid_weread_book_id
# 微信客户端全量通道（profile_ext）：开源版仓库不包含 wechat_client 模块，改为可选导入
try:
    from backend.wechat_client import has_client_credential, fetch_articles_via_profile_ext
except ImportError:
    def has_client_credential():
        return False
    def fetch_articles_via_profile_ext(*args, **kwargs):
        raise RuntimeError("当前版本未包含微信客户端抓包模块")

articles_bp = Blueprint("articles", __name__, url_prefix="/api/articles")

# 下载进度管理 & 历史文件并发锁
_download_tasks = {}
_download_lock = threading.Lock()
_history_lock = threading.Lock()


def _safe_account_dirname(name: str, fallback: str = "unknown") -> str:
    """清理公众号目录名，防止 ../ 路径穿越或非法字符"""
    raw = str(name or "").strip()
    raw = raw.replace("/", "_").replace("\\", "_")
    raw = re.sub(r'[<>:"|?*\x00-\x1f]', "_", raw)
    raw = raw.strip(" .")
    if not raw or raw in (".", ".."):
        return fallback
    return raw


def _is_within_dir(target: Path, base: Path) -> bool:
    """严格判断 target 是否位于 base 目录内部（杜绝同前缀目录绕过漏洞）"""
    try:
        t_res = target.resolve()
        b_res = base.resolve()
        return t_res == b_res or b_res in t_res.parents
    except Exception:
        return False


def _save_history_locked(history: list):
    """线程安全保存下载历史"""
    with _history_lock:
        save_json(DOWNLOAD_HISTORY_FILE, history)


def _append_history_locked(new_entries: list):
    """线程安全追加下载历史（防止多任务并发导出时互相覆盖历史记录）"""
    if not new_entries:
        return
    with _history_lock:
        cur = load_json(DOWNLOAD_HISTORY_FILE, [])
        if not isinstance(cur, list):
            cur = []
        cur.extend(new_entries)
        save_json(DOWNLOAD_HISTORY_FILE, cur)


def _prune_old_tasks(max_finished: int = 100, max_age_sec: int = 3600):
    """清理过期的已完成任务，防止 _download_tasks 长期运行导致内存泄漏"""
    now = time.time()
    with _download_lock:
        finished = [
            (tid, float(t.get("end_time") or t.get("start_time") or 0))
            for tid, t in _download_tasks.items()
            if t.get("status") in ("completed", "failed", "cancelled")
        ]
        for tid, ts in finished:
            if ts and (now - ts) > max_age_sec:
                _download_tasks.pop(tid, None)
        remaining = sorted(
            (
                (tid, float(t.get("end_time") or t.get("start_time") or 0))
                for tid, t in _download_tasks.items()
                if t.get("status") in ("completed", "failed", "cancelled")
            ),
            key=lambda x: x[1],
            reverse=True,
        )
        for tid, _ in remaining[max_finished:]:
            _download_tasks.pop(tid, None)


def _get_session():
    """获取凭证（通过账号池）"""
    account_id, token, cookie_str = borrow_session()
    return token, cookie_str


def fetch_article_detail_content(url: str, review_id: str = "") -> str:
    """抓取微信公众号文章网页并提取 HTML 正文（.rich_media_content），还原图片 data-src
    三条抓取通道：微信读书免风控正文接口、移动端高仿请求、无头浏览器兜底
    """
    import bs4
    from backend.downloader import fetch_wechat_article_html

    raw_html, _, error = fetch_wechat_article_html(url, review_id=review_id)
    if not raw_html:
        raise RuntimeError(error or "抓取文章内容失败")

    soup = bs4.BeautifulSoup(raw_html, "html.parser")
    content_node = soup.select_one(".rich_media_content") or soup.select_one("#js_content") or soup.select_one("#js_article")
    if not content_node:
        return raw_html

    for img in content_node.find_all("img"):
        if img.get("data-src"):
            img["src"] = img["data-src"]
            del img["data-src"]

    return str(content_node)


_review_url_cache: dict[str, str] = {}
_review_cache_lock = threading.Lock()


def normalize_wechat_short_id(sid: str) -> str:
    """【参数错误根治】还原微信读书 reviewId 尾段中转义过的字符。

    实测结论（49 篇文章全量验证）：微信读书生成 reviewId 时用它内部的
    "_" 分隔符方案，会把微信短链 id 里的 "_" 转义成 "~"。凡尾段含 "~" 的
    链接（如 /s/YGjjK2cLAhch-HLvSj~xAA）微信网关一律返回"参数错误"，
    把 "~" 还原为 "_" 后（/s/YGjjK2cLAhch-HLvSj_xAA）即可正常返回正文。
    13/13 篇含 "~" 的文章全部验证通过，36 篇不含 "~" 的不受影响。"""
    return (sid or "").replace("~", "_")


def _resolve_review_doc_url(review_id: str, headers: dict) -> str:
    """通过微信读书 review/single 接口解析原生微信推文链接 (优先解析为免风控短链)"""
    if not review_id:
        return ""
    # 优先直接使用 review_id 包含的短链标识（如 MP_WXS_2940696320_yvrxT0XE-9ELBG4gQZhB4g -> yvrxT0XE-9ELBG4gQZhB4g）
    # 短链在微信网关下直接返回文章内容，完全绕过长链接引发的风控验证码
    # 【参数错误根治】尾段必须先经 normalize_wechat_short_id 还原 "~"→"_"，
    # 否则含 "~" 的文章链接必报"参数错误"
    if "_" in review_id:
        sid = normalize_wechat_short_id(review_id.split("_")[-1])
        if len(sid) >= 15:
            return f"https://mp.weixin.qq.com/s/{sid}"

    with _review_cache_lock:
        if review_id in _review_url_cache:
            return _review_url_cache[review_id]
    try:
        url = f"https://i.weread.qq.com/review/single?reviewId={review_id}"
        s = get_weread_session()
        resp = s.get(url, headers=headers, timeout=6)
        if resp.status_code == 200:
            mp_info = resp.json().get("review", {}).get("mpInfo", {})
            orig_id = mp_info.get("originalId", "")
            if orig_id and len(orig_id) >= 15:
                # originalId 同样可能是 "~" 转义形态，统一还原
                doc_url = f"https://mp.weixin.qq.com/s/{normalize_wechat_short_id(orig_id)}"
            else:
                doc_url = mp_info.get("doc_url", "")
            if doc_url:
                with _review_cache_lock:
                    _review_url_cache[review_id] = doc_url
                return doc_url
    except Exception:
        pass
    return ""








# 【全量抓取修复·前置常量】微信读书 mp/chapters 接口存在"访问窗口"硬限制：
# 只有 offset + count < 500 的请求才会返回数据，越界一律返回空数组（注意：
# 空数组 ≠ 没有更多文章，只是这次请求落在了窗口之外）。实测对照：
#   offset=436 count=50 (486) -> 49 条  ✅
#   offset=485 count=10 (495) -> 10 条  ✅
#   offset=485 count=15 (500) -> 0 条   ❌ 越界
#   offset=490 count=10 (500) -> 0 条   ❌ 越界
_MAX_CHAP_WINDOW = 500


def _fetch_articles_page(fakeid: str, begin: int, count: int, keyword: str = "", account_name: str = "", from_article_id: str = "") -> tuple:
    """使用微信读书官方推文聚合引擎获取文章列表
    返回五元组 (articles, total_count, can_continue, consumed, channel)：
      articles     - 已解析出原生链接的文章列表（可能因去重/过滤少于原始条目）
      total_count  - 已消费到的原始索引位置
      can_continue - 1 表示后面可能还有更多；0 表示已到尽头（本页空/到达窗口上限）
      consumed     - 本页实际消费的原始条目数，前端据此精确推进 offset
      channel      - 本次实际使用的通道："client"=微信客户端全量(profile_ext) / "weread"=微信读书(约500篇窗口)
    1. 统一 401 静默自愈续期通道，遇到凭据过期自动换取最新 token
    2. 首屏优先获取 mp/cover 置顶最新推文 (100% 成功率，带 doc_url)
    3. 获取 mp/chapters 分页推文；若受 499 临时限制自动平滑降级，绝不抛出 500
    4. 备用通道 article/list 兜底，并发解析每篇推文原生微信链接
    """
    # ── 【双通道路由】优先走微信客户端全量通道 profile_ext ──────────────
    # 若本机已嗅探到微信客户端凭证（uin + key + pass_ticket 三件套齐全），
    # 则走 profile_ext 接口抓取，可突破微信读书「约 500 篇窗口」的限制，
    # 拿到公众号全量历史文章（对照：大智近妖 1623 篇）。
    # 无凭证、或该通道异常时，自动回落到下方的微信读书通道（约 500 篇兜底），
    # 保证「有凭证则全量、无凭证也不回归报错」。
    if has_client_credential():
        try:
            # profile_ext 返回 4 元组，这里补上通道标识 "client"（全量通道）
            result = fetch_articles_via_profile_ext(
                fakeid=fakeid,
                begin=begin,
                count=count,
                keyword=keyword,
                account_name=account_name,
            ) + ("client",)
            # 【空结果也降级】实测发现：新版 PC 微信客户端签发的网页会话 key 已被
            # 腾讯收窄数据权限——profile_ext 对这类会话不报错、只"礼貌性"返回
            # ret=0 + 空列表。若这里直接 return，前端会显示 0 篇且无任何降级。
            # 因此只要本页拿到 0 篇文章，就继续走下方微信读书通道兜底，
            # 保证用户至少能看到微信读书窗口（约 500 篇）内的文章。
            if result[0]:
                return result
            print("[_fetch_articles_page] 微信客户端通道(profile_ext)返回 0 篇（新版权限收窄），降级微信读书通道", flush=True)
        except Exception as e:
            # 凭证失效 (ret=-3)、频率风控 (ret=-6)、网络异常等都可能落到这里；
            # 打印告警并平滑降级到微信读书通道，避免整页直接失败。
            print(f"[_fetch_articles_page] 微信客户端通道(profile_ext)失败，降级微信读书通道: {e}", flush=True)

    book_id = biz_to_book_id(fakeid)
    if not book_id:
        raise ValueError(f"无效的公众号标识: {fakeid}")
    if not is_valid_weread_book_id(book_id):
        raise ValueError(
            f"公众号标识格式无效（当前解析为「{book_id}」，并非微信读书要求的 MP_WXS_数字格式）。"
            f"这会导致接口返回参数格式错误 (-2003)，并非频率限流。"
            f"请回到「公众号管理」，粘贴该公众号任意一篇文章的链接重新建档后再同步。"
        )

    s = get_weread_session()

    # 严格区分各类 499 业务错误码，不再把 -2041/-2013/-2003 统统伪装成 -2014 频率限流
    rate_limited_accounts = []
    verify_required_accounts = []
    other_blocked_errors = []
    chapters_http_ok = False
    chapters_blocked = False

    def _build_cooldown_message(acc_info: dict, acc_id: str) -> str:
        remain = max(0, int(acc_info.get("cooldown_until", 0) - time.time()))
        remain_min = max(1, (remain + 59) // 60)
        nick = acc_info.get("nickname") or acc_id
        errcode = acc_info.get("last_errcode")
        last_err = str(acc_info.get("last_error") or "").strip()

        if errcode == -2041 or "-2041" in last_err:
            return (
                f"微信读书服务端要求安全激活/人工验证（errcode=-2041），账号「{nick}」本地暂停约 {remain_min} 分钟。"
                f"注意：这不是 -2014 频率限流！请在手机微信读书 App 中搜索任意公众号并点开阅读一篇文章（完成可能出现的安全验证），"
                f"然后点击下方「清除冷却并重试」；或点「切换账号」扫码登录其他微信号。"
            )
        if errcode == -2014 or "2014" in last_err or errcode == 429:
            return (
                f"微信读书服务端对文章接口触发频率限流（errcode={errcode or -2014}），账号「{nick}」"
                f"已进入保护性冷却（本地计时剩余约 {remain_min} 分钟）。"
                f"⚠ 本地计时只是保护节流，不代表服务端已解除限流，服务端窗口通常更长（严重时可能持续 24~72 小时）。"
                f"建议：先在「切换账号」中真正扫码新增另一个有阅读历史的微信号（或先退出旧号再扫码）；"
                f"若确认已解除，可点击「清除冷却并重试」。"
            )
        detail = last_err or f"errcode={errcode or '未知'}"
        return (
            f"微信读书接口拒绝了账号「{nick}」的请求（{detail}，本地暂停约 {remain_min} 分钟）。"
            f"这可能不是频率限流，请先在手机微信读书 App 内确认能否正常打开公众号文章；"
            f"也可点击「清除冷却并重试」或「切换账号」扫码登录其他微信号。"
        )

    def _do_get(url: str):
        """内部请求函数：遇到 401 自动静默续期并重试，遇到 499 按真实 errcode 分类并轮换账号池"""
        last_resp = None
        last_h = None
        last_acc = None
        tried_acc_ids = set()
        pool_snap = account_pool.get_status() if hasattr(account_pool, "get_status") else None
        max_attempts = max(2, min(4, len((pool_snap or {}).get("accounts") or []) + 1))

        for att in range(max_attempts):
            try:
                acc_id, vid, tok, h = borrow_weread_session()
            except RuntimeError as e:
                raise RuntimeError("账号池中无可用微信读书账号，请先在『账号池』页面扫码登录") from e
            last_h = h
            last_acc = acc_id

            # 关键防抖：借到的账号处于冷却期（说明账号池已无可用 active 账号），
            # 按真实 errcode 直接报错，不再打接口加深惩罚。
            pool_snapshot = account_pool.get_status() if hasattr(account_pool, "get_status") else None
            if pool_snapshot:
                acc_info = next((a for a in pool_snapshot.get("accounts", []) if a.get("id") == acc_id), None)
                if acc_info and acc_info.get("status") == "cooldown":
                    raise RuntimeError(_build_cooldown_message(acc_info, acc_id))

            if att > 0 and acc_id in tried_acc_ids and last_resp is not None and last_resp.status_code != 401:
                break
            tried_acc_ids.add(acc_id)

            try:
                r = s.get(url, headers=h, timeout=10)
                last_resp = r
                if r.status_code == 401:
                    print(f"[_fetch_articles_page] 微信读书 401 Token 过期，触发自动静默续期 (第 {att+1} 次)...", flush=True)
                    account_pool.report(acc_id, status_code=401)
                    time.sleep(0.5)
                    continue
                if r.status_code == 499:
                    err_json = {}
                    try:
                        err_json = r.json()
                    except Exception:
                        pass
                    err_c = err_json.get("errcode")
                    err_m = str(err_json.get("errmsg") or "").strip()

                    if err_c == -2003:
                        raise ValueError(
                            f"微信读书接口返回参数格式错误 (-2003: {err_m or '参数格式错误'})，"
                            f"bookId={book_id}。这不是频率限流，请重新粘贴该公众号文章链接建档。"
                        )

                    if err_c in (-2012, -2010):
                        print(f"[_fetch_articles_page] 账号 [{acc_id}] 499({err_c} {err_m})，按会话过期触发自动续期...", flush=True)
                        account_pool.report(acc_id, status_code=401, ret=err_c, error_msg=err_m)
                        time.sleep(0.5)
                        continue

                    if err_c == -2041 or "2041" in err_m:
                        print(f"[_fetch_articles_page] 账号 [{acc_id}] 触发安全激活/验证 (-2041 {err_m})，尝试 mobileSync...", flush=True)
                        from backend.weread_signer import activate_terminal_session
                        if activate_terminal_session(h, session=s):
                            try:
                                r_retry = s.get(url, headers=h, timeout=10)
                                if r_retry.status_code == 200:
                                    print(f"[_fetch_articles_page] 账号 [{acc_id}] mobileSync 激活成功，重试通过！", flush=True)
                                    return r_retry, h, acc_id
                                last_resp = r_retry
                                try:
                                    retry_json = r_retry.json()
                                    err_c = retry_json.get("errcode", err_c)
                                    err_m = str(retry_json.get("errmsg") or err_m).strip()
                                except Exception:
                                    pass
                            except Exception as ex:
                                logger.debug("重试请求异常: %s", ex)
                        if acc_id not in verify_required_accounts:
                            verify_required_accounts.append(acc_id)
                        account_pool.report(
                            acc_id,
                            status_code=499,
                            ret=-2041,
                            error_msg=f"微信读书需安全激活 (-2041: {err_m or '请在手机微信读书 App 中打开任意公众号阅读一次'})",
                        )
                    elif err_c == -2014 or "2014" in err_m:
                        print(f"[_fetch_articles_page] 账号 [{acc_id}] 遇到 499 频率限流 ({err_c} {err_m})...", flush=True)
                        if acc_id not in rate_limited_accounts:
                            rate_limited_accounts.append(acc_id)
                        account_pool.report(
                            acc_id,
                            status_code=499,
                            ret=-2014,
                            error_msg=f"微信读书服务端频率限流 (-2014 {err_m or '请求频率过高'})",
                        )
                    else:
                        msg_detail = f"HTTP 499 errcode={err_c} errmsg={err_m or r.text[:120]}"
                        print(f"[_fetch_articles_page] 账号 [{acc_id}] 遇到非典型 499: {msg_detail}", flush=True)
                        other_blocked_errors.append(msg_detail)
                        account_pool.report(
                            acc_id,
                            status_code=499,
                            ret=err_c,
                            error_msg=f"微信读书接口拒绝请求 ({msg_detail})",
                        )

                    time.sleep(1.5)
                    continue
                return r, h, acc_id
            except (RuntimeError, ValueError):
                raise
            except Exception as e:
                logger.debug("[_fetch_articles_page] 网络异常: %s", e)
                time.sleep(0.5)
        return last_resp, last_h, last_acc

    articles = []
    has_more = False
    active_headers = None
    active_acc_id = None

    # ── 1. 优先获取 mp/cover 最新置顶推文 (第一页时优先执行，100% 成功率带 doc_url) ──
    if begin == 0:
        try:
            u_cov = f"https://i.weread.qq.com/mp/cover?bookId={book_id}"
            resp_cov, h_cov, acc_cov = _do_get(u_cov)
            if resp_cov and resp_cov.status_code == 200:
                active_headers = h_cov
                active_acc_id = acc_cov
                cdata = resp_cov.json()
                rid = cdata.get("reviewId", "")
                if rid:
                    doc_u = _resolve_review_doc_url(rid, h_cov or {})
                    t_cov = cdata.get("title", "")
                    if not keyword or keyword.lower() in t_cov.lower():
                        articles.append({
                            "title": t_cov,
                            "link": doc_u,
                            "cover": cdata.get("pic", "") or cdata.get("avatar", ""),
                            "digest": "",
                            "author": account_name or cdata.get("name", ""),
                            "update_time": 0,
                            "is_original": True,
                            "item_show_type": 0,
                            "id": rid,
                        })
        except (RuntimeError, ValueError):
            raise
        except Exception as e:
            logger.debug("[_fetch_articles_page] mp/cover 获取异常: %s", e)

    # ── 2. 尝试从 mp/chapters 获取分页推文列表 ──
    raw_items = []
    # 【全量抓取修复·关键一】按微信读书的"访问窗口"动态裁剪本页请求条数，
    # 保证 offset + eff_count < 500 不越界。旧代码固定用 count=50 一路翻页，
    # 一旦接近 500 就会越界拿到空数组，被误判成"没有更多文章"。
    eff_count = min(count, max(0, _MAX_CHAP_WINDOW - 1 - begin))
    if eff_count <= 0:
        print(f"[_fetch_articles_page] 已达微信读书访问窗口上限 (offset={begin})，此通道无法再提供更多文章", flush=True)
        return articles, begin + len(articles), 0, 0, "weread"
    try:
        # 补齐 synckey=0（微信读书部分节点/账号缺省 synckey 会直接返回 499/-2041）
        url_chap = f"https://i.weread.qq.com/mp/chapters?bookId={book_id}&count={eff_count}&offset={begin}&synckey=0&pf=android"
        resp_chap, h_chap, acc_chap = _do_get(url_chap)
        if resp_chap:
            if resp_chap.status_code == 200:
                chapters_http_ok = True
                active_headers = h_chap or active_headers
                active_acc_id = acc_chap or active_acc_id
                data = resp_chap.json()
                raw_items = data.get("data") or data.get("chapters") or data.get("list") or []
                has_more = len(raw_items) > 0
            elif resp_chap.status_code in (429, 499):
                chapters_blocked = True
                print(f"[_fetch_articles_page] mp/chapters 返回 HTTP {resp_chap.status_code}，尝试安全降级...", flush=True)
    except (RuntimeError, ValueError):
        raise
    except Exception as e:
        logger.debug("[_fetch_articles_page] mp/chapters 异常: %s", e)

    # ── 3. 备用通道：仅在推文为空且未触发 -2014 频率限流时，尝试从 article/list 补齐 ──
    if len(articles) == 0 and len(raw_items) == 0 and not rate_limited_accounts:
        try:
            u_alist = f"https://i.weread.qq.com/article/list?bookId={book_id}&synckey=0"
            resp_alist, h_alist, acc_alist = _do_get(u_alist)
            if resp_alist and resp_alist.status_code == 200:
                active_headers = h_alist or active_headers
                active_acc_id = acc_alist or active_acc_id
                al_data = resp_alist.json()
                raw_items = al_data.get("reviews") or al_data.get("data") or []
        except (RuntimeError, ValueError):
            raise
        except Exception as e:
            logger.debug("[_fetch_articles_page] article/list 备用拉取异常: %s", e)

    # ── 4. 并发解析推文原生官方链接 doc_url 并去重合并 ──
    if raw_items:
        import concurrent.futures
        def _get_url(it):
            rid = it.get("reviewId", "")
            if rid and "_" in rid:
                # 【参数错误根治】尾段先经 normalize_wechat_short_id 还原 "~"→"_"：
                # 微信读书把短链 id 里的 "_" 转义成了 "~"，原样拼接必报"参数错误"
                sid = normalize_wechat_short_id(rid.split("_")[-1])
                if len(sid) >= 15:
                    return f"https://mp.weixin.qq.com/s/{sid}"
            doc_u = it.get("mpInfo", {}).get("doc_url", "")
            if doc_u:
                return doc_u
            return _resolve_review_doc_url(rid, active_headers or {})

        # 并发线程从 10 降到 3：过高并发是触发微信读书 499 频控的主要原因之一
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(3, max(1, len(raw_items)))) as ex:
            urls = list(ex.map(_get_url, raw_items))

        for it, doc_u in zip(raw_items, urls):
            mp_i = it.get("mpInfo", {})
            title = mp_i.get("title") or it.get("title") or ""
            if not title:
                continue
            if keyword and keyword.lower() not in title.lower():
                continue
            # 去重：若已有（如置顶推文），跳过
            if any(existing.get("title") == title for existing in articles):
                continue

            pic = mp_i.get("pic_url") or mp_i.get("thumbUrl") or it.get("cover") or ""
            create_t = it.get("createTime") or mp_i.get("time") or 0
            review_id = it.get("reviewId") or ""

            articles.append({
                "title": title,
                "link": doc_u,
                "cover": pic,
                "digest": mp_i.get("digest", ""),
                "author": mp_i.get("author") or account_name or "",
                "update_time": create_t,
                "is_original": True,
                "item_show_type": 0,
                "id": review_id,
            })

    # 【多图文断档修复】微信读书 mp/chapters 的 offset / count 均按「群发批次（推送槽位）」
    # 计数，而不是展开后的文章总篇数。一推多文时（如一次群发 3 篇），offset=0&count=50
    # 会返回 100~150+ 条 raw_items，但下一页的正确起点仍是 offset=50（即 begin + eff_count）。
    # 旧代码用 consumed = len(raw_items) 推进 offset，会导致一推多文的公众号直接跳过几十到上百次
    # 群发（表现为中间数月文章整段断档），并提前撞上 offset<500 窗口上限。
    consumed = eff_count if (chapters_http_ok and raw_items) else len(raw_items)
    total_count = begin + consumed
    can_continue = 1 if has_more else 0

    # 仅在 mp/chapters 真正返回 HTTP 200 且未触发拦截时，才上报成功并清零限流计数；
    # 防止 mp/cover 成功(1篇) 覆盖掉 mp/chapters 刚写入的 499 冷却状态。
    if active_acc_id and chapters_http_ok and not chapters_blocked:
        account_pool.report(active_acc_id, is_success=True)

    # ── 5. 按真实 499 错误码向上抛错，不再把 -2041/-2013 误报成 -2014 或静默返回空列表 ──
    if len(articles) == 0:
        if verify_required_accounts:
            raise RuntimeError(
                "微信读书服务端要求安全激活/人工验证（errcode=-2041）。"
                "说明：这不是 -2014 频率限流！通常是新设备/会话未激活或触发了风控验证。"
                "请先在手机微信读书 App 中搜索任意公众号并点开阅读一篇文章，完成可能出现的安全验证，"
                "然后点击下方「清除冷却并重试」；或点击「切换账号」扫码登录其他微信号。"
            )
        if rate_limited_accounts:
            raise RuntimeError(
                "微信读书服务端对文章列表接口触发频率限流（errcode=-2014 请求频率过高）。"
                "说明：账号本身有效，这是服务端风控/频控拦截；"
                "本地冷却倒计时 ≠ 服务端恢复时间，服务端窗口通常更长（严重时可能持续 24~72 小时）。"
                "建议：点击「切换账号」真正扫码新增另一个有阅读历史的微信号（或先退出旧号再扫码）；"
                "或暂停高频操作后再点「清除冷却并重试」。"
            )
        if other_blocked_errors:
            raise RuntimeError(
                f"微信读书服务端拒绝了文章列表请求（{other_blocked_errors[0]}）。"
                "注意：这并非已确认的 -2014 频率限流。请检查手机微信读书 App 能否正常打开公众号文章，"
                "或尝试「切换账号」重新扫码登录。"
            )

    return articles, total_count, can_continue, consumed, "weread"


# =========================================================================
# 文章列表本地持久化：公众号列表抓取一次就存到磁盘，
# 之后每次打开页面直接读本地缓存，不再重复调用微信读书接口（防频控也省时间）。
# 存储位置：data/article_lists/<md5(fakeid)>.json
# =========================================================================
import hashlib

ARTICLE_LIST_DIR = DATA_DIR / "article_lists"


def _article_list_path(fakeid: str) -> Path:
    """按 fakeid 生成本地缓存文件路径（md5 摘要避免 base64 字符作文件名的问题）"""
    key = hashlib.md5(str(fakeid).encode("utf-8")).hexdigest()
    return ARTICLE_LIST_DIR / f"{key}.json"


@articles_bp.route("/cached-list/<fakeid>", methods=["GET"])
def get_cached_article_list(fakeid):
    """读取某公众号已保存的文章列表。

    返回 {cached: true, articles: [...], done: 是否完整抓取过, updated_at, nickname}
    没有缓存时返回 {cached: false}，由前端决定是否发起首次抓取。

    【参数错误根治 · 存量数据修复】旧版本保存的链接里，短链 id 中的 "_"
    被微信读书转义成了 "~"，点开必报"参数错误"。读取时逐条做幂等修复
    （link 与 id 尾段的 "~"→"_"），修复后有变化就写回磁盘，前端拿到的
    永远是修复后的链接，无需用户重新抓取列表。"""
    path = _article_list_path(fakeid)
    if not path.exists():
        return jsonify({"cached": False})
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        articles = data.get("articles") or []
        # 幂等修复存量链接：仅处理 mp.weixin.qq.com/s/ 短链形态，含 ~ 才需要改写。
        # 注意只修 link（微信短链需要 "_" 形态）；id 字段是微信读书原始 reviewId，
        # review/single 与 web/mp/content 接口要求原样（含 ~），绝不能改。
        changed = False
        for a in articles:
            link = (a.get("link") or "").strip()
            if "mp.weixin.qq.com/s/" in link and "~" in link.rsplit("/s/", 1)[-1]:
                head, tail = link.rsplit("/s/", 1)
                a["link"] = f"{head}/s/{normalize_wechat_short_id(tail)}"
                changed = True
        if changed:
            try:
                data["articles"] = articles
                path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
                logger.info("[cached-list] 已修复存量文章链接中的 '~' 转义字符 fakeid=%s", fakeid)
            except Exception as fix_err:
                logger.debug("[cached-list] 修复写回失败（不影响返回）: %s", fix_err)
        return jsonify({
            "cached": True,
            "fakeid": fakeid,
            "articles": articles,
            "done": bool(data.get("done")),
            "next_offset": max(0, int(data.get("next_offset") or 0)),
            "updated_at": data.get("updated_at", 0),
            "nickname": data.get("nickname", ""),
            "is_imported": bool(data.get("is_imported") or str(fakeid).startswith("IMP_")),
        })
    except Exception as e:
        logger.debug("[cached-list] 读取失败 fakeid=%s: %s", fakeid, e)
        return jsonify({"cached": False})


@articles_bp.route("/cached-list/<fakeid>", methods=["POST"])
def save_cached_article_list(fakeid):
    """保存某公众号的文章列表到本地磁盘（前端每次抓取完成后自动调用）。"""
    data = request.get_json() or {}
    articles = data.get("articles") or []

    # 保留已有缓存中的合集标签（albums）及导入标记（is_imported），避免重新同步后丢失
    cache_path = _article_list_path(fakeid)
    preserve_imported = False
    if cache_path.exists():
        try:
            from backend.downloader import article_identity_key
            old_payload = json.loads(cache_path.read_text(encoding="utf-8"))
            preserve_imported = bool(old_payload.get("is_imported"))
            old_articles = old_payload.get("articles") or []
            old_by_link = {}
            old_by_title = {}
            for oa in old_articles:
                albs = oa.get("albums")
                if not albs:
                    continue
                ol = article_identity_key(oa.get("link") or "")
                ot = (oa.get("title") or "").strip().lower()
                if ol:
                    old_by_link[ol] = albs
                if ot:
                    old_by_title[ot] = albs
            if old_by_link or old_by_title:
                for na in articles:
                    if na.get("albums"):
                        continue
                    nl = article_identity_key(na.get("link") or "")
                    nt = (na.get("title") or "").strip().lower()
                    matched_albs = old_by_link.get(nl) or (old_by_title.get(nt) if nt else None)
                    if matched_albs:
                        na["albums"] = matched_albs
        except Exception:
            pass

    try:
        next_offset = max(0, int(data.get("next_offset") or 0))
    except (TypeError, ValueError):
        next_offset = 0

    payload = {
        "fakeid": fakeid,
        "nickname": data.get("nickname") or "",
        # done=False 表示上次没抓完（限频中断），前端下次会提示用户续拉
        "done": bool(data.get("done")),
        # 记录真实的微信读书分页游标（群发槽位 offset），断点续拉时不能用文章篇数替代
        "next_offset": 0 if data.get("done") else next_offset,
        "updated_at": time.time(),
        "count": len(articles),
        "articles": articles,
    }
    if preserve_imported or data.get("is_imported"):
        payload["is_imported"] = True
    try:
        ARTICLE_LIST_DIR.mkdir(parents=True, exist_ok=True)
        cache_path.write_text(
            json.dumps(payload, ensure_ascii=False),
            encoding="utf-8"
        )
        return jsonify({"success": True, "count": len(articles)})
    except Exception as e:
        return jsonify({"error": f"保存文章列表失败: {e}"}), 500


@articles_bp.route("/import-batch", methods=["POST"])
def import_articles_batch():
    """批量导入公众号历史文章（支持上传 JSON、Excel、CSV 或直接提交 JSON 数据）"""
    import tempfile
    from backend.article_importer import (
        parse_articles_from_json,
        parse_articles_from_excel,
        parse_articles_from_csv,
        import_articles_data,
    )

    target_fakeid = request.form.get("fakeid", "").strip() if request.form else ""
    account_name = request.form.get("account_name", "").strip() if request.form else ""

    articles = []
    detected_author = ""

    # 1. 检查文件上传
    uploaded_file = request.files.get("file") if request.files else None
    if uploaded_file and uploaded_file.filename:
        filename = uploaded_file.filename.lower()
        try:
            if filename.endswith(".json"):
                raw_text = uploaded_file.read().decode("utf-8", errors="replace")
                articles, detected_author = parse_articles_from_json(raw_text)
            elif filename.endswith((".xlsx", ".xls")):
                with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as tmp:
                    uploaded_file.save(tmp.name)
                    tmp_path = tmp.name
                try:
                    articles, detected_author = parse_articles_from_excel(tmp_path)
                finally:
                    try:
                        os.unlink(tmp_path)
                    except Exception:
                        pass
            elif filename.endswith(".csv"):
                raw_bytes = uploaded_file.read()
                articles, detected_author = parse_articles_from_csv(raw_bytes)
            else:
                return jsonify({"error": "不支持的文件格式，仅支持 .json, .xlsx, .csv"}), 400
        except Exception as e:
            return jsonify({"error": f"文件解析失败: {e}"}), 400
    else:
        # 2. 检查 JSON 请求体
        data = request.get_json(silent=True) or {}
        target_fakeid = target_fakeid or data.get("fakeid", "").strip()
        account_name = account_name or data.get("account_name", "").strip()
        raw_articles = data.get("articles") or data.get("items") or data.get("list") or []
        if isinstance(data, list) and not raw_articles:
            raw_articles = data
        if isinstance(raw_articles, list) and raw_articles:
            from backend.article_importer import _normalize_item
            for item in raw_articles:
                if isinstance(item, dict):
                    norm = _normalize_item(item, default_author=account_name)
                    if norm:
                        articles.append(norm)

    if not articles:
        return jsonify({"error": "未在提交的内容中解析出有效文章数据"}), 400

    # 执行存盘去重导入
    res = import_articles_data(
        articles=articles,
        target_fakeid=target_fakeid,
        account_name=account_name or detected_author,
    )
    return jsonify(res)


@articles_bp.route("/import-links", methods=["POST"])
def import_articles_by_links():
    """【粘贴链接导入】把一批微信推文链接解析成标准文章条目，并入指定公众号的本地文章库。

    为什么需要它：
      某些公众号的历史文章在常规通道里抓不到（被限流 / 未被收录），但用户手头
      可能有整理好的文章链接清单。此接口让用户直接粘贴链接，系统逐条联网抓网页，
      自动提取标题/发布时间/封面/摘要，补齐成标准文章条目后写进本地缓存
      （data/article_lists/<md5(fakeid)>.json，done=True），刷新页面也不会丢。

    入参 JSON：{fakeid, account_name, urls}
      - urls 支持数组，也支持整段多行文本（一行一条，允许链接前后夹带标题/序号/标点）
    返回：{success, count, imported, total, failed:[{url,error}], nickname, fakeid, message}
    """
    # 延迟导入：避免模块加载期就拉起下载/导入子模块（与文件内其它接口风格保持一致）
    from backend.article_importer import import_articles_data, _normalize_item
    from backend.downloader import fetch_wechat_article_html, clean_wechat_article_url

    data = request.get_json(silent=True) or {}
    target_fakeid = str(data.get("fakeid") or "").strip()
    account_name = str(data.get("account_name") or "").strip()

    raw_urls = data.get("urls") or data.get("links") or []
    # 用户很可能是把整段清单直接粘贴进来（换行分隔），这里统一先拆成列表再逐条提取
    if isinstance(raw_urls, str):
        raw_urls = [u.strip() for u in raw_urls.split("\n") if u.strip()]
    if not isinstance(raw_urls, list) or not raw_urls:
        return jsonify({"error": "请粘贴至少一条微信公众号文章链接"}), 400

    # 与 /download-url 完全一致的容错提取策略：
    # 兼容"序号 + 标题 + 链接"这类混排文本，剥掉链接尾部的括号/中文标点，并去重
    extracted_urls = []
    for item in raw_urls:
        if not item or not isinstance(item, str):
            continue
        found = re.findall(r'https?://(?:mp\.weixin\.qq\.com/s[^\s\'"<>]+|mp\.weixin\.qq\.com/[^\s\'"<>]+)', item)
        if found:
            for u in found:
                u = re.sub(r'[\)\]\>，。、]+$', '', u)
                if u not in extracted_urls:
                    extracted_urls.append(u)
        elif item.strip().startswith("http://") or item.strip().startswith("https://"):
            u = item.strip()
            if u not in extracted_urls:
                extracted_urls.append(u)

    if not extracted_urls:
        return jsonify({"error": "未检测到有效的微信公众号文章链接"}), 400

    normalized_articles = []   # 成功解析出的标准文章条目（可直接入库）
    failed = []                # 抓取/解析失败的链接，回传给前端展示，便于用户排查

    for idx, url in enumerate(extracted_urls):
        try:
            # 复用下载模块的三级抗风控抓取（短链规范化 → 移动端 HTTP → 微信读书 → 无头浏览器兜底）
            raw_html, final_url, err = fetch_wechat_article_html(url)
            if err or not raw_html:
                failed.append({"url": url, "error": err or "抓取失败"})
                continue

            # 标题提取：og:title → window.title → <title> 三级兜底（与下载模块同一套规则）
            title = ""
            m = re.search(r'<meta\b[^>]*property="og:title"[^>]*content="([^"]*)"', raw_html)
            if not m:
                m = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:title"', raw_html)
            if m:
                title = m.group(1).strip()
            if not title:
                m = re.search(r'window\.title\s*=\s*["\'](.*?)["\']', raw_html)
                if m:
                    title = m.group(1).strip()
            if not title:
                m = re.search(r'<title>([^<]*)</title>', raw_html, re.I)
                if m:
                    title = m.group(1).strip()
            if not title:
                failed.append({"url": url, "error": "未能提取到文章标题（可能已删除或需验证）"})
                continue

            # 发布时间：优先取微信文章里的 ct 时间戳，取不到再退回 publish_time
            update_time = 0
            m = re.search(r'\bct\s*=\s*["\']?(\d+)["\']?', raw_html)
            if m:
                update_time = int(m.group(1))
            else:
                m = re.search(r'\bpublish_time\s*=\s*["\']?(\d+)["\']?', raw_html)
                if m:
                    update_time = int(m.group(1))

            # 封面：og:image（拿不到就留空，不影响入库）
            cover = ""
            m = re.search(r'<meta\b[^>]*property="og:image"[^>]*content="([^"]*)"', raw_html)
            if not m:
                m = re.search(r'<meta\b[^>]*content="([^"]*)"[^>]*property="og:image"', raw_html)
            if m:
                cover = m.group(1).strip()

            # 入库链接优先用抓取后的最终真实链接（已跟随跳转），再清掉风控追踪参数
            link = clean_wechat_article_url(final_url or url) or url
            # 统一成规范短链形态：微信跳转后常带 ?nwr_flag=1 之类的残留参数，
            # 去掉后与"其它来源"的链接格式保持一致，点击更稳、去重也更准
            if "/s/" in link:
                sid = link.split("/s/", 1)[1].split("?")[0].strip("/")
                if sid:
                    link = f"https://mp.weixin.qq.com/s/{sid}"

            # 顺手从文章 HTML 中提取所属合集标签（静默容错，不影响原有导入）
            art_albums = []
            try:
                from backend.wechat_album import extract_albums_from_article_html, _extract_biz_and_author
                _abiz, _ = _extract_biz_and_author(raw_html, final_url or url)
                for _alb in extract_albums_from_article_html(raw_html, _abiz):
                    art_albums.append({
                        "id": _alb.get("album_id") or _alb.get("title"),
                        "title": _alb.get("title") or _alb.get("album_id"),
                        "url": _alb.get("url") or "",
                    })
            except Exception:
                pass

            # 复用导入模块的标准化逻辑，保证字段结构与文件导入/列表缓存完全一致
            item = _normalize_item({
                "title": title,
                "link": link,
                "cover": cover,
                "update_time": update_time,
                "author": account_name or "链接导入",
                "albums": art_albums,
            }, default_author=account_name)
            if item:
                normalized_articles.append(item)
            else:
                failed.append({"url": url, "error": "条目标准化失败（标题或链接为空）"})
        except Exception as e:
            failed.append({"url": url, "error": f"解析异常: {e}"})

        # 逐条之间稍作停顿：短时间密集抓取容易被微信页面风控，加个间隔更稳
        if idx < len(extracted_urls) - 1:
            time.sleep(0.8)

    if not normalized_articles:
        return jsonify({
            "error": "所有链接均未能解析成功，请确认链接能在浏览器正常打开",
            "failed": failed,
            "total": len(extracted_urls),
        }), 400

    # 合并去重并落盘（与文件导入共用同一套入库逻辑，默认 done=True 表示数据已完整）
    res = import_articles_data(
        articles=normalized_articles,
        target_fakeid=target_fakeid,
        account_name=account_name,
    )
    # 附加本次链接导入的统计信息：本次成功解析条数 / 总链接数 / 失败清单
    res["imported"] = len(normalized_articles)
    res["total"] = len(extracted_urls)
    res["failed"] = failed
    # 覆盖默认文案：默认文案说的是"库存总数"，这里说明"本次解析了几条链接"更直观
    res["message"] = (
        f"已解析 {len(normalized_articles)} 条链接并入库，"
        f"「{res.get('nickname') or account_name}」本地文章库现有 {res.get('count')} 篇"
        + (f"（{len(failed)} 条失败）" if failed else "")
    )
    return jsonify(res)


@articles_bp.route("/scan-albums", methods=["POST"])
def scan_wechat_albums_route():
    """免凭证探测单篇推文或合集链接关联的公众号合集列表（供确认弹窗与合集采集复用）。"""
    from backend.wechat_album import scan_albums

    data = request.get_json(silent=True) or {}
    target = str(data.get("target") or data.get("url") or data.get("urls") or "").strip()
    if not target:
        return jsonify({"error": "请提供微信公众号文章链接或合集链接"}), 400

    try:
        res = scan_albums(target)
        if not res.get("success"):
            return jsonify(res), 400
        return jsonify(res)
    except Exception as e:
        return jsonify({"error": f"探测合集失败: {e}", "albums": []}), 500


@articles_bp.route("/import-album", methods=["POST"])
def import_articles_by_album():
    """按微信公众号合集链接（或合集内任意单篇链接）全量抓取合集文章并入库。

    入参 JSON：{
      urls: str | list[str]   # 一个或多个合集链接；若传的是单篇推文链接则自动探测其所属合集
      fakeid?: str            # 可选：指定归入的公众号 fakeid；为空时按合集解析出的 __biz/昵称自动匹配或建档
      account_name?: str      # 可选：公众号名称兜底
    }
    """
    from backend.wechat_album import (
        extract_wechat_urls,
        is_album_url,
        scan_albums,
        fetch_album_articles,
    )
    from backend.article_importer import import_articles_data

    data = request.get_json(silent=True) or {}
    target_fakeid = str(data.get("fakeid") or "").strip()
    account_name = str(data.get("account_name") or "").strip()
    raw_urls = data.get("urls") or data.get("url") or data.get("target") or ""

    urls = extract_wechat_urls(raw_urls)
    if not urls:
        return jsonify({"error": "请粘贴至少一条微信公众号合集链接或推文链接"}), 400

    album_targets = []  # [{"url": ..., "title": ...}]
    seen_album_urls = set()

    for u in urls:
        if is_album_url(u):
            if u not in seen_album_urls:
                seen_album_urls.add(u)
                album_targets.append({"url": u, "title": ""})
        else:
            # 单篇链接：自动探测该文章挂载的合集
            scanned = scan_albums(u)
            for alb in (scanned.get("albums") or []):
                au = alb.get("url") or ""
                if au and au not in seen_album_urls:
                    seen_album_urls.add(au)
                    album_targets.append({"url": au, "title": alb.get("title") or ""})

    if not album_targets:
        return jsonify({"error": "未从链接中检测到任何公众号合集，请确认该文章已收录于合集或直接粘贴合集链接"}), 400

    all_articles = []
    parsed_albums = []
    detected_biz = ""
    detected_author = ""

    for idx, t in enumerate(album_targets):
        res_alb = fetch_album_articles(t["url"], album_title=t["title"])
        if res_alb.get("biz") and not detected_biz:
            detected_biz = res_alb["biz"]
        if res_alb.get("author") and res_alb["author"] != "微信公众号" and not detected_author:
            detected_author = res_alb["author"]
        arts = res_alb.get("articles") or []
        if arts:
            all_articles.extend(arts)
            parsed_albums.append({
                "id": res_alb.get("album_id") or res_alb.get("title"),
                "title": res_alb.get("title"),
                "url": res_alb.get("url"),
                "count": len(arts),
            })
        if idx < len(album_targets) - 1:
            time.sleep(0.4)

    if not all_articles:
        return jsonify({"error": "未能从合集中解析出文章，请检查合集链接是否可在浏览器正常打开"}), 400

    final_fakeid = target_fakeid or detected_biz
    final_name = account_name or detected_author or "微信公众号"
    import_res = import_articles_data(
        articles=all_articles,
        target_fakeid=final_fakeid,
        account_name=final_name,
    )
    album_names = "、".join(f"《{a['title']}》({a['count']}篇)" for a in parsed_albums)
    import_res["albums"] = parsed_albums
    import_res["imported"] = len(all_articles)
    import_res["message"] = (
        f"已采集 {len(parsed_albums)} 个合集（{album_names}），"
        f"并入「{import_res.get('nickname') or final_name}」文章库（共 {import_res.get('count')} 篇）"
    )
    return jsonify(import_res)


@articles_bp.route("/list/<fakeid>", methods=["GET"])
def get_articles(fakeid):
    """获取指定公众号的文章列表（支持 MMTLS 原生协议通道与微信读书辅助通道彻底隔离）"""
    begin = request.args.get("begin", 0, type=int)
    count = request.args.get("count", 10, type=int)
    keyword = request.args.get("keyword", "").strip()
    from_article_id = request.args.get("from_article_id", "").strip()
    # 2026-10-21：MMTLS 直连通道已下线，默认通道改为微信读书；
    # 前端也不再传 channel=native，除非显式指定，否则一律走微信读书通道
    channel = request.args.get("channel", "weread").strip().lower()
    # 【强制刷新开关 · 2026-10-21】refresh=1 表示用户主动点了「重新加载」。
    # 作用是让后端绕过"联网抓取产生的本地缓存"，重新联网把历史文章抓全
    # （用于修复历史上"只抓到一页 50 篇就被误标为已加载全部"的旧缓存）。
    # 具体绕过规则见下方"1. 优先读取本地历史归档缓存"处的注释。
    refresh = request.args.get("refresh", "").strip().lower() in ("1", "true", "yes")

    t_start = time.time()
    print(f"[Articles API] Start fetching articles for fakeid={fakeid} begin={begin} count={count} channel={channel}", flush=True)

    cache_path = _article_list_path(fakeid)
    is_native_mode = channel in ("native", "client", "import") or str(fakeid).startswith("IMP_")

    # 1. 优先读取本地历史归档缓存（无论是哪个通道，本地存档优先且秒开）
    if cache_path.exists():
        try:
            cached_data = json.loads(cache_path.read_text(encoding="utf-8", errors="replace"))
            cached_articles = cached_data.get("articles") or []
            cache_done = bool(cached_data.get("done"))              # 这份缓存是否"已确认抓完整"
            cache_imported = bool(cached_data.get("is_imported"))   # 是否来自用户导入的数据包

            # 【强制刷新】用户点「重新加载」时前端会带 refresh=1：
            #   - 对"联网抓取产生的缓存" → 直接绕过，重新联网抓全；
            #   - 对"导入的数据包" → 不绕过（那是用户手里整理好的权威全量，
            #     若重新联网抓，很可能只抓到窗口内的少量文章，把导入数据覆盖掉）。
            bypass_cache = refresh and not cache_imported and not is_native_mode

            # 【增量缓存自拦截修复】仅在缓存已完整（done=True）或本地导入/直连模式下才由缓存应答。
            # 未抓完（done=False）的增量缓存按“文章篇数”存放，而微信读书的 begin 是“群发槽位 offset”：
            # 一推多文时第 1 页（offset=0, count=50）就会落盘 100+ 篇文章，旧代码判断
            # begin < len(cached_articles)（50 < 150）为真，把第 2 页强行拦回缓存直到 begin=150，
            # 导致再次跳过 offset=50~149 的整段历史文章。
            if (not bypass_cache) and ((cached_articles and cache_done) or is_native_mode):
                if keyword:
                    cached_articles = [a for a in cached_articles if keyword.lower() in (a.get("title") or "").lower()]
                paged = cached_articles[begin:begin + count]
                can_continue = 1 if (begin + count) < len(cached_articles) else 0
                return jsonify({
                    "articles": paged,
                    "total": len(cached_articles),
                    "can_msg_continue": can_continue,
                    "begin": begin,
                    "count": len(paged),
                    "consumed": len(paged),
                    "channel": "import" if cache_imported else "native",
                    "is_full_history": True,
                })
        except Exception as e:
            logger.error("[Articles API] 读取本地文章缓存失败: %s", e)

    # 2. 优先尝试 MMTLS 客户端全量直连通道（若本机包含 wechat_client 模块）
    if is_native_mode and not str(fakeid).startswith("IMP_"):
        if has_client_credential():
            try:
                res = fetch_articles_via_profile_ext(
                    fakeid=fakeid,
                    begin=begin,
                    count=count,
                    keyword=keyword,
                    account_name=keyword,
                )
                if res[0]:
                    return jsonify({
                        "articles": res[0],
                        "total": res[1],
                        "can_msg_continue": res[2],
                        "begin": begin,
                        "count": len(res[0]),
                        "consumed": res[3],
                        "channel": "client",
                        "is_full_history": True,
                    })
            except Exception as e:
                err_str = str(e)
                print(f"[Articles API] MMTLS profile_ext 直连抓取异常: {err_str}", flush=True)
                # 当腾讯服务端对 profile_ext 会话返回 ret=-3 / no session 时，自动无缝平滑回退到微信读书通道兜底，
                # 绝不无限弹窗死循环阻断用户，确保用户点击同步时能稳定拉取推文列表！
                try:
                    articles, total_count, can_continue, consumed, actual_channel = _fetch_articles_page(
                        fakeid, begin, count, keyword, account_name=keyword, from_article_id=from_article_id
                    )
                    if articles:
                        return jsonify({
                            "articles": articles,
                            "total": total_count,
                            "can_msg_continue": can_continue,
                            "begin": begin,
                            "count": len(articles),
                            "consumed": consumed,
                            "channel": actual_channel,
                            "is_full_history": False,
                        })
                except Exception as fb_err:
                    print(f"[Articles API] 微信读书兜底通道同步尝试: {fb_err}", flush=True)

                if "ret=-3" in err_str or "过期" in err_str:
                    from backend.wechat_auth import invalidate_client_auth
                    invalidate_client_auth()
                    # 只有在完全没有兜底数据可用时才引导嗅探
                    return jsonify({
                        "articles": [],
                        "total": 0,
                        "can_msg_continue": 0,
                        "begin": 0,
                        "count": 0,
                        "consumed": 0,
                        "channel": "native",
                        "needs_capture": True,
                        "reason": "credential_expired",
                        "message": "微信直连通信凭据已自然过期 (ret=-3)。系统已自动开启本地安全嗅探，请在电脑微信中轻点该公众号文章即可自动重新激活！",
                    }), 200

        # 如果没有客户端凭据，先尝试平滑通过微信读书通道同步
        try:
            articles, total_count, can_continue, consumed, actual_channel = _fetch_articles_page(
                fakeid, begin, count, keyword, account_name=keyword, from_article_id=from_article_id
            )
            if articles:
                return jsonify({
                    "articles": articles,
                    "total": total_count,
                    "can_msg_continue": can_continue,
                    "begin": begin,
                    "count": len(articles),
                    "consumed": consumed,
                    "channel": actual_channel,
                    "is_full_history": False,
                })
        except Exception as e:
            print(f"[Articles API] 微信读书尝试同步: {e}", flush=True)

        # 两个通道均无法拉取时，才弹出引导向导
        return jsonify({
            "articles": [],
            "total": 0,
            "can_msg_continue": 0,
            "begin": 0,
            "count": 0,
            "consumed": 0,
            "channel": "native",
            "needs_capture": True,
            "reason": "no_credential",
            "message": "未检测到该公众号的本地文章归档。\n请在电脑微信中点开该公众号文章或主页，系统将秒级截获并同步！",
        }), 200

    if str(fakeid).startswith("IMP_"):
        return jsonify({
            "articles": [],
            "total": 0,
            "can_msg_continue": 0,
            "begin": 0,
            "count": 0,
            "consumed": 0,
            "channel": "import",
            "message": "该导入档案暂无文章数据，请点击「导入」上传历史文章数据包",
        })

    # 3. 仅在常规通道/显式微信读书通道时调用聚合引擎
    try:
        articles, total_count, can_continue, consumed, actual_channel = _fetch_articles_page(
            fakeid, begin, count, keyword, account_name=keyword, from_article_id=from_article_id
        )
        print(f"[Articles API] WeRead Fetch finished in {time.time() - t_start:.2f}s, got {len(articles)} articles", flush=True)

        return jsonify({
            "articles": articles,
            "total": total_count,
            "can_msg_continue": can_continue,
            "begin": begin,
            "count": len(articles),
            "consumed": consumed,
            "channel": actual_channel,
        })
    except PermissionError as e:
        return jsonify({"error": str(e)}), 401
    except ValueError as e:
        return jsonify({
            "error": str(e),
            "errcode": -2003,
            "articles": [],
            "total": 0,
            "count": 0
        }), 400
    except RuntimeError as e:
        return jsonify({
            "error": str(e),
            "articles": [],
            "total": 0,
            "count": 0
        }), 429
    except Exception as e:
        return jsonify({"error": f"微信读书接口请求失败: {str(e)}", "articles": [], "total": 0, "count": 0}), 200


@articles_bp.route("/list-via-appmsg/<fakeid>", methods=["GET"])
def get_articles_appmsg(fakeid):
    """向后兼容接口：获取指定公众号文章列表"""
    return get_articles(fakeid)


def _parse_publish_response(data: dict) -> tuple:
    """解析 appmsgpublish 返回的数据"""
    publish_page_str = data.get("publish_page", "")
    if not publish_page_str:
        return [], 0

    publish_page = json.loads(publish_page_str)
    publish_list = publish_page.get("publish_list", [])
    total_count = publish_page.get("total_count", 0)

    articles = []
    for item in publish_list:
        publish_info_str = item.get("publish_info", "")
        if not publish_info_str:
            continue
        publish_info = json.loads(publish_info_str)
        appmsgex = publish_info.get("appmsgex", [])
        for a in appmsgex:
            articles.append({
                "title": a.get("title", ""),
                "link": a.get("link", ""),
                "cover": a.get("cover", ""),
                "digest": a.get("digest", ""),
                "author": a.get("author", ""),
                "update_time": a.get("update_time", a.get("create_time", 0)),
                "is_original": a.get("copyright_type", "0") != "0",
                "item_show_type": a.get("item_show_type", 0),
            })

    return articles, total_count


@articles_bp.route("/download", methods=["POST"])
def start_download():
    """批量下载文章"""
    data = request.get_json() or {}
    articles = data.get("articles", [])
    account_name = data.get("account_name", "unknown")
    # 导出格式选择：允许值 md/html/txt/pdf/docx；空列表或缺失 = 按全局设置全量生成
    formats = data.get("formats") or []
    formats = [f for f in formats if f in ("md", "html", "txt", "pdf", "docx")]
    # 文件命名模式：date_title(日期_标题) / index_title(序号_标题) / title(纯标题)
    naming_mode = str(data.get("naming_mode") or "date_title").strip().lower()
    if naming_mode not in ("date_title", "index_title", "title"):
        naming_mode = "date_title"
    # 配图模式三档：thumbnail缩略图 / original原图 / none无图（兼容旧版布尔 auto_save_images）
    image_mode = data.get("image_mode")
    if image_mode not in ("thumbnail", "original", "none"):
        image_mode = None
    auto_save_images = data.get("auto_save_images")
    if auto_save_images is not None:
        auto_save_images = bool(auto_save_images)

    if not articles:
        return jsonify({"error": "没有选择要下载的文章"}), 400

    _prune_old_tasks()
    task_id = f"batch_{int(time.time())}_{uuid.uuid4().hex[:6]}"

    with _download_lock:
        _download_tasks[task_id] = {
            "status": "running",
            "total": len(articles),
            "completed": 0,
            "failed": 0,
            "current": "",
            "results": [],
            "start_time": time.time(),
        }

    thread = threading.Thread(
        target=_do_batch_download,
        args=(task_id, articles, account_name),
        kwargs={
            "formats": set(formats) if formats else None,
            "auto_save_images": auto_save_images,
            "image_mode": image_mode,
            "naming_mode": naming_mode,
        },
        daemon=True,
    )
    thread.start()

    return jsonify({"task_id": task_id, "message": f"已启动下载任务，共 {len(articles)} 篇"})


def _build_inlined_text(file_path: Path):
    """【单文件下载裂图根治】把文档里的本地图片引用内嵌成 base64，返回内嵌后的文本。

    背景：导出产物在磁盘上都是"文件夹形态"，正文用相对路径引用图片——
      单篇文章：{文章目录}/xxx.html 里写 media/xxx
      合集文档：{导出文件夹}/合并总文档/xxx.html 里写 ../images/art_N_img_M.jpg
    只有把整个文件夹一起带走，图片才能显示。而浏览器单文件下载只会拿到一个
    .md/.html，图片目录不会跟随，用户打开就是满屏裂图。

    这里以"文件所在目录"为基准解析这些相对引用并内嵌为 base64：
      - media/xxx      → {文章目录}/media/xxx
      - ../images/xxx  → {导出文件夹}/images/xxx

    :return: 内嵌后的文本；文件无需处理（非文本/无图片引用/图片都缺失）时返回 None。
             注意只返回文本、不写回源文件，避免把用户的导出产物改成臃肿的 base64 版本。
    """
    if not file_path or not file_path.exists():
        return None
    suffix = file_path.suffix.lower()
    if suffix not in (".md", ".html", ".htm"):
        return None
    try:
        import base64
        import re as _re
        text = file_path.read_text(encoding="utf-8")
        # 两种引用形态：单篇的 media/ 与合集的 ../images/；都没有就没必要处理
        if "media/" not in text and "images/" not in text:
            return None

        mime_map = {
            ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
            ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
        }
        # 相对引用的解析基准 = 文件所在目录（单篇/合集都能天然对上）
        base_dir = file_path.parent

        def _to_data_uri(m: "_re.Match") -> str:
            rel = m.group(1)
            img_path = base_dir / rel
            if not img_path.exists():
                return m.group(0)  # 图片缺失时保留原引用，不破坏文本
            # 注意：mime_map 的键带点（".jpg"），所以这里直接取 suffix（含点）来查表，
            # 不再 lstrip(".")，否则 PNG/WEBP 会被错误地退化成 image/jpeg
            mime = mime_map.get(img_path.suffix.lower(), "image/jpeg")
            b64 = base64.b64encode(img_path.read_bytes()).decode("ascii")
            return m.group(0).replace(rel, f"data:{mime};base64,{b64}")

        # 匹配 media/ 或 ../images/ 开头的本地图片引用（Markdown 链接与 HTML src 两种形态统一覆盖）
        pattern = _re.compile(
            r"((?:\.\./)?(?:media|images)/[\w\-]+\.(?:jpg|jpeg|png|gif|webp|bmp))(?:\?[^\s\"'\)]*)?",
            _re.IGNORECASE,
        )
        new_text = pattern.sub(_to_data_uri, text)
        if new_text == text:
            return None  # 没有可内嵌的图片（引用本来就指向不存在的文件等）
        logger.info("[inline-images] 已内嵌 %d 处本地图片为 base64: %s",
                    len(pattern.findall(text)), file_path.name)
        return new_text
    except Exception as e:
        logger.debug("[inline-images] 图片内嵌失败（不影响下载）: %s", e)
        return None


def _finish_single_task(task_id: str, success: bool, message: str = "", extra: dict = None) -> None:
    """收尾单篇下载任务（供 /download-one 的各分支调用；无 task_id 时静默跳过）。"""
    if not task_id:
        return
    with _download_lock:
        t = _download_tasks.get(task_id)
        if not t:
            return
        t["status"] = "completed" if success else "failed"
        t["completed"] = 1 if success else 0
        t["failed"] = 0 if success else 1
        t["current"] = message or ("导出完成" if success else "导出失败")
        t["end_time"] = time.time()
        if extra:
            t.update(extra)


@articles_bp.route("/download-one", methods=["POST"])
def download_one():
    """同步下载单篇文章的指定格式文件（带本地缓存复用）。

    与 /download 的差异：
      - 同步阻塞：请求返回时文件已就绪，前端拿到 URL 即可触发浏览器下载，无需轮询任务进度；
      - 缓存优先：该文章此前下载过且目标格式文件还在，直接返回已有文件（秒回，不重复联网）。

    请求体: {url, title, review_id, format(md|html|txt|pdf|docx), account_name, image_mode}
    返回:   {success, title, cached, download_url}  download_url 指向 /serve-file 供浏览器下载
    """
    data = request.get_json() or {}
    url = (data.get("url") or "").strip()
    fmt = (data.get("format") or "md").lower().strip()
    title = (data.get("title") or "article").strip()
    review_id = (data.get("review_id") or data.get("id") or "").strip()
    account_name = (data.get("account_name") or "unknown").strip()
    image_mode = data.get("image_mode")
    if image_mode not in ("thumbnail", "original", "none"):
        image_mode = None
    publish_time = data.get("publish_time")
    try:
        publish_time = int(publish_time) if publish_time else 0
    except (TypeError, ValueError):
        publish_time = 0

    # 【进度条支持】前端可传 task_id：后端把单篇下载的阶段进度写进任务表，
    # 前端用同一个 /download-status/<task_id> 轮询，就能在等待同步响应期间画出真实进度条。
    task_id = (data.get("task_id") or "").strip()
    progress_cb = None
    if task_id:
        with _download_lock:
            _download_tasks[task_id] = {
                "status": "running",
                "mode": "single",
                "total": 1,
                "completed": 0,
                "failed": 0,
                "current": "准备导出…",
                "stage": "prepare",
                "stage_done": 0,
                "stage_total": 0,
                "results": [],
                "start_time": time.time(),
            }

        def progress_cb(ev):  # noqa: F811
            with _download_lock:
                t = _download_tasks.get(task_id)
                if not t or t.get("status") != "running":
                    return
                t["stage"] = ev.get("stage") or t.get("stage")
                t["stage_done"] = ev.get("done") or 0
                t["stage_total"] = ev.get("total") or 0
                if ev.get("text"):
                    t["current"] = ev["text"]

    if not url:
        _finish_single_task(task_id, False, "缺少文章链接")
        return jsonify({"error": "缺少文章链接"}), 400
    if fmt not in ("md", "html", "txt", "pdf", "docx"):
        _finish_single_task(task_id, False, f"不支持的格式: {fmt}")
        return jsonify({"error": f"不支持的格式: {fmt}"}), 400

    from backend.downloader import download_single_article

    settings = get_settings()
    download_dir_str = settings.get("download_dir") or str(OUTPUT_DIR)
    out_dir = Path(download_dir_str) / _safe_account_dirname(account_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        result = download_single_article(
            url, out_dir, title,
            review_id=review_id,
            formats={fmt},
            use_cache=True,
            image_mode=image_mode,
            extra_meta={"publish_time": publish_time} if publish_time > 0 else None,
            progress_cb=progress_cb,
        )
    except Exception as e:
        _finish_single_task(task_id, False, f"下载异常: {e}")
        return jsonify({"error": f"下载异常: {e}"}), 500

    if not result.get("success"):
        # 下载失败统一返回 502，body 里带具体原因（如"作者已删除"、"页面缺少正文"）
        _finish_single_task(task_id, False, result.get("error") or "下载失败")
        return jsonify({
            "error": result.get("error") or "下载失败",
            "title": result.get("title") or title,
        }), 502

    file_path = (result.get("files") or {}).get(fmt)
    if not file_path:
        _finish_single_task(task_id, False, f"文件未生成（{fmt}）")
        return jsonify({"error": f"文件未生成（{fmt}）"}), 500

    # 把绝对路径转成相对 download_dir 的路径，交给 /serve-file 提供浏览器下载
    try:
        rel_path = Path(file_path).resolve().relative_to(Path(download_dir_str).resolve()).as_posix()
    except ValueError:
        _finish_single_task(task_id, False, "文件路径异常，无法提供下载")
        return jsonify({"error": "文件路径异常，无法提供下载"}), 500

    # 【下载被浏览器拦截修复】文件名里含半角 %（如标题"暴涨 16%"）时，
    # 裸路径里的 "% " 会被浏览器当成非法的百分号编码，直接报"无法下载-已阻止"。
    # 这里对相对路径做标准 URL 编码（quote 保留斜杠），浏览器收到的就是合法 URL。
    from urllib.parse import quote as _quote
    encoded_rel = _quote(rel_path)
    # 【单文件带图修复】down_url 带 inline=1：/serve-file 会在回传前把 media/ 图片
    # 内嵌成 base64，这样浏览器只拿到一个文件也能正常显示图片（不内嵌就是满屏裂图），
    # 且内嵌只发生在下载响应里，不会改写磁盘上的导出文件。
    download_url = f"/api/articles/serve-file/{encoded_rel}?inline=1"
    _finish_single_task(task_id, True, "导出完成", {"download_url": download_url, "cached": bool(result.get("cached"))})
    return jsonify({
        "success": True,
        "title": result.get("title") or title,
        "cached": bool(result.get("cached")),
        "path": result.get("path", ""),
        "download_url": download_url,
        "task_id": task_id,
    })


@articles_bp.route("/export-data", methods=["POST"])
def export_article_data():
    """导出文章数据表（Excel + CSV），供「导出近一年文章数据」等功能使用。

    请求体:
        articles:     文章对象数组（前端已按当前排序 + 时间范围筛好，数组顺序即导出顺序）
        account_name: 公众号名（决定输出目录与文件名前缀）
        range_label:  时间范围文案（如"近一年"），写进文件名
        formats:      ["xlsx", "csv"] 子集；缺省两种都出
    返回:
        {success, count, files: {"xlsx": 相对路径, "csv": 相对路径}, folder}
    """
    data = request.get_json() or {}
    articles = data.get("articles") or []
    account_name = (data.get("account_name") or "微信公众号").strip() or "微信公众号"
    range_label = (data.get("range_label") or "").strip()
    want = {f for f in (data.get("formats") or ["xlsx", "csv"]) if f in ("xlsx", "csv")}
    if not want:
        want = {"xlsx", "csv"}
    if not articles:
        return jsonify({"error": "没有可导出的文章数据"}), 400

    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    out_dir = download_dir / _safe_account_dirname(account_name, fallback="微信公众号")
    out_dir.mkdir(parents=True, exist_ok=True)

    def _safe(name: str) -> str:
        return re.sub(r'[\\/:*?"<>|]', "_", name or "").strip() or "公众号"

    stamp = datetime.now().strftime("%Y-%m-%d")
    label = f"_{_safe(range_label)}" if range_label else ""
    base = f"【{_safe(account_name)}】文章数据{label}_{stamp}"

    # ── 全量行数据（含所有候选列），再按"整列是否有值"自适应裁掉空列 ──
    # 背景：微信读书通道抓到的列表通常没有阅读量/点赞/在看（微信读书接口不返回
    # 这些互动数据），导入数据包才有。全列输出会是一排空列，观感像"导出坏了"；
    # 这里先拼全量字段，再只保留至少有一篇文章有值的列（序号/标题/发布时间/链接/
    # 公众号 始终保留）。
    def _to_int(v):
        try:
            return int(v)
        except (TypeError, ValueError):
            return 0

    all_rows = []
    month_counts = {}
    album_counts = {}
    untagged_count = 0
    valid_ts_list = []
    original_count = 0
    total_reads = 0
    max_reads = 0
    total_likes = 0

    for i, a in enumerate(articles, 1):
        try:
            ts = _to_int(a.get("update_time") or a.get("publish_time") or 0)
            if ts > 100_000_000_000:
                ts //= 1000
        except (TypeError, ValueError):
            ts = 0
        if ts > 0:
            dt = datetime.fromtimestamp(ts)
            pub = dt.strftime("%Y-%m-%d %H:%M")
            ym = dt.strftime("%Y-%m")
            month_counts[ym] = month_counts.get(ym, 0) + 1
            valid_ts_list.append(ts)
        else:
            pub = ""

        # 提取所属合集名称
        raw_albums = a.get("albums")
        album_names = []
        if isinstance(raw_albums, list):
            seen_alb = set()
            for alb in raw_albums:
                if isinstance(alb, dict):
                    t = str(alb.get("title") or alb.get("id") or "").strip()
                    if t and t not in seen_alb:
                        seen_alb.add(t)
                        album_names.append(t)
                        album_counts[t] = album_counts.get(t, 0) + 1
        if not album_names:
            untagged_count += 1
        album_str = " / ".join(album_names)

        reads = _to_int(a.get("read_num"))
        likes = _to_int(a.get("like_num"))
        looking = _to_int(a.get("looking_num"))
        is_orig = bool(a.get("is_original"))
        if is_orig:
            original_count += 1
        total_reads += reads
        if reads > max_reads:
            max_reads = reads
        total_likes += likes

        all_rows.append([
            i,
            (a.get("title") or "").strip(),
            pub,
            album_str,
            (a.get("link") or "").strip(),
            (a.get("author") or "").strip(),
            (a.get("digest") or "").strip(),
            reads,
            likes,
            looking,
            "是" if is_orig else "",
            account_name,
        ])

    all_headers = ["序号", "标题", "发布时间", "所属合集", "链接", "作者", "摘要",
                   "阅读量", "点赞量", "在看数", "原创", "公众号"]
    col_widths = [6, 58, 18, 22, 46, 14, 38, 10, 10, 10, 8, 18]
    always_keep = {0, 1, 2, 4, 11}  # 序号/标题/发布时间/链接/公众号
    keep_idx = [idx for idx in range(len(all_headers))
                if idx in always_keep or any(r[idx] not in ("", 0, None) for r in all_rows)]
    headers = [all_headers[i] for i in keep_idx]
    col_widths = [col_widths[i] for i in keep_idx]
    rows = [[r[i] for i in keep_idx] for r in all_rows]

    files = {}
    if "csv" in want:
        import csv as _csv
        csv_path = out_dir / f"{base}.csv"
        with open(csv_path, "w", encoding="utf-8-sig", newline="") as fh:
            writer = _csv.writer(fh)
            writer.writerow(headers)
            writer.writerows(rows)
        files["csv"] = csv_path

    if "xlsx" in want:
        try:
            from openpyxl import Workbook
            from openpyxl.styles import Font, PatternFill
            wb = Workbook()
            ws = wb.active
            ws.title = "文章数据"
            ws.append(headers)
            for cell in ws[1]:
                cell.font = Font(bold=True)
            for row in rows:
                ws.append(row)
            ws.freeze_panes = "A2"
            for idx, width in enumerate(col_widths, 1):
                ws.column_dimensions[ws.cell(row=1, column=idx).column_letter].width = width

            # ── 第 2 个工作表：发文统计汇总（方便年度汇报与直接插入月度趋势图）──
            ws_stat = wb.create_sheet(title="发文统计汇总")
            total_n = len(rows)
            section_font = Font(bold=True, size=12)
            header_font = Font(bold=True)
            header_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")

            ws_stat.append(["核心指标概览", "统计结果"])
            ws_stat.cell(row=1, column=1).font = section_font
            ws_stat.cell(row=1, column=2).font = header_font
            ws_stat.cell(row=1, column=1).fill = header_fill
            ws_stat.cell(row=1, column=2).fill = header_fill

            span_str = (
                f"{datetime.fromtimestamp(min(valid_ts_list)).strftime('%Y-%m-%d')} ~ "
                f"{datetime.fromtimestamp(max(valid_ts_list)).strftime('%Y-%m-%d')}"
                if valid_ts_list else "无有效发布时间"
            )
            orig_ratio = f"{(original_count / total_n * 100):.1f}%" if total_n else "0.0%"
            summary_rows = [
                ["公众号名称", account_name],
                ["统计范围", range_label or "全部已选文章"],
                ["文章总篇数", total_n],
                ["实际发文时间跨度", span_str],
                ["原创篇数 / 占比", f"{original_count} 篇（{orig_ratio}）"],
                ["涉及合集 / 栏目数", len(album_counts)],
            ]
            if total_reads > 0:
                summary_rows.extend([
                    ["累计阅读量", total_reads],
                    ["篇均阅读量", round(total_reads / total_n, 1) if total_n else 0],
                    ["最高单篇阅读量", max_reads],
                    ["累计点赞量", total_likes],
                ])
            for sr in summary_rows:
                ws_stat.append(sr)

            # 按月份发文统计表（按 YYYY-MM 升序，框选即可插柱状图/折线图）
            ws_stat.append([])
            r_month_title = ws_stat.max_row + 1
            ws_stat.append(["按月份发文统计"])
            ws_stat.cell(row=r_month_title, column=1).font = section_font
            r_month_hdr = ws_stat.max_row + 1
            ws_stat.append(["月份", "发文篇数", "占总数比例"])
            for c in range(1, 4):
                cell = ws_stat.cell(row=r_month_hdr, column=c)
                cell.font = header_font
                cell.fill = header_fill
            for ym in sorted(month_counts.keys()):
                cnt = month_counts[ym]
                pct = f"{(cnt / total_n * 100):.1f}%" if total_n else "0.0%"
                ws_stat.append([ym, cnt, pct])
            no_ts_cnt = total_n - sum(month_counts.values())
            if no_ts_cnt > 0:
                pct = f"{(no_ts_cnt / total_n * 100):.1f}%" if total_n else "0.0%"
                ws_stat.append(["无发布时间（如置顶）", no_ts_cnt, pct])
            r_total = ws_stat.max_row + 1
            ws_stat.append(["合计", total_n, "100.0%" if total_n else "0.0%"])
            for c in range(1, 4):
                ws_stat.cell(row=r_total, column=c).font = header_font

            # 按合集 / 栏目分布表（仅当至少有 1 篇文章带有合集标签时输出）
            if album_counts:
                ws_stat.append([])
                r_alb_title = ws_stat.max_row + 1
                ws_stat.append(["按合集 / 栏目分布"])
                ws_stat.cell(row=r_alb_title, column=1).font = section_font
                r_alb_hdr = ws_stat.max_row + 1
                ws_stat.append(["合集 / 栏目", "文章篇数", "占总数比例"])
                for c in range(1, 4):
                    cell = ws_stat.cell(row=r_alb_hdr, column=c)
                    cell.font = header_font
                    cell.fill = header_fill
                for alb_name, cnt in sorted(album_counts.items(), key=lambda kv: (-kv[1], kv[0])):
                    pct = f"{(cnt / total_n * 100):.1f}%" if total_n else "0.0%"
                    ws_stat.append([alb_name, cnt, pct])
                if untagged_count > 0:
                    pct = f"{(untagged_count / total_n * 100):.1f}%" if total_n else "0.0%"
                    ws_stat.append(["未归入合集", untagged_count, pct])

            ws_stat.column_dimensions["A"].width = 28
            ws_stat.column_dimensions["B"].width = 26
            ws_stat.column_dimensions["C"].width = 16

            xlsx_path = out_dir / f"{base}.xlsx"
            wb.save(xlsx_path)
            files["xlsx"] = xlsx_path
        except Exception as e:
            logger.warning("[export-data] xlsx 生成失败: %s", e)
            if not files:
                return jsonify({"error": f"生成 Excel 失败：{e}"}), 500

    rel = {}
    for fmt_key, abs_path in files.items():
        try:
            rel[fmt_key] = abs_path.resolve().relative_to(download_dir.resolve()).as_posix()
        except ValueError:
            continue
    return jsonify({"success": True, "count": len(rows), "files": rel,
                    "columns": headers, "folder": str(out_dir)})


@articles_bp.route("/download-range", methods=["POST"])
def start_range_download():
    """按时间范围分页拉取文章并逐篇下载。"""
    data = request.get_json() or {}
    fakeid = data.get("fakeid", "")
    account_name = data.get("account_name", "unknown")
    try:
        start_time = int(data.get("start_time", 0) or 0)
        end_time = int(data.get("end_time", 0) or 0)
        page_size = max(1, min(50, int(data.get("page_size", 10) or 10)))
    except (TypeError, ValueError):
        return jsonify({"error": "日期或分页参数格式无效"}), 400
    keyword = (data.get("keyword") or "").strip()

    if not fakeid:
        return jsonify({"error": "缺少公众号 fakeid"}), 400
    if not start_time or not end_time:
        return jsonify({"error": "请选择完整的开始和结束日期"}), 400
    if start_time > end_time:
        return jsonify({"error": "开始日期不能晚于结束日期"}), 400

    _prune_old_tasks()
    task_id = f"range_{int(time.time())}_{uuid.uuid4().hex[:6]}"
    with _download_lock:
        _download_tasks[task_id] = {
            "status": "running",
            "mode": "range",
            "total": 0,
            "completed": 0,
            "failed": 0,
            "scanned": 0,
            "current": "",
            "results": [],
            "start_time": time.time(),
            "cancel_requested": False,
            "stop_reason": "",
        }

    thread = threading.Thread(
        target=_do_range_download,
        args=(task_id, fakeid, account_name, start_time, end_time, keyword, page_size),
        daemon=True,
    )
    thread.start()

    return jsonify({"task_id": task_id, "message": "已启动按时间范围下载任务"})


@articles_bp.route("/download-cancel/<task_id>", methods=["POST"])
def cancel_download(task_id):
    """请求停止下载任务。"""
    with _download_lock:
        task = _download_tasks.get(task_id)
        if not task:
            return jsonify({"error": "任务不存在"}), 404
        if task["status"] not in ("running",):
            return jsonify({"message": "任务已结束"})
        task["cancel_requested"] = True
        task["status"] = "cancelling"
        task["stop_reason"] = "用户请求停止"
    return jsonify({"message": "正在停止下载任务"})


@articles_bp.route("/download-url", methods=["POST"])
def download_by_url():
    """通过 URL 下载单篇/多篇文章或微信合集（免登录可用，支持自定义导出格式与配图模式）"""
    from backend.wechat_album import extract_wechat_urls, is_album_url, fetch_album_articles
    from backend.article_importer import import_articles_data

    data = request.get_json() or {}
    raw_urls = data.get("urls", [])
    if isinstance(raw_urls, str):
        raw_urls = [u.strip() for u in raw_urls.split("\n") if u.strip()]

    if not raw_urls:
        return jsonify({"error": "请输入文章或合集链接"}), 400

    extracted_urls = extract_wechat_urls(raw_urls)
    if not extracted_urls:
        return jsonify({"error": "未检测到有效的微信公众号文章或合集链接"}), 400

    formats = data.get("formats")
    if isinstance(formats, list):
        formats = [f for f in formats if f in ("md", "html", "txt", "pdf", "docx")]
    else:
        formats = None

    image_mode = data.get("image_mode")
    if image_mode not in ("thumbnail", "original", "none"):
        image_mode = None

    save_to_library = bool(data.get("save_to_library"))
    has_album = any(is_album_url(u) for u in extracted_urls)

    _prune_old_tasks()
    task_id = f"url_{int(time.time())}_{uuid.uuid4().hex[:6]}"

    with _download_lock:
        _download_tasks[task_id] = {
            "status": "running",
            "total": len(extracted_urls),
            "completed": 0,
            "failed": 0,
            "current": "正在解析合集链接…" if has_album else "正在准备下载任务…",
            "results": [],
            "account_name": "url_download",
            "start_time": time.time(),
            "cancel_requested": False,
            "stop_reason": "",
        }

    def _run_url_or_album_download():
        articles = []
        seen_links = set()
        album_titles = []
        detected_author = ""
        detected_biz = ""
        library_articles = []

        try:
            album_urls = [u for u in extracted_urls if is_album_url(u)]
            single_urls = [u for u in extracted_urls if not is_album_url(u)]

            # 1. 展开所有合集链接（跨合集去重合并）
            for a_idx, a_url in enumerate(album_urls, 1):
                with _download_lock:
                    t = _download_tasks.get(task_id, {})
                    if t.get("cancel_requested") or t.get("status") == "cancelling":
                        t["status"] = "cancelled"
                        t["end_time"] = time.time()
                        return
                    t["current"] = f"正在解析合集 {a_idx}/{len(album_urls)}…"

                def _cb(msg):
                    with _download_lock:
                        if task_id in _download_tasks:
                            _download_tasks[task_id]["current"] = msg

                alb_res = fetch_album_articles(a_url, progress_cb=_cb)
                if alb_res.get("title"):
                    album_titles.append(alb_res["title"])
                if alb_res.get("author") and alb_res["author"] != "微信公众号" and not detected_author:
                    detected_author = alb_res["author"]
                if alb_res.get("biz") and not detected_biz:
                    detected_biz = alb_res["biz"]

                for art in (alb_res.get("articles") or []):
                    lk = art.get("link") or ""
                    if lk and lk not in seen_links:
                        seen_links.add(lk)
                        articles.append(art)
                        library_articles.append(art)

                if a_idx < len(album_urls):
                    time.sleep(0.4)

            # 2. 处理普通单篇推文链接（有微信读书账号时尝试预解析短链，没有则直接走免登录链接）
            if single_urls:
                url_info_map = {}
                long_urls_to_resolve = [u for u in single_urls if "__biz=" in u]
                if long_urls_to_resolve:
                    try:
                        from backend.account_pool import borrow_weread_session, get_weread_session
                        _, _, _, h = borrow_weread_session()
                        s = get_weread_session()
                        res = s.post("https://i.weread.qq.com/mp/getreviewid", json={"urls": long_urls_to_resolve}, headers=h, timeout=8).json()
                        for r_item in res.get("reviewIds", []):
                            orig_u = r_item.get("url", "")
                            rid = r_item.get("reviewId", "")
                            if rid and "_" in rid:
                                sid = normalize_wechat_short_id(rid.split("_")[-1])
                                if len(sid) >= 15:
                                    url_info_map[orig_u] = {
                                        "short_url": f"https://mp.weixin.qq.com/s/{sid}",
                                        "review_id": rid,
                                    }
                    except Exception as e:
                        logger.debug(f"[download_by_url] 批量预解析短链跳过: {e}")

                for i, raw_u in enumerate(single_urls):
                    mapped = url_info_map.get(raw_u, {})
                    short_u = mapped.get("short_url")
                    rid = mapped.get("review_id", "")
                    lk = short_u or raw_u
                    if lk not in seen_links:
                        seen_links.add(lk)
                        articles.append({
                            "title": f"article_{i+1}",
                            "link": lk,
                            "id": rid,
                            "aid": rid,
                            "original_url": raw_u,
                        })

            if not articles:
                with _download_lock:
                    t = _download_tasks[task_id]
                    t["status"] = "failed"
                    t["current"] = "未能从链接中解析出任何文章，请检查链接是否有效"
                    t["stop_reason"] = t["current"]
                    t["end_time"] = time.time()
                return

            # 可选：同步把合集文章并入公众号本地文章库（便于合集筛选与管理）
            if save_to_library and library_articles:
                try:
                    import_articles_data(
                        articles=library_articles,
                        target_fakeid=detected_biz,
                        account_name=detected_author or "微信公众号",
                    )
                except Exception as e:
                    logger.debug("[download_by_url] 同步入库失败（不影响下载）: %s", e)

            # 决定归档目录名：单合集用「公众号_合集名」或「合集名」，否则用公众号名或 url_download
            if len(album_titles) == 1:
                account_label = f"{detected_author}_{album_titles[0]}" if detected_author else album_titles[0]
            elif len(album_titles) > 1:
                account_label = f"{detected_author}_合集导出" if detected_author else f"{album_titles[0]}等{len(album_titles)}个合集"
            elif detected_author:
                account_label = detected_author
            else:
                account_label = "url_download"

            with _download_lock:
                _download_tasks[task_id]["total"] = len(articles)
                _download_tasks[task_id]["account_name"] = account_label
                _download_tasks[task_id]["current"] = f"已解析 {len(articles)} 篇文章，开始下载…"

            _do_batch_download(
                task_id,
                articles,
                account_label,
                formats=set(formats) if formats else None,
                image_mode=image_mode,
            )
        except Exception as e:
            with _download_lock:
                t = _download_tasks.get(task_id)
                if t:
                    t["status"] = "failed"
                    t["current"] = f"解析链接失败: {e}"
                    t["stop_reason"] = str(e)
                    t["end_time"] = time.time()

    thread = threading.Thread(target=_run_url_or_album_download, daemon=True)
    thread.start()

    return jsonify({
        "task_id": task_id,
        "has_album": has_album,
        "message": "已启动合集解析与下载任务" if has_album else f"已启动下载任务，共 {len(extracted_urls)} 条链接",
    })


@articles_bp.route("/download-progress/<task_id>", methods=["GET"])
def get_download_progress(task_id):
    """获取下载进度（SSE）"""
    def generate():
        while True:
            with _download_lock:
                task = _download_tasks.get(task_id)

            if not task:
                yield f"data: {json.dumps({'error': '任务不存在'})}\n\n"
                break

            yield f"data: {json.dumps(task, ensure_ascii=False)}\n\n"

            if task["status"] in ("completed", "failed", "cancelled"):
                break

            time.sleep(0.5)

    return Response(
        generate(),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        }
    )


@articles_bp.route("/download-status/<task_id>", methods=["GET"])
def get_download_status(task_id):
    """获取下载任务状态（普通 HTTP）"""
    with _download_lock:
        task = _download_tasks.get(task_id)
    if not task:
        return jsonify({"error": "任务不存在"}), 404
    return jsonify(task)


def _sync_history_from_disk(history: list) -> bool:
    """自动扫描本地下载文件夹，同步历史记录中缺失的条目"""
    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    if not download_dir.exists():
        return False

    existing_paths = {item.get("path") for item in history if isinstance(item, dict) and item.get("path")}
    changed = False

    try:
        for account_dir in download_dir.iterdir():
            if not account_dir.is_dir() or account_dir.name in ("channels", "douyin_downloads", "xhs_downloads", "temp_uploads"):
                continue

            for art_dir in account_dir.iterdir():
                if not art_dir.is_dir():
                    continue

                art_path_str = str(art_dir)
                if art_path_str in existing_paths:
                    continue

                meta_file = art_dir / "metadata.json"
                if not meta_file.exists():
                    continue

                try:
                    meta = json.loads(meta_file.read_text(encoding="utf-8"))
                    link = meta.get("url", "")
                    mtime = art_dir.stat().st_mtime
                    time_val = mtime
                    if meta.get("time"):
                        try:
                            # 尝试解析 2026-06-17T08:12:44 等标准 ISO 格式时间
                            time_val = datetime.fromisoformat(meta["time"]).timestamp()
                        except Exception:
                            pass

                    has_md = meta.get("has_markdown") if "has_markdown" in meta else (any(art_dir.glob("*.md")))
                    has_pdf = meta.get("has_pdf") if "has_pdf" in meta else (any(art_dir.glob("*.pdf")))
                    new_item = {
                        "title": meta.get("title") or art_dir.name,
                        "link": link,
                        "account": account_dir.name,
                        "success": True,
                        "time": time_val,
                        "error": None,
                        "path": art_path_str,
                        "cover_url": meta.get("cover_url", ""),
                        "digest": meta.get("digest", ""),
                        "publish_time": meta.get("publish_time") or int(time_val),
                        "has_markdown": has_md,
                        "has_pdf": has_pdf,
                    }
                    history.append(new_item)
                    existing_paths.add(art_path_str)
                    changed = True
                except Exception:
                    pass
    except Exception:
        pass

    return changed


@articles_bp.route("/history", methods=["GET"])
def get_history():
    """获取下载历史"""
    history = load_json(DOWNLOAD_HISTORY_FILE, [])
    
    # 自动从磁盘同步丢失的历史记录
    if _sync_history_from_disk(history):
        save_json(DOWNLOAD_HISTORY_FILE, history)

    indexed_history = []
    for index, item in enumerate(history):
        if isinstance(item, dict):
            if item.get("account") == "微信视频号":
                continue
            indexed = dict(item)
            indexed["_index"] = index
            indexed_history.append(indexed)
    indexed_history.sort(key=lambda x: x.get("time", 0), reverse=True)
    # 限制返回数量
    limit = request.args.get("limit", 50, type=int)
    sliced_history = indexed_history if limit <= 0 else indexed_history[:limit]
    return jsonify({"history": sliced_history, "total": len(indexed_history)})


@articles_bp.route("/history", methods=["DELETE"])
def clear_history():
    """清空下载历史，并删除对应的本地下载文件/目录"""
    settings = get_settings()
    dl_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    deleted_dirs_count = 0

    with _history_lock:
        history = load_json(DOWNLOAD_HISTORY_FILE, [])
        remaining_history = []
        for item in history:
            if not isinstance(item, dict):
                continue

            # 保留微信视频号的历史记录不作处理（视频号有自己的 channels.py 清空接口）
            if item.get("account") == "微信视频号":
                remaining_history.append(item)
                continue

            path_str = item.get("path", "")
            if path_str:
                try:
                    path = Path(path_str)
                    if path.exists() and (_is_within_dir(path, dl_dir) or _is_within_dir(path, OUTPUT_DIR)):
                        if path.is_dir():
                            shutil.rmtree(path)
                        else:
                            path.unlink()
                        deleted_dirs_count += 1
                except Exception:
                    pass

        save_json(DOWNLOAD_HISTORY_FILE, remaining_history)

    # 自动清理空出来的公众号目录
    try:
        settings = get_settings()
        download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
        if download_dir.exists():
            for account_dir in download_dir.iterdir():
                if account_dir.is_dir() and account_dir.name not in ("channels", "douyin_downloads", "xhs_downloads", "temp_uploads"):
                    # 如果该公众号目录没有任何文件/文件夹，则将其删除
                    if not any(account_dir.iterdir()):
                        account_dir.rmdir()
    except Exception:
        pass

    return jsonify({
        "message": f"历史已清空，成功删除 {deleted_dirs_count} 个本地下载内容。"
    })


@articles_bp.route("/history/<int:index>", methods=["DELETE"])
def delete_history_item(index):
    """删除单条下载历史，并删除对应下载文件夹。"""
    settings = get_settings()
    dl_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    with _history_lock:
        history = load_json(DOWNLOAD_HISTORY_FILE, [])
        if index < 0 or index >= len(history):
            return jsonify({"error": "历史记录不存在"}), 404

        item = history[index]
        path_str = item.get("path", "") if isinstance(item, dict) else ""
        file_status = "no_path"
        if path_str:
            try:
                path = Path(path_str)
                if path.exists():
                    if _is_within_dir(path, dl_dir) or _is_within_dir(path, OUTPUT_DIR):
                        if path.is_dir():
                            shutil.rmtree(path)
                        else:
                            path.unlink()
                        file_status = "deleted"
                    else:
                        file_status = "skipped_outside_download_dir"
                else:
                    file_status = "missing"
            except Exception as e:
                file_status = f"error: {str(e)}"

        history.pop(index)
        save_json(DOWNLOAD_HISTORY_FILE, history)

    messages = {
        "deleted": "已删除下载文件和记录",
        "missing": "下载文件已不存在，已删除记录",
        "no_path": "记录没有文件路径，已删除记录",
    }
    msg = messages.get(file_status, f"下载文件清理失败（{file_status}），但已清除历史记录")
    return jsonify({"message": msg, "file_status": file_status})


# 单篇独立文章子目录的展示顺序：与工具栏勾选格式的排列一致，前端按钮即按此渲染
_BUNDLE_SUB_ORDER = [
    "单篇独立文章_Markdown", "单篇独立文章_HTML",
    "单篇独立文章_Word", "单篇独立文章_PDF", "单篇独立文章_TXT",
]
# 子目录名 → 按钮上显示的中文标签
_BUNDLE_SUB_LABELS = {
    "单篇独立文章_Markdown": "Markdown",
    "单篇独立文章_HTML": "HTML",
    "单篇独立文章_Word": "Word",
    "单篇独立文章_PDF": "PDF",
    "单篇独立文章_TXT": "纯文本",
}
# 【多余格式修复】导出格式码 → 对应的单篇独立子目录名
# 用途：只有本次真正勾选的格式，才允许出现在「分篇 ZIP」下载列表里。
# 为什么需要它：导出文件夹按"仅日期"命名（同一天重复导出会复用同一个文件夹），
# 里面可能残留以前导出的 Word / TXT 子目录；若只是扫磁盘列目录，
# 用户明明没勾纯文本和 Word，列表里却冒出它们 —— 这正是本轮要根治的问题。
_BUNDLE_FMT_SUBDIR = {
    "md": "单篇独立文章_Markdown",
    "html": "单篇独立文章_HTML",
    "docx": "单篇独立文章_Word",
    "pdf": "单篇独立文章_PDF",
    "txt": "单篇独立文章_TXT",
}


def _build_export_bundle(folder_abs: str, download_dir: Path, formats=None) -> dict:
    """整理导出文件夹里「可整包 ZIP 下载」的内容清单，供前端渲染下载按钮。

    背景：浏览器不能直接下载一个目录，所以导出完成后的"分篇 ZIP / 合集 ZIP"
    必须先由服务端压成压缩包。这里把候选目标提前算好并塞进任务数据，
    前端只管按清单渲染按钮，不必再去猜磁盘上有哪些目录。

    :param folder_abs: 导出文件夹（形如 ……/【作者】文章合集_2026-10-18）的绝对路径
    :param download_dir: 配置的下载根目录，用于把绝对路径换算成相对路径
    :param formats: 本次实际勾选的格式集合（如 {"md","html","pdf"}）；
                    传 None/空表示未指定，退回"列出磁盘上全部存在的单篇目录"
    :return: {"folder": 相对路径, "name": 文件夹名, "sub_dirs": [{"path","label"}, ...]}
             目录不存在或缺参数时返回空 dict（前端据此隐藏分篇/合集 ZIP 区）
    """
    if not folder_abs:
        return {}
    folder = Path(folder_abs)
    if not folder.is_dir():
        return {}
    try:
        rel = folder.resolve().relative_to(download_dir.resolve()).as_posix()
    except ValueError:
        return {}  # 不在下载目录内（异常情况）就不提供下载入口

    # 【多余格式修复】把本次勾选的格式换算成允许出现的子目录名集合。
    # 注意 formats 里可能含 "xlsx"（清单表）等不在映射中的键，直接忽略即可。
    allowed = None
    if formats:
        allowed = {_BUNDLE_FMT_SUBDIR[f] for f in formats if f in _BUNDLE_FMT_SUBDIR}

    # 只列出"本次勾选过 + 真实存在且非空"的子目录，避免出现点了就报错的空按钮
    sub_dirs = []
    for name in _BUNDLE_SUB_ORDER:
        if allowed is not None and name not in allowed:
            continue  # 本次没勾选这个格式 → 不生成下载按钮
        d = folder / name
        if d.is_dir() and any(d.iterdir()):
            sub_dirs.append({"path": name, "label": _BUNDLE_SUB_LABELS.get(name, name)})

    return {"folder": rel, "name": folder.name, "sub_dirs": sub_dirs}


def _do_batch_download(task_id: str, articles: list, account_name: str, formats=None, auto_save_images=None, image_mode=None, naming_mode: str = "date_title"):
    """执行批量下载（后台线程）

    formats / auto_save_images / image_mode 由前端导出面板透传：
      formats=None 时按全局设置生成全部格式（md/html/txt/pdf/docx），否则只生成指定格式。
      image_mode 三档：thumbnail（缩略图）/ original（原图）/ none（无图）。
    """
    from backend.downloader import download_single_article

    settings = get_settings()
    delay = settings.get("request_delay", 0.8)
    max_retries = settings.get("max_retries", 3)
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    safe_account = _safe_account_dirname(account_name)

    out_dir = download_dir / safe_account
    out_dir.mkdir(parents=True, exist_ok=True)

    new_history_entries = []

    try:
        for i, article in enumerate(articles):
            with _download_lock:
                task = _download_tasks.get(task_id, {})
                if task.get("cancel_requested") or task.get("status") == "cancelling":
                    task["status"] = "cancelled"
                    task["current"] = ""
                    task["end_time"] = time.time()
                    task["stop_reason"] = task.get("stop_reason") or "用户请求停止"
                    _append_history_locked(new_history_entries)
                    return

            link = article.get("link", "")
            title = article.get("title", f"article_{i+1}")

            with _download_lock:
                _download_tasks[task_id]["current"] = f"正在下载第 {i+1} 篇..."

            if not link:
                with _download_lock:
                    _download_tasks[task_id]["failed"] += 1
                    _download_tasks[task_id]["results"].append({
                        "title": title, "success": False, "error": "无链接", "index": i, "link": link
                    })
                continue

            success = False
            error_msg = ""
            result = {}
            review_id = article.get("id") or article.get("aid") or ""

            for attempt in range(1, max_retries + 1):
                try:
                    extra_m = {
                        "read_num": article.get("read_num"),
                        "like_num": article.get("like_num"),
                        "looking_num": article.get("looking_num"),
                        "author": article.get("author"),
                        "publish_time": article.get("update_time") or article.get("publish_time"),
                    }
                    result = download_single_article(
                        link, out_dir, title,
                        review_id=review_id,
                        formats=formats,
                        auto_save_images=auto_save_images,
                        image_mode=image_mode,
                        extra_meta=extra_m,
                    )
                    if result.get("success"):
                        success = True
                        break
                    error_msg = result.get("error", "未知错误")
                except Exception as e:
                    error_msg = str(e)
                time.sleep(1)

            if result.get("title"):
                title = result["title"]

            downloaded_path = result.get("path") if success else None

            with _download_lock:
                if success:
                    _download_tasks[task_id]["completed"] += 1
                    _download_tasks[task_id]["current"] = f"已完成：{title}"
                    _download_tasks[task_id]["results"].append({
                        "title": title, "success": True, "path": downloaded_path or str(out_dir / title),
                        "index": i, "link": link,
                    })
                else:
                    _download_tasks[task_id]["failed"] += 1
                    _download_tasks[task_id]["current"] = f"下载失败：{title}"
                    _download_tasks[task_id]["results"].append({
                        "title": title, "success": False, "error": error_msg,
                        "index": i, "link": link,
                    })

            real_account = result.get("author") or (account_name if account_name != "url_download" else "链接下载")
            # 记录到下载历史（任务结束/中止时在 _history_lock 下合并写入，避免并发互相覆盖）
            new_history_entries.append({
                "title": title,
                "link": article.get("original_url") or link,
                "account": real_account,
                "success": success,
                "time": time.time(),
                "error": error_msg if not success else None,
                "path": downloaded_path,
                "cover_url": result.get("cover_url", ""),
                "digest": result.get("digest", ""),
                "publish_time": result.get("publish_time", int(time.time())),
                "has_markdown": result.get("has_markdown", False),
                "has_pdf": result.get("has_pdf", False),
            })

            if i < len(articles) - 1:
                import random
                time.sleep(max(1.0, delay) + random.uniform(0.3, 1.2))

        # 线程安全追加保存历史
        _append_history_locked(new_history_entries)

        # ── 合集导出（离线多格式合并模板）──
        # 把本次成功下载的逐篇目录合并导出为合集文件：
        # Markdown（合集头+目录）/ HTML（侧边栏离线电子书）/ Word（出版级排版）/
        # PDF（A4 打印版）/ 纯文本，格式跟随本次导出面板的选择。
        # 图片直接从各篇 media/ 目录读取内嵌 base64，合集文件单文件自包含、零联网。
        try:
            from backend.collection_export import export_collection

            ok_dirs = []
            with _download_lock:
                ok_dirs = [
                    Path(r["path"]) for r in _download_tasks[task_id].get("results", [])
                    if r.get("success") and r.get("path") and Path(r["path"]).exists()
                ]
            if ok_dirs:
                # 【文案修正】进度提示按本次实际勾选的格式动态拼装，
                # 不再硬编码"Markdown / HTML / Word / PDF / 纯文本"——
                # 否则用户只勾了 3 种格式，进度条却把 Word/纯文本也写出来，容易被误认为多导了格式。
                _fmt_label_map = {"md": "Markdown", "html": "HTML",
                                  "docx": "Word", "pdf": "PDF", "txt": "纯文本"}
                _chosen = set(formats) if formats else set(_fmt_label_map)
                _labels = " / ".join(_fmt_label_map[f] for f in
                                     ("md", "html", "docx", "pdf", "txt") if f in _chosen)
                with _download_lock:
                    _download_tasks[task_id]["current"] = f"正在生成合集文件（{_labels}）..."

                settings2 = get_settings()
                download_dir_str2 = settings2.get("download_dir") or str(OUTPUT_DIR)
                # 合集文件放到 download_dir/{账号}/ 下，确保 /serve-file 能直接提供下载
                coll_out_dir = Path(download_dir_str2) / safe_account

                # 合集格式跟随面板选择；xlsx 文章清单表始终附带（对齐桌面端合集结构）
                coll_formats = set(formats) if formats else None
                if coll_formats:
                    coll_formats.add("xlsx")

                coll_files = export_collection(
                    ok_dirs,
                    formats=coll_formats,
                    out_dir=coll_out_dir,
                    author_name=account_name,
                    image_mode=image_mode or "compressed",
                    naming_mode=naming_mode,
                )
                # 取出导出文件夹的绝对路径（特殊键 _folder）；它只用于定位整包 ZIP 目标，
                # 必须先剔除再遍历，否则会被误当成一种"导出格式"渲染出错误的下载按钮。
                folder_abs = coll_files.pop("_folder", "") if coll_files else ""
                if coll_files:
                    rel_files = {}
                    for fmt_key, abs_path in coll_files.items():
                        try:
                            rel_files[fmt_key] = Path(abs_path).resolve().relative_to(
                                Path(download_dir_str2).resolve()
                            ).as_posix()
                        except ValueError:
                            continue
                    # 记录"分篇 ZIP / 整个合集文件夹 ZIP"下载所需的信息：
                    # 导出文件夹相对路径 + 本次实际勾选格式对应的可打包子目录清单。
                    # 传入 coll_formats 是为了过滤掉同日复用文件夹里的历史残留目录
                    # （如上次导出的 单篇独立文章_Word / _TXT），避免出现未勾选的格式按钮。
                    bundle = _build_export_bundle(folder_abs, Path(download_dir_str2), coll_formats)
                    with _download_lock:
                        _download_tasks[task_id]["collection_files"] = rel_files
                        _download_tasks[task_id]["export_bundle"] = bundle
                    print(f"[_do_batch_download] 合集导出完成: {list(rel_files.keys())}", flush=True)
        except Exception as coll_err:
            # 合集导出失败不影响已生成的单篇文件
            print(f"[_do_batch_download] 合集导出失败（不影响单篇文件）: {coll_err}", flush=True)

        with _download_lock:
            task = _download_tasks[task_id]
            if task.get("status") == "cancelling":
                task["status"] = "cancelled"
                task["stop_reason"] = task.get("stop_reason") or "用户请求停止"
            else:
                task["status"] = "completed"
            # 记录最终输出目录，前端完成后提供"打开文件夹"入口
            task["out_dir"] = str(out_dir)
            task["current"] = ""
            task["end_time"] = time.time()
    except Exception as e:
        print(f"[_do_batch_download] 异常: {e}", flush=True)
        _append_history_locked(new_history_entries)
        with _download_lock:
            task = _download_tasks.get(task_id, {})
            task["status"] = "failed"
            task["current"] = ""
            task["stop_reason"] = str(e)
            task["end_time"] = time.time()


def _download_article_into_task(task_id: str, article: dict, account_name: str, history: list, index: int = 0):
    """Download one article and update task progress."""
    from backend.downloader import download_single_article

    settings = get_settings()
    max_retries = settings.get("max_retries", 3)
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    out_dir = download_dir / _safe_account_dirname(account_name)
    out_dir.mkdir(parents=True, exist_ok=True)

    link = article.get("link", "")
    title = article.get("title", f"article_{index + 1}")
    review_id = article.get("id") or article.get("aid") or ""

    with _download_lock:
        _download_tasks[task_id]["current"] = title

    if not link:
        with _download_lock:
            _download_tasks[task_id]["failed"] += 1
            _download_tasks[task_id]["results"].append({
                "title": title, "success": False, "error": "无链接"
            })
        return

    success = False
    error_msg = ""
    result = {}
    for _ in range(max_retries):
        try:
            result = download_single_article(link, out_dir, title, review_id=review_id)
            if result.get("success"):
                success = True
                break
            error_msg = result.get("error", "未知错误")
        except Exception as e:
            error_msg = str(e)
        time.sleep(1)

    if result.get("title"):
        title = result["title"]
    downloaded_path = result.get("path") if success else None

    with _download_lock:
        if success:
            _download_tasks[task_id]["completed"] += 1
            _download_tasks[task_id]["results"].append({
                "title": title, "success": True, "path": downloaded_path or str(out_dir / title)
            })
        else:
            _download_tasks[task_id]["failed"] += 1
            _download_tasks[task_id]["results"].append({
                "title": title, "success": False, "error": error_msg
            })

    history.append({
        "title": title,
        "link": link,
        "account": account_name,
        "success": success,
        "time": time.time(),
        "error": error_msg if not success else None,
        "path": downloaded_path,
        "cover_url": result.get("cover_url", ""),
        "digest": result.get("digest", ""),
        "publish_time": result.get("publish_time", int(time.time())),
        "has_markdown": result.get("has_markdown", False),
        "has_pdf": result.get("has_pdf", False),
    })


def _do_range_download(
    task_id: str,
    fakeid: str,
    account_name: str,
    start_time: int,
    end_time: int,
    keyword: str,
    page_size: int,
):
    """分页拉取文章，下载时间范围内文章，遇到更早文章后停止。"""
    settings = get_settings()
    delay = settings.get("request_delay", 0.8)
    history = load_json(DOWNLOAD_HISTORY_FILE, [])
    begin = 0
    downloaded_index = 0
    stop = False

    try:
        while not stop:
            with _download_lock:
                task = _download_tasks.get(task_id, {})
                if task.get("cancel_requested") or task.get("status") == "cancelling":
                    task["status"] = "cancelled"
                    task["current"] = ""
                    task["end_time"] = time.time()
                    task["stop_reason"] = task.get("stop_reason") or "用户请求停止"
                    save_json(DOWNLOAD_HISTORY_FILE, history)
                    return
                task["current"] = f"正在获取第 {begin // page_size + 1} 页"

            res = _fetch_articles_page(fakeid, begin, page_size, keyword, account_name=account_name)
            articles, total_count, can_continue = res[0], res[1], res[2]
            # 本页从微信读书实际消费的原始条目数：用它推进 offset，
            # 避免用固定步长 page_size 推进导致的索引错位与漏抓。
            consumed = res[3] if len(res) > 3 else len(articles)
            if not articles and not consumed:
                stop = True
                with _download_lock:
                    _download_tasks[task_id]["stop_reason"] = "没有更多文章"
                break

            with _download_lock:
                _download_tasks[task_id]["scanned"] += len(articles)

            out_of_range_count = 0
            for article in articles:
                article_time = article.get("update_time") or 0
                # update_time 为 0 表示时间未知，不做时间过滤（宁多勿漏）
                if article_time > 0:
                    if article_time > end_time:
                        continue
                    if article_time < start_time:
                        out_of_range_count += 1
                        continue

                with _download_lock:
                    task = _download_tasks.get(task_id, {})
                    if task.get("cancel_requested") or task.get("status") == "cancelling":
                        task["status"] = "cancelled"
                        task["current"] = ""
                        task["end_time"] = time.time()
                        task["stop_reason"] = task.get("stop_reason") or "用户请求停止"
                        save_json(DOWNLOAD_HISTORY_FILE, history)
                        return
                    task["total"] += 1

                _download_article_into_task(task_id, article, account_name, history, downloaded_index)
                downloaded_index += 1
                # 增加防风控随机抖动延迟 (1.2s - 2.5s) 模拟人类请求
                import random
                sleep_time = max(1.0, delay) + random.uniform(0.3, 1.2)
                time.sleep(sleep_time)

            # 当前页所有文章都早于 start_time，说明后续页也不会有范围内的文章了
            if out_of_range_count > 0 and out_of_range_count >= len(articles):
                stop = True
                with _download_lock:
                    _download_tasks[task_id]["stop_reason"] = "已到达所选时间范围之前的文章"

            # 按本页实际消费条数推进（而非固定 page_size），防止索引错位漏抓
            begin += (consumed if consumed else page_size)
            if not can_continue:
                with _download_lock:
                    _download_tasks[task_id]["stop_reason"] = "已扫描全部文章"
                break

        save_json(DOWNLOAD_HISTORY_FILE, history)
        with _download_lock:
            task = _download_tasks[task_id]
            if task["status"] not in ("cancelled",):
                task["status"] = "completed"
            task["current"] = ""
            task["end_time"] = time.time()

    except PermissionError as e:
        save_json(DOWNLOAD_HISTORY_FILE, history)
        with _download_lock:
            task = _download_tasks[task_id]
            task["status"] = "failed"
            task["current"] = ""
            task["stop_reason"] = str(e)
            task["end_time"] = time.time()
    except Exception as e:
        save_json(DOWNLOAD_HISTORY_FILE, history)
        with _download_lock:
            task = _download_tasks[task_id]
            task["status"] = "failed"
            task["current"] = ""
            task["stop_reason"] = str(e)
            task["end_time"] = time.time()


@articles_bp.route("/open-folder", methods=["POST"])
def open_folder():
    """在系统文件管理器中打开微信下载目录"""
    import subprocess
    import sys
    
    data = request.get_json() or {}
    account = data.get("account", "").strip()
    
    settings = get_settings()
    download_dir_str = settings.get("download_dir") or str(OUTPUT_DIR)
    path = Path(download_dir_str)
    
    if account:
        path = path / _safe_account_dirname(account)
    
    try:
        path.mkdir(parents=True, exist_ok=True)
        resolved_path = str(path.resolve())
        if sys.platform == "darwin":
            subprocess.run(["open", resolved_path])
        elif sys.platform == "win32":
            if hasattr(os, "startfile"):
                os.startfile(resolved_path)
            else:
                subprocess.run(["explorer", resolved_path])
        else:
            subprocess.run(["xdg-open", resolved_path])
        return jsonify({"message": "文件夹已打开"})
    except Exception as e:
        return jsonify({"error": f"打开文件夹失败: {str(e)}"}), 500


@articles_bp.route("/open-file", methods=["POST"])
def open_file():
    """在系统默认程序中打开特定的文件或文件夹，支持按类型定位 pdf/md"""
    import subprocess
    import sys

    data = request.get_json() or {}
    path_str = data.get("path", "")
    target_type = (data.get("type", "") or "").lower().strip()
    if not path_str:
        return jsonify({"error": "路径不能为空"}), 400

    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    try:
        path = Path(path_str)
        if not path.exists():
            return jsonify({"error": "文件或文件夹不存在"}), 404
        if not (_is_within_dir(path, download_dir) or _is_within_dir(path, DATA_DIR)):
            return jsonify({"error": "禁止访问下载目录以外的路径"}), 403

        resolved_target = path
        if path.is_dir() and target_type:
            if target_type == "pdf":
                pdfs = list(path.glob("*.pdf"))
                if pdfs:
                    resolved_target = pdfs[0]
                else:
                    return jsonify({"error": "未找到 PDF 文件"}), 404
            elif target_type in ("md", "markdown"):
                mds = list(path.glob("*.md"))
                if mds:
                    resolved_target = mds[0]
                else:
                    return jsonify({"error": "未找到 Markdown 文件"}), 404

        resolved_path = str(resolved_target.resolve())
        if sys.platform == "darwin":
            subprocess.run(["open", resolved_path])
        elif sys.platform == "win32":
            if hasattr(os, "startfile"):
                os.startfile(resolved_path)
            else:
                subprocess.run(["explorer", resolved_path])
        else:
            subprocess.run(["xdg-open", resolved_path])
        return jsonify({"message": "已打开"})
    except Exception as e:
        return jsonify({"error": f"打开失败: {str(e)}"}), 500


@articles_bp.route("/open-parent", methods=["POST"])
def open_parent():
    """打开文件所在的父目录并选中当前文件"""
    import subprocess
    import sys

    data = request.get_json() or {}
    path_str = data.get("path", "")
    if not path_str:
        return jsonify({"error": "路径不能为空"}), 400

    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))
    try:
        path = Path(path_str)
        if not path.exists():
            return jsonify({"error": "文件或文件夹不存在"}), 404
        if not (_is_within_dir(path, download_dir) or _is_within_dir(path, DATA_DIR)):
            return jsonify({"error": "禁止访问下载目录以外的路径"}), 403

        resolved_path = str(path.resolve())
        if path.is_file():
            if sys.platform == "darwin":
                subprocess.run(["open", "-R", resolved_path], check=False)
            elif sys.platform == "win32":
                subprocess.run(["explorer", "/select,", resolved_path], check=False)
            else:
                subprocess.run(["xdg-open", str(path.parent.resolve())], check=False)
        else:
            if sys.platform == "darwin":
                subprocess.run(["open", resolved_path])
            elif sys.platform == "win32":
                if hasattr(os, "startfile"):
                    os.startfile(resolved_path)
                else:
                    subprocess.run(["explorer", resolved_path])
            else:
                subprocess.run(["xdg-open", resolved_path])
        return jsonify({"message": "已打开"})
    except Exception as e:
        return jsonify({"error": f"打开失败: {str(e)}"}), 500


@articles_bp.route("/serve-file/<path:filepath>", methods=["GET"])
def serve_file(filepath):
    """
    Serve a file from the configured download directory.

    【含 % 文件名修复】Flask 的 <path:filepath> 路由已经做过一次 URL 解码，
    这里不能再 unquote 二次解码——否则文件名里的字面百分号（如"暴涨 16%"）
    会与其后字符拼成转义序列被误解，导致路径对不上返回 404。

    查询参数：
        inline: 传 1 时，先把文档里的本地图片引用内嵌成 base64 再回传。
                用途：完成面板里的"下载 HTML / Markdown 合集"只取单个文件，
                而合集文档引用的是 ../images/xxx，图片目录不会跟随下载，
                不内嵌就是打开满屏裂图。内嵌后单文件自包含，双击即看。
    """
    from flask import send_from_directory, send_file
    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR))

    try:
        # Resolve target path safely（filepath 已由 Flask 路由解码，直接使用）
        target_path = (download_dir / filepath).resolve()
        
        # Check exists
        if not target_path.exists():
            return "File not found", 404
            
        # Security check: strictly verify path is inside download_dir (prevents prefix bypass)
        if not _is_within_dir(target_path, download_dir):
            return "Access denied", 403

        # 【裂图修复】按需内嵌图片：把 ../images/xxx 与 media/xxx 换成 base64 再回传，
        # 单文件即自包含、双击就能看到图；只改内存里的内容，不写回磁盘，
        # 用户导出产物保持原样（图片目录该在还在）。
        if request.args.get("inline") in ("1", "true", "yes"):
            inlined = _build_inlined_text(target_path)
            if inlined is not None:
                from io import BytesIO
                _suffix = target_path.suffix.lower()
                _mime = ("text/html; charset=utf-8" if _suffix in (".html", ".htm")
                         else "text/markdown; charset=utf-8")
                return send_file(
                    BytesIO(inlined.encode("utf-8")),
                    mimetype=_mime,
                    as_attachment=True,
                    download_name=target_path.name,
                )

        return send_from_directory(target_path.parent, target_path.name)
    except Exception as e:
        return f"Error serving file: {str(e)}", 500


def _locate_zip_target(account: str, sub: str = ""):
    """定位 ZIP 打包目标。

    :return: 成功 (download_dir, export_folder, target, None)；
             失败 (None, None, None, (错误文案, HTTP 状态码))。
    """
    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR)).resolve()
    safe_acc = _safe_account_dirname(account)
    acc_dir = download_dir / safe_acc

    # 文件夹按"仅日期"命名，同一天多次导出会复用同名文件夹，
    # 所以取修改时间最新的那个，保证打包的就是本次刚生成的内容。
    # 不用 glob（防账号名含 [ ] 等通配符导致匹配失败），改用 startswith 精确匹配。
    prefix = f"【{safe_acc}】文章合集_"
    folders = [p for p in acc_dir.iterdir() if p.is_dir() and p.name.startswith(prefix)] if acc_dir.is_dir() else []
    if not folders:
        return None, None, None, ("尚未找到该公众号的导出文件夹", 404)
    export_folder = max(folders, key=lambda p: p.stat().st_mtime).resolve()

    target = (export_folder / sub).resolve() if sub else export_folder.resolve()

    # 安全校验：目标必须落在 download_dir 内，防止 ../ 之类目录穿越
    if target != download_dir and download_dir not in target.parents:
        return None, None, None, ("非法路径", 403)
    if not target.exists():
        return None, None, None, ("要打包的内容不存在", 404)
    return download_dir, export_folder, target, None


def _iter_zip_entries(target: Path, export_folder: Path):
    """按打包顺序产出 (磁盘路径, ZIP 内归档名)。"""
    if target.is_dir():
        # 整个导出文件夹：以父目录为基准，ZIP 顶层就是"【作者】文章合集_日期"；
        # 只打包子目录时以导出文件夹为基准，让 images/ 与子目录同级、相对引用可解析
        base = export_folder.parent if target == export_folder else export_folder
        for root, _dirs, fnames in os.walk(target):
            for fn in fnames:
                full = Path(root) / fn
                yield full, full.relative_to(base).as_posix()
        if target != export_folder:
            # 【裂图修复】只打包子目录时必须连带共享 images/，否则解压后 ../images 不存在
            images_dir = export_folder / "images"
            if images_dir.is_dir():
                for root, _dirs, fnames in os.walk(images_dir):
                    for fn in fnames:
                        full = Path(root) / fn
                        yield full, full.relative_to(export_folder).as_posix()
    else:
        yield target, target.name


def _build_zip(target: Path, export_folder: Path, zip_path: Path, progress_cb=None) -> int:
    """把 target 打成 zip_path；progress_cb 用于汇报文件数/字节数进度。返回文件总数。"""
    import zipfile
    entries = list(_iter_zip_entries(target, export_folder))
    total = len(entries)
    bytes_total = 0
    for full, _arc in entries:
        try:
            bytes_total += full.stat().st_size
        except OSError:
            pass

    def _report(done: int, bytes_done: int, text: str) -> None:
        if not progress_cb:
            return
        try:
            progress_cb({"stage": "zip", "done": done, "total": total,
                         "bytes_done": bytes_done, "bytes_total": bytes_total, "text": text})
        except Exception:
            pass

    _report(0, 0, f"正在打包 0/{total} 个文件")
    bytes_done = 0
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for i, (full, arc) in enumerate(entries, 1):
            zf.write(full, arc)
            try:
                bytes_done += full.stat().st_size
            except OSError:
                pass
            _report(i, bytes_done, f"正在打包 {i}/{total} 个文件")
    return total


@articles_bp.route("/zip-start", methods=["POST"])
def zip_start():
    """后台把导出文件夹（或其子目录）打成 ZIP，进度写进任务表供前端画进度条。

    请求体: {account, sub}；返回 {task_id, zip_name}
    打包完成后前端用 /download-zip?account=..&sub=..&prepared=<zip_name> 直接取包。
    """
    data = request.get_json() or {}
    account = (data.get("account") or "").strip()
    sub = (data.get("sub") or "").strip()
    if not account:
        return jsonify({"error": "缺少 account 参数"}), 400

    download_dir, export_folder, target, err = _locate_zip_target(account, sub)
    if err:
        return jsonify({"error": err[0]}), err[1]

    zip_dir = download_dir / "_zips"
    zip_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"{target.name}.zip"
    task_id = f"zip_{int(time.time() * 1000)}"
    with _download_lock:
        _download_tasks[task_id] = {
            "status": "running",
            "mode": "zip",
            "total": 0,
            "completed": 0,
            "failed": 0,
            "current": "正在统计要打包的文件…",
            "stage": "zip",
            "stage_done": 0,
            "stage_total": 0,
            "bytes_done": 0,
            "bytes_total": 0,
            "zip_name": zip_name,
            "results": [],
            "start_time": time.time(),
        }

    def _run():
        try:
            def _cb(ev):
                with _download_lock:
                    t = _download_tasks.get(task_id)
                    if not t or t.get("status") != "running":
                        return
                    t["stage_done"] = ev.get("done") or 0
                    t["stage_total"] = ev.get("total") or 0
                    t["total"] = ev.get("total") or 0
                    t["bytes_done"] = ev.get("bytes_done") or 0
                    t["bytes_total"] = ev.get("bytes_total") or 0
                    if ev.get("text"):
                        t["current"] = ev["text"]

            _build_zip(target, export_folder, zip_dir / zip_name, progress_cb=_cb)
            with _download_lock:
                t = _download_tasks[task_id]
                t["status"] = "completed"
                t["current"] = "打包完成，正在开始下载"
                t["end_time"] = time.time()
        except Exception as e:
            with _download_lock:
                t = _download_tasks.get(task_id) or {}
                t["status"] = "failed"
                t["current"] = f"打包失败：{e}"
                t["stop_reason"] = str(e)
                t["end_time"] = time.time()
                _download_tasks[task_id] = t

    threading.Thread(target=_run, daemon=True).start()
    return jsonify({"task_id": task_id, "zip_name": zip_name})


@articles_bp.route("/download-zip", methods=["GET"])
def download_zip():
    """把导出文件夹（或其某个子目录）打包成 ZIP 下载。

    背景：导出产物在磁盘上是文件夹（【作者】文章合集_日期/ 以及里面的
    "单篇独立文章_HTML / 合并总文档" 等子目录），浏览器无法直接下载目录，
    所以这里按需在服务端压成 ZIP，再以附件形式回传（点击即下载）。

    查询参数：
        account: 公众号名；导出文件夹位于 download_dir/{account}/ 下
        sub:     相对导出文件夹的子路径；留空表示打包整个导出文件夹
    """
    from flask import send_file

    account = (request.args.get("account") or "").strip()
    sub = (request.args.get("sub") or "").strip()
    prepared = (request.args.get("prepared") or "").strip()
    if not account:
        return jsonify({"error": "缺少 account 参数"}), 400

    settings = get_settings()
    download_dir = Path(settings.get("download_dir") or str(OUTPUT_DIR)).resolve()
    zip_dir = download_dir / "_zips"
    zip_dir.mkdir(parents=True, exist_ok=True)

    # 【进度条支持】prepared=<zip 文件名>：/zip-start 已在后台打好包，这里直接回传，
    # 既不重复打包，也保证前端进度条走完后拿到的就是同一个包。
    if prepared:
        if "/" in prepared or "\\" in prepared or not prepared.endswith(".zip"):
            return jsonify({"error": "非法的压缩包名"}), 400
        zip_path = (zip_dir / prepared).resolve()
        if zip_path.parent != zip_dir.resolve() or not zip_path.is_file():
            return jsonify({"error": "压缩包不存在或已过期，请重新打包"}), 404
        return send_file(zip_path, mimetype="application/zip", as_attachment=True, download_name=prepared)

    # 1) 定位该账号下最新的导出文件夹 + 2) 目标（整个导出文件夹或指定子目录）+ 3) 安全校验
    download_dir, export_folder, target, err = _locate_zip_target(account, sub)
    if err:
        return jsonify({"error": err[0]}), err[1]

    # 4) 在 download_dir/_zips/ 下生成压缩包
    #    放在 download_dir 根下而不是导出文件夹里，这样打"整个导出文件夹"时
    #    不会把压缩包自己再压进去（避免自我嵌套/体积翻倍）
    zip_name = f"{target.name}.zip"
    try:
        _build_zip(target, export_folder, zip_dir / zip_name)
    except Exception as e:
        return jsonify({"error": f"打包失败: {str(e)}"}), 500

    return send_file(
        zip_dir / zip_name,
        mimetype="application/zip",
        as_attachment=True,
        download_name=zip_name,
    )


@articles_bp.route("/rss", methods=["GET"])
@articles_bp.route("/rss/<account>", methods=["GET"])
def get_rss(account=None):
    """
    Generate an RSS 2.0 feed of successfully downloaded articles.
    Merges manually downloaded articles with auto-fetched RSS subscription articles.
    """
    import email.utils
    from urllib.parse import quote
    import html

    history = load_json(DOWNLOAD_HISTORY_FILE, [])
    # Filter successful downloads and exclude channels
    items = [item for item in history if isinstance(item, dict) and item.get("success") and item.get("account") != "微信视频号"]

    # Filter by account if specified
    if account:
        items = [item for item in items if item.get("account") == account]
        feed_title = f"微信公众号 - {account} RSS"
        feed_desc = f"{account} 微信公众号文章订阅"
    else:
        feed_title = "微信公众号 RSS"
        feed_desc = "微信公众号文章订阅"

    # Merge auto-fetched RSS articles
    try:
        from backend.rss_scheduler import rss_scheduler
        if account:
            rss_arts = rss_scheduler.get_articles(account)
        else:
            # Get articles from all subscriptions
            rss_arts = []
            for sub in rss_scheduler.get_subscriptions():
                rss_arts.extend(rss_scheduler.get_articles(sub.get("nickname", "")))

        # Convert auto-fetched articles to the same format, dedup by link
        existing_links = {item.get("link") for item in items if item.get("link")}
        for art in rss_arts:
            link = art.get("link", "")
            if link and link not in existing_links:
                items.append({
                    "title": art.get("title", ""),
                    "link": link,
                    "account": account or art.get("author", ""),
                    "success": True,
                    "time": art.get("update_time", 0),
                    "publish_time": art.get("update_time", 0),
                    "cover_url": art.get("cover", ""),
                    "digest": art.get("digest", ""),
                    "path": art.get("path", ""),
                })
                existing_links.add(link)
    except Exception:
        pass  # If scheduler not available, just use download history
        
    # Get server host/port dynamically to construct local URLs
    host_url = request.host_url
    
    xml_items = []
    for item in items:
        # Defensively convert all values to strings to prevent AttributeError on html.escape(None)
        title_val = item.get("title") or ""
        title = html.escape(str(title_val))
        
        acc_name_val = item.get("account") or "unknown"
        acc_name = str(acc_name_val)
        
        safe_title = item.get("title") or ""
        
        # Check if local HTML file exists
        local_exists = False
        path_str = item.get("path")
        if path_str:
            try:
                local_path = Path(path_str)
                if local_path.exists():
                    local_exists = True
            except Exception:
                pass

        orig_url_val = item.get("link") or ""
        orig_url = html.escape(str(orig_url_val))

        if local_exists:
            p_obj = Path(path_str)
            local_url = f"{host_url}api/articles/serve-file/{quote(p_obj.parent.name)}/{quote(p_obj.name)}/{quote(p_obj.name)}.html"
            xml_link = html.escape(local_url)
        else:
            xml_link = orig_url
        
        pub_time_val = item.get("publish_time") or item.get("time") or time.time()
        try:
            pub_time = float(pub_time_val)
        except Exception:
            pub_time = time.time()
        pub_date = email.utils.formatdate(pub_time, usegmt=True)
        
        digest_val = item.get("digest") or ""
        digest = html.escape(str(digest_val))
        
        cover_url_val = item.get("cover_url") or ""
        cover_url = html.escape(str(cover_url_val))
        
        # Read content.txt if available for full text
        content_encoded = ""
        if path_str:
            try:
                txt_path = Path(path_str) / "content.txt"
                if txt_path.exists():
                    clean_text = txt_path.read_text(encoding="utf-8")
                    clean_text = clean_text.replace("]]>", "]]&gt;")
                    content_encoded = f"<content:encoded><![CDATA[{clean_text}]]></content:encoded>"
            except Exception:
                pass
                
        enclosure = f'<enclosure url="{cover_url}" type="image/jpeg" length="0"/>' if cover_url else ""
        
        xml_items.append(f"""    <item>
      <title>{title}</title>
      <link>{xml_link}</link>
      <guid isPermaLink="false">{orig_url or xml_link}</guid>
      <pubDate>{pub_date}</pubDate>
      <description>{digest}</description>
      {enclosure}
      {content_encoded}
    </item>""")
    
    items_str = "\n".join(xml_items)
    
    rss_xml = f"""<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:content="http://purl.org/rss/1.0/modules/content/">
  <channel>
    <title>{html.escape(feed_title)}</title>
    <link>{host_url}</link>
    <description>{html.escape(feed_desc)}</description>
    <language>zh-CN</language>
    <lastBuildDate>{email.utils.formatdate(time.time(), usegmt=True)}</lastBuildDate>
{items_str}
  </channel>
</rss>"""

    return Response(rss_xml, mimetype="application/xml")
