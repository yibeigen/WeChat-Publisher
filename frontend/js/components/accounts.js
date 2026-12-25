/**
 * accounts.js
 * 公众号管理页面：搜索/添加公众号、展示已收藏公众号卡片
 */

(function () {
    "use strict";

    // 默认头像兜底
    const DEFAULT_LOGO = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Crect width='100' height='100' rx='2' fill='%2318181b'/%3E%3Crect x='25' y='25' width='50' height='50' rx='2' fill='none' stroke='%2371717a' stroke-width='6'/%3E%3Cpath d='M35 42h30M35 52h22M35 62h15' stroke='%23a1a1aa' stroke-width='4' stroke-linecap='round'/%3E%3C/svg%3E";

    /**
     * 渲染整个「公众号管理」页面
     */
    window.renderAccountsPage = function (container) {
        if (!container) container = document.getElementById("page-container");

        container.innerHTML = `
            <!-- 板块一：添加公众号建档（聚焦单一主路径，去除冗余历史导入入口） -->
            <div class="archive-section-card">
                <div style="display:flex;align-items:flex-start;justify-content:space-between;flex-wrap:wrap;gap:12px;margin-bottom:14px;">
                    <div>
                        <h2 class="archive-section-title">公众号档案库</h2>
                        <p class="archive-section-subtitle" style="margin-bottom:0;">
                            粘贴目标公众号任意一篇文章链接，自动识别官方头像与唯一标识建档；纯本地离线管理。
                        </p>
                    </div>
                    <a href="#link-download" class="archive-btn archive-btn-soft-accent archive-btn-sm" style="align-self:center;">
                        免建档直出单篇 / 合集 →
                    </a>
                </div>

                <!-- 主输入指令栏 -->
                <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;">
                    <input type="text" id="direct-acc-name" class="archive-input" placeholder="粘贴该公众号任意一篇文章链接（推荐 · 自动提取头像与 ID），或输入公众号名称" style="min-width:280px;flex:1;">
                    <input type="text" id="direct-acc-id" class="archive-input" placeholder="微信号 / fakeid（选填）" style="flex:0 0 185px;min-width:150px;">
                    <button id="direct-acc-btn" class="archive-btn archive-btn-accent" style="padding:0 20px;">解析并建档</button>
                </div>
                <div style="font-size:12px;line-height:1.6;color:var(--archive-text-muted);margin-top:8px;">
                    微信底层接口以 <code>__biz</code> 识别公众号：贴任意推文链接可精准解析真实 ID；建档后点击卡片「查看文章」即可用微信读书通道同步历史推文或按合集采集。
                </div>
                <div id="direct-acc-status" style="display:none;"></div>
            </div>

            <!-- 板块二：已归档 / 已收藏的公众号画廊 -->
            <div class="archive-section-card">
                <div style="display:flex;align-items:baseline;justify-content:space-between;flex-wrap:wrap;gap:8px;margin-bottom:16px;">
                    <div>
                        <h2 class="archive-section-title" style="margin-bottom:4px;">已收藏的公众号</h2>
                        <p class="archive-section-subtitle" style="margin-bottom:0;">点击「查看文章」进入同步、合集筛选与多格式出版导出</p>
                    </div>
                    <span id="accounts-total-pill" style="font-size:12px;font-weight:600;color:var(--archive-text-secondary);background:var(--archive-surface-subtle);padding:4px 11px;border-radius:999px;border:1px solid var(--archive-border);"></span>
                </div>
                <div id="account-list" class="archive-account-grid"></div>
            </div>
        `;

        bindDirectAdd();
        bindWechatCred();
        refreshWechatCredBadge();
        loadAccounts();
    };

    /**
     * 绑定直接建立归档档案事件（免微信读书）
     */
    function bindDirectAdd() {
        const directBtn = document.getElementById("direct-acc-btn");
        if (directBtn) {
            directBtn.addEventListener("click", async () => {
                const nameInput = document.getElementById("direct-acc-name");
                const idInput = document.getElementById("direct-acc-id");
                const statusEl = document.getElementById("direct-acc-status");
                const nickname = (nameInput?.value || "").trim();
                const fakeid = (idInput?.value || "").trim();
                if (!nickname && !fakeid) {
                    if (statusEl) {
                        statusEl.style.display = "block";
                        statusEl.innerHTML = `
                            <div class="tactical-status-box error">
                                <span class="tactical-tag error">[ALERT]</span> 请输入公众号名称或粘贴文章链接
                            </div>
                        `;
                    }
                    return;
                }
                directBtn.disabled = true;
                if (statusEl) {
                    statusEl.style.display = "block";
                    statusEl.innerHTML = `
                        <div class="tactical-status-box loading">
                            <span class="tactical-tag">[PARSING]</span> 正在解析公众号官方唯一标识 fakeid 与元数据...
                        </div>
                    `;
                }
                try {
                    const res = await fetch("/api/accounts/add-direct", {
                        method: "POST",
                        headers: { "Content-Type": "application/json" },
                        body: JSON.stringify({ nickname, fakeid })
                    });
                    const data = await res.json();
                    if (data.success) {
                        const accName = data.account?.name || data.nickname || nickname;
                        const realFid = data.account?.fakeid || data.fakeid || fakeid;
                        if (statusEl) {
                            statusEl.style.display = "block";
                            statusEl.innerHTML = `
                                <div class="tactical-status-box success">
                                    <div class="tactical-status-header">
                                        <span class="tactical-tag success">[STATUS // 档案建立成功]</span>
                                        <span class="tactical-time">${new Date().toLocaleTimeString()}</span>
                                    </div>
                                    <div class="tactical-status-content">
                                        已成功建立公众号 <strong>「${escapeHtml(accName)}」</strong> 本地直连归档
                                        ${realFid ? `<span class="tactical-chip">fakeid: ${escapeHtml(realFid)}</span>` : ''}
                                    </div>
                                    <div class="tactical-status-actions">
                                        <a href="#articles" class="archive-btn archive-btn-primary archive-btn-sm">[立即进入文章下载]</a>
                                        <button type="button" class="archive-btn archive-btn-secondary archive-btn-sm" onclick="document.getElementById('direct-acc-status').style.display='none'">[关闭提示]</button>
                                    </div>
                                </div>
                            `;
                        }
                        nameInput.value = "";
                        if (idInput) idInput.value = "";
                        loadAccounts();
                    } else {
                        if (statusEl) {
                            statusEl.style.display = "block";
                            statusEl.innerHTML = `
                                <div class="tactical-status-box error">
                                    <div class="tactical-status-header">
                                        <span class="tactical-tag error">[ERROR // 创建档案失败]</span>
                                        <button type="button" class="archive-btn archive-btn-secondary archive-btn-sm" style="padding:2px 8px;font-size:11px;" onclick="document.getElementById('direct-acc-status').style.display='none'">[关闭]</button>
                                    </div>
                                    <div class="tactical-status-content">${escapeHtml(data.error || "创建档案失败，请检查链接或网络")}</div>
                                </div>
                            `;
                        }
                    }
                } catch (e) {
                    if (statusEl) {
                        statusEl.style.display = "block";
                        statusEl.innerHTML = `
                            <div class="tactical-status-box error">
                                <span class="tactical-tag error">[ERROR]</span> 网络请求失败，请检查后端运行状态
                            </div>
                        `;
                    }
                } finally {
                    directBtn.disabled = false;
                }
            });
        }
    }

    /**
     * 绑定「获取微信凭证」按钮：点击打开凭证获取弹窗
     */
    function bindWechatCred() {
        const btn = document.getElementById("wechat-cred-btn");
        if (btn) btn.addEventListener("click", openWechatCredentialModal);

        const importBtn = document.getElementById("wechat-import-btn");
        if (importBtn) {
            importBtn.addEventListener("click", function () {
                if (window.openImportArticlesModal) {
                    window.openImportArticlesModal();
                }
            });
        }
    }

    /**
     * 绑定搜索框和按钮事件
     */
    function bindSearch() {
        const input = document.getElementById("account-search-input");
        const btn = document.getElementById("account-search-btn");

        // 输入框回车触发搜索
        input.addEventListener("keydown", function (e) {
            if (e.key === "Enter") handleSearch();
        });

        btn.addEventListener("click", handleSearch);
    }

    /**
     * 处理搜索/添加公众号
     */
    async function handleSearch() {
        const input = document.getElementById("account-search-input");
        const resultsEl = document.getElementById("account-search-results");
        const btn = document.getElementById("account-search-btn");
        const query = input.value.trim();

        if (!query) {
            showToast("请输入公众号名称", "warning");
            return;
        }

        // 当前后端搜索接口只支持公众号名称关键字，不支持直接解析文章链接
        // 如果用户粘贴的是 mp.weixin.qq.com 文章链接，给一个明确提示
        if (/mp\.weixin\.qq\.com/i.test(query)) {
            showToast("请直接输入公众号名称进行搜索，暂不支持文章链接自动识别", "warning");
            return;
        }

        // 先把按钮置为加载态
        const originalText = btn.textContent;
        btn.innerHTML = '<span class="archive-spin"></span> 搜索中...';
        btn.disabled = true;
        resultsEl.innerHTML = "";

        try {
            // 第一步：调用搜索接口获取候选结果
            const searchRes = await fetch("/api/accounts/search", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ keyword: query })
            });
            const searchData = await searchRes.json();

            // 后端出错时返回 error
            if (searchData.error) {
                showToast(searchData.error, "error");
                return;
            }

            if (!searchData.results || searchData.results.length === 0) {
                resultsEl.innerHTML = `<p style="color:#9ca3af;">未找到相关公众号</p>`;
                return;
            }

            // 如果只有一个精确命中，直接添加
            if (searchData.results.length === 1) {
                await addAccount(searchData.results[0]);
                return;
            }

            // 多个结果时展示候选列表，让用户选择
            renderSearchCandidates(searchData.results, resultsEl);
        } catch (err) {
            console.error("搜索公众号失败:", err);
            showToast("搜索失败，请检查后端服务", "error");
        } finally {
            btn.innerHTML = originalText;
            btn.disabled = false;
        }
    }

    /**
     * 渲染候选公众号列表
     */
    function renderSearchCandidates(candidates, container) {
        container.innerHTML = '<p style="margin-bottom:10px;color:#6b7280;">请选择要添加的公众号：</p>';
        const list = document.createElement("div");
        list.style.display = "flex";
        list.style.flexDirection = "column";
        list.style.gap = "10px";

        candidates.forEach(function (item) {
            const row = document.createElement("div");
            row.className = "archive-account-item";
            row.style.cursor = "pointer";
            row.innerHTML = `
                <img src="${item.round_head_img || item.image || DEFAULT_LOGO}" alt="" style="width:48px;height:48px;border-radius:10px;">
                <div class="archive-account-meta">
                    <p class="archive-account-item-title" style="margin:0 0 4px;">${escapeHtml(item.nickname || "未知")}</p>
                    <p class="archive-account-item-desc" style="margin:0;">${escapeHtml(item.alias || "")}</p>
                </div>
                <button class="archive-btn archive-btn-primary archive-btn-sm">添加</button>
            `;

            // 点击整行或按钮都添加
            row.addEventListener("click", function (e) {
                if (e.target.tagName === "BUTTON") return;
                addAccount(item);
            });
            row.querySelector("button").addEventListener("click", function () {
                addAccount(item);
            });

            list.appendChild(row);
        });

        container.appendChild(list);
    }

    /**
     * 添加公众号到收藏
     */
    async function addAccount(item) {
        try {
            // 后端添加接口是 POST /api/accounts
            const res = await fetch("/api/accounts", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                // 补齐字段名：后端期望 fakeid/nickname/round_head_img 等
                body: JSON.stringify({
                    fakeid: item.fakeid || item.fake_id,
                    bookId: item.bookId,
                    nickname: item.nickname,
                    alias: item.alias,
                    round_head_img: item.round_head_img || item.image,
                    signature: item.signature,
                    service_type: item.service_type
                })
            });
            const data = await res.json();

            if (data.error) {
                showToast(data.error, "error");
                return;
            }

            if (data.account) {
                showToast(data.message || "公众号添加成功", "success");
                document.getElementById("account-search-input").value = "";
                document.getElementById("account-search-results").innerHTML = "";
                await loadAccounts();
            } else {
                showToast(data.message || "添加失败", "error");
            }
        } catch (err) {
            console.error("添加公众号失败:", err);
            showToast("添加失败，请检查后端服务", "error");
        }
    }

    /**
     * 加载已收藏的公众号列表
     */
    async function loadAccounts() {
        const container = document.getElementById("account-list");
        container.innerHTML = '<div class="archive-empty"><div class="spinner"></div><p>加载中...</p></div>';

        try {
            // 后端真实接口是 GET /api/accounts，返回 { accounts: [...], total }
            const res = await fetch("/api/accounts");
            const data = await res.json();

            if (!data.accounts || data.accounts.length === 0) {
                container.innerHTML = `
                    <div class="archive-empty" style="grid-column:1/-1;">
                        <p>还没有收藏公众号</p>
                        <p style="font-size:13px;">在上方输入名称或粘贴文章链接即可添加</p>
                    </div>
                `;
                return;
            }

            container.innerHTML = "";
            const totalPill = document.getElementById("accounts-total-pill");
            if (totalPill) totalPill.textContent = `共 ${data.accounts.length} 个公众号`;
            data.accounts.forEach(function (account, idx) {
                const card = createAccountCard(account);
                card.style.animationDelay = `${Math.min(idx * 30, 240)}ms`;
                container.appendChild(card);
            });
        } catch (err) {
            console.error("加载公众号列表失败:", err);
            container.innerHTML = `
                <div class="archive-empty" style="grid-column:1/-1;">
                    <p>加载失败</p>
                    <p style="font-size:13px;">请确认后端服务已启动</p>
                </div>
            `;
        }
    }

    /**
     * 创建单个公众号卡片 DOM
     */
    function createAccountCard(account) {
        const card = document.createElement("div");
        card.className = "archive-account-item";
        // 后端字段名为 fakeid，不是 fake_id
        card.dataset.fakeId = account.fakeid;

        // 后端使用 round_head_img 字段保存公众号头像
        const logo = account.round_head_img || account.image || DEFAULT_LOGO;
        const subText = (account.signature && !account.signature.includes("从外部历史文章"))
            ? account.signature
            : "已建立本地档案";

        card.innerHTML = `
            <div class="archive-account-item-head">
                <img src="${logo}" alt="${escapeHtml(account.nickname)}" onerror="this.src='${DEFAULT_LOGO}'">
                <div class="archive-account-meta">
                    <p class="archive-account-item-title" title="${escapeHtml(account.nickname)}">${escapeHtml(account.nickname)}</p>
                    <p class="archive-account-item-desc" title="${escapeHtml(subText)}">
                        <span class="archive-status-dot"></span>
                        <span style="overflow:hidden;text-overflow:ellipsis;">${escapeHtml(subText)}</span>
                    </p>
                </div>
            </div>
            <div class="archive-account-actions">
                <button class="archive-btn archive-btn-primary archive-btn-sm btn-primary-grow btn-view-articles">查看文章 →</button>
                <button class="archive-icon-action btn-copy-rss" title="复制 RSS 订阅链接">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 11a9 9 0 0 1 9 9"/><path d="M4 4a16 16 0 0 1 16 16"/><circle cx="5" cy="19" r="1"/></svg>
                </button>
                <button class="archive-icon-action danger btn-delete-account" title="删除公众号">
                    <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6"/><path d="M10 11v6"/><path d="M14 11v6"/><path d="M9 6V4a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2"/></svg>
                </button>
            </div>
        `;

        // 导入历史文章
        const importBtn = card.querySelector(".btn-import-articles");
        if (importBtn) {
            importBtn.addEventListener("click", function () {
                if (window.openImportArticlesModal) {
                    window.openImportArticlesModal(account.fakeid, account.nickname);
                }
            });
        }

        // 查看文章：跳转到文章下载页，并带上 fakeid
        card.querySelector(".btn-view-articles").addEventListener("click", function () {
            window.location.hash = `articles?fake_id=${encodeURIComponent(account.fakeid)}`;
        });

        // 复制 RSS 链接
        card.querySelector(".btn-copy-rss").addEventListener("click", function () {
            const url = `${window.location.origin}/api/articles/rss/${encodeURIComponent(account.fakeid || "")}`;
            copyText(url, "RSS 链接已复制");
        });

        // 删除公众号
        card.querySelector(".btn-delete-account").addEventListener("click", function () {
            confirmDelete(account);
        });

        return card;
    }

    /**
     * 删除公众号确认（使用应用内模态弹窗，防止浏览器屏蔽原生 confirm）
     */
    function confirmDelete(account) {
        const accName = account.nickname || "目标公众号";
        Modal.open({
            title: "删除公众号确认",
            content: `
                <div style="font-size:13.5px;line-height:1.7;color:var(--archive-text);">
                    <p style="margin-bottom:12px;">确定要从收藏列表中删除公众号 <strong>「${escapeHtml(accName)}」</strong> 吗？</p>
                    <p style="font-size:12px;color:var(--archive-text-secondary);margin:0;">
                        系统将同时自动清理该公众号的本地文章列表归档索引。
                    </p>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary" onclick="Modal.close()">取消</button>
                <button id="modal-confirm-delete-action-btn" class="archive-btn archive-btn-primary" style="background:var(--archive-danger,#ef4444);border-color:var(--archive-danger,#ef4444);color:#fff;font-weight:700;">确认删除</button>
            `,
            onOpen: function () {
                const btn = document.getElementById("modal-confirm-delete-action-btn");
                if (!btn) return;
                btn.addEventListener("click", async function () {
                    btn.disabled = true;
                    btn.textContent = "正在删除...";
                    try {
                        const res = await fetch(`/api/accounts/${encodeURIComponent(account.fakeid)}`, {
                            method: "DELETE"
                        });
                        const data = await res.json().catch(() => ({}));
                        if (!res.ok && data.error) {
                            throw new Error(data.error);
                        }
                        Modal.close();
                        showToast(data.message || "已成功删除", "success");
                        loadAccounts();
                    } catch (err) {
                        showToast(err.message || "删除失败", "error");
                        btn.disabled = false;
                        btn.textContent = "确认删除";
                    }
                });
            }
        });
    }

    /**
     * 工具函数：复制文本到剪贴板
     */
    function copyText(text, successMsg) {
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(() => {
                showToast(successMsg, "success");
            }).catch(() => {
                fallbackCopy(text, successMsg);
            });
        } else {
            fallbackCopy(text, successMsg);
        }
    }

    /**
     * 复制文本兜底方案（兼容旧浏览器和 http 环境）
     */
    function fallbackCopy(text, successMsg) {
        const textarea = document.createElement("textarea");
        textarea.value = text;
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        document.body.appendChild(textarea);
        textarea.select();
        try {
            document.execCommand("copy");
            showToast(successMsg, "success");
        } catch (err) {
            showToast("复制失败", "error");
        }
        document.body.removeChild(textarea);
    }

    /**
     * 转义 HTML 特殊字符，防止 XSS
     */
    function escapeHtml(text) {
        if (text === null || text === undefined) return "";
        return String(text)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    /* ================= 微信客户端凭证（全量通道）================= */

    // 「获取微信凭证」弹窗的状态轮询定时器
    let wechatPollTimer = null;

    /** 统一的 JSON GET（accounts.js 其余处用裸 fetch，这里为凭证模块补两个小助手） */
    async function credFetchJSON(url, opts = {}) {
        const res = await fetch(url, opts);
        const data = await res.json().catch(() => ({}));
        return { ok: res.ok, status: res.status, data };
    }

    /** 统一的 JSON POST */
    function credPostJSON(url, body) {
        return credFetchJSON(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body)
        });
    }

    /**
     * 刷新「微信客户端通道」卡片上的状态徽章
     * 三种状态：已连接（显示剩余有效期）/ 限频冷却中（显示还需等待多久）/ 未连接
     */
    async function refreshWechatCredBadge() {
        const badge = document.getElementById("wechat-cred-badge");
        if (!badge) return;
        try {
            const { ok, data } = await credFetchJSON("/api/wechat/credential/info");
            if (!ok || !data) { badge.textContent = ""; return; }
            if (data.freq_control_wait > 0) {
                badge.textContent = `微信限频中，约 ${data.freq_control_wait} 秒后可重试`;
                badge.style.color = "var(--archive-warning)";
            } else if (data.available) {
                const mins = Math.max(1, Math.round(data.remaining_seconds / 60));
                badge.textContent = `已连接微信客户端（全量通道，凭证约剩 ${mins} 分钟）`;
                badge.style.color = "var(--archive-success)";
            } else {
                badge.textContent = "直连凭据待激活（在电脑微信中打开公众号主页即可自动握手）";
                badge.style.color = "var(--archive-text-secondary)";
            }
        } catch (err) {
            badge.textContent = "";
        }
    }

    /** 停止弹窗的状态轮询（弹窗关闭或捕获完成时调用，避免定时器泄漏） */
    function stopWechatPolling() {
        if (wechatPollTimer) {
            clearInterval(wechatPollTimer);
            wechatPollTimer = null;
        }
    }

    /**
     * 把后端嗅探状态渲染进弹窗
     * phase 取值：installing_ca 装证书 / listening 监听中 / captured 成功 / error 失败 / idle 已停止
     */
    function renderWechatSniffStatus(status) {
        const msgEl = document.getElementById("wc-msg");
        const progEl = document.getElementById("wc-progress");
        const startBtn = document.getElementById("wc-start-btn");
        const stopBtn = document.getElementById("wc-stop-btn");
        if (!msgEl) return;

        const phase = status.phase || "idle";
        msgEl.textContent = status.message || "";

        if (progEl) {
            if (phase === "listening") {
                progEl.style.display = "block";
                progEl.textContent = `剩余等待时间：${status.remaining_seconds} 秒`;
            } else {
                progEl.style.display = "none";
            }
        }

        const busy = (phase === "listening" || phase === "installing_ca");
        if (startBtn) startBtn.disabled = busy;
        if (stopBtn) stopBtn.disabled = !busy;

        if (phase === "captured") {
            stopWechatPolling();
            refreshWechatCredBadge();
            showToast("已成功连接微信客户端，现在可抓取公众号全量历史文章", "success");
            setTimeout(function () { Modal.close(true); }, 1200);
        } else if (phase === "error") {
            stopWechatPolling();
        }
    }

    /** 打开弹窗后启动轮询：每 1 秒拉一次状态，驱动倒计时与按钮刷新 */
    function startWechatPolling() {
        stopWechatPolling();
        wechatPollTimer = setInterval(async function () {
            try {
                const { ok, data } = await credFetchJSON("/api/wechat/credential/status");
                if (ok && data) renderWechatSniffStatus(data);
            } catch (err) {}
        }, 1000);
    }

    /** 点击「开始获取」：调用后端启动嗅探，并把返回的首帧状态立即渲染 */
    async function startWechatSniff() {
        const startBtn = document.getElementById("wc-start-btn");
        if (startBtn) startBtn.disabled = true;
        const msgEl = document.getElementById("wc-msg");
        if (msgEl) msgEl.textContent = "正在启动嗅探器…";
        try {
            const { ok, data } = await credPostJSON("/api/wechat/credential/start", { timeout: 120 });
            if (ok && data) renderWechatSniffStatus(data);
            else if (msgEl) msgEl.textContent = "启动失败，请重试";
        } catch (err) {
            if (msgEl) msgEl.textContent = "启动异常：" + (err.message || err);
            if (startBtn) startBtn.disabled = false;
        }
    }

    /** 点击「停止」/关窗时：调用后端停止嗅探并还原系统代理（保证网络立刻恢复） */
    async function stopWechatSniff() {
        try {
            const { data } = await credPostJSON("/api/wechat/credential/stop", {});
            if (data) renderWechatSniffStatus(data);
        } catch (err) {}
        refreshWechatCredBadge();
    }

    /**
     * 打开「获取微信凭证」弹窗
     * 统一委托给全局 MMTLS 原生协议直连同步向导（纯自研 Python 靶向嗅探，无需任何第三方驱动）
     */
    async function openWechatCredentialModal() {
        if (typeof window.openMmtlsGuideModal === "function") {
            window.openMmtlsGuideModal();
            return;
        }

        Modal.open({
            title: "全量历史文章直连采集向导 (纯自研纯本地闭环)",
            content: `
                <div style="font-size:13px;line-height:1.75;color:var(--archive-text-secondary);">
                    <p style="margin:0 0 10px;">
                        基于自研轻量靶向嗅探架构，实现公众号创号以来的<b>全量历史文章无损采集</b>。<b>100% 纯本地离线闭环，零外传、免扫码、零限频。</b>
                    </p>
                    <div style="background:var(--archive-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px;margin-bottom:12px;">
                        <div style="font-weight:700;color:var(--archive-text);margin-bottom:6px;font-family:ui-monospace,monospace;font-size:12.5px;">[执行流程] 纯自研 0 秒嗅探三步法：</div>
                        <ol style="margin:0 0 10px 18px;padding:0;font-size:12.5px;">
                            <li>点击下方「开始嗅探」，系统自动开启本地靶向代理与流量监听；</li>
                            <li>切到<b>电脑微信</b>，在搜索栏进入任意目标公众号，<b>点开任意一篇文章</b>；</li>
                            <li>系统将在 <b>0.1 秒内自动截获凭据</b>并立刻恢复系统网络环境，即可畅享全量归档！</li>
                        </ol>
                        <div id="wc-msg" style="min-height:20px;font-weight:600;color:var(--archive-text);margin-top:8px;">
                            点击下方按钮开始
                        </div>
                        <div id="wc-progress" style="display:none;margin-top:8px;font-size:12.5px;"></div>
                    </div>
                </div>
            `,
            footer: `
                <button id="wc-stop-btn" class="archive-btn archive-btn-secondary" disabled>停止嗅探</button>
                <button id="wc-start-btn" class="archive-btn archive-btn-primary">开始嗅探</button>
            `,
            onOpen: function () {
                const startBtn = document.getElementById("wc-start-btn");
                const stopBtn = document.getElementById("wc-stop-btn");
                if (startBtn) startBtn.addEventListener("click", startWechatSniff);
                if (stopBtn) stopBtn.addEventListener("click", stopWechatSniff);

                credFetchJSON("/api/wechat/credential/status").then(function (r) {
                    if (r.ok && r.data) renderWechatSniffStatus(r.data);
                }).catch(function () {});

                startWechatPolling();
            },
            onClose: function () {
                stopWechatPolling();
                credFetchJSON("/api/wechat/credential/status").then(function (r) {
                    const phase = r.ok && r.data ? r.data.phase : "";
                    if (phase === "listening" || phase === "installing_ca") {
                        stopWechatSniff();
                    }
                }).catch(function () {});
            }
        });
    }

    window.openWechatCredentialModal = openWechatCredentialModal;
})();
