/**
 * rss.js
 * RSS 订阅页面：统一管理已收藏公众号的 RSS Feed 链接
 */

(function () {
    "use strict";

    const DEFAULT_LOGO = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 100 100'%3E%3Crect width='100' height='100' rx='4' fill='%2318181b'/%3E%3Ccircle cx='30' cy='70' r='10' fill='%2310b981'/%3E%3Cpath d='M20 40a40 40 0 0 1 40 40M20 20a60 60 0 0 1 60 60' fill='none' stroke='%2371717a' stroke-width='8' stroke-linecap='round'/%3E%3C/svg%3E";

    /**
     * 渲染「RSS 订阅」页面
     */
    window.renderRssPage = function (container) {
        if (!container) container = document.getElementById("page-container");

        container.innerHTML = `
            <div class="archive-section-card">
                <h2 class="archive-section-title">RSS 订阅管理</h2>
                <p class="archive-section-subtitle">每个收藏的公众号都会自动生成 RSS Feed，复制下方链接到任意 RSS 阅读器即可订阅</p>
                <div id="rss-list" class="archive-account-grid"></div>
            </div>
        `;

        loadRssAccounts();
    };

    /**
     * 加载已收藏公众号并生成 RSS 链接卡片
     */
    async function loadRssAccounts() {
        const container = document.getElementById("rss-list");
        container.innerHTML = '<div class="archive-empty"><div class="spinner"></div><p>加载中...</p></div>';

        try {
            const res = await fetch("/api/accounts");
            const data = await res.json();

            if (!data.accounts || data.accounts.length === 0) {
                container.innerHTML = `
                    <div class="archive-empty" style="grid-column:1/-1;">
                        <p>还没有可订阅的公众号</p>
                        <button class="archive-btn archive-btn-primary" onclick="window.location.hash='accounts'">去添加公众号</button>
                    </div>
                `;
                return;
            }

            container.innerHTML = "";
            data.accounts.forEach(function (account) {
                container.appendChild(createRssCard(account));
            });
        } catch (err) {
            console.error("加载 RSS 列表失败:", err);
            container.innerHTML = `
                <div class="archive-empty" style="grid-column:1/-1;">
                    <p>加载失败</p>
                    <p style="font-size:13px;">请确认后端服务已启动</p>
                </div>
            `;
        }
    }

    /**
     * 创建单个 RSS 卡片
     */
    function createRssCard(account) {
        const encodedId = encodeURIComponent(account.fakeid || "");
        const feedUrl = `${window.location.origin}/api/articles/rss/${encodedId}`;
        const safeFeedUrl = escapeHtml(feedUrl);
        const safeLogo = escapeHtml(account.round_head_img || account.image || DEFAULT_LOGO);
        const card = document.createElement("div");
        card.className = "archive-account-item";

        card.innerHTML = `
            <div class="archive-account-item-head">
                <img src="${safeLogo}" alt="" onerror="this.src='${DEFAULT_LOGO}'">
                <div class="archive-account-meta">
                    <p class="archive-account-item-title" title="${escapeHtml(account.nickname)}">${escapeHtml(account.nickname)}</p>
                    <p class="archive-account-item-desc" style="font-family:ui-monospace,monospace;" title="${safeFeedUrl}">${safeFeedUrl}</p>
                </div>
            </div>
            <div class="archive-account-actions">
                <button class="archive-btn archive-btn-primary archive-btn-sm btn-primary-grow btn-copy-rss">复制订阅链接</button>
                <a class="archive-btn archive-btn-secondary archive-btn-sm" href="${safeFeedUrl}" target="_blank" rel="noopener noreferrer">预览</a>
            </div>
        `;

        card.querySelector(".btn-copy-rss").addEventListener("click", function () {
            copyText(feedUrl, "RSS 链接已复制");
        });

        return card;
    }

    /**
     * 复制文本到剪贴板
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

    function escapeHtml(text) {
        if (text === null || text === undefined) return "";
        return String(text)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }
})();
