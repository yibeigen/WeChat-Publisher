/**
 * app.js
 * 微信公众号文章出版归档工具主入口
 * 负责账号状态刷新、主题切换、顶层事件绑定
 */

(function () {
    "use strict";

    // 默认头像，用于账号未登录或头像加载失败时兜底
    const DEFAULT_AVATAR = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Crect width='100' height='100' rx='4' fill='%2327272a'/%3E%3Ccircle cx='50' cy='38' r='18' fill='%2371717a'/%3E%3Cpath d='M22 84c0-15 12-24 28-24s28 9 28 24' fill='%2371717a'/%3E%3C/svg%3E";

    /**
     * 刷新顶部账号状态卡片
     * 调用 /api/auth/status 接口：未登录显示 "未登录"，已登录显示 "当前账号可用"
     */
    async function refreshAccountStatus() {
        const nameEl = document.getElementById("archive-account-name");
        const statusEl = document.getElementById("archive-account-status");
        const avatarEl = document.getElementById("archive-account-avatar");

        try {
            const res = await fetch("/api/auth/status");
            const data = await res.json();

            // 后端返回：logged_in / account_info.nickname / account_info.avatar
            if (data && data.logged_in && data.account_info && data.account_info.nickname) {
                nameEl.textContent = `微信读书 · ${data.account_info.nickname}`;
                statusEl.textContent = "当前账号可用";
                statusEl.className = "archive-account-status online";

                if (data.account_info.avatar) {
                    avatarEl.src = data.account_info.avatar;
                    // 如果头像加载失败，回退到默认头像
                    avatarEl.onerror = () => { avatarEl.src = DEFAULT_AVATAR; };
                } else {
                    avatarEl.src = DEFAULT_AVATAR;
                }
            } else if (data && data.account_info && data.account_info.nickname
                       && data.pool_summary && data.pool_summary.cooldown > 0) {
                // 账号存在但进入暂停/冷却：按真实 errcode 展示，避免把 -2041 误报成频率限流
                const ec = data.account_info.last_errcode;
                nameEl.textContent = `微信读书 · ${data.account_info.nickname}`;
                if (ec === -2041) {
                    statusEl.textContent = "需手机 App 激活 (-2041)";
                } else if (ec === -2014) {
                    statusEl.textContent = "服务端限流 (-2014)，勿频繁点击";
                } else {
                    statusEl.textContent = `接口受限 (${ec || 499})，点击换号`;
                }
                statusEl.className = "archive-account-status";
                if (data.account_info.avatar) {
                    avatarEl.src = data.account_info.avatar;
                    avatarEl.onerror = () => { avatarEl.src = DEFAULT_AVATAR; };
                } else {
                    avatarEl.src = DEFAULT_AVATAR;
                }
            } else {
                nameEl.textContent = "微信读书 · 未登录";
                statusEl.textContent = "未登录，点击扫码";
                statusEl.className = "archive-account-status offline";
                avatarEl.src = DEFAULT_AVATAR;
            }
        } catch (err) {
            console.error("获取账号状态失败:", err);
            nameEl.textContent = "微信读书 · 未登录";
            statusEl.textContent = "服务未启动";
            statusEl.className = "archive-account-status offline";
            avatarEl.src = DEFAULT_AVATAR;
        }

        // 同时检测 MMTLS 原生引擎状态
        try {
            const driverText = document.getElementById("archive-driver-status-text");
            if (driverText) {
                const credRes = await fetch("/api/wechat/credential/info");
                const credData = await credRes.json().catch(() => ({}));
                if (credData && credData.available) {
                    const mins = Math.max(1, Math.round(credData.remaining_seconds / 60));
                    driverText.textContent = `直连会话活跃 (约剩${mins}m)`;
                    driverText.style.color = "var(--archive-success, #10b981)";
                } else {
                    driverText.textContent = "全量直连就绪 (点此向导)";
                    driverText.style.color = "var(--archive-primary, #2563eb)";
                }
            }
        } catch (e) {}
    }

    /**
     * 绑定 MMTLS 驱动卡片点击事件：拉起 MMTLS 采集向导
     */
    function bindDriverCard() {
        const card = document.getElementById("archive-driver-status-card");
        if (card) {
            card.addEventListener("click", () => {
                if (window.openMmtlsGuideModal) {
                    window.openMmtlsGuideModal();
                } else if (window.openWechatCredentialModal) {
                    window.openWechatCredentialModal();
                } else {
                    window.location.hash = "#articles";
                }
            });
        }
        const customBtn = document.getElementById("archive-custom-btn");
        if (customBtn && !customBtn._customBound) {
            customBtn._customBound = true;
            customBtn.addEventListener("click", () => {
                if (typeof window.openCustomServiceModal === "function") {
                    window.openCustomServiceModal();
                }
            });
        }
    }

    /**
     * 绑定账号状态卡片点击事件：未登录时拉起扫码弹窗
     */
    function bindAccountCard() {
        bindDriverCard();
        const card = document.getElementById("archive-account-card");
        if (!card) return;

        card.addEventListener("click", async () => {
            try {
                // 后端接口为 /api/auth/qrcode
                const res = await fetch("/api/auth/qrcode");
                const data = await res.json();

                // 后端返回的二维码可能在 qrcode_url / login_state.qrcode / qrcode.qrcodebase64 中
                let qrUrl = "";
                if (data.qrcode_url) {
                    qrUrl = data.qrcode_url;
                } else if (data.login_state && data.login_state.qrcode) {
                    qrUrl = data.login_state.qrcode;
                } else if (data.qrcode && data.qrcode.qrcodebase64) {
                    qrUrl = `data:image/jpeg;base64,${data.qrcode.qrcodebase64}`;
                }

                const qrUuid = data.uuid || (data.login_state && data.login_state.uuid) || "";
                if (qrUrl) {
                    showLoginQR(qrUrl, qrUuid);
                } else if (data && data.error) {
                    showToast(data.error, "error");
                } else {
                    showToast("获取登录二维码失败，请检查后端服务", "error");
                }
            } catch (err) {
                showToast("无法连接后端服务", "error");
            }
        });
    }

    /**
     * 显示微信读书扫码弹窗
     * 注意：必须按本次二维码的 qrUuid 匹配 login_state.status === "success"，
     * 否则在「切换账号」且旧号仍在线时，会因 data.logged_in === true 而秒关弹窗！
     */
    function showLoginQR(qrUrl, qrUuid) {
        let overlay = document.getElementById("login-modal-overlay");
        let dialog = document.getElementById("login-modal-dialog");
        dialog.innerHTML = `
            <div class="modal-header">
                <h3 class="modal-title">微信读书扫码登录</h3>
                <button class="modal-close" id="login-modal-close">&times;</button>
            </div>
            <div class="modal-body" style="text-align:center;padding:24px;">
                <img src="${qrUrl}" alt="登录二维码" style="max-width:240px;border-radius:12px;border:1px solid #e5e7eb;">
                <div id="login-state-box" style="margin-top:16px;">
                    <p id="login-state-text" style="margin:0;color:#6b7280;">请使用微信读书 App 扫码登录</p>
                    <div id="login-state-progress" style="display:none;margin-top:10px;height:4px;background:#e5e7eb;border-radius:2px;overflow:hidden;">
                        <div style="height:100%;width:0%;background:#2563eb;transition:width 0.3s ease;"></div>
                    </div>
                </div>
            </div>
        `;
        // 使用 "active" 类名匹配 style.css 中 .modal-overlay.active 的显示规则
        overlay.classList.add("active");

        const stateText = document.getElementById("login-state-text");
        const progressBox = document.getElementById("login-state-progress");
        const progressBar = progressBox ? progressBox.querySelector("div") : null;

        document.getElementById("login-modal-close").addEventListener("click", () => {
            overlay.classList.remove("active");
        });

        overlay.addEventListener("click", (e) => {
            if (e.target === overlay) overlay.classList.remove("active");
        });

        let expired = false;

        // 每 1 秒轮询一次登录状态，实时更新提示
        const timer = setInterval(async () => {
            try {
                const res = await fetch("/api/auth/status");
                const data = await res.json();

                const ls = data && data.login_state ? data.login_state : {};
                if (qrUuid && ls.uuid && ls.uuid !== qrUuid) {
                    return;
                }

                // 仅当本次二维码对应的换票入库真正完成时才关闭弹窗
                if (ls.status === "success" && (!qrUuid || ls.uuid === qrUuid)) {
                    clearInterval(timer);
                    overlay.classList.remove("active");
                    showToast(ls.message || "登录成功", "success");
                    await refreshAccountStatus();
                    if (typeof window.refreshWereadAccountPill === "function") {
                        window.refreshWereadAccountPill();
                    }
                    return;
                }

                const status = ls.status || "scanning";
                const message = ls.message || "请使用微信读书 App 扫码登录";
                const progress = typeof ls.progress === "number" ? ls.progress : 0;

                // 更新弹窗内的状态提示和进度条
                if (stateText) {
                    stateText.textContent = message;
                }
                if (progressBox && progressBar) {
                    progressBox.style.display = "block";
                    progressBar.style.width = `${Math.max(0, Math.min(100, progress))}%`;
                }

                // 二维码过期或被取消，停止轮询
                if (status === "expired" || status === "failed") {
                    clearInterval(timer);
                    expired = true;
                }

                if (!overlay.classList.contains("active")) {
                    clearInterval(timer);
                }
            } catch (err) {
                // 忽略轮询错误，避免网络抖动影响体验
            }
        }, 1000);
    }

    /**
     * 主题切换：读取 localStorage 保存的主题偏好，并绑定切换按钮
     */
    function initTheme() {
        const savedTheme = localStorage.getItem("archive-theme");
        if (savedTheme === "dark") {
            document.documentElement.classList.add("dark-mode");
            document.body.classList.add("dark-mode");
        }

        const btn = document.getElementById("archive-theme-btn");
        if (btn) {
            btn.addEventListener("click", () => {
                const isDark = document.documentElement.classList.toggle("dark-mode");
                document.body.classList.toggle("dark-mode", isDark);
                localStorage.setItem("archive-theme", isDark ? "dark" : "light");
            });
        }
    }

    /**
     * 页面初始化
     */
    async function init() {
        initTheme();
        await refreshAccountStatus();
        bindAccountCard();
        if (window.Updater && typeof window.Updater.init === "function") {
            window.Updater.init();
        }

        // 如果路由模块存在，初始化路由
        if (typeof initRouter === "function") {
            initRouter();
        } else {
            // 兜底：如果 router.js 还没加载好，默认渲染公众号管理页
            if (typeof renderAccountsPage === "function") {
                renderAccountsPage();
            }
        }
    }

    // DOM 加载完成后执行
    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", init);
    } else {
        init();
    }

    // 把刷新函数暴露给路由/子页面调用
    window.refreshArchiveAccount = refreshAccountStatus;
})();
