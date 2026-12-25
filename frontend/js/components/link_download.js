/**
 * link_download.js
 * 微信公众号「链接下载」独立页面（免登录 · 单篇推文 / 合集链接直出）
 *
 * 交互与样式参考：
 *   - 顶部绿色边框导出说明卡（免登录单篇 + 合集链接 + 单篇自动探测所属合集）；
 *   - 模式切换胶囊（单篇推文链接 / 合集链接）+ 粘贴/清空快捷按钮 + 自动识别提示；
 *   - 确认弹窗内嵌「合集自动探测区」：贴单篇链接时自动探测所属合集，勾选即可合并导出整套合集；
 *   - 下方内联完整进度面板（五步阶段条 / 百分比 / 篇目看板 / 实时日志 / 合集与 ZIP 下载）。
 */

(function () {
    "use strict";

    let inputMode = "single"; // "single" | "album"
    let currentTaskId = null;
    let currentAccountName = "url_download";
    let pollTimer = null;
    let elapsedTimer = null;
    let taskStartTs = 0;
    let exportLogs = [];
    let lastLoggedCurrent = "";
    let lastLoggedCount = 0;
    let lastBundle = null;

    // 单篇探测合集结果缓存（key = 链接文本，避免反复点导出时重复请求）
    const albumScanCache = new Map();

    const PREFS_KEY = "wechat_publisher_link_dl_prefs";

    function loadPrefs() {
        try {
            return JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") || {};
        } catch (e) {
            return {};
        }
    }

    function savePrefs(patch) {
        try {
            const cur = loadPrefs();
            Object.assign(cur, patch || {});
            localStorage.setItem(PREFS_KEY, JSON.stringify(cur));
        } catch (e) { /* 静默跳过 */ }
    }

    function escapeHtml(s) {
        return String(s || "")
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#39;");
    }

    function showToast(msg, type) {
        if (window.Toast && typeof window.Toast.show === "function") {
            window.Toast.show(msg, type || "info");
        } else if (typeof window.showToast === "function") {
            window.showToast(msg, type || "info");
        }
    }

    async function postJSON(url, body) {
        const resp = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body || {})
        });
        const data = await resp.json().catch(() => ({}));
        return { ok: resp.ok, status: resp.status, data };
    }

    async function fetchJSON(url) {
        const resp = await fetch(url);
        const data = await resp.json().catch(() => ({}));
        return { ok: resp.ok, status: resp.status, data };
    }

    /** 识别输入类型：empty / album / single / name */
    function detectWechatInputType(text) {
        const t = (text || "").trim();
        if (!t) return "empty";
        if (/appmsgalbum|album_id=/i.test(t)) return "album";
        if (/https?:\/\/mp\.weixin\.qq\.com\//i.test(t)) return "single";
        if (/https?:\/\//i.test(t)) return "single";
        return "name";
    }

    function countWechatUrls(text) {
        const lines = (text || "").split(/\r?\n/).map(s => s.trim()).filter(Boolean);
        const found = [];
        lines.forEach(function (line) {
            const matches = line.match(/https?:\/\/mp\.weixin\.qq\.com\/[^\s'"<>]+/gi);
            if (matches) {
                matches.forEach(function (u) {
                    const clean = u.replace(/[\)\]\>，。、;；]+$/, "");
                    if (clean && !found.includes(clean)) found.push(clean);
                });
            } else if (/^https?:\/\//i.test(line)) {
                if (!found.includes(line)) found.push(line);
            }
        });
        return found;
    }

    function renderLinkDownloadPage(container) {
        // 清理上一次离开页面时可能残留的定时器
        stopPolling();

        const prefs = loadPrefs();
        const savedFormats = Array.isArray(prefs.formats) && prefs.formats.length ? prefs.formats : ["md", "docx"];
        const savedImageMode = prefs.imageMode || "thumbnail";
        const savedToLib = prefs.saveToLibrary !== false;
        // 单篇模式下的默认行为："direct" = 直接导出当前单篇（默认，绝不擅自展开合集）；"scan" = 先探测所属合集再勾选导出
        const savedSingleAction = prefs.singleAction === "scan" ? "scan" : "direct";

        container.innerHTML = `
            <style>
                .ld-guide-box {
                    padding: 16px 18px;
                    background: var(--archive-accent-soft);
                    border: 1px solid var(--archive-accent-border);
                    border-radius: 12px;
                    margin-bottom: 18px;
                }
                .ld-guide-title {
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    font-family: var(--archive-font-display);
                    font-weight: 700;
                    font-size: 15.5px;
                    color: var(--archive-text);
                    margin-bottom: 6px;
                }
                .ld-guide-desc {
                    font-size: 13px;
                    color: var(--archive-text-secondary);
                    line-height: 1.7;
                }
                .ld-head-row {
                    display: flex;
                    justify-content: space-between;
                    align-items: center;
                    flex-wrap: wrap;
                    gap: 8px;
                    margin-bottom: 12px;
                }
                .ld-head-title {
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    font-weight: 700;
                    font-size: 14.5px;
                    color: var(--archive-text);
                }
                .ld-quick-actions {
                    display: flex;
                    gap: 6px;
                    align-items: center;
                }
                .ld-mode-row {
                    display: flex;
                    gap: 8px;
                    align-items: center;
                    flex-wrap: wrap;
                    margin-bottom: 10px;
                }
                .wechat-mode-tab {
                    height: 34px;
                    padding: 0 15px;
                    font-size: 13px;
                    font-weight: 600;
                    border-radius: 999px;
                    border: 1px solid var(--archive-border-strong);
                    background: var(--archive-card-bg);
                    color: var(--archive-text-secondary);
                    cursor: pointer;
                    transition: all 0.16s ease;
                }
                .wechat-mode-tab:hover {
                    border-color: var(--archive-accent-border);
                    color: var(--archive-accent);
                }
                .wechat-mode-tab.active {
                    background: var(--archive-accent);
                    border-color: var(--archive-accent);
                    color: #ffffff;
                    box-shadow: 0 2px 8px -2px rgba(5, 150, 105, 0.45);
                }
                .ld-textarea {
                    width: 100%;
                    min-height: 124px;
                    padding: 13px 15px;
                    border: 1px solid var(--archive-border-strong);
                    border-radius: 11px;
                    background: var(--archive-surface-subtle);
                    color: var(--archive-text);
                    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                    font-size: 13px;
                    line-height: 1.65;
                    resize: vertical;
                    box-sizing: border-box;
                    outline: none;
                    transition: border-color 0.15s ease, box-shadow 0.15s ease, background-color 0.15s ease;
                }
                .ld-textarea:focus {
                    border-color: var(--archive-accent);
                    box-shadow: 0 0 0 3px var(--archive-accent-soft);
                    background: var(--archive-card-bg);
                }
                .ld-options-bar {
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    flex-wrap: wrap;
                    gap: 12px;
                    margin-top: 14px;
                    padding: 12px 14px;
                    border-radius: 11px;
                    background: var(--archive-surface-subtle);
                    border: 1px solid var(--archive-border);
                }
                .ld-fmt-group {
                    display: flex;
                    align-items: center;
                    gap: 8px;
                    flex-wrap: wrap;
                }
                .ld-fmt-chip {
                    display: inline-flex;
                    align-items: center;
                    padding: 5px 12px;
                    border-radius: 999px;
                    font-size: 12px;
                    font-weight: 600;
                    border: 1px solid var(--archive-border-strong);
                    background: var(--archive-card-bg);
                    color: var(--archive-text-secondary);
                    cursor: pointer;
                    user-select: none;
                    transition: all 0.14s ease;
                }
                .ld-fmt-chip:hover {
                    border-color: var(--archive-accent-border);
                    color: var(--archive-accent);
                }
                .ld-fmt-chip.active {
                    background: var(--archive-accent);
                    border-color: var(--archive-accent);
                    color: #ffffff;
                    box-shadow: 0 2px 6px -2px rgba(5, 150, 105, 0.45);
                }
                .ld-cta-row {
                    display: flex;
                    align-items: center;
                    justify-content: space-between;
                    flex-wrap: wrap;
                    gap: 12px;
                    margin-top: 14px;
                }
                .ld-primary-btn {
                    background: linear-gradient(135deg, #10b981, #059669) !important;
                    border-color: #059669 !important;
                    color: #ffffff !important;
                    font-weight: 700;
                    padding: 9px 22px;
                    font-size: 14px;
                    border-radius: 8px;
                }
                .ld-primary-btn:hover {
                    filter: brightness(1.06);
                }
                .ld-primary-btn:disabled {
                    opacity: 0.6;
                    cursor: not-allowed;
                }
                .ld-steps {
                    display: flex;
                    align-items: center;
                    gap: 6px;
                    flex-wrap: wrap;
                    margin: 12px 0;
                    font-size: 12px;
                }
                .ld-step {
                    display: inline-flex;
                    align-items: center;
                    gap: 5px;
                    padding: 3px 9px;
                    border-radius: 999px;
                    background: var(--archive-bg);
                    color: var(--archive-text-secondary);
                    border: 1px solid var(--archive-border);
                }
                .ld-step.active {
                    background: rgba(16, 185, 129, 0.12);
                    border-color: #10b981;
                    color: #059669;
                    font-weight: 700;
                }
                .ld-step.done {
                    background: rgba(5, 150, 105, 0.12);
                    border-color: rgba(5, 150, 105, 0.35);
                    color: var(--archive-success);
                }
                .ld-bar-track {
                    height: 8px;
                    border-radius: 999px;
                    background: var(--archive-bg);
                    border: 1px solid var(--archive-border);
                    overflow: hidden;
                    margin: 8px 0 12px;
                }
                .ld-bar-fill {
                    height: 100%;
                    width: 0%;
                    background: linear-gradient(90deg, #10b981, #059669);
                    transition: width 0.25s ease;
                }
                .ld-board {
                    display: flex;
                    flex-wrap: wrap;
                    gap: 6px;
                    max-height: 150px;
                    overflow-y: auto;
                    padding: 8px;
                    border-radius: 6px;
                    background: var(--archive-bg);
                    border: 1px solid var(--archive-border);
                    margin-bottom: 10px;
                }
                .ld-board-chip {
                    padding: 2px 8px;
                    border-radius: 4px;
                    font-size: 11.5px;
                    max-width: 240px;
                    overflow: hidden;
                    text-overflow: ellipsis;
                    white-space: nowrap;
                }
                .ld-board-chip.ok {
                    background: rgba(16, 185, 129, 0.14);
                    color: #059669;
                    border: 1px solid rgba(16, 185, 129, 0.3);
                }
                .ld-board-chip.fail {
                    background: rgba(239, 68, 68, 0.12);
                    color: #dc2626;
                    border: 1px solid rgba(239, 68, 68, 0.3);
                }
                .ld-log {
                    background: #0f172a;
                    color: #cbd5e1;
                    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
                    font-size: 11.5px;
                    line-height: 1.6;
                    padding: 10px 12px;
                    border-radius: 6px;
                    max-height: 150px;
                    overflow-y: auto;
                    white-space: pre-wrap;
                    word-break: break-all;
                }
                .ld-done-links {
                    display: flex;
                    flex-wrap: wrap;
                    gap: 8px;
                    margin-top: 8px;
                }
            </style>

            <div class="archive-section-card">
                <div class="ld-guide-box">
                    <div class="ld-guide-title">
                        <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#10b981" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"></path></svg>
                        <span>微信公众号免登录链接下载说明</span>
                    </div>
                    <div class="ld-guide-desc">
                        无需登录微信读书或建档公众号：<b>单篇推文模式</b>默认直接导出所贴单篇（回车换行可添加多篇）；如想按文章找同专题，可切换下方「先探测所属合集」或点击「探测所属合集」按钮。
                        切换到<b>合集链接模式</b>则直接粘贴公众号合集/专辑页链接，全自动翻页拉取全部文章并导出为 Word / PDF / Markdown / HTML / 合集包（合集 ≠ 号主全部历史文章）。
                    </div>
                </div>

                <div class="ld-head-row">
                    <div class="ld-head-title">
                        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"></path><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"></path></svg>
                        <span>粘贴微信文章链接（单篇推文 / 合集链接，单篇可自动探测所属合集）</span>
                    </div>
                    <div class="ld-quick-actions">
                        <button type="button" id="ld-paste-btn" class="archive-btn archive-btn-secondary archive-btn-sm" title="从剪贴板快速粘贴"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect width="8" height="4" x="8" y="2" rx="1" ry="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2"/></svg>粘贴</button>
                        <button type="button" id="ld-clear-btn" class="archive-btn archive-btn-secondary archive-btn-sm" title="清空输入框"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M18 6 6 18"/><path d="m6 6 12 12"/></svg>清空</button>
                    </div>
                </div>

                <!-- 模式切换胶囊（线性 SVG 图标） -->
                <div class="ld-mode-row">
                    <button type="button" id="ld-tab-single" class="wechat-mode-tab active" style="display:inline-flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="16" y1="13" x2="8" y2="13"/><line x1="16" y1="17" x2="8" y2="17"/></svg>单篇推文链接</button>
                    <button type="button" id="ld-tab-album" class="wechat-mode-tab" style="display:inline-flex;align-items:center;gap:6px;"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/></svg>合集链接</button>
                    <span id="ld-mode-hint" style="font-size:12.5px;color:var(--archive-text-secondary);">粘贴单篇推文链接，每行一条；确认时可自动探测所属合集合并导出</span>
                </div>

                <textarea id="ld-main-input" class="ld-textarea" placeholder="【单篇推文模式】粘贴微信推文链接，每行一条；写一条按回车换行，可连续添加多篇&#10;确认导出时会自动探测文章所属的合集，可勾选合并导出&#10;示例：&#10;https://mp.weixin.qq.com/s/xxxxxxxxx"></textarea>

                <!-- 单篇模式专属选项：明确让用户决定直接导出单篇，还是先探测所属合集 -->
                <div id="ld-single-action-row" style="display:flex;align-items:center;gap:14px;flex-wrap:wrap;margin-top:12px;padding:10px 14px;border-radius:10px;background:var(--archive-surface-subtle);border:1px solid var(--archive-border);font-size:12.5px;">
                    <span style="font-weight:700;color:var(--archive-text);">单篇导出方式：</span>
                    <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;color:var(--archive-text);">
                        <input type="radio" name="ld-single-action" value="direct" ${savedSingleAction === "direct" ? "checked" : ""} style="accent-color:var(--archive-accent);">
                        <span>直接导出当前粘贴的单篇推文</span>
                    </label>
                    <label style="display:inline-flex;align-items:center;gap:6px;cursor:pointer;color:var(--archive-text);">
                        <input type="radio" name="ld-single-action" value="scan" ${savedSingleAction === "scan" ? "checked" : ""} style="accent-color:var(--archive-accent);">
                        <span>先探测所属公众号合集，勾选后再导出</span>
                    </label>
                </div>

                <!-- 导出格式与配图设置 -->
                <div class="ld-options-bar">
                    <div class="ld-fmt-group">
                        <span style="font-size:13px;font-weight:600;color:var(--archive-text);">导出格式：</span>
                        <div id="ld-format-chips" style="display:flex;gap:6px;flex-wrap:wrap;">
                            <span class="ld-fmt-chip ${savedFormats.includes("md") ? "active" : ""}" data-fmt="md">Markdown</span>
                            <span class="ld-fmt-chip ${savedFormats.includes("docx") ? "active" : ""}" data-fmt="docx">Word</span>
                            <span class="ld-fmt-chip ${savedFormats.includes("html") ? "active" : ""}" data-fmt="html">HTML</span>
                            <span class="ld-fmt-chip ${savedFormats.includes("pdf") ? "active" : ""}" data-fmt="pdf">PDF</span>
                            <span class="ld-fmt-chip ${savedFormats.includes("txt") ? "active" : ""}" data-fmt="txt">纯文本</span>
                        </div>
                    </div>
                    <div class="ld-fmt-group">
                        <span style="font-size:13px;font-weight:600;color:var(--archive-text);">配图模式：</span>
                        <select id="ld-image-mode" class="archive-input archive-input-sm">
                            <option value="thumbnail" ${savedImageMode === "thumbnail" ? "selected" : ""}>缩略图（体积小、速度快）</option>
                            <option value="original" ${savedImageMode === "original" ? "selected" : ""}>原图（保留原始画质）</option>
                            <option value="none" ${savedImageMode === "none" ? "selected" : ""}>无图（纯文字最快）</option>
                        </select>
                    </div>
                </div>

                <!-- 底部操作栏 -->
                <div class="ld-cta-row">
                    <label style="display:inline-flex;align-items:center;gap:7px;font-size:12.5px;color:var(--archive-text-secondary);cursor:pointer;">
                        <input type="checkbox" id="ld-save-to-library" ${savedToLib ? "checked" : ""}>
                        <span>合集文章同时存入「文章下载」列表（便于按合集筛选与二次导出）</span>
                    </label>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;">
                        <button type="button" id="ld-scan-only-btn" class="archive-btn archive-btn-secondary"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>探测所属合集</button>
                        <button type="button" id="ld-start-btn" class="archive-btn ld-primary-btn">开始下载导出</button>
                    </div>
                </div>
            </div>

            <!-- 实时导出进度与下载结果卡（任务启动后展开） -->
            <div id="ld-task-card" class="archive-section-card" style="display:none;">
                <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;font-weight:700;font-size:15px;">
                        <span id="ld-task-status">正在解析并导出…</span>
                        <span id="ld-task-timer" style="font-size:12px;font-weight:600;color:var(--archive-text-secondary);padding:2px 8px;border-radius:999px;background:var(--archive-bg);border:1px solid var(--archive-border);">00:00</span>
                    </div>
                    <div style="display:flex;gap:8px;">
                        <button type="button" id="ld-cancel-btn" class="archive-btn archive-btn-danger archive-btn-sm">终止任务</button>
                    </div>
                </div>

                <div id="ld-steps" class="ld-steps"></div>

                <div style="display:flex;justify-content:space-between;align-items:center;font-size:13px;">
                    <span id="ld-task-current" style="color:var(--archive-text-secondary);">正在准备…</span>
                    <b id="ld-task-percent" style="color:#059669;">0%</b>
                </div>
                <div class="ld-bar-track"><div id="ld-task-bar" class="ld-bar-fill"></div></div>

                <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--archive-text-secondary);margin-bottom:6px;">
                    <span>下载篇目进度</span>
                    <b id="ld-board-count">0 / 0</b>
                </div>
                <div id="ld-board" class="ld-board"></div>

                <div style="display:flex;justify-content:space-between;align-items:center;font-size:12px;color:var(--archive-text-secondary);margin-bottom:6px;">
                    <span>实时执行日志</span>
                    <button type="button" id="ld-clear-log-btn" class="archive-btn archive-btn-secondary archive-btn-sm" style="padding:2px 8px;font-size:11px;">清空日志</button>
                </div>
                <div id="ld-log" class="ld-log"></div>

                <div id="ld-done-actions" style="display:none;margin-top:14px;padding-top:14px;border-top:1px solid var(--archive-border);">
                    <div id="ld-collection-wrap" style="display:none;margin-bottom:12px;">
                        <div style="font-size:12.5px;font-weight:700;color:var(--archive-text);margin-bottom:4px;">合并合集文件（全部文章合成一份，图片已内嵌）</div>
                        <div id="ld-collection-grid" class="ld-done-links"></div>
                    </div>
                    <div id="ld-bundle-wrap" style="display:none;margin-bottom:12px;">
                        <div style="font-size:12.5px;font-weight:700;color:var(--archive-text);margin-bottom:4px;">分篇独立文章 / 整包 ZIP 下载</div>
                        <div id="ld-bundle-grid" class="ld-done-links"></div>
                    </div>
                    <button type="button" id="ld-open-folder-btn" class="archive-btn archive-btn-primary archive-btn-sm"><svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M22 19a2 2 0 0 1-2 2H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h5l2 3h9a2 2 0 0 1 2 2z"/></svg>打开下载文件夹</button>
                </div>
            </div>
        `;

        bindEvents();
        switchInputMode("single");
    }

    function switchInputMode(mode) {
        inputMode = mode === "album" ? "album" : "single";
        const tabSingle = document.getElementById("ld-tab-single");
        const tabAlbum = document.getElementById("ld-tab-album");
        const input = document.getElementById("ld-main-input");
        const singleActionRow = document.getElementById("ld-single-action-row");
        if (tabSingle) tabSingle.classList.toggle("active", inputMode === "single");
        if (tabAlbum) tabAlbum.classList.toggle("active", inputMode === "album");
        if (singleActionRow) singleActionRow.style.display = inputMode === "single" ? "flex" : "none";
        if (input) {
            input.placeholder = inputMode === "album"
                ? "【合集模式】粘贴微信合集/专辑页链接（可多行粘贴多个合集），自动翻页获取全部文章\n获取方式：微信里打开任意合集 → 右上角「…」→ 复制链接\n示例：\nhttps://mp.weixin.qq.com/mp/appmsgalbum?__biz=xxx&action=getalbum&album_id=xxxxxxxxx"
                : "【单篇推文模式】粘贴微信推文链接，每行一条；写一条按回车换行，可连续添加多篇\n确认导出时会自动探测文章所属的合集，可勾选合并导出\n示例：\nhttps://mp.weixin.qq.com/s/xxxxxxxxx";
        }
        updateModeHint();
    }

    function updateModeHint(detectedOverride) {
        const hint = document.getElementById("ld-mode-hint");
        const input = document.getElementById("ld-main-input");
        if (!hint || !input) return;
        const val = (input.value || "").trim();
        const d = detectedOverride || detectWechatInputType(val);
        if (d === "empty") {
            hint.textContent = inputMode === "album"
                ? "粘贴合集/专辑页链接，自动翻页获取合集中全部文章"
                : "粘贴单篇推文链接，每行一条；确认时可自动探测所属合集合并导出";
            hint.style.color = "var(--archive-text-secondary)";
        } else if (d === "name") {
            hint.textContent = "请输入有效的微信公众号推文或合集链接（以 https://mp.weixin.qq.com/ 开头）";
            hint.style.color = "#ef4444";
        } else {
            const urls = countWechatUrls(val);
            if (d === "album") {
                hint.textContent = `已识别为合集链接（共 ${urls.length} 条），将自动翻页拉取全部文章`;
            } else {
                hint.textContent = `已识别为单篇推文链接（共 ${urls.length} 条），导出前可自动探测所属合集`;
            }
            hint.style.color = "#059669";
        }
    }

    function getSelectedFormats() {
        return [...document.querySelectorAll("#ld-format-chips .ld-fmt-chip.active")].map(el => el.dataset.fmt);
    }

    function bindEvents() {
        const input = document.getElementById("ld-main-input");
        document.getElementById("ld-tab-single").addEventListener("click", () => switchInputMode("single"));
        document.getElementById("ld-tab-album").addEventListener("click", () => switchInputMode("album"));

        input.addEventListener("input", function () {
            const detected = detectWechatInputType(input.value);
            if ((detected === "album" || detected === "single") && detected !== inputMode) {
                switchInputMode(detected);
            }
            updateModeHint(detected);
        });

        document.getElementById("ld-paste-btn").addEventListener("click", async function () {
            try {
                const text = await navigator.clipboard.readText();
                if (!text) { showToast("剪贴板为空", "warning"); return; }
                input.value = input.value.trim() ? (input.value.trim() + "\n" + text.trim()) : text.trim();
                input.dispatchEvent(new Event("input"));
                showToast("已从剪贴板粘贴", "success");
            } catch (e) {
                showToast("浏览器限制读取剪贴板，请直接在输入框按 Ctrl+V 粘贴", "info");
                input.focus();
            }
        });

        document.getElementById("ld-clear-btn").addEventListener("click", function () {
            input.value = "";
            updateModeHint("empty");
            input.focus();
        });

        document.getElementById("ld-format-chips").addEventListener("click", function (e) {
            const chip = e.target.closest(".ld-fmt-chip");
            if (!chip) return;
            chip.classList.toggle("active");
            savePrefs({ formats: getSelectedFormats() });
        });

        document.getElementById("ld-image-mode").addEventListener("change", function (e) {
            savePrefs({ imageMode: e.target.value });
        });

        document.getElementById("ld-save-to-library").addEventListener("change", function (e) {
            savePrefs({ saveToLibrary: e.target.checked });
        });

        document.querySelectorAll('input[name="ld-single-action"]').forEach(function (radio) {
            radio.addEventListener("change", function (e) {
                if (e.target.checked) savePrefs({ singleAction: e.target.value });
            });
        });

        document.getElementById("ld-scan-only-btn").addEventListener("click", function () {
            handleStartClick(true);
        });

        document.getElementById("ld-start-btn").addEventListener("click", function () {
            handleStartClick(false);
        });

        document.getElementById("ld-cancel-btn").addEventListener("click", function () {
            if (!pollTimer) {
                document.getElementById("ld-task-card").style.display = "none";
                return;
            }
            if (!currentTaskId) return;
            postJSON(`/api/articles/download-cancel/${currentTaskId}`, {})
                .then(() => showToast("正在停止下载任务", "info"))
                .catch(() => showToast("停止失败", "error"));
        });

        document.getElementById("ld-clear-log-btn").addEventListener("click", function () {
            exportLogs = [];
            renderLog();
        });

        document.getElementById("ld-open-folder-btn").addEventListener("click", function () {
            postJSON("/api/articles/open-folder", { account: currentAccountName })
                .then(({ ok, data }) => {
                    if (!ok) showToast((data && data.error) || "打开文件夹失败", "error");
                });
        });
    }

    async function handleStartClick(scanOnly) {
        if (window.License && !window.License.isActivated()) {
            window.License.openModal(() => handleStartClick(scanOnly));
            return;
        }
        if (pollTimer) {
            showToast("当前已有链接下载任务正在进行中，请稍候", "warning");
            return;
        }

        const raw = (document.getElementById("ld-main-input").value || "").trim();
        if (!raw) {
            showToast("请先粘贴微信公众号推文链接或合集链接", "warning");
            return;
        }
        const detected = detectWechatInputType(raw);
        if (detected === "name") {
            showToast("请粘贴有效的微信推文或合集链接（以 https://mp.weixin.qq.com/ 开头）", "warning");
            return;
        }
        const urls = countWechatUrls(raw);
        if (!urls.length) {
            showToast("未检测到有效链接", "warning");
            return;
        }

        const formats = getSelectedFormats();
        if (!scanOnly && !formats.length) {
            showToast("请至少选择一种导出格式", "warning");
            return;
        }

        // 1. 合集链接且非“仅探测” → 直接启动合集下载
        if (detected === "album" && !scanOnly) {
            await launchDownload(urls, formats);
            return;
        }

        // 2. 单篇推文模式：严格尊重用户选择的「直接导出单篇」vs「先探测所属合集」
        const selectedSingleAction = (document.querySelector('input[name="ld-single-action"]:checked') || {}).value || "direct";
        if (!scanOnly && selectedSingleAction === "direct") {
            await launchDownload(urls, formats);
            return;
        }

        // 3. 明确选择“先探测所属合集”或点击「探测所属合集」：打开探测弹窗让用户自主勾选
        openConfirmWithAlbumScan(urls, formats, detected, scanOnly);
    }

    function openConfirmWithAlbumScan(urls, formats, detected, scanOnly) {
        const FMT_NAMES = { md: "Markdown", docx: "Word", html: "HTML", pdf: "PDF", txt: "纯文本" };
        const IMG_NAMES = { thumbnail: "缩略图", original: "原图", none: "无图" };
        const imgMode = document.getElementById("ld-image-mode").value;
        const fmtText = formats.map(f => FMT_NAMES[f] || f.toUpperCase()).join(" / ") || "（仅探测）";

        Modal.open({
            title: scanOnly ? "探测文章所属公众号合集" : "确认导出任务",
            content: `
                <div style="font-size:13px;line-height:1.75;color:var(--archive-text-secondary);">
                    <div style="background:var(--archive-bg);border:1px solid var(--archive-border);border-radius:8px;padding:12px 14px;margin-bottom:12px;">
                        <div><b style="color:var(--archive-text);">目标链接：</b>共 ${urls.length} 条（${detected === "album" ? "合集链接" : "单篇推文链接"}）</div>
                        ${scanOnly ? "" : `<div><b style="color:var(--archive-text);">导出格式：</b>${escapeHtml(fmtText)}</div>
                        <div><b style="color:var(--archive-text);">配图模式：</b>${escapeHtml(IMG_NAMES[imgMode] || imgMode)}</div>`}
                    </div>

                    <!-- 自动探测合集结果区（对齐下载各个平台 wechatAlbumScanBox 交互） -->
                    <div id="ld-album-scan-box" style="padding:12px 14px;background:var(--archive-bg);border:1.5px solid rgba(16,185,129,0.45);border-radius:8px;">
                        <div id="ld-album-scan-spinner" style="color:#059669;font-weight:600;">正在自动探测该文章所属的公众号合集…</div>
                        <div id="ld-album-scan-empty" style="display:none;color:var(--archive-text-secondary);">未检测到该文章挂载的公众号合集，可点击下方「仅导出当前单篇」直接导出。</div>
                        <div id="ld-album-scan-result" style="display:none;">
                            <div id="ld-album-scan-title" style="font-weight:700;color:var(--archive-text);margin-bottom:8px;"></div>
                            <div id="ld-album-scan-list" style="display:flex;flex-direction:column;gap:6px;max-height:190px;overflow-y:auto;"></div>
                            <div style="margin-top:8px;font-size:11.5px;color:var(--archive-text-secondary);">
                                提示：合集为公众号部分专题，≠ 号主全部历史文章。若只想下载当前篇，请点下方「仅导出当前单篇」。
                            </div>
                        </div>
                    </div>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary" onclick="Modal.close()">取消</button>
                <button id="ld-confirm-single-btn" class="archive-btn archive-btn-secondary">仅导出当前单篇 (${urls.length})</button>
                <button id="ld-confirm-go-btn" class="archive-btn ld-primary-btn" disabled>导出所选合集</button>
            `,
            onOpen: function () {
                const singleOnlyBtn = document.getElementById("ld-confirm-single-btn");
                if (singleOnlyBtn) {
                    singleOnlyBtn.addEventListener("click", async function () {
                        const finalFmts = getSelectedFormats();
                        if (!finalFmts.length) {
                            showToast("请至少选择一种导出格式", "warning");
                            return;
                        }
                        Modal.close();
                        await launchDownload(urls, finalFmts);
                    });
                }

                const goBtn = document.getElementById("ld-confirm-go-btn");
                goBtn.addEventListener("click", async function () {
                    const checkedAlbums = [...document.querySelectorAll(".ld-album-check:checked")]
                        .map(el => el.dataset.url)
                        .filter(Boolean);
                    const finalFmts = getSelectedFormats();
                    if (!finalFmts.length) {
                        showToast("请至少选择一种导出格式", "warning");
                        return;
                    }
                    if (!checkedAlbums.length) {
                        showToast("请先勾选至少一个合集，或点「仅导出当前单篇」", "warning");
                        return;
                    }
                    const inputEl = document.getElementById("ld-main-input");
                    if (inputEl) inputEl.value = checkedAlbums.join("\n");
                    switchInputMode("album");
                    Modal.close();
                    await launchDownload(checkedAlbums, finalFmts);
                });

                // 异步拉取合集探测结果（不阻塞用户直接点“仅导出当前单篇”）
                runAlbumScan(urls.join("\n"));
            }
        });
    }

    function renderAlbumScanResult(albums) {
        const spinner = document.getElementById("ld-album-scan-spinner");
        const empty = document.getElementById("ld-album-scan-empty");
        const result = document.getElementById("ld-album-scan-result");
        const titleEl = document.getElementById("ld-album-scan-title");
        const listEl = document.getElementById("ld-album-scan-list");
        if (spinner) spinner.style.display = "none";

        const goBtn = document.getElementById("ld-confirm-go-btn");
        if (!albums || !albums.length) {
            if (empty) empty.style.display = "block";
            if (result) result.style.display = "none";
            if (goBtn) goBtn.disabled = true;
            return;
        }
        if (goBtn) goBtn.disabled = false;
        if (empty) empty.style.display = "none";
        if (titleEl) titleEl.textContent = `检测到 ${albums.length} 个合集，勾选后一键导出整套合集：`;
        if (listEl) {
            listEl.innerHTML = albums.map(function (a, i) {
                const cnt = a.article_count ? `（约 ${a.article_count} 篇）` : "";
                const title = escapeHtml(a.title || `合集_${a.album_id || i + 1}`);
                const safeUrl = escapeHtml(a.url || "");
                return `<label style="display:flex;align-items:flex-start;gap:7px;cursor:pointer;padding:3px 4px;border-radius:4px;">
                    <input type="checkbox" class="ld-album-check" checked data-url="${safeUrl}" style="margin-top:3px;">
                    <span style="color:var(--archive-text);font-weight:600;">《${title}》<span style="font-weight:400;color:var(--archive-text-secondary);">${cnt}</span></span>
                </label>`;
            }).join("");
        }
        if (result) result.style.display = "block";
    }

    async function runAlbumScan(targetText) {
        if (albumScanCache.has(targetText)) {
            renderAlbumScanResult(albumScanCache.get(targetText));
            return;
        }
        try {
            const { ok, data } = await postJSON("/api/articles/scan-albums", { target: targetText });
            const albums = (ok && data && data.success && Array.isArray(data.albums)) ? data.albums : [];
            albumScanCache.set(targetText, albums);
            renderAlbumScanResult(albums);
        } catch (e) {
            renderAlbumScanResult([]);
        }
    }

    async function launchDownload(urls, formats) {
        const imgMode = document.getElementById("ld-image-mode").value;
        const saveToLib = document.getElementById("ld-save-to-library").checked;
        const startBtn = document.getElementById("ld-start-btn");
        if (startBtn) startBtn.disabled = true;

        try {
            const { ok, data } = await postJSON("/api/articles/download-url", {
                urls: urls,
                formats: formats,
                image_mode: imgMode,
                save_to_library: saveToLib
            });
            if (!ok || !data.task_id) {
                showToast((data && data.error) || "启动下载失败", "error");
                if (startBtn) startBtn.disabled = false;
                return;
            }
            showToast(data.message || "已开始下载任务", "success");
            startPolling(data.task_id);
        } catch (err) {
            showToast("启动下载异常：" + (err.message || err), "error");
            if (startBtn) startBtn.disabled = false;
        }
    }

    const STEPS = ["1. 解析链接/合集", "2. 逐篇下载", "3. 格式排版", "4. 合成合集包", "5. 导出完成"];

    function renderSteps(activeIdx) {
        const el = document.getElementById("ld-steps");
        if (!el) return;
        el.innerHTML = STEPS.map(function (label, i) {
            const cls = i < activeIdx ? "done" : (i === activeIdx ? "active" : "");
            return `<span class="ld-step ${cls}">${label}</span>`;
        }).join("");
    }

    function appendLog(line) {
        if (!line) return;
        const now = new Date();
        const ts = [now.getHours(), now.getMinutes(), now.getSeconds()].map(n => String(n).padStart(2, "0")).join(":");
        exportLogs.push(`[${ts}] ${line}`);
        if (exportLogs.length > 200) exportLogs = exportLogs.slice(-200);
        renderLog();
    }

    function renderLog() {
        const el = document.getElementById("ld-log");
        if (!el) return;
        el.textContent = exportLogs.join("\n");
        el.scrollTop = el.scrollHeight;
    }

    function stopPolling() {
        if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
        if (elapsedTimer) { clearInterval(elapsedTimer); elapsedTimer = null; }
        if (window.setRouteTaskRunning) window.setRouteTaskRunning("link-download", false);
    }

    function startPolling(taskId) {
        stopPolling();
        currentTaskId = taskId;
        if (window.setRouteTaskRunning) window.setRouteTaskRunning("link-download", true);
        currentAccountName = "url_download";
        exportLogs = [];
        lastLoggedCurrent = "";
        lastLoggedCount = 0;
        lastBundle = null;
        taskStartTs = Date.now();

        const card = document.getElementById("ld-task-card");
        if (card) card.style.display = "block";
        document.getElementById("ld-done-actions").style.display = "none";
        document.getElementById("ld-collection-wrap").style.display = "none";
        document.getElementById("ld-bundle-wrap").style.display = "none";
        document.getElementById("ld-board").innerHTML = "";
        document.getElementById("ld-board-count").textContent = "0 / 0";
        document.getElementById("ld-task-status").textContent = "正在解析并导出…";
        document.getElementById("ld-task-bar").style.width = "4%";
        document.getElementById("ld-task-percent").textContent = "0%";
        const cancelBtn = document.getElementById("ld-cancel-btn");
        cancelBtn.textContent = "终止任务";
        cancelBtn.className = "archive-btn archive-btn-danger archive-btn-sm";
        renderSteps(0);
        appendLog("任务已启动：" + taskId);

        elapsedTimer = setInterval(function () {
            const sec = Math.floor((Date.now() - taskStartTs) / 1000);
            const mm = String(Math.floor(sec / 60)).padStart(2, "0");
            const ss = String(sec % 60).padStart(2, "0");
            const tEl = document.getElementById("ld-task-timer");
            if (tEl) tEl.textContent = `${mm}:${ss}`;
        }, 1000);

        pollTimer = setInterval(async function () {
            try {
                const { ok, data } = await fetchJSON(`/api/articles/download-status/${taskId}`);
                if (!ok || !data || data.error) return;

                if (data.account_name) currentAccountName = data.account_name;

                const total = data.total || 0;
                const done = (data.completed || 0) + (data.failed || 0);
                const cur = data.current || "";
                const pct = total > 0 ? Math.min(99, Math.round((done / total) * 100)) : 5;

                document.getElementById("ld-task-current").textContent = cur || "处理中…";
                document.getElementById("ld-task-percent").textContent = (data.status === "completed" ? 100 : pct) + "%";
                document.getElementById("ld-task-bar").style.width = (data.status === "completed" ? 100 : Math.max(4, pct)) + "%";
                document.getElementById("ld-board-count").textContent = `已处理 ${done} / ${total} 篇（成功 ${data.completed || 0}，失败 ${data.failed || 0}）`;

                // 步骤条推导
                if (data.status === "completed") {
                    renderSteps(5);
                } else if (/合集文件|打包/.test(cur)) {
                    renderSteps(3);
                } else if (done > 0 || /正在下载/.test(cur)) {
                    renderSteps(1);
                } else {
                    renderSteps(0);
                }

                // 篇目看板
                const results = data.results || [];
                if (results.length > lastLoggedCount) {
                    const board = document.getElementById("ld-board");
                    for (let i = lastLoggedCount; i < results.length; i++) {
                        const r = results[i];
                        const chip = document.createElement("span");
                        chip.className = "ld-board-chip " + (r.success ? "ok" : "fail");
                        chip.title = r.error || r.title || "";
                        chip.textContent = (r.success ? "✓ " : "✗ ") + (r.title || `第${i + 1}篇`);
                        board.appendChild(chip);
                        appendLog(r.success ? `[OK] ${r.title}` : `[FAIL] ${r.title}（${r.error || "失败"}）`);
                    }
                    lastLoggedCount = results.length;
                }
                if (cur && cur !== lastLoggedCurrent && !cur.startsWith("已完成：") && !cur.startsWith("下载失败：")) {
                    lastLoggedCurrent = cur;
                    appendLog(cur);
                }

                if (["completed", "failed", "cancelled"].includes(data.status)) {
                    stopPolling();
                    const startBtn = document.getElementById("ld-start-btn");
                    if (startBtn) startBtn.disabled = false;
                    cancelBtn.textContent = "收起面板";
                    cancelBtn.className = "archive-btn archive-btn-secondary archive-btn-sm";

                    if (data.status === "completed") {
                        document.getElementById("ld-task-status").textContent = `导出完成（成功 ${data.completed || 0} 篇${data.failed ? `，失败 ${data.failed} 篇` : ""}）`;
                        appendLog("全部导出流程完成！");
                        renderDoneDownloads(data.collection_files, data.export_bundle);
                        showToast(`导出完成，成功 ${data.completed || 0} 篇`, "success");
                    } else if (data.status === "cancelled") {
                        document.getElementById("ld-task-status").textContent = "任务已停止";
                        appendLog("任务已由用户终止");
                        showToast("导出已停止", "info");
                    } else {
                        document.getElementById("ld-task-status").textContent = "导出失败";
                        appendLog("[ERROR] " + (data.stop_reason || data.current || "任务失败"));
                        showToast(data.stop_reason || data.current || "导出失败", "error");
                    }
                }
            } catch (e) { /* 单轮轮询抖动忽略 */ }
        }, 900);
    }

    function renderDoneDownloads(collectionFiles, bundle) {
        const doneBox = document.getElementById("ld-done-actions");
        doneBox.style.display = "block";

        // 1. 合并合集单文件下载按钮
        const collWrap = document.getElementById("ld-collection-wrap");
        const collGrid = document.getElementById("ld-collection-grid");
        const entries = Object.entries(collectionFiles || {});
        if (entries.length) {
            const FMT_LABELS = { md: "Markdown", html: "HTML", txt: "纯文本", docx: "Word", pdf: "PDF", xlsx: "Excel 清单" };
            collGrid.innerHTML = entries.map(function ([fmtKey, relPath]) {
                const base = fmtKey.replace(/_vol\d+$/, "");
                const label = (FMT_LABELS[base] || base.toUpperCase()) + (/_vol\d+$/.test(fmtKey) ? " 卷" + fmtKey.split("_vol")[1] : "");
                const url = `/api/articles/serve-file/${relPath.split("/").map(encodeURIComponent).join("/")}?inline=1`;
                return `<a class="archive-btn archive-btn-primary archive-btn-sm" href="${url}" download>⬇ 下载 ${escapeHtml(label)}</a>`;
            }).join("");
            collWrap.style.display = "block";
        } else {
            collWrap.style.display = "none";
        }

        // 2. 分篇 ZIP 与整包文件夹 ZIP
        const bundleWrap = document.getElementById("ld-bundle-wrap");
        const bundleGrid = document.getElementById("ld-bundle-grid");
        lastBundle = bundle;
        const subs = (bundle && bundle.sub_dirs) || [];
        if (bundle && bundle.folder) {
            let html = subs.map(function (s) {
                const dlUrl = `/api/articles/download-zip?account=${encodeURIComponent(currentAccountName)}&sub=${encodeURIComponent(s.path)}`;
                return `<a class="archive-btn archive-btn-secondary archive-btn-sm" href="${dlUrl}" download>⬇ ${escapeHtml(s.label)} 分篇 ZIP</a>`;
            }).join("");
            const fullUrl = `/api/articles/download-zip?account=${encodeURIComponent(currentAccountName)}`;
            html += `<a class="archive-btn ld-primary-btn archive-btn-sm" style="padding:5px 12px;font-size:12.5px;" href="${fullUrl}" download>⬇ 整个合集文件夹 ZIP</a>`;
            bundleGrid.innerHTML = html;
            bundleWrap.style.display = "block";
        } else {
            bundleWrap.style.display = "none";
        }
    }

    window.renderLinkDownloadPage = renderLinkDownloadPage;
})();
