"""
微信侧通道 · 凭证读写与状态摘要
==============================

本模块负责 data/wechat_session.json 的读写，集中管理「微信客户端原生通道」
所需的凭据（五件套）：

    uin            微信客户端用户标识（Cookie wxuin/malluin/uin）
    key            核心通行密钥（Cookie key/mallkey 或 URL key），约 30 分钟自然失效
    pass_ticket    会话票据
    wap_sid2       会话标识
    appmsg_token   附加令牌（可选）

设计原则：
    1. 合并式落盘：只覆盖本次真正拿到值的字段，避免把其它字段（如微信读书
       相关凭据）误清空；新旧数据在同一个 JSON 内和平共存。
    2. 账号级通用：一份凭证可抓任意公众号，因此不与 fakeid 绑定。
    3. 只存本机：凭证绝不上传任何服务器（安全要求见开发文档第八节）。
"""

import time
from typing import Any, Dict

from backend.config import DATA_DIR, load_json, save_json

# 微信客户端凭证落盘位置（与项目其它 data/*.json 同级）
WECHAT_SESSION_FILE = DATA_DIR / "wechat_session.json"

# 客户端 key 判活窗口：保守按 30 分钟（1800 秒）。
# 实测有效期约 90~100 分钟，但保守判活可避免"看似有效实则已失效"的误判。
CLIENT_KEY_TTL_SECONDS = 1800


def get_saved_wechat_auth() -> Dict[str, Any]:
    """读取已保存的全部微信凭据（不存在时返回空字典）"""
    return load_json(WECHAT_SESSION_FILE, {})


def save_wechat_auth(
    cookie: str = "",
    token: str = "",
    fakeid: str = "",
    account_name: str = "",
    uin: str = "",
    key: str = "",
    pass_ticket: str = "",
    appmsg_token: str = "",
    wap_sid2: str = "",
    avatar: str = "",
    token_expires_at: int = 0,
) -> Dict[str, Any]:
    """合并式保存微信凭据到 wechat_session.json

    合并策略：先读出旧数据，再只用「本次有值」的字段去覆盖，最后写回。
    这样既不会清掉其它来源（如微信读书通道）保存的字段，也便于复用同一份文件。

    :return: 保存后的完整凭据字典
    """
    data = get_saved_wechat_auth()

    # 只写入非空字段（空值代表"本次没拿到"，不应覆盖旧值）
    merged_fields = {
        "cookie": cookie,
        "token": token,
        "fakeid": fakeid,
        "account_name": account_name,
        "uin": uin,
        "key": key,
        "pass_ticket": pass_ticket,
        "appmsg_token": appmsg_token,
        "wap_sid2": wap_sid2,
        "avatar": avatar,
    }
    for field_name, field_value in merged_fields.items():
        if field_value:
            data[field_name] = field_value

    if token_expires_at:
        data["token_expires_at"] = token_expires_at

    # 记录客户端凭据写入时刻，供前端显示剩余有效时间
    if uin or key or pass_ticket or wap_sid2:
        data["client_key_timestamp"] = time.time()
        data["client_key_updated_at"] = time.strftime(
            "%Y-%m-%d %H:%M:%S", time.localtime()
        )

    # 【防频控自愈】新凭据到位即视为一次风控解除，清掉历史频控标记
    data.pop("freq_control_until", None)
    data.pop("freq_control_hits", None)

    save_json(WECHAT_SESSION_FILE, data)
    print(f"[WeChatAuth] 已保存微信客户端凭证: uin={bool(uin)} key={bool(key)} "
          f"pass_ticket={bool(pass_ticket)} wap_sid2={bool(wap_sid2)}", flush=True)
    return data


def record_freq_control_event(wait_seconds: int = 60) -> None:
    """记录一次「频控（ret=-6）」事件，写入冷却截止时间

    用途：profile_ext 抓取遇到频率风控时，把冷却信息落盘，
    前端/后续请求据此给出明确提示，而不是静默失败。
    """
    data = get_saved_wechat_auth()
    data["freq_control_until"] = time.time() + max(1, int(wait_seconds))
    data["freq_control_hits"] = int(data.get("freq_control_hits", 0)) + 1
    save_json(WECHAT_SESSION_FILE, data)

def invalidate_client_auth() -> None:
    """当微信接口返回 ret=-3 (凭证失效) 时，立即将本地凭据置为失效"""
    data = get_saved_wechat_auth()
    data["client_key_timestamp"] = 0
    data["key"] = ""
    save_json(WECHAT_SESSION_FILE, data)
    print("[WeChatAuth] 微信客户端凭证已标记为失效 (ret=-3)", flush=True)


def get_client_auth_status() -> Dict[str, Any]:
    """返回当前微信客户端凭证的有效性摘要（供前端/路由判断是否走全量通道）

    :return: {
        "available":      是否具备可用凭据（uin + key + pass_ticket 核心三项齐全且未过期）,
        "uin":            客户端用户标识,
        "has_key":        是否持有 key,
        "has_pass_ticket":是否持有 pass_ticket,
        "has_wap_sid2":   是否持有 wap_sid2,
        "updated_at":     写入时刻（时间戳，0 表示从未写入）,
        "remaining_seconds": 按 30 分钟保守判活的剩余秒数（已过期则为 0）,
        "freq_control_wait": 若正处于频控冷却，返回还需等待秒数，否则 0
    }
    """
    data = get_saved_wechat_auth()

    uin = str(data.get("uin") or "").strip()
    key = str(data.get("key") or "").strip()
    pass_ticket = str(data.get("pass_ticket") or "").strip()
    wap_sid2 = str(data.get("wap_sid2") or "").strip()

    ts = float(data.get("client_key_timestamp") or 0)
    elapsed = (time.time() - ts) if ts else CLIENT_KEY_TTL_SECONDS + 1
    remaining = max(0, int(CLIENT_KEY_TTL_SECONDS - elapsed))

    # 频控冷却剩余时间
    fc_until = float(data.get("freq_control_until") or 0)
    freq_wait = max(0, int(fc_until - time.time())) if fc_until else 0

    # 「可用」定义：核心三项齐全 + 未过判活窗口 + 不在频控冷却中
    available = bool(uin and key and pass_ticket) and remaining > 0

    return {
        "available": available,
        "uin": uin,
        "has_key": bool(key),
        "has_pass_ticket": bool(pass_ticket),
        "has_wap_sid2": bool(wap_sid2),
        "updated_at": ts,
        "remaining_seconds": remaining,
        "freq_control_wait": freq_wait,
    }
