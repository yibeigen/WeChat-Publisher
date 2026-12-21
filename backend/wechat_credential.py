"""
微信客户端凭证嗅探 · 后端接口
============================

本蓝图对外暴露 4 个接口，供前端「获取微信凭证」弹窗调用：

    POST /api/wechat/credential/start   启动嗅探（可传 timeout 秒数）
    GET  /api/wechat/credential/status  轮询状态（倒计时 / 提示 / 是否已捕获）
    POST /api/wechat/credential/stop    手动停止并还原系统代理
    GET  /api/wechat/credential/info    返回当前凭据有效性摘要

设计说明：
    真正的状态机与网络接管逻辑都封装在 backend.wechat_client.sniffer_manager
    这个全局单例里；本蓝图只是一层薄薄的 HTTP 适配壳，负责参数校验、
    异常兜底与 JSON 序列化，保持接口层「轻」。
"""

from flask import Blueprint, jsonify, request

try:
    from backend.wechat_client import sniffer_manager
except ImportError:
    sniffer_manager = None
from backend.wechat_auth import get_client_auth_status

# 蓝图挂载前缀：/api/wechat/credential/xxx
wechat_credential_bp = Blueprint(
    "wechat_credential", __name__, url_prefix="/api/wechat/credential"
)


@wechat_credential_bp.route("/start", methods=["POST"])
def start_sniffing():
    """启动微信凭证嗅探

    请求体（可选）：
        { "timeout": 120 }   # 等待捕获的超时秒数，默认 120 秒

    返回：嗅探器当前状态（phase / message / remaining_seconds 等）
    """
    data = request.get_json(silent=True) or {}
    try:
        # timeout 做健壮性处理：非数字/过小/过大都收敛到合理区间 [30, 600]
        raw_timeout = data.get("timeout", 120)
        try:
            timeout = int(raw_timeout)
        except (TypeError, ValueError):
            timeout = 120
        timeout = max(30, min(600, timeout))

        if sniffer_manager is None:
            return jsonify({"phase": "error", "message": "当前版本未包含微信客户端抓包模块，请使用微信读书通道或导入数据包"}), 501

        status = sniffer_manager.start(timeout=timeout)
        return jsonify(status)
    except Exception as e:
        # 任何未预料的异常都统一兜底，避免前端拿不到结构化错误
        return jsonify({"phase": "error", "message": f"启动嗅探失败: {e}"}), 500


@wechat_credential_bp.route("/status", methods=["GET"])
def sniffing_status():
    """轮询嗅探状态（前端倒计时与提示文案的数据源）"""
    try:
        if sniffer_manager is None:
            return jsonify({"phase": "idle", "available": False, "message": "当前版本未包含微信客户端抓包模块"})
        return jsonify(sniffer_manager.get_status())
    except Exception as e:
        return jsonify({"phase": "error", "message": f"获取状态失败: {e}"}), 500


@wechat_credential_bp.route("/stop", methods=["POST"])
def stop_sniffing():
    """手动停止嗅探并还原系统代理（保证网络立即恢复正常）"""
    try:
        if sniffer_manager is None:
            return jsonify({"phase": "idle", "message": "当前版本未包含微信客户端抓包模块"})
        sniffer_manager.stop(reason="用户手动停止")
        return jsonify(sniffer_manager.get_status())
    except Exception as e:
        return jsonify({"phase": "error", "message": f"停止嗅探失败: {e}"}), 500


@wechat_credential_bp.route("/info", methods=["GET"])
def credential_info():
    """返回当前已保存微信客户端凭据的有效性摘要

    前端据此判断是否展示「已连接微信客户端」状态与剩余有效时间。
    """
    try:
        return jsonify(get_client_auth_status())
    except Exception as e:
        return jsonify({"available": False, "message": f"读取凭据失败: {e}"}), 500


@wechat_credential_bp.route("/launch-driver", methods=["POST"])
@wechat_credential_bp.route("/launch-keyhole", methods=["POST"])
def launch_capture_driver():
    """纯自研轻量凭据嗅探服务一键启动适配"""
    try:
        if sniffer_manager is None:
            return jsonify({"success": False, "message": "当前版本未包含微信客户端抓包模块"}), 501
        status = sniffer_manager.start(timeout=180)
        return jsonify({
            "success": True,
            "message": "自研纯 Python 微信凭据嗅探服务已启动，正在监听通信流量",
            "status": status,
        })
    except Exception as e:
        return jsonify({"success": False, "message": f"嗅探服务启动失败: {e}"}), 500
