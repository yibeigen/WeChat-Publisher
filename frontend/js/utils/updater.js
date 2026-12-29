/**
 * updater.js
 * GitHub Release 检查更新与弹窗下载组件
 */

(function () {
    "use strict";

    const DEFAULT_RELEASES_URL = "https://github.com/yibeigen/WeChat-Publisher/releases";
    const NOTIFIED_PREFIX = "wp_update_notified_";
    const SKIPPED_PREFIX = "wp_update_skipped_";

    let currentVersion = "";
    let latestInfo = null;
    let isChecking = false;
    let progressTimer = null;

    // 弹窗在 wechat-theme 下底色恒为白色，统一使用固定色值避免暗色模式对比度异常
    const TEXT_MAIN = "#1d1d1f";
    const TEXT_SUB = "#6b7280";
    const BORDER = "#e5e7eb";
    const BG_SOFT = "#f8fafc";

    function escapeHtml(text) {
        if (text === null || text === undefined) return "";
        return String(text)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    function formatBytes(bytes) {
        const n = Number(bytes) || 0;
        if (n <= 0) return "";
        if (n >= 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
        if (n >= 1024) return (n / 1024).toFixed(1) + " KB";
        return n + " B";
    }

    function stopProgressPolling() {
        if (progressTimer) {
            clearInterval(progressTimer);
            progressTimer = null;
        }
    }

    function updateHeaderButton(info) {
        const btn = document.getElementById("archive-update-btn");
        const dot = document.getElementById("archive-update-dot");
        const text = document.getElementById("archive-update-text");
        if (!btn) return;

        if (info && info.has_update && info.latest_version) {
            btn.title = `发现新版本 v${info.latest_version}（当前 v${info.current_version || currentVersion}），点击查看并更新`;
            btn.style.borderColor = "#f59e0b";
            if (dot) dot.style.display = "inline-block";
            if (text) text.textContent = `发现 v${info.latest_version}`;
        } else {
            btn.title = `检查 GitHub 更新${currentVersion ? `（当前 v${currentVersion}）` : ""}`;
            btn.style.borderColor = "";
            if (dot) dot.style.display = "none";
            if (text) text.textContent = "检查更新";
        }
    }

    function updateAboutVersionBadge() {
        const el = document.getElementById("about-current-version");
        if (el && currentVersion) {
            el.textContent = `v${currentVersion}`;
        }
        const statusEl = document.getElementById("about-update-status");
        if (!statusEl || !latestInfo) return;
        if (latestInfo.has_update) {
            statusEl.textContent = `发现新版本 v${latestInfo.latest_version}`;
            statusEl.style.color = "#d97706";
        } else if (!latestInfo.error) {
            statusEl.textContent = "已是最新版本";
            statusEl.style.color = "#10b981";
        }
    }

    function renderModal(info) {
        const curVer = info.current_version || currentVersion || "未知";
        const latVer = info.latest_version || curVer;
        const releaseUrl = info.release_url || info.releases_url || DEFAULT_RELEASES_URL;
        const downloadUrl = info.download_url || "";
        const assetName = info.asset_name || (downloadUrl ? downloadUrl.split("/").pop() : "");
        const assetSize = formatBytes(info.asset_size);
        const rawNotes = (info.release_notes || "").trim();
        const notesHtml = rawNotes
            ? escapeHtml(rawNotes)
            : "暂无更新说明，可前往 GitHub Release 页面查看详情。";
        const published = info.published_at ? String(info.published_at).slice(0, 10) : "";

        const hasUpdate = !!info.has_update;
        const isError = !!info.error;

        let statusBanner = "";
        if (isError) {
            statusBanner = `
                <div style="padding:10px 12px;border-radius:8px;background:#fef2f2;border:1px solid #fecaca;color:#b91c1c;font-size:13px;line-height:1.6;">
                    ${escapeHtml(info.error)}
                </div>`;
        } else if (hasUpdate) {
            statusBanner = `
                <div style="padding:10px 12px;border-radius:8px;background:#fffbeb;border:1px solid #fde68a;color:#92400e;font-size:13px;line-height:1.6;">
                    检测到 GitHub 新版本 <b>v${escapeHtml(latVer)}</b>${published ? `（发布于 ${escapeHtml(published)}）` : ""}，当前版本为 <b>v${escapeHtml(curVer)}</b>。
                </div>`;
        } else {
            statusBanner = `
                <div style="padding:10px 12px;border-radius:8px;background:#ecfdf5;border:1px solid #a7f3d0;color:#065f46;font-size:13px;line-height:1.6;">
                    当前已是最新版本 <b>v${escapeHtml(curVer)}</b>，无需更新。
                </div>`;
        }

        const isWindows = String(info.platform || "").toLowerCase() === "windows"
            || (!info.platform && /win/i.test(navigator.platform || ""));
        const isExe = /\.exe$/i.test(assetName);
        const isInstalled = !!info.is_installed;
        const assetLabel = isWindows
            ? (isExe ? "Windows 安装版（.exe，推荐优先下载）" : "Windows 便携版（.zip）")
            : "当前平台安装包";

        const assetRow = hasUpdate && assetName ? `
            <div style="margin-top:10px;padding:9px 12px;border-radius:8px;background:${BG_SOFT};border:1px solid ${BORDER};font-size:12.5px;color:${TEXT_SUB};line-height:1.6;">
                <div>${escapeHtml(assetLabel)}：<b style="color:${TEXT_MAIN};">${escapeHtml(assetName)}</b>${assetSize ? `（${escapeHtml(assetSize)}）` : ""}</div>
                ${isWindows && isExe && !isInstalled ? `<div style="margin-top:4px;color:#92400e;">提示：当前为绿色版，推荐改用 <b>Windows 安装版（.exe）</b> 方便以后直接双击升级；迁移时将原目录的 <code>data/</code> 复制到新安装目录即可保留数据。</div>` : ""}
                ${isWindows && !isExe ? `<div style="margin-top:4px;color:#92400e;">提示：如需更省心的升级体验，可点击「前往 GitHub ↗」优先下载带 <b>Windows / Setup</b> 的 <b>.exe 安装版</b>。</div>` : ""}
            </div>` : "";

        const notesSection = hasUpdate ? `
            <div style="margin-top:14px;">
                <div style="font-size:12.5px;font-weight:700;color:${TEXT_MAIN};margin-bottom:6px;">更新日志</div>
                <pre style="margin:0;padding:10px 12px;max-height:220px;overflow-y:auto;background:${BG_SOFT};border:1px solid ${BORDER};border-radius:8px;font-size:12.5px;line-height:1.6;color:${TEXT_MAIN};white-space:pre-wrap;word-break:break-word;font-family:inherit;">${notesHtml}</pre>
            </div>` : "";

        const doneTipText = isExe
            ? (isInstalled
                ? "下载完成！点击「立即安装更新」将启动 Windows 安装程序并自动覆盖升级（自动保留 data 数据目录）。"
                : "下载完成！点击「立即安装更新」按向导安装 Windows 安装版；如从绿色版迁移，记得把旧目录的 data/ 复制到新安装目录。")
            : "下载完成！点击「打开更新文件夹」手动解压或运行安装程序覆盖更新（升级时不会覆盖你的 data 数据目录）。";

        const progressSection = `
            <div id="updater-progress-box" style="display:none;margin-top:14px;">
                <div style="display:flex;justify-content:space-between;font-size:12.5px;color:${TEXT_SUB};margin-bottom:6px;">
                    <span id="updater-progress-text">正在下载更新包…</span>
                    <b id="updater-progress-pct" style="color:${TEXT_MAIN};">0%</b>
                </div>
                <div style="height:8px;border-radius:4px;background:${BORDER};overflow:hidden;">
                    <div id="updater-progress-bar" style="height:100%;width:0%;background:#2563eb;transition:width .25s ease;"></div>
                </div>
                <div id="updater-done-tip" style="display:none;margin-top:8px;font-size:12px;color:#065f46;line-height:1.6;">
                    ${escapeHtml(doneTipText)}
                </div>
            </div>`;

        const footerBtns = `
            ${hasUpdate ? `<button type="button" id="updater-skip-btn" class="archive-btn archive-btn-ghost archive-btn-sm" style="margin-right:auto;color:${TEXT_SUB};">跳过此版本</button>` : ""}
            <button type="button" class="archive-btn archive-btn-secondary archive-btn-sm" onclick="Modal.close()">稍后再说</button>
            <a href="${escapeHtml(releaseUrl)}" target="_blank" rel="noopener noreferrer"
               class="archive-btn archive-btn-secondary archive-btn-sm" style="text-decoration:none;">前往 GitHub ↗</a>
            ${hasUpdate && downloadUrl ? `<button type="button" id="updater-download-btn" class="archive-btn archive-btn-primary archive-btn-sm">${isExe ? "下载 Windows 安装版" : "下载更新包"}</button>` : ""}
            <button type="button" id="updater-open-folder-btn" class="archive-btn archive-btn-secondary archive-btn-sm" style="display:none;">打开更新文件夹</button>
            ${isExe ? `<button type="button" id="updater-install-btn" class="archive-btn archive-btn-primary archive-btn-sm" style="display:none;">立即安装更新</button>` : ""}
        `;

        Modal.open({
            title: hasUpdate ? `发现新版本 v${escapeHtml(latVer)}` : "检查更新",
            content: `
                <div style="color:${TEXT_MAIN};font-size:13px;">
                    ${statusBanner}
                    ${assetRow}
                    ${notesSection}
                    ${progressSection}
                </div>
            `,
            footer: footerBtns,
            onOpen: function () {
                const dlBtn = document.getElementById("updater-download-btn");
                const openBtn = document.getElementById("updater-open-folder-btn");
                const installBtn = document.getElementById("updater-install-btn");
                const skipBtn = document.getElementById("updater-skip-btn");

                if (skipBtn && hasUpdate && latVer) {
                    skipBtn.addEventListener("click", function () {
                        try { localStorage.setItem(SKIPPED_PREFIX + latVer, "1"); } catch (e) {}
                        Modal.close();
                        showToast(`已跳过 v${latVer} 启动提醒，仍可随时点击右上角「发现 v${latVer}」查看`, "info", 4000);
                    });
                }

                if (openBtn) {
                    openBtn.addEventListener("click", async function () {
                        try {
                            await fetch("/api/version/open-update-folder", { method: "POST" });
                        } catch (e) {
                            showToast("打开更新目录失败", "error");
                        }
                    });
                }

                if (installBtn) {
                    installBtn.addEventListener("click", async function () {
                        installBtn.disabled = true;
                        installBtn.textContent = "正在启动安装程序…";
                        try {
                            const res = await fetch("/api/version/launch-installer", { method: "POST" });
                            const d = await res.json().catch(() => ({}));
                            if (!res.ok || d.error) {
                                installBtn.disabled = false;
                                installBtn.textContent = "立即安装更新";
                                showToast(d.error || "启动安装包失败，请打开更新文件夹手动运行", "error");
                                return;
                            }
                            if (d.will_exit) {
                                installBtn.textContent = "已启动安装程序";
                                showToast("正在启动 Windows 安装程序，当前窗口即将自动关闭以完成升级…", "success", 5000);
                            } else {
                                installBtn.textContent = "安装程序已启动";
                                showToast("已打开 Windows 安装程序，请按向导完成安装", "success", 5000);
                            }
                        } catch (e) {
                            installBtn.disabled = false;
                            installBtn.textContent = "立即安装更新";
                            showToast("启动安装包失败，请打开更新文件夹手动运行", "error");
                        }
                    });
                }

                if (dlBtn && downloadUrl) {
                    dlBtn.addEventListener("click", function () {
                        startDownload(downloadUrl, isExe);
                    });
                }
            },
            onClose: stopProgressPolling,
        });
    }

    async function startDownload(url, isExe) {
        const dlBtn = document.getElementById("updater-download-btn");
        const openBtn = document.getElementById("updater-open-folder-btn");
        const installBtn = document.getElementById("updater-install-btn");
        const box = document.getElementById("updater-progress-box");
        const bar = document.getElementById("updater-progress-bar");
        const pctEl = document.getElementById("updater-progress-pct");
        const textEl = document.getElementById("updater-progress-text");
        const doneTip = document.getElementById("updater-done-tip");

        if (dlBtn) {
            dlBtn.disabled = true;
            dlBtn.textContent = "下载中…";
        }
        if (box) box.style.display = "block";
        if (doneTip) doneTip.style.display = "none";

        try {
            const res = await fetch("/api/version/download", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ url }),
            });
            const data = await res.json().catch(() => ({}));
            if (!res.ok || data.error) {
                if (textEl) textEl.textContent = data.error || "启动下载失败";
                if (dlBtn) {
                    dlBtn.disabled = false;
                    dlBtn.textContent = "重试下载";
                }
                showToast(data.error || "启动下载失败", "error");
                return;
            }
        } catch (e) {
            if (dlBtn) {
                dlBtn.disabled = false;
                dlBtn.textContent = "重试下载";
            }
            showToast("下载请求失败：" + (e.message || e), "error");
            return;
        }

        stopProgressPolling();
        progressTimer = setInterval(async function () {
            try {
                const res = await fetch("/api/version/download-progress");
                const st = await res.json().catch(() => ({}));
                const pct = Math.max(0, Math.min(100, Number(st.progress) || 0));
                if (bar) bar.style.width = `${pct}%`;
                if (pctEl) pctEl.textContent = `${pct}%`;

                if (st.status === "downloading") {
                    const got = formatBytes(st.downloaded);
                    const total = formatBytes(st.total_size);
                    if (textEl) textEl.textContent = total ? `正在下载 (${got} / ${total})…` : `正在下载 (${got || "准备中"})…`;
                } else if (st.status === "done") {
                    stopProgressPolling();
                    if (textEl) textEl.textContent = "更新包下载完成";
                    if (doneTip) doneTip.style.display = "block";
                    if (dlBtn) dlBtn.style.display = "none";
                    if (openBtn) {
                        openBtn.style.display = "";
                        if (!isExe) openBtn.className = "archive-btn archive-btn-primary archive-btn-sm";
                    }
                    if (installBtn && isExe) installBtn.style.display = "";
                    showToast(
                        isExe ? "Windows 安装版下载完成，点击「立即安装更新」开始安装" : "更新包下载完成，点击「打开更新文件夹」安装",
                        "success"
                    );
                } else if (st.status === "error") {
                    stopProgressPolling();
                    if (textEl) textEl.textContent = "下载失败：" + (st.error || "未知错误");
                    if (bar) bar.style.background = "#ef4444";
                    if (dlBtn) {
                        dlBtn.disabled = false;
                        dlBtn.textContent = "重试下载";
                    }
                    showToast("更新包下载失败：" + (st.error || "未知错误"), "error");
                }
            } catch (e) {
                // 单次轮询抖动忽略
            }
        }, 600);
    }

    async function loadCurrentVersion() {
        try {
            const res = await fetch("/api/version/info");
            const data = await res.json().catch(() => ({}));
            if (data && data.current_version) {
                currentVersion = data.current_version;
                updateHeaderButton(latestInfo);
                updateAboutVersionBadge();
            }
        } catch (e) {
            // 忽略
        }
    }

    async function check(manual) {
        if (isChecking) return latestInfo;
        isChecking = true;

        const textEl = document.getElementById("archive-update-text");
        const prevText = textEl ? textEl.textContent : "";
        if (manual && textEl) textEl.textContent = "检查中…";

        try {
            const url = manual ? "/api/version/check?force=1" : "/api/version/check";
            const res = await fetch(url);
            const data = await res.json().catch(() => ({}));
            latestInfo = data;
            if (data.current_version) currentVersion = data.current_version;

            updateHeaderButton(data);
            updateAboutVersionBadge();

            if (manual) {
                if (data.error) {
                    showToast(data.error, "warning", 5500);
                    renderModal(data);
                } else if (data.has_update) {
                    renderModal(data);
                } else {
                    showToast(`当前已是最新版本 v${data.current_version || currentVersion}`, "success", 3500);
                }
            } else if (data.has_update && data.latest_version) {
                const ver = String(data.latest_version);
                const notifiedKey = NOTIFIED_PREFIX + ver;
                const skippedKey = SKIPPED_PREFIX + ver;
                const skipped = (function () {
                    try { return !!localStorage.getItem(skippedKey); } catch (e) { return false; }
                })();

                // 启动自动检测到新版本：未跳过且本次会话未弹过 → 直接弹出更新提示窗口（不打断正在打开的其他弹窗）
                if (!skipped && !sessionStorage.getItem(notifiedKey)) {
                    sessionStorage.setItem(notifiedKey, "1");
                    const modalOpen = document.getElementById("modal-overlay")?.classList.contains("active")
                        || document.getElementById("login-modal-overlay")?.classList.contains("active");
                    if (!modalOpen && window.Modal && typeof window.Modal.open === "function") {
                        renderModal(data);
                    } else {
                        showToast(`发现 GitHub 新版本 v${ver}，点击右上角「发现 v${ver}」查看更新`, "info", 7000, "有新版本可用");
                    }
                }
            }
            return data;
        } catch (e) {
            if (manual) {
                const fallback = {
                    has_update: false,
                    current_version: currentVersion,
                    latest_version: currentVersion,
                    releases_url: DEFAULT_RELEASES_URL,
                    error: "无法连接本地更新接口：" + (e.message || e),
                };
                showToast(fallback.error, "error");
                renderModal(fallback);
            }
            return null;
        } finally {
            isChecking = false;
            if (manual && textEl && (!latestInfo || !latestInfo.has_update)) {
                textEl.textContent = prevText === "检查中…" ? "检查更新" : (prevText || "检查更新");
            }
        }
    }

    function bindHeaderButton() {
        const btn = document.getElementById("archive-update-btn");
        if (!btn || btn.dataset.bound === "1") return;
        btn.dataset.bound = "1";
        btn.addEventListener("click", function () {
            if (latestInfo && latestInfo.has_update) {
                renderModal(latestInfo);
            } else {
                check(true);
            }
        });
    }

    function init() {
        bindHeaderButton();
        loadCurrentVersion();
        // 启动后延迟 1.5 秒静默检查一次，避免抢占首屏加载
        setTimeout(function () { check(false); }, 1500);
    }

    window.Updater = {
        init,
        check,
        openModal: function () {
            if (latestInfo) renderModal(latestInfo);
            else check(true);
        },
        getCurrentVersion: function () { return currentVersion; },
        getLatestInfo: function () { return latestInfo; },
    };
})();
