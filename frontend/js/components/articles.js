/**
 * articles.js
 * 文章下载页面（参考出版归档控制台样式重写）
 *
 * 核心改进：
 *  1. 总篇数徽章：工具栏常显「历史文章：共 N 篇」，加载中显示「已加载 X 篇…」
 *  2. 自动加载：进入页面后自动循环翻页拉取文章列表。
 *     通道说明（2026-10-21 起仅保留微信读书通道）：
 *       · 通过右上角扫码登录微信读书后，可拉取该公众号在微信读书中收录的历史文章；
 *       · 微信读书没收录的更早文章，可通过「导入数据包」补充本地历史档案。
 *  3. 「导出数据」：按时间范围（近一年/近半年/自定义）导出文章数据表 Excel/CSV，
 *     也可把该范围内的文章一键送进批量导出（全文合集）
 *  4. 多格式导出：Markdown / HTML / 纯文本 / PDF 多选 chips + 配图模式 + 批量导出
 *  5. 单篇多格式下载：每行 MD / HTML / TXT / 原文 按钮，带本地缓存复用（重复下载秒回）
 *  6. 本地即时搜索：数据全量在内存，搜索框输入即过滤，不再请求后端
 */

(function () {
    "use strict";

    // 每页拉取条数：50 篇/页
    const PAGE_SIZE = 50;
    // 翻页之间的间隔（毫秒）：旧值 400ms 太激进，会在连续翻页时触发微信读书
    // 499 频控，导致抓取中途中断。这里放宽到 3 秒，给接口足够喘息时间。
    const PAGE_DELAY_MS = 3000;

    // ── 页面状态 ──
    let accountsList = [];        // 已收藏公众号列表
    let currentFakeId = "";       // 当前选中的公众号 fakeid
    let currentAccountName = "";  // 当前公众号昵称（也作为下载文件夹名）
    let allArticles = [];         // 当前公众号的全量文章
    let selectedLinks = new Set();// 勾选的文章（以 link 为唯一键）
    let downloadedLinks = new Set(); // 已下载过的文章链接索引（用于"已下载"徽章）
    let isLoadingAll = false;     // 是否正在全量加载
    let loadAbortFlag = false;    // 用户切换账号时中断加载循环
    let loadInterrupted = false;  // 上次全量加载是否因限频/网络中断（决定按钮是"继续"还是"重来"）
    let nextLoadOffset = 0;       // 微信读书真实翻页游标（按群发槽位推进，不能用 allArticles.length 替代）
    let sortOldestFirst = false;  // 排序方向（默认从新到旧）
    let selectedAlbumId = "";     // 当前合集筛选（""=全部文章 / "__none__"=未归入合集 / 具体合集 id）
    let selectedDateFilter = "";  // 当前时间筛选（""=全部 / "year:2026" / "days:365" / "custom"）
    let customDateFrom = "";      // 自定义筛选起始日期 YYYY-MM-DD
    let customDateTo = "";        // 自定义筛选结束日期 YYYY-MM-DD
    let lastBatchInputArticles = []; // 最近一次批量导出的输入文章快照（用于失败篇目一键重试）
    let lastBatchFormats = [];       // 最近一次批量导出选中的格式列表
    let lastFailedArticles = [];     // 最近一次批量导出失败的文章对象列表
    let exportTimer = null;       // 导出任务轮询定时器
    let currentTaskId = null;     // 当前导出任务 id（停止按钮用）
    // 通道模式：2026-10-21 起 MMTLS 原生直连已下线，固定使用微信读书通道（weread）。
    // 说明：native（PC 微信直连）在 PC 微信 4.x 上签发的 key 没有历史列表权限
    // （实测 ret=0 但 msg_count=0），点同步会陷入「弹向导→同步→0篇→再弹窗」的死循环，
    // 故已备份并下线，仅保留微信读书通道 + 本地导入数据包两条可用路径。
    let currentChannelMode = "weread";
    let wizardAutoOpened = false;      // 直连向导自动唤起标记：每次只自动弹一次，防止死循环
    let lastChannel = "weread";        // 后端本次实际使用的通道（client/weread/native）

    // ── 导出进度面板的富信息状态（步骤条 / 看板 / 日志）──
    let exportLogs = [];          // 日志行数组 [{cls, text}]，终端式渲染
    let exportLogCurrent = "";    // 上一条已记录的"当前动作"文案，避免同一句重复刷屏
    let exportLogResults = 0;     // 已写入日志的 results 条数（增量比对，新增一篇写一条）

    /* ================= 工具函数 ================= */

    function escapeHtml(text) {
        if (text === null || text === undefined) return "";
        return String(text)
            .replace(/&/g, "&amp;")
            .replace(/</g, "&lt;")
            .replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;")
            .replace(/'/g, "&#039;");
    }

    // 链接归一化：生成文章唯一标识（兼容短链 /s/<id> 与长链 /s?__biz=...&mid=...&idx=...）
    // 绝不能只用 split("?")[0]，否则合集导入的所有长链都会坍缩成同一个 /s！
    function normalizeLink(link) {
        const s = String(link || "").trim();
        if (!s) return "";
        const sMatch = s.match(/\/s\/([^/?#]+)/i);
        if (sMatch && sMatch[1]) {
            return "s:" + sMatch[1].replace(/~/g, "_");
        }
        if (s.includes("__biz=") && s.includes("mid=")) {
            try {
                const u = new URL(s.startsWith("http") ? s : "https://" + s);
                const biz = u.searchParams.get("__biz") || "";
                const mid = u.searchParams.get("mid") || "";
                const idx = u.searchParams.get("idx") || "1";
                if (biz && mid) return `l:${biz}:${mid}:${idx}`;
            } catch (e) {
                const bm = s.match(/[?&]__biz=([^&#]+)/);
                const mm = s.match(/[?&]mid=([^&#]+)/);
                const im = s.match(/[?&]idx=([^&#]+)/);
                if (bm && mm) return `l:${bm[1]}:${mm[1]}:${im ? im[1] : "1"}`;
            }
        }
        return s.split("?")[0].split("#")[0];
    }

    function formatTime(ts) {
        if (!ts) return "置顶"; // mp/cover 拿到的置顶推文没有发布时间
        const d = new Date(ts * 1000);
        if (isNaN(d.getTime())) return "未知时间";
        const y = d.getFullYear();
        const m = String(d.getMonth() + 1).padStart(2, "0");
        const day = String(d.getDate()).padStart(2, "0");
        return `${y}-${m}-${day}`;
    }

    async function fetchJSON(url, opts = {}) {
        const res = await fetch(url, opts);
        const data = await res.json().catch(() => ({}));
        return { ok: res.ok, status: res.status, data };
    }

    function postJSON(url, body) {
        return fetchJSON(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body)
        });
    }

    function getHashParams() {
        const hash = window.location.hash.replace("#", "");
        const [page, query] = hash.split("?");
        const params = {};
        if (query) {
            query.split("&").forEach(function (pair) {
                const [k, v] = pair.split("=");
                if (k) params[decodeURIComponent(k)] = decodeURIComponent(v || "");
            });
        }
        return { page: page || "accounts", params: params };
    }

    /* ================= 工具栏选择的本地持久化 ================= */

    // localStorage 键名：把「导出格式 / 配图模式 / 排序方向」记下来。
    // 目的：用户选好参数后刷新页面（或换账号回来）时，选择保持不变，
    // 避免"刷新后又变回默认值"导致误以为参数生效、导出结果不符预期。
    const EXPORT_PREFS_KEY = "wp_export_prefs";

    /** 读取已保存的工具偏好（解析失败/从未保存过都返回空对象，不影响页面初始化） */
    function loadExportPrefs() {
        try {
            return JSON.parse(localStorage.getItem(EXPORT_PREFS_KEY)) || {};
        } catch (e) {
            return {};
        }
    }

    /** 增量保存偏好：只覆盖传入的字段，其余保持原样 */
    function saveExportPrefs(patch) {
        try {
            const cur = loadExportPrefs();
            Object.assign(cur, patch);
            localStorage.setItem(EXPORT_PREFS_KEY, JSON.stringify(cur));
        } catch (e) { /* 隐私模式等禁用 localStorage 时静默跳过，不阻塞页面 */ }
    }

    /** 判断某个 <select> 里是否真的存在该值：防止旧存档里的选项已被删除导致选中异常 */
    function selectHasOption(sel, value) {
        if (!sel || !value) return false;
        return Array.prototype.some.call(sel.options, function (o) { return o.value === value; });
    }

    /**
     * 把本地保存的偏好回填到工具栏控件上。
     * 必须在 container.innerHTML 渲染之后、数据表格渲染之前调用：
     * 排序方向要在首次 renderTable 之前就位，否则首屏会是错的顺序。
     */
    function applyExportPrefs() {
        const prefs = loadExportPrefs();

        // 1) 导出格式 chips：存档里存的是选中格式的数组（如 ["md","html"]）
        const fmts = Array.isArray(prefs.formats) ? prefs.formats : null;
        if (fmts && fmts.length) {
            document.querySelectorAll("#format-chips .fmt-chip").forEach(function (el) {
                el.classList.toggle("active", fmts.indexOf(el.dataset.fmt) >= 0);
            });
        }

        // 2) 配图模式（缩略图 / 原图 / 无图）
        const imgSel = document.getElementById("image-mode");
        if (selectHasOption(imgSel, prefs.imageMode)) imgSel.value = prefs.imageMode;

        // 2.5) 文件命名模式（日期_标题 / 序号_标题 / 纯标题）
        const nameSel = document.getElementById("naming-mode");
        if (selectHasOption(nameSel, prefs.namingMode)) nameSel.value = prefs.namingMode;

        // 3) 排序方向（从新到旧 / 从旧到新）
        const sortSel = document.getElementById("sort-order-select");
        if (selectHasOption(sortSel, prefs.sortOrder)) {
            sortSel.value = prefs.sortOrder;
            sortOldestFirst = prefs.sortOrder === "oldest"; // 同步到内存变量，供 renderTable 使用
        }
    }

    /* ================= 页面骨架 ================= */

    window.renderArticlesPage = function (container) {
        if (!container) container = document.getElementById("page-container");
        const { params } = getHashParams();

        container.innerHTML = `
            <!-- 顶部账号指令栏：选号 + 同步 + 合集采集，右侧轻量展示微信读书态 -->
            <div class="archive-section-card" style="padding:16px 20px;">
                <div style="display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;">
                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                        <select id="account-select" class="archive-input" style="max-width:240px;min-width:170px;height:36px;">
                            <option value="">加载公众号列表中…</option>
                        </select>
                        <button id="load-all-btn" class="archive-btn archive-btn-primary" style="height:36px;">同步最新推文</button>
                        <button id="import-album-btn" class="archive-btn archive-btn-soft-accent" style="height:36px;" title="粘贴微信公众号合集链接或合集内任意一篇文章链接，免登录全量采集并按合集归类">按合集采集</button>
                        <button id="import-articles-btn" class="archive-btn archive-btn-secondary" style="height:36px;" title="粘贴漏收的单篇推文链接补录进列表，或导入外部 Excel/CSV/JSON 历史文章数据包">补录 / 导入</button>
                    </div>
                    <div style="display:flex;align-items:center;gap:8px;flex-wrap:wrap;">
                        <span id="actual-channel-pill" class="art-meta-pill" style="display:none;"></span>
                        <span id="weread-status-pill" class="art-meta-pill">检查登录态…</span>
                        <button id="weread-login-btn" class="archive-btn archive-btn-ghost archive-btn-sm">扫码登录</button>
                        <button id="weread-logout-btn" class="archive-btn archive-btn-ghost archive-btn-sm" style="display:none;color:var(--archive-text-muted);">退出</button>
                    </div>
                </div>
                <div id="account-info-bar" style="display:none;align-items:center;gap:12px;margin-top:12px;padding-top:12px;border-top:1px solid var(--archive-border);">
                    <img id="account-avatar" src="" alt="" style="width:38px;height:38px;border-radius:50%;object-fit:cover;border:1px solid var(--archive-border-strong);background:#ffffff;" onerror="this.style.display='none'">
                    <div style="min-width:0;">
                        <div id="account-name" style="font-weight:700;font-size:14px;color:var(--archive-text);"></div>
                        <div id="account-fakeid" style="font-size:11.5px;color:var(--archive-text-muted);font-family:ui-monospace,monospace;"></div>
                    </div>
                </div>
            </div>

            <!-- 主工作台卡片：简洁两行工具栏 + 文章列表 -->
            <div class="archive-section-card" style="padding:18px 20px;">
                <!-- 第一行：左侧篇数/选择/状态，右侧筛选与搜索 -->
                <div class="art-filter-bar">
                    <div class="art-bar-group" style="gap:10px;">
                        <span id="count-badge" class="art-count-text"><b>0</b> 篇</span>
                        <span class="art-divider"></span>
                        <div class="art-select-links">
                            <button id="select-all-btn" type="button" class="art-text-btn">全选</button>
                            <button id="invert-select-btn" type="button" class="art-text-btn">反选</button>
                            <button id="deselect-all-btn" type="button" class="art-text-btn">清空</button>
                        </div>
                        <span id="load-status" class="art-load-status"></span>
                    </div>
                    <div class="art-bar-group" style="gap:7px;">
                        <div class="art-search-wrap">
                            <svg class="art-search-icon" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>
                            <input type="text" id="article-keyword" class="art-search-input" placeholder="搜索标题…">
                        </div>
                        <select id="album-filter-select" class="archive-input archive-input-sm" title="按微信公众号合集筛选">
                            <option value="">全部合集</option>
                        </select>
                        <select id="date-filter-select" class="archive-input archive-input-sm" title="按年份或时间范围筛选">
                            <option value="">全部时间</option>
                        </select>
                        <select id="sort-order-select" class="archive-input archive-input-sm" title="排列顺序">
                            <option value="newest">从新到旧</option>
                            <option value="oldest">从旧到新</option>
                            <option value="reads">按阅读量</option>
                            <option value="likes">按点赞量</option>
                        </select>
                    </div>
                </div>

                <!-- 第二行：导出格式与参数操作条 -->
                <div class="art-export-dock">
                    <div class="art-bar-group" style="gap:8px;">
                        <span class="art-dock-label">导出</span>
                        <div id="format-chips" style="display:flex;gap:5px;flex-wrap:wrap;">
                            <span class="fmt-chip active" data-fmt="md">Markdown</span>
                            <span class="fmt-chip" data-fmt="docx">Word</span>
                            <span class="fmt-chip" data-fmt="html">HTML</span>
                            <span class="fmt-chip" data-fmt="pdf">PDF</span>
                            <span class="fmt-chip" data-fmt="txt">纯文本</span>
                        </div>
                        <span class="art-divider"></span>
                        <select id="image-mode" class="archive-input archive-input-sm" title="缩略图=体积小速度快；原图=保留画质；无图=纯文字最快">
                            <option value="thumbnail">缩略图</option>
                            <option value="original">原图</option>
                            <option value="none">无图</option>
                        </select>
                        <select id="naming-mode" class="archive-input archive-input-sm" title="单篇导出文件命名方式">
                            <option value="date_title">日期_标题</option>
                            <option value="index_title">序号_标题</option>
                            <option value="title">纯标题</option>
                        </select>
                    </div>
                    <div class="art-bar-group" style="gap:6px;">
                        <button id="export-selected-btn" class="archive-btn archive-btn-accent archive-btn-sm" disabled>批量导出</button>
                        <div class="archive-dropdown" id="more-export-dropdown">
                            <button type="button" id="more-export-toggle" class="archive-btn archive-btn-secondary archive-btn-sm">更多 ▾</button>
                            <div class="archive-dropdown-menu">
                                <button type="button" id="export-links-btn" class="archive-dropdown-item">导出文章链接 (TXT)</button>
                                <button type="button" id="export-title-links-btn" class="archive-dropdown-item">导出标题 + 链接 (TXT)</button>
                                <button type="button" id="export-data-btn" class="archive-dropdown-item">导出数据表 (Excel / CSV)</button>
                            </div>
                        </div>
                    </div>
                </div>

                <div id="article-list" class="archive-article-list">
                    <div class="archive-empty" style="padding:40px 0;color:var(--archive-text-muted);font-size:13px;">
                        选择上方公众号后查看历史文章
                    </div>
                </div>
            </div>

            <!-- 导出进度悬浮面板：固定在右下角（CSS position:fixed），滚动页面也始终可见。
                 富信息布局：头部状态+计时 → 五步阶段条 → 百分比进度条 →
                 篇目进度看板 → 实时执行日志终端 → 完成后的合集下载与打开文件夹 -->
            <div id="export-task-card" class="export-float-panel" style="display:none;">
                <!-- 头部：转圈图标 + 状态文案 + 计时徽章 + 终止按钮 -->
                <div class="export-float-head">
                    <div class="export-float-title">
                        <span class="export-spinner" id="task-spinner"></span>
                        <span id="task-status-text">正在导出</span>
                    </div>
                    <div class="export-float-actions">
                        <span class="export-timer-badge" title="任务已运行时长" style="display:inline-flex;align-items:center;gap:4px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg><b id="task-timer">00:00</b></span>
                        <button id="cancel-task-btn" class="archive-btn archive-btn-danger archive-btn-sm">终止任务</button>
                    </div>
                </div>

                <!-- 五步阶段条：容器由 JS 填充（准备 / 下载 / 校验 / 排版 / 打包） -->
                <div id="task-steps" class="export-steps"></div>

                <!-- 当前动作 + 百分比 + 进度条 -->
                <div class="export-progress-line">
                    <span id="task-current" class="export-current-text">正在准备导出…</span>
                    <b id="task-percent" class="export-percent">0%</b>
                </div>
                <div class="export-float-bar-track">
                    <div id="task-bar" class="export-float-bar animating"></div>
                </div>

                <!-- 篇目进度看板：每篇一个小卡片，绿=成功 / 红=失败 / 灰=待处理 -->
                <div class="export-board-head">
                    <span>篇目进度</span>
                    <b id="task-board-count">已处理 0/0 篇</b>
                </div>
                <div id="task-board" class="export-board"></div>

                <!-- 实时执行日志：终端式黑底、自动向下滚动、可一键清空 -->
                <div class="export-board-head">
                    <span>执行日志</span>
                    <button id="clear-log-btn" class="export-link-btn">清空</button>
                </div>
                <div id="task-log" class="export-log"></div>

                <!-- 完成后的操作区：失败重试 + 合集下载链接 + 整包 ZIP 下载 + 打开文件夹（进行中隐藏） -->
                <div id="task-done-actions" style="display:none;">
                    <button id="retry-failed-btn" class="archive-btn archive-btn-danger archive-btn-sm" style="display:none;width:100%;margin-bottom:8px;font-weight:700;"></button>
                    <div id="collection-links" style="display:none;">
                        <div class="export-float-subtitle">合并合集文件（全部文章合成一份）</div>
                        <div id="collection-links-grid" class="export-float-links"></div>
                    </div>
                    <!-- 整包 ZIP 下载：分篇独立文章（按格式各打包一个）+ 整个合集文件夹 -->
                    <div id="bundle-links" style="display:none;">
                        <div class="export-float-subtitle">分篇独立文章压缩包（每种格式一个 ZIP）</div>
                        <div id="bundle-single-grid" class="export-float-links"></div>
                        <div class="export-float-subtitle">合集压缩包（整个导出文件夹，含图片与清单表）</div>
                        <div id="bundle-folder-grid" class="export-float-links"></div>
                    </div>
                    <button id="open-folder-btn" class="archive-btn archive-btn-primary archive-btn-sm" style="width:100%;">打开下载文件夹</button>
                    <div style="margin-top:8px;font-size:11.5px;color:var(--archive-text-muted);text-align:center;">
                        需要去水印 / 企业专属汇报模板 / 全量数据代采？<a href="javascript:void(0)" onclick="window.openCustomServiceModal && window.openCustomServiceModal()" style="color:var(--archive-accent);font-weight:600;text-decoration:none;">联系作者定制 ›</a>
                    </div>
                </div>
            </div>
        `;

        addExtraStyles();
        // 把工具栏原生的 <select> 增强为柔和精致的自定义下拉面板（彻底去掉生硬的系统蓝框）
        initCustomSelects();
        // 回填上次保存的工具偏好（导出格式 / 配图模式 / 排序方向）：
        // 这样刷新页面后选择不会被重置，导出参数始终与用户上一次设置一致。
        applyExportPrefs();
        syncAllCustomSelects();
        bindEvents();

        if (!params.fake_id) {
            // 没有 hash 参数：仍然展示下拉，让用户直接在这里选公众号
            initAccountSelect("");
            return;
        }
        initAccountSelect(params.fake_id);
    };

    /**
     * Keep-Alive 切回「文章下载」页时调用：不重置 DOM 与进行中的导出任务，
     * 仅在 hash 显式指定了新 fake_id 时切换公众号，并静默同步账号下拉列表（防新增/删除账号不同步）。
     */
    window.onArticlesReactivated = async function () {
        const { params } = getHashParams();
        const wantFid = params && params.fake_id ? String(params.fake_id) : "";
        refreshWereadAccountPill();
        const sel = document.getElementById("account-select");
        if (!sel) return;

        // 刷新下拉选项（保留当前选中状态，不打断正在执行的任务）
        try {
            const { data } = await fetchJSON("/api/accounts");
            const freshList = (data && data.accounts) || [];
            accountsList = freshList;
            const keepFid = wantFid || currentFakeId || sel.value || "";
            if (!freshList.length) {
                sel.innerHTML = '<option value="">暂无收藏的公众号</option>';
            } else {
                sel.innerHTML = '<option value="">请选择公众号…</option>' + freshList.map(function (a) {
                    const isImported = a.fakeid && (String(a.fakeid).startsWith("IMP_") || a.is_imported);
                    const tag = isImported ? "[直连] " : "[归档] ";
                    return `<option value="${escapeHtml(a.fakeid)}">${tag}${escapeHtml(a.nickname || a.account)}</option>`;
                }).join("");
                if (keepFid && freshList.some(function (a) { return String(a.fakeid) === String(keepFid); })) {
                    sel.value = keepFid;
                }
            }
            syncCustomSelect("account-select");
        } catch (err) { /* 静默忽略 */ }

        if (wantFid && wantFid !== String(currentFakeId) && !isLoadingAll) {
            switchAccount(wantFid);
        }
    };

    /**
     * 补充本页专用的小样式（格式 chips / 已下载徽章 / 表格）
     */
    function addExtraStyles() {
        if (document.getElementById("article-extra-css")) return;
        const style = document.createElement("style");
        style.id = "article-extra-css";
        style.textContent = `
            .art-filter-bar {
                display: flex; align-items: center; justify-content: space-between;
                gap: 10px 12px; flex-wrap: wrap; margin-bottom: 12px;
            }
            .art-export-dock {
                display: flex; align-items: center; justify-content: space-between;
                gap: 10px 12px; flex-wrap: wrap; padding: 8px 12px; margin-bottom: 14px;
                background: var(--archive-surface-subtle);
                border: 1px solid var(--archive-border);
                border-radius: 10px;
            }
            .art-bar-group {
                display: flex; align-items: center; gap: 6px; flex-wrap: wrap;
            }
            .art-divider {
                width: 1px; height: 16px; background: var(--archive-border-strong); margin: 0 2px; flex-shrink: 0;
            }
            .art-meta-pill {
                padding: 3px 9px; border-radius: 999px; font-size: 11.5px;
                display: inline-flex; align-items: center; gap: 5px;
                background: var(--archive-surface-subtle); border: 1px solid var(--archive-border);
                color: var(--archive-text-secondary);
            }
            .art-count-text {
                font-size: 13px; color: var(--archive-text-secondary); white-space: nowrap;
            }
            .art-count-text b { color: var(--archive-text); font-weight: 700; font-variant-numeric: tabular-nums; }
            .art-select-links {
                display: inline-flex; align-items: center; padding: 2px;
                border-radius: 7px; background: var(--archive-card-bg);
                border: 1px solid var(--archive-border-strong);
            }
            .art-text-btn {
                border: none; background: transparent; color: var(--archive-text);
                font-size: 12px; font-weight: 500; padding: 3px 9px; border-radius: 5px;
                cursor: pointer; font-family: inherit;
                transition: color 0.12s ease, background 0.12s ease;
            }
            .art-text-btn + .art-text-btn {
                position: relative;
            }
            .art-text-btn + .art-text-btn::before {
                content: ""; position: absolute; left: 0; top: 5px; bottom: 5px;
                width: 1px; background: var(--archive-border);
            }
            .art-text-btn:hover {
                color: var(--archive-accent); background: var(--archive-accent-soft);
            }
            .art-text-btn:hover::before, .art-text-btn:hover + .art-text-btn::before {
                opacity: 0;
            }
            .art-load-status {
                display: inline-flex; align-items: center; gap: 6px;
                font-size: 12px; font-weight: 500; color: var(--archive-text-muted);
            }
            .art-status-dot {
                width: 6px; height: 6px; border-radius: 50%; flex-shrink: 0; display: inline-block;
            }
            .art-dock-label {
                font-size: 12px; font-weight: 600; color: var(--archive-text-muted); padding: 0 2px;
            }
            /* 搜索框：白底细边 + 内嵌放大镜图标 */
            .art-search-wrap {
                position: relative; display: inline-flex; align-items: center;
            }
            .art-search-icon {
                position: absolute; left: 9px; color: var(--archive-text-muted); pointer-events: none;
            }
            .art-search-input {
                width: 168px; height: 32px; padding: 0 10px 0 28px;
                border: 1px solid var(--archive-border-strong); border-radius: 8px;
                background: var(--archive-card-bg); color: var(--archive-text);
                font-size: 12.5px; font-family: inherit; outline: none;
                transition: border-color 0.14s ease, box-shadow 0.14s ease, width 0.18s ease;
            }
            .art-search-input::placeholder { color: var(--archive-text-muted); }
            .art-search-input:hover { border-color: rgba(15, 23, 42, 0.24); }
            html.dark-mode .art-search-input:hover { border-color: rgba(255, 255, 255, 0.24); }
            .art-search-input:focus {
                width: 210px; border-color: var(--archive-accent);
                box-shadow: 0 0 0 3px var(--archive-accent-soft);
            }
            /* ── 精致自定义下拉菜单（替代系统原生蓝框 <select>）── */
            .cs-native-hidden {
                position: absolute !important; opacity: 0 !important; pointer-events: none !important;
                width: 0 !important; height: 0 !important; margin: 0 !important; padding: 0 !important; border: 0 !important;
            }
            .cs-wrap {
                position: relative; display: inline-flex; align-items: center;
            }
            .cs-trigger {
                display: inline-flex; align-items: center; justify-content: space-between; gap: 7px;
                height: 32px; padding: 0 10px 0 11px;
                border: 1px solid var(--archive-border-strong); border-radius: 8px;
                background: var(--archive-card-bg); color: var(--archive-text);
                font-size: 12.5px; font-weight: 500; font-family: inherit;
                cursor: pointer; white-space: nowrap; max-width: 220px;
                transition: border-color 0.14s ease, box-shadow 0.14s ease, background-color 0.14s ease;
            }
            .cs-wrap.cs-lg .cs-trigger {
                height: 36px; min-width: 170px; max-width: 250px; padding: 0 11px 0 12px; font-size: 13px; font-weight: 600;
            }
            .cs-trigger:hover {
                border-color: rgba(15, 23, 42, 0.24);
            }
            html.dark-mode .cs-trigger:hover {
                border-color: rgba(255, 255, 255, 0.24);
            }
            .cs-wrap.open .cs-trigger, .cs-trigger:focus-visible {
                outline: none; border-color: var(--archive-accent);
                box-shadow: 0 0 0 3px var(--archive-accent-soft);
            }
            .cs-label {
                display: inline-flex; align-items: center; gap: 5px;
                overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
            }
            .cs-prefix {
                color: var(--archive-text-muted); font-weight: 400; font-size: 11.5px; flex-shrink: 0;
            }
            .cs-chevron {
                flex-shrink: 0; color: var(--archive-text-muted); transition: transform 0.16s ease;
            }
            .cs-wrap.open .cs-chevron {
                transform: rotate(180deg); color: var(--archive-accent);
            }
            .cs-menu {
                display: none; position: absolute; left: 0; top: calc(100% + 5px);
                min-width: 100%; width: max-content; max-width: 280px; max-height: 340px;
                overflow-y: auto; padding: 6px;
                background: var(--archive-card-bg);
                border: 1px solid var(--archive-border-strong);
                border-radius: 10px;
                box-shadow: 0 12px 32px -6px rgba(15, 23, 42, 0.16), 0 2px 6px rgba(15, 23, 42, 0.06);
                z-index: 80; flex-direction: column; gap: 2px;
            }
            .cs-wrap.cs-align-right .cs-menu { left: auto; right: 0; }
            .cs-wrap.open .cs-menu {
                display: flex; animation: archivePageIn 0.12s ease;
            }
            .cs-sep {
                height: 1px; background: var(--archive-border); margin: 4px 6px; flex-shrink: 0;
            }
            .cs-item {
                display: flex; align-items: center; justify-content: space-between; gap: 12px;
                width: 100%; padding: 7px 10px; border: none; border-radius: 7px; flex-shrink: 0;
                background: transparent; color: var(--archive-text);
                font-size: 12.5px; font-weight: 500; font-family: inherit;
                text-align: left; cursor: pointer; transition: background 0.12s ease, color 0.12s ease;
            }
            .cs-item:hover {
                background: var(--archive-surface-subtle);
            }
            .cs-item.active {
                color: var(--archive-accent); font-weight: 600; background: var(--archive-accent-soft);
            }
            .cs-item.cs-action {
                color: var(--archive-accent); font-weight: 500;
            }
            .cs-item.cs-action:hover {
                background: var(--archive-accent-soft);
            }
            .cs-item-main {
                display: inline-flex; align-items: center; gap: 6px; min-width: 0;
                overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
            }
            .cs-item-meta {
                font-size: 11.5px; color: var(--archive-text-muted); font-variant-numeric: tabular-nums; flex-shrink: 0;
            }
            .cs-tag {
                font-size: 10.5px; font-weight: 600; padding: 1px 5px; border-radius: 4px;
                background: var(--archive-surface-subtle); color: var(--archive-text-muted); flex-shrink: 0;
            }
            .cs-check {
                flex-shrink: 0; color: var(--archive-accent);
            }
            .fmt-chip {
                padding: 4px 10px; border-radius: 7px; font-size: 12px; font-weight: 500;
                border: 1px solid transparent; background: transparent;
                color: var(--archive-text-secondary); cursor: pointer; user-select: none;
                transition: all 0.12s ease;
            }
            .fmt-chip:hover {
                background: var(--archive-card-bg); color: var(--archive-text);
            }
            .fmt-chip.active {
                background: var(--archive-card-bg);
                border-color: var(--archive-accent-border);
                color: var(--archive-accent);
                font-weight: 600;
                box-shadow: 0 1px 2px rgba(15, 23, 42, 0.06);
            }
            .article-table { width: 100%; border-collapse: collapse; font-size: 13px; }
            .article-table th, .article-table td {
                padding: 11px 10px; text-align: left; border-bottom: 1px solid var(--archive-border);
            }
            .article-table th {
                font-size: 11.5px; color: var(--archive-text-muted); font-weight: 600;
                letter-spacing: 0.02em;
            }
            .article-table tr:hover td { background: var(--archive-surface-subtle); }
            .article-table .t-title a { color: var(--archive-text); font-weight: 500; text-decoration: none; line-height: 1.5; }
            .article-table .t-title a:hover { color: var(--archive-accent); }
            .article-table .t-date { white-space: nowrap; color: var(--archive-text-secondary); font-size: 12px; }
            .article-table .t-actions { white-space: nowrap; display: flex; gap: 5px; }
            .article-table .t-actions .archive-btn {
                height: 26px; padding: 0 8px; font-size: 11px; font-weight: 600;
                border-radius: 6px; box-shadow: none;
            }
            .article-table .t-actions .one-dl[data-fmt="md"] {
                background: var(--archive-surface-subtle); color: var(--archive-text); border-color: var(--archive-border-strong);
            }
            .article-table .t-actions .one-dl[data-fmt="md"]:hover {
                background: #111827; color: #ffffff; border-color: #111827;
            }
            .article-table .t-actions .one-dl[data-fmt="docx"] {
                background: rgba(37, 99, 235, 0.07); color: #2563eb; border-color: rgba(37, 99, 235, 0.22);
            }
            .article-table .t-actions .one-dl[data-fmt="docx"]:hover {
                background: #2563eb; color: #ffffff; border-color: #2563eb;
            }
            .article-table .t-actions .one-dl[data-fmt="html"] {
                background: rgba(5, 150, 105, 0.07); color: #059669; border-color: rgba(5, 150, 105, 0.22);
            }
            .article-table .t-actions .one-dl[data-fmt="html"]:hover {
                background: #059669; color: #ffffff; border-color: #059669;
            }
            .article-table .t-actions .one-dl[data-fmt="pdf"] {
                background: rgba(220, 38, 38, 0.07); color: #dc2626; border-color: rgba(220, 38, 38, 0.22);
            }
            .article-table .t-actions .one-dl[data-fmt="pdf"]:hover {
                background: #dc2626; color: #ffffff; border-color: #dc2626;
            }
            .dl-badge {
                display: inline-block; margin-left: 7px; padding: 1px 7px; border-radius: 999px;
                font-size: 10.5px; font-weight: 600; vertical-align: 1px;
                background: var(--archive-accent-soft); color: var(--archive-accent);
                border: 1px solid var(--archive-accent-border);
            }
            .album-pill {
                display: inline-block; margin-left: 6px; padding: 1px 7px; border-radius: 999px;
                font-size: 10.5px; font-weight: 600; vertical-align: 1px; cursor: pointer;
                background: var(--archive-accent-soft); color: var(--archive-accent);
                border: 1px solid var(--archive-accent-border);
                transition: all 0.14s ease;
            }
            .album-pill:hover {
                background: var(--archive-accent); color: #ffffff; border-color: var(--archive-accent);
            }
            .checkbox-lg { width: 15px; height: 15px; cursor: pointer; accent-color: var(--archive-accent); }
            .article-scroll-wrap {
                max-height: 64vh; overflow-y: auto;
                border: 1px solid var(--archive-border); border-radius: 11px;
            }
            .article-scroll-wrap .article-table thead th {
                position: sticky; top: 0; z-index: 5;
                background: var(--archive-card-bg);
                box-shadow: 0 1px 0 var(--archive-border);
            }

            /* ── 导出进度悬浮面板（精致圆角浮层）── */
            .export-float-panel {
                position: fixed;
                right: 22px;
                bottom: 22px;
                z-index: 9000;
                width: 540px;
                max-width: calc(100vw - 32px);
                max-height: 82vh;
                overflow-y: auto;
                padding: 16px 18px;
                border-radius: 14px !important;
                background: var(--archive-card-bg, #fff);
                border: 1px solid var(--archive-border);
                border-radius: 14px;
                box-shadow: 0 16px 40px rgba(0, 0, 0, 0.20), 0 4px 10px rgba(0, 0, 0, 0.08);
                animation: exportPanelIn .3s cubic-bezier(0.16, 1, 0.3, 1);
            }
            @keyframes exportPanelIn {
                from { opacity: 0; transform: translateY(16px) scale(.98); }
                to   { opacity: 1; transform: translateY(0) scale(1); }
            }
            .export-float-head {
                display: flex; justify-content: space-between; align-items: center;
                gap: 8px; margin-bottom: 10px;
            }
            .export-float-title {
                display: flex; align-items: center; gap: 8px;
                font-size: 13.5px; font-weight: 700;
            }
            .export-float-actions { display: flex; align-items: center; gap: 8px; }
            /* 计时徽章：等宽数字，秒数跳动时不抖动 */
            .export-timer-badge {
                display: inline-flex; align-items: center; gap: 3px;
                font-size: 12px; font-variant-numeric: tabular-nums;
                padding: 2px 9px; border-radius: 20px;
                background: var(--archive-bg); border: 1px solid var(--archive-border);
                color: var(--archive-text-secondary);
            }
            .export-float-bar-track {
                height: 8px; border-radius: 5px;
                background: var(--archive-bg);
                border: 1px solid var(--archive-border);
                overflow: hidden;
            }
            .export-float-bar {
                height: 100%; width: 0%; border-radius: 5px;
                background: var(--archive-primary);
                transition: width .35s ease;
            }
            /* 进行中：进度条上叠加一条流动高光，直观表达"还在跑，没卡死" */
            .export-float-bar.animating {
                background-image: linear-gradient(90deg, var(--archive-primary) 0%, #93c5fd 50%, var(--archive-primary) 100%);
                background-size: 200% 100%;
                animation: exportBarFlow 1.3s linear infinite;
            }
            @keyframes exportBarFlow {
                from { background-position: 200% 0; }
                to   { background-position: -200% 0; }
            }
            /* ── 五步阶段条：已完成=绿点，进行中=蓝点+高亮文字 ── */
            .export-steps { display: flex; align-items: center; flex-wrap: wrap; gap: 4px; margin: 4px 0 12px; }
            .export-step { display: inline-flex; align-items: center; gap: 5px; font-size: 12px; color: var(--archive-text-secondary); }
            .export-step .step-dot { width: 8px; height: 8px; border-radius: 50%; background: var(--archive-border); }
            .export-step.done { color: var(--archive-text); }
            .export-step.done .step-dot { background: var(--archive-success, #10b981); }
            .export-step.active { color: var(--archive-primary); font-weight: 700; }
            .export-step.active .step-dot {
                background: var(--archive-primary);
                box-shadow: 0 0 0 3px rgba(37, 99, 235, 0.18);
            }
            .export-step .step-arrow { color: var(--archive-border); margin: 0 3px; }

            /* ── 当前动作 + 百分比 ── */
            .export-progress-line { display: flex; align-items: center; justify-content: space-between; gap: 10px; margin: 2px 0 6px; }
            .export-current-text {
                font-size: 12.5px; color: var(--archive-text-secondary);
                overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
            }
            .export-percent { font-size: 13px; color: var(--archive-success, #10b981); font-variant-numeric: tabular-nums; }

            /* ── 看板/日志的分区标题行 ── */
            .export-board-head {
                display: flex; align-items: center; justify-content: space-between;
                font-size: 12.5px; font-weight: 600; margin: 12px 0 6px;
            }
            .export-link-btn {
                background: none; border: none; padding: 0; cursor: pointer;
                color: var(--archive-primary); font-size: 12px;
            }
            .export-link-btn:hover { text-decoration: underline; }

            /* ── 篇目进度看板：每篇一个小胶囊，绿=成功 / 红=失败 / 灰=待处理 ── */
            .export-board { display: flex; flex-wrap: wrap; gap: 5px; max-height: 92px; overflow-y: auto; }
            .export-board-chip {
                font-size: 11px; padding: 2px 8px; border-radius: 6px;
                border: 1px solid var(--archive-border); background: var(--archive-bg);
                color: var(--archive-text-secondary);
                max-width: 170px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
            }
            .export-board-chip.ok {
                background: rgba(16, 185, 129, 0.12); border-color: rgba(16, 185, 129, 0.40);
                color: var(--archive-success, #10b981);
            }
            .export-board-chip.fail {
                background: rgba(239, 68, 68, 0.12); border-color: rgba(239, 68, 68, 0.40);
                color: #ef4444;
            }

            /* ── 实时执行日志：终端式黑底，自动滚到底部 ── */
            .export-log {
                background: #0f172a; color: #cbd5e1;
                font-family: Consolas, Monaco, "Courier New", monospace;
                font-size: 11.5px; line-height: 1.65;
                border-radius: 8px; padding: 8px 10px;
                height: 128px; overflow-y: auto;
                white-space: pre-wrap; word-break: break-all;
            }
            .export-log .log-time { color: #64748b; }
            .export-log .log-line.ok  { color: #34d399; }
            .export-log .log-line.err { color: #f87171; }
            .export-log .log-line.sys { color: #93c5fd; }
            .export-float-subtitle { font-size: 12.5px; font-weight: 600; margin: 10px 0 6px; }
            .export-float-links { display: flex; gap: 6px; flex-wrap: wrap; margin-bottom: 10px; }
            /* 转圈指示器：转动即为"仍在进行中" */
            .export-spinner {
                width: 14px; height: 14px; flex-shrink: 0; border-radius: 50%;
                border: 2px solid rgba(37, 99, 235, 0.25);
                border-top-color: var(--archive-primary);
                animation: exportSpin .7s linear infinite;
            }
            .export-spinner.done {
                border-color: var(--archive-success, #10b981);
                border-top-color: var(--archive-success, #10b981);
                animation: none;
            }
            @keyframes exportSpin { to { transform: rotate(360deg); } }
        `;
        document.head.appendChild(style);
    }

    /* ================= 精致自定义下拉菜单 ================= */

    const CUSTOM_SELECT_CONFIG = [
        { id: "account-select", cls: "cs-lg", prefix: "" },
        { id: "album-filter-select", cls: "", prefix: "" },
        { id: "date-filter-select", cls: "", prefix: "" },
        { id: "sort-order-select", cls: "cs-align-right", prefix: "" },
        { id: "image-mode", cls: "", prefix: "配图" },
        { id: "naming-mode", cls: "", prefix: "命名" },
    ];
    const CHEVRON_SVG = `<svg class="cs-chevron" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="6 9 12 15 18 9"/></svg>`;
    const CHECK_SVG = `<svg class="cs-check" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>`;

    function closeAllCustomSelects(exceptWrap) {
        document.querySelectorAll(".cs-wrap.open").forEach(function (w) {
            if (w !== exceptWrap) w.classList.remove("open");
        });
    }

    function formatSelectOptionParts(selId, opt) {
        const text = opt.textContent || "";
        const val = opt.value || "";
        if (selId === "account-select") {
            const m = text.match(/^\[(直连|归档)\]\s*(.*)$/);
            if (m) return { tag: m[1], label: m[2], meta: "", isAction: false };
            return { tag: "", label: text, meta: "", isAction: false };
        }
        if (val === "__collect__") {
            return { tag: "", label: "+ 按合集采集…", meta: "", isAction: true };
        }
        if (val === "custom" && text.indexOf("自定义") === 0) {
            return { tag: "", label: "自定义日期…", meta: "", isAction: true };
        }
        const cntM = text.match(/^(.*?)\s*\((\d+)\s*篇?\)$/);
        if (cntM) {
            return { tag: "", label: cntM[1].trim(), meta: cntM[2], isAction: false };
        }
        return { tag: "", label: text, meta: "", isAction: false };
    }

    function initCustomSelects() {
        CUSTOM_SELECT_CONFIG.forEach(function (cfg) {
            const sel = document.getElementById(cfg.id);
            if (!sel || sel.dataset.csReady === "1") return;
            sel.dataset.csReady = "1";
            sel.classList.add("cs-native-hidden");

            const wrap = document.createElement("div");
            wrap.className = "cs-wrap" + (cfg.cls ? " " + cfg.cls : "");
            wrap.dataset.for = cfg.id;

            const trigger = document.createElement("button");
            trigger.type = "button";
            trigger.className = "cs-trigger";
            trigger.title = sel.title || "";
            trigger.innerHTML = `<span class="cs-label"></span>${CHEVRON_SVG}`;

            const menu = document.createElement("div");
            menu.className = "cs-menu";

            sel.parentNode.insertBefore(wrap, sel);
            wrap.appendChild(trigger);
            wrap.appendChild(menu);
            wrap.appendChild(sel);

            trigger.addEventListener("click", function (e) {
                e.stopPropagation();
                const willOpen = !wrap.classList.contains("open");
                closeAllCustomSelects(wrap);
                const moreDrop = document.getElementById("more-export-dropdown");
                if (moreDrop) moreDrop.classList.remove("open");
                if (willOpen) {
                    syncCustomSelect(cfg.id);
                    wrap.classList.add("open");
                } else {
                    wrap.classList.remove("open");
                }
            });

            menu.addEventListener("click", function (e) {
                const item = e.target.closest(".cs-item");
                if (!item) return;
                e.stopPropagation();
                const nextVal = item.dataset.value;
                wrap.classList.remove("open");
                sel.value = nextVal;
                sel.dispatchEvent(new Event("change", { bubbles: true }));
                syncCustomSelect(cfg.id);
            });

            syncCustomSelect(cfg.id);
        });

        if (!window.__csGlobalBound) {
            window.__csGlobalBound = true;
            document.addEventListener("click", function () { closeAllCustomSelects(null); });
            document.addEventListener("keydown", function (e) {
                if (e.key === "Escape") closeAllCustomSelects(null);
            });
        }
    }

    function syncCustomSelect(id) {
        const sel = document.getElementById(id);
        if (!sel) return;
        const wrap = sel.closest(".cs-wrap");
        if (!wrap) return;
        const labelEl = wrap.querySelector(".cs-label");
        const menu = wrap.querySelector(".cs-menu");
        if (!labelEl || !menu) return;

        const opts = Array.prototype.slice.call(sel.options);
        const curOpt = opts[sel.selectedIndex] || opts[0];
        const cfg = CUSTOM_SELECT_CONFIG.find(function (c) { return c.id === id; });
        const prefix = (cfg && cfg.prefix) || "";
        if (curOpt) {
            const p = formatSelectOptionParts(id, curOpt);
            labelEl.innerHTML = (prefix ? `<span class="cs-prefix">${escapeHtml(prefix)}</span>` : "") + escapeHtml(p.label);
        } else {
            labelEl.textContent = "";
        }

        const htmlParts = [];
        opts.forEach(function (opt) {
            const p = formatSelectOptionParts(id, opt);
            const active = (opt.value === sel.value && !p.isAction);
            if (p.isAction && htmlParts.length) {
                htmlParts.push('<div class="cs-sep"></div>');
            }
            const tagHtml = p.tag ? `<span class="cs-tag">${escapeHtml(p.tag)}</span>` : "";
            const rightHtml = active
                ? CHECK_SVG
                : (p.meta ? `<span class="cs-item-meta">${escapeHtml(p.meta)}</span>` : "");
            htmlParts.push(
                `<button type="button" class="cs-item${active ? " active" : ""}${p.isAction ? " cs-action" : ""}" data-value="${escapeHtml(opt.value)}">`
                + `<span class="cs-item-main">${tagHtml}<span>${escapeHtml(p.label)}</span></span>`
                + rightHtml
                + `</button>`
            );
        });
        menu.innerHTML = htmlParts.join("");
    }

    function syncAllCustomSelects() {
        CUSTOM_SELECT_CONFIG.forEach(function (cfg) { syncCustomSelect(cfg.id); });
    }

    /* ================= 数据加载 ================= */

    /**
     * 初始化公众号下拉框，并按需自动选中
     */
    async function initAccountSelect(preferFakeId) {
        const sel = document.getElementById("account-select");
        try {
            const { data } = await fetchJSON("/api/accounts");
            accountsList = data.accounts || [];
        } catch (err) {
            sel.innerHTML = '<option value="">公众号列表加载失败</option>';
            showToast("公众号列表加载失败", "error");
            return;
        }

        if (!accountsList.length) {
            sel.innerHTML = '<option value="">暂无收藏的公众号</option>';
            document.getElementById("article-list").innerHTML = `
                <div class="archive-empty" style="padding:24px 0;">
                    <p>请先到「公众号管理」添加并收藏公众号</p>
                    <button class="archive-btn archive-btn-primary" onclick="window.location.hash='accounts'">去公众号管理</button>
                </div>`;
            return;
        }

        sel.innerHTML = '<option value="">请选择公众号…</option>' + accountsList.map(function (a) {
            const isImported = a.fakeid && (String(a.fakeid).startsWith("IMP_") || a.is_imported);
            const tag = isImported ? "[直连] " : "[归档] ";
            return `<option value="${escapeHtml(a.fakeid)}">${tag}${escapeHtml(a.nickname || a.account)}</option>`;
        }).join("");

        // 优先选中 hash 指定的；否则不自动选（避免一进页面就打接口）
        const target = preferFakeId && accountsList.some(function (a) { return String(a.fakeid) === String(preferFakeId); })
            ? preferFakeId : "";
        if (target) sel.value = target;
        syncCustomSelect("account-select");
        syncLoadButtonState();

        if (target) return switchAccount(target);
    }

    /**
     * 切换公众号：有会话缓存直接恢复（中断过的自动续拉），否则自动开始全量加载
     */
    async function switchAccount(fakeid) {
        // 中断可能还在进行的旧加载循环
        loadAbortFlag = true;
        // 等待旧加载真正停下来（最多约 2 秒），避免新加载被 isLoadingAll 挡住
        let waited = 0;
        while (isLoadingAll && waited < 2000) {
            await new Promise(function (r) { setTimeout(r, 50); });
            waited += 50;
        }

        currentFakeId = String(fakeid);
        const selEl = document.getElementById("account-select");
        if (selEl && Array.prototype.some.call(selEl.options, function (o) { return String(o.value) === currentFakeId; })) {
            selEl.value = currentFakeId;
            syncCustomSelect("account-select");
        }
        const acc = accountsList.find(function (a) { return String(a.fakeid) === currentFakeId; });
        currentAccountName = (acc && (acc.nickname || acc.account)) || "unknown";

        // 顶部账号信息条
        const bar = document.getElementById("account-info-bar");
        if (acc) {
            bar.style.display = "flex";
            const avatar = document.getElementById("account-avatar");
            avatar.style.display = "";
            avatar.src = acc.round_head_img || acc.image || "";
            document.getElementById("account-name").textContent = currentAccountName;
            document.getElementById("account-fakeid").textContent = "fakeid: " + currentFakeId;
        } else {
            bar.style.display = "none";
        }

        // ── 优先读本地保存的文章列表（后端持久化），绝不自动重复抓取 ──
        // 只有该公众号从未抓取过（无本地缓存）时才自动开始首次加载
        let saved = null;
        try {
            const { data } = await fetchJSON(`/api/articles/cached-list/${encodeURIComponent(currentFakeId)}`);
            if (data && data.cached) saved = data;
        } catch (err) { /* 本地缓存读取失败按无缓存处理 */ }

        if (saved && saved.articles && saved.articles.length) {
            allArticles = saved.articles;
            selectedLinks.clear();
            selectedAlbumId = "";
            selectedDateFilter = "";
            customDateFrom = "";
            customDateTo = "";
            loadInterrupted = !saved.done; // 上次没抓完 → 提示用户点"继续加载"
            // 仅使用缓存记录的真实群发槽位 offset 续拉；旧版缓存无此字段时从 0 补拉去重，绝不用文章篇数跳页
            nextLoadOffset = (!saved.done && typeof saved.next_offset === "number" && saved.next_offset > 0)
                ? saved.next_offset
                : 0;
            // 本次数据直接来自本地档案，没有联网：来源徽章如实标注
            updateActualChannelPill(saved.is_imported ? "import" : "native");
            refreshAlbumFilterOptions();
            refreshDateFilterOptions("");
            refreshSortOptions();
            refreshCountBadge();
            renderTable();
            setLoadButtonState(false);
            if (saved.done) {
                const el = document.getElementById("load-status");
                if (el) {
                    const dt = saved.updated_at ? new Date(saved.updated_at * 1000) : null;
                    const shortTime = (dt && !isNaN(dt.getTime()))
                        ? `${String(dt.getMonth() + 1).padStart(2, "0")}/${String(dt.getDate()).padStart(2, "0")} ${String(dt.getHours()).padStart(2, "0")}:${String(dt.getMinutes()).padStart(2, "0")}`
                        : "";
                    const srcLabel = saved.is_imported ? "导入档案" : "本地归档";
                    el.innerHTML = `<span class="art-status-dot" style="background:var(--archive-success,#10b981);"></span>${srcLabel}${shortTime ? " · " + shortTime : ""}`;
                    el.style.color = "var(--archive-text-muted)";
                }
            } else {
                // 上次没抓完：明确提示，等待用户主动续拉，不自动打接口
                setLoadStatus("interrupted");
            }
        } else {
            allArticles = [];
            selectedLinks.clear();
            selectedAlbumId = "";
            selectedDateFilter = "";
            customDateFrom = "";
            customDateTo = "";
            loadInterrupted = false;
            nextLoadOffset = 0;
            refreshAlbumFilterOptions();
            refreshDateFilterOptions("");
            refreshSortOptions();
            refreshCountBadge();
            renderTable();
            setLoadStatus("");
            loadAllArticles(false); // 首次抓取该公众号
        }
    }

    /**
     * 全量加载文章：自动循环翻页，直到接口告知没有更多。
     * 断点续拉：如果之前因限频中断，再次调用会从已加载位置继续，不从头来。
     */
    async function loadAllArticles(force) {
        if (!currentFakeId) { showToast("请先选择公众号", "warning"); return; }
        if (isLoadingAll) { showToast("正在加载中，请稍候…", "info"); return; }

        if (force) {
            // 强制重来：清空已有数据与选择
            allArticles = [];
            selectedLinks.clear();
            nextLoadOffset = 0;
        }
        // 断点续拉使用真实的微信读书群发槽位游标 nextLoadOffset，绝不能用 allArticles.length
        // （一推多文时文章篇数远大于群发槽位数，用篇数当 offset 会直接跳过整段历史文章）
        const startBegin = force ? 0 : nextLoadOffset;
        const isResume = !force && allArticles.length > 0 && startBegin > 0;

        isLoadingAll = true;
        loadAbortFlag = false;
        setLoadButtonState(true, isResume ? "继续加载…" : "加载中…");
        setLoadStatus("loading");
        setListPlaceholder(isResume ? "正在从断点继续加载…" : "正在加载全部文章…");

        let begin = startBegin;
        let hadError = false;
        let needsCaptureOccurred = false;
        // 【精准提示·2026-10-21】用于跨 catch/finally 传递"服务端限流"文案。
        // 限流必须做成"常驻提示"，不能让 finally 里"暂无文章"之类逻辑把它覆盖掉。
        let limitErrorMsg = "";
        const ownerFakeId = currentFakeId; // 记录本次加载归属，防止切换账号后把数据写错缓存

        try {
            while (true) {
                if (loadAbortFlag) break; // 用户切换了账号，立即停止

                // 联网拉取循环始终带 refresh=1，避免被每页增量落盘的本地缓存反过来拦截；
                // 后端对导入数据包（is_imported）仍会保护，不会绕过导入档案。
                const url = `/api/articles/list/${encodeURIComponent(currentFakeId)}?begin=${begin}&count=${PAGE_SIZE}&channel=${encodeURIComponent(currentChannelMode)}&refresh=1`;
                const { ok, status, data } = await fetchJSON(url);

                if (loadAbortFlag) break;

                // MMTLS 直连已移除：正常情况下不会再返回 needs_capture；
                // 若后端仍返回，统一按"暂无归档"处理，引导用户用微信读书通道或导入数据包
                if (data && data.needs_capture) {
                    needsCaptureOccurred = true;
                    hadError = false;
                    allArticles = [];
                    setLoadStatus("");
                    const listEl = document.getElementById("article-list");
                    if (listEl) {
                        listEl.innerHTML = `
                            <div class="archive-empty" style="padding:36px 20px;text-align:center;">
                                <p style="margin:0 0 10px;font-weight:700;color:var(--archive-text);">暂未获取到该公众号的文章</p>
                                <p style="margin:0 auto 16px;max-width:520px;font-size:13px;line-height:1.8;color:var(--archive-text-secondary);">
                                    请确认已扫码登录微信读书，且该公众号能在微信读书中搜索到；也可以用「导入数据包」补充本地历史档案。
                                </p>
                                <button class="archive-btn archive-btn-primary" onclick="document.getElementById('weread-login-btn') && document.getElementById('weread-login-btn').click()">扫码登录微信读书</button>
                            </div>`;
                    }
                    break;
                }

                // 后端对限频返回 429 + 明确文案；未登录 401；其余错误统一提示
                if (!ok || data.error) {
                    hadError = true;
                    const msg = data.error || `请求失败（HTTP ${status}）`;
                    // 【精准提示·2026-10-21】识别"微信读书服务端限流"类错误。
                    // 为什么单独处理：这类错误原来只弹一次 toast——toast 一闪而过、长文案会被截断，
                    // 用户根本看不到"该怎么办"，于是反复点击同步，反而把服务端限流窗口越刷越长。
                    // 这里改成"列表区常驻卡片 + 状态条"双通道展示，并给出两个可直接点击的出路。
                    const isParamError = status === 400 || /-2003|参数格式错误|标识格式无效/.test(msg);
                    const isVerifyRequired = /-2041|安全激活|人工验证/.test(msg);
                    const isRateLimit = !isParamError && (status === 429 || isVerifyRequired || /限流|频率|保护性冷却|-2014|冷却|499/.test(msg));
                    if (isRateLimit) {
                        limitErrorMsg = msg;
                        showToast(isVerifyRequired ? "微信读书要求安全激活/验证（-2041）" : "微信读书接口受限：请查看下方真实原因与处理方式", "warning");
                    } else {
                        showToast(msg, "error");
                    }
                    if (!allArticles.length) {
                        if (isRateLimit) {
                            renderRateLimitCard(msg);
                        } else {
                            document.getElementById("article-list").innerHTML = `
                            <div class="archive-empty" style="padding:24px 0;">
                                <p style="color:var(--archive-danger);">${escapeHtml(msg)}</p>
                                ${status === 401 ? '<button class="archive-btn archive-btn-primary" onclick="window.location.reload()">刷新重试</button>' : ''}
                            </div>`;
                        }
                    }
                    break;
                }

                const pageArticles = data.articles || [];
                // 记录后端本次实际使用的通道（client=微信客户端直连 / weread=微信读书 / native=本地归档 / import=导入），
                // 并立刻在「本次来源」徽章上显示出来，让用户一眼看清这批文章是怎么来的。
                if (data.channel) {
                    lastChannel = data.channel;
                    updateActualChannelPill(lastChannel);
                }
                // 按 link 去重合并（接口可能在翻页间返回重复条目）
                const seen = new Set(allArticles.map(function (a) { return normalizeLink(a.link); }));
                let added = 0;
                pageArticles.forEach(function (a) {
                    const key = normalizeLink(a.link);
                    if (!key || seen.has(key)) return;
                    seen.add(key);
                    allArticles.push(a);
                    added++;
                });

                renderTable(true); // 增量渲染：只追加新行，避免整表重建
                refreshCountBadge();

                // 按后端返回的 consumed（微信读书通道为群发槽位步长 eff_count）推进 offset，
                // 并先更新游标再增量落盘，确保中途刷新或中断时保存的 next_offset 精确无误。
                const consumed = (typeof data.consumed === "number")
                    ? data.consumed
                    : (pageArticles.length || added);
                begin += Math.max(1, consumed);
                nextLoadOffset = begin;

                // 【增量落盘·2026-10-21】每抓完一页就立刻把已拿到的数据及真实 next_offset 写进本地缓存
                if (allArticles.length) {
                    await saveArticleList(ownerFakeId, false, true, begin);
                }

                // 没有更多了：can_msg_continue 为 0，或本页没有消费到任何原始条目
                if (!data.can_msg_continue || !consumed) break;

                // 翻页间隔：温柔对待微信读书接口
                await new Promise(function (r) { setTimeout(r, PAGE_DELAY_MS); });
            }
        } catch (err) {
            console.error("全量加载失败:", err);
            hadError = true;
            showToast("加载失败：" + (err.message || err), "error");
        } finally {
            const aborted = loadAbortFlag; // 先快照，避免误读下一次加载的状态
            isLoadingAll = false;
            // 只有当前仍停留在发起加载的账号时，才更新它的缓存与按钮状态
            if (currentFakeId === ownerFakeId) {
                // 中断（但已拿到部分数据）→ 标记可续拉；正常结束 → 清除标记
                loadInterrupted = hadError && allArticles.length > 0;
                setLoadButtonState(false);
                refreshAlbumFilterOptions(selectedAlbumId);
                refreshDateFilterOptions(selectedDateFilter);
                refreshSortOptions();
                refreshCountBadge();
                // 明确的完成/中断状态提示
                if (needsCaptureOccurred) {
                    setLoadStatus("");
                } else if (limitErrorMsg) {
                    // 【精准提示·2026-10-21】限流优先：状态条保留"服务端限流"口径，
                    // 不清空、也不被"暂无文章"覆盖，用户一眼能看到原因和等待建议。
                    setLoadStatus("rate_limit");
                } else if (loadInterrupted) {
                    setLoadStatus("interrupted");
                } else if (allArticles.length) {
                    setLoadStatus("done");
                } else {
                    setLoadStatus("");
                    if (!hadError) {
                        setListPlaceholder("该公众号暂无文章，或接口未返回数据");
                    }
                }

                // ── 自动保存到本地（后端持久化）──
                // 只要抓到了数据就存：完整抓完存 done=true（清空游标）；中断也存 done=false 及真实 next_offset。
                // 之后进页面直接用这份本地缓存，不再重复调用微信读书接口。
                if (allArticles.length) {
                    const isDone = loadInterrupted ? false : !aborted;
                    if (isDone) nextLoadOffset = 0;
                    else nextLoadOffset = begin;
                    saveArticleList(ownerFakeId, isDone, false, isDone ? 0 : begin);
                }
            }
        }
    }

    /**
     * 把当前公众号的文章列表保存到后端本地磁盘（持久化缓存）
     * @param {string} fakeid     归属公众号 fakeid（用本次加载的 ownerFakeId，避免串档）
     * @param {boolean} done      是否已完整抓完（false = 还没抓完，下次提示"继续加载"）
     * @param {boolean} silent    静默模式：抓取过程中的逐页落盘不弹提示，避免刷屏；
     *                            只有整轮结束的最终一次保存才弹"已保存 N 篇"。
     * @param {number} nextOffset 未抓完时的真实翻页游标（群发槽位 offset）
     */
    async function saveArticleList(fakeid, done, silent, nextOffset) {
        try {
            const { ok, data } = await postJSON(`/api/articles/cached-list/${encodeURIComponent(fakeid)}`, {
                articles: allArticles,
                done: !!done,
                next_offset: done ? 0 : Math.max(0, Number(nextOffset || 0)),
                nickname: currentAccountName
            });
            if (ok && data.success && !silent) {
                showToast(`已保存「${currentAccountName}」${data.count} 篇文章到本地`, "success");
            }
        } catch (err) { /* 保存失败不影响浏览，下次加载会重新保存 */ }
    }

    /* ================= 渲染 ================= */

    function refreshCountBadge() {
        const badge = document.getElementById("count-badge");
        if (!badge) return;
        if (isLoadingAll) {
            badge.innerHTML = `已加载 <b>${allArticles.length}</b> 篇…`;
        } else {
            badge.innerHTML = `<b>${allArticles.length}</b> 篇`;
        }
    }

    /**
     * 更新「本次来源」徽章：把后端返回的 channel 翻译成人话
     *   client = 微信客户端直连（真正从微信客户端抓到了列表）
     *   weread = 微信读书通道（扫码登录后抓取）
     *   native = 直接命中本地归档文件，本次没有联网
     *   import = 来自导入的数据包
     */
    function updateActualChannelPill(channel) {
        const el = document.getElementById("actual-channel-pill");
        if (!el) return;
        const map = {
            client: { text: "本次来源：微信客户端直连", color: "#2563eb" },
            weread: { text: "本次来源：微信读书", color: "#10b981" },
            native: { text: "本次来源：本地归档（未联网）", color: "#6b7280" },
            import: { text: "本次来源：导入数据包", color: "#8b5cf6" },
        };
        const info = map[channel] || { text: "本次来源：未知", color: "#6b7280" };
        el.textContent = info.text;
        el.style.color = info.color;
        // 有真实来源才显示，避免出现「待加载」这类占位文案
        el.style.display = "";
    }

    /**
     * 加载状态条：明确告知用户"文章是否已经加载完成"
     * state: loading=加载中 / done=已加载完成（口径随通道而变） / interrupted=中断可续拉
     */
    function setLoadStatus(state) {
        const el = document.getElementById("load-status");
        if (!el) return;
        if (state === "loading") {
            el.innerHTML = `<span class="art-status-dot" style="background:var(--archive-warning,#f59e0b);"></span>正在同步…`;
            el.style.color = "var(--archive-text-secondary)";
        } else if (state === "done") {
            const doneMap = {
                client: "已同步 · 微信直连",
                weread: "已同步 · 微信读书",
                native: "本地归档",
                import: "导入档案",
            };
            el.innerHTML = `<span class="art-status-dot" style="background:var(--archive-success,#10b981);"></span>${doneMap[lastChannel] || "已同步全部"}`;
            el.style.color = "var(--archive-text-muted)";
        } else if (state === "interrupted") {
            el.innerHTML = `<span class="art-status-dot" style="background:var(--archive-danger,#ef4444);"></span>同步中断（已加载 ${allArticles.length} 篇），可继续加载`;
            el.style.color = "var(--archive-danger, #ef4444)";
        } else if (state === "rate_limit") {
            const tip = allArticles.length
                ? `服务端限流中断（已加载 ${allArticles.length} 篇），建议静默 30~60 分钟后再试`
                : "微信读书触发限流，建议静默 30~60 分钟或切换账号";
            el.innerHTML = `<span class="art-status-dot" style="background:var(--archive-danger,#ef4444);"></span>${tip}`;
            el.style.color = "var(--archive-danger, #ef4444)";
        } else {
            el.textContent = "";
        }
    }

    function renderNeedsCaptureCard(msg) {
        const listEl = document.getElementById("article-list");
        if (!listEl) return;
        const targetTitle = currentAccountName ? `「${escapeHtml(currentAccountName)}」` : "当前公众号";
        listEl.innerHTML = `
            <div class="archive-empty" style="padding:36px 20px;text-align:center;">
                <div style="display:inline-flex;align-items:center;justify-content:center;width:48px;height:48px;border-radius:2px;background:var(--archive-bg);border:1px solid var(--archive-border-strong);margin-bottom:14px;color:var(--archive-text);">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="2" width="20" height="8" rx="2" ry="2"></rect><rect x="2" y="14" width="20" height="8" rx="2" ry="2"></rect><line x1="6" y1="6" x2="6.01" y2="6"></line><line x1="6" y1="18" x2="6.01" y2="18"></line></svg>
                </div>
                <h3 style="margin:0 0 10px;font-size:16px;color:var(--archive-text);">【MMTLS 原生协议直连】尚未完成 ${targetTitle} 本地历史归档</h3>
                <p style="max-width:620px;margin:0 auto 16px;font-size:13px;line-height:1.8;color:var(--archive-text-secondary);">
                    本通道采用<b>微信底层原生协议直连</b>，彻底脱离微信读书，<b style="color:var(--archive-text);">零频控冷却、不借用微信读书会话、绝无 429 报错</b>！<br>
                    若您已在电脑微信中点开了该公众号主页，点击<b>「立即同步推文」</b>即可开始全量采集；或点击<b>「直连向导」</b>查看 3 步操作说明。
                </p>
                <div style="display:flex;justify-content:center;gap:12px;flex-wrap:wrap;margin-top:14px;">
                    <button id="card-try-sync-btn" class="archive-btn archive-btn-primary" style="font-weight:700;">立即同步推文</button>
                    <button id="card-launch-guide-btn" class="archive-btn archive-btn-secondary">查看直连向导 (3 步指引)</button>
                    <button id="card-import-btn" class="archive-btn archive-btn-secondary">导入数据包</button>
                </div>
            </div>`;
        const syncBtn = document.getElementById("card-try-sync-btn");
        if (syncBtn) {
            syncBtn.addEventListener("click", function () {
                loadAllArticles(true);
            });
        }
        const guideBtn = document.getElementById("card-launch-guide-btn");
        if (guideBtn) {
            guideBtn.addEventListener("click", function () {
                openMmtlsGuideModal(currentFakeId, currentAccountName);
            });
        }
        const iBtn = document.getElementById("card-import-btn");
        if (iBtn) {
            iBtn.addEventListener("click", function () {
                openImportModal(currentFakeId, currentAccountName);
            });
        }
    }

    function setListPlaceholder(text) {
        if (!text) return;
        if (allArticles.length === 0) {
            document.getElementById("article-list").innerHTML =
                `<div class="archive-empty" style="padding:24px 0;"><p>${escapeHtml(text)}</p></div>`;
        }
    }

    /**
     * 「微信读书服务端限流」常驻提示卡片
     * 【精准提示·2026-10-21】用户明确要求：提示必须准确、精准，让用户一眼知道"该怎么做"。
     * 因此这里不是弹一个转瞬即逝的 toast，而是把完整说明 + 两个可直接点击的出路常驻在列表区：
     *   1) 切换账号：扫码登录另一个微信号，绕开当前被限流的账号；
     *   2) 稍后重试：完全静默一段时间后再同步（明确告知服务端窗口远长于本地冷却计时）。
     * 说明：本函数由 loadAllArticles 在识别到限流错误且列表为空时调用。
     */
    function renderRateLimitCard(msg) {
        const listEl = document.getElementById("article-list");
        if (!listEl) return;
        const isVerify = /-2041|安全激活|人工验证/.test(msg || "");
        const isRate = !isVerify && /-2014|频率限流/.test(msg || "");
        const title = isVerify
            ? "微信读书要求安全激活 / 人工验证 (-2041)"
            : (isRate ? "微信读书服务端触发频率限流 (-2014)" : "微信读书接口拒绝请求");
        listEl.innerHTML = `
            <div class="archive-empty" style="padding:30px 20px;text-align:center;">
                <div style="display:inline-flex;align-items:center;justify-content:center;width:48px;height:48px;border-radius:2px;background:var(--archive-bg);border:1px solid var(--archive-border-strong);margin-bottom:14px;color:var(--archive-warning,#f59e0b);">
                    <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><line x1="12" y1="8" x2="12" y2="12"></line><line x1="12" y1="16" x2="12.01" y2="16"></line></svg>
                </div>
                <h3 style="margin:0 0 10px;font-size:16px;color:var(--archive-warning,#f59e0b);">${escapeHtml(title)}</h3>
                <p style="max-width:640px;margin:0 auto 12px;font-size:13px;line-height:1.9;color:var(--archive-text-secondary);">${escapeHtml(msg)}</p>
                <div style="max-width:640px;margin:0 auto 16px;text-align:left;background:var(--archive-bg);border:1px solid var(--archive-border);border-radius:8px;padding:12px 16px;font-size:12.5px;line-height:2;color:var(--archive-text-secondary);">
                    <div style="font-weight:700;color:var(--archive-text);margin-bottom:4px;">排查指引（请根据上方实际 errcode 操作）：</div>
                    <div><b style="color:var(--archive-text);">① 安全激活 / -2041（并非限流）：</b>在<b style="color:var(--archive-text);">手机微信读书 App</b> 里搜索任意公众号并点开读一篇（若出现验证请完成），回来点下方「清除冷却并重试」。</div>
                    <div><b style="color:var(--archive-text);">② 频率限流 / -2014：</b>微信读书会对高频或第三方调用做账号级风控（小黑屋可能持续 24~72 小时，仅换 WiFi/热点往往无效）。</div>
                    <div><b style="color:var(--archive-text);">③ 确认真的切换了新账号：</b>旧版在已有账号在线时点「切换账号」会误判秒关弹窗！新版已修复，请先点「退出登录」或确认扫码后顶部昵称确实已变化。</div>
                    <div><b style="color:var(--archive-text);">④ 参数错误 / -2003：</b>不是账号问题，请在「公众号管理」粘贴该公众号任意一篇文章链接重新建档。</div>
                </div>
                <div style="display:flex;justify-content:center;gap:12px;flex-wrap:wrap;">
                    <button id="rate-limit-switch-account-btn" class="archive-btn archive-btn-primary" style="font-weight:700;">切换账号（扫码登录另一个微信号）</button>
                    <button id="rate-limit-clear-retry-btn" class="archive-btn archive-btn-secondary">清除冷却并重试</button>
                </div>
                <div style="margin-top:12px;font-size:12px;color:var(--archive-text-muted);">
                    如需单号超长全量历史代采、含阅读/点赞数据报表或企业多号定制，可 <a href="javascript:void(0)" onclick="window.openCustomServiceModal && window.openCustomServiceModal()" style="color:var(--archive-accent);font-weight:600;text-decoration:none;">联系作者协助 ›</a>
                </div>
            </div>`;
        const switchBtn = document.getElementById("rate-limit-switch-account-btn");
        if (switchBtn) {
            switchBtn.addEventListener("click", function () { openWereadLoginModal(); });
        }
        const retryBtn = document.getElementById("rate-limit-clear-retry-btn");
        if (retryBtn) {
            retryBtn.addEventListener("click", async function () {
                await postJSON("/api/auth/clear-cooldown", {});
                refreshWereadAccountPill();
                loadAllArticles(false);
            });
        }
    }

    function setLoadButtonState(busy, text) {
        const btn = document.getElementById("load-all-btn");
        if (!btn) return;
        btn.disabled = busy || !currentFakeId;
        btn.className = "archive-btn archive-btn-primary";
        btn.style.fontWeight = "700";
        btn.textContent = busy
            ? (text || "归档同步中…")
            : (allArticles.length ? "刷新 / 同步推文" : "同步最新推文");
    }

    // 切换账号后同步按钮可用态
    function syncLoadButtonState() {
        setLoadButtonState(false);
    }

    /** 排序方式 → 人类可读文案（导出弹窗里告诉用户"文件按什么顺序排"） */
    const SORT_LABELS = {
        newest: "从新到旧",
        oldest: "从旧到新",
        reads: "按阅读量降序",
        likes: "按点赞量降序"
    };

    /** 判断当前公众号列表是否包含真实互动数据（阅读量/点赞/在看） */
    function hasEngagementData() {
        return allArticles.some(function (a) {
            return Number(a.read_num || 0) > 0 || Number(a.like_num || 0) > 0 || Number(a.looking_num || 0) > 0;
        });
    }

    /** 根据是否存在互动数据动态生成排序选项（无数据时隐藏无意义的阅读/点赞排序） */
    function refreshSortOptions() {
        const sel = document.getElementById("sort-order-select");
        if (!sel) return;
        const hasReads = allArticles.some(function (a) { return Number(a.read_num || 0) > 0; });
        const hasLikes = allArticles.some(function (a) { return Number(a.like_num || 0) > 0; });
        const prev = sel.value || (sortOldestFirst ? "oldest" : "newest");

        let html = `<option value="newest">从新到旧</option><option value="oldest">从旧到新</option>`;
        if (hasReads) html += `<option value="reads">按阅读量</option>`;
        if (hasLikes) html += `<option value="likes">按点赞量</option>`;
        sel.innerHTML = html;

        const exists = Array.prototype.some.call(sel.options, function (o) { return o.value === prev; });
        sel.value = exists ? prev : "newest";
        sortOldestFirst = sel.value === "oldest";
        syncCustomSelect("sort-order-select");
    }

    /** 当前排序方式（与工具栏下拉保持一致；下拉不存在时回退到内存变量） */
    function currentSortValue() {
        const el = document.getElementById("sort-order-select");
        return (el && el.value) || (sortOldestFirst ? "oldest" : "newest");
    }

    /**
     * 按当前排序方式重排文章（不改动原数组）。
     * 【导出顺序修复】表格渲染、批量导出、导出链接、数据导出全部走这里，
     * 保证"页面上看到的顺序"与"导出文件里的顺序"完全一致。
     */
    function sortArticles(list) {
        const arr = (list || []).slice();
        const sortVal = currentSortValue();
        if (sortVal === "oldest") {
            arr.reverse(); // 后端给的是从新到旧，反转即从旧到新
        } else if (sortVal === "reads") {
            arr.sort(function (a, b) { return (b.read_num || 0) - (a.read_num || 0); });
        } else if (sortVal === "likes") {
            arr.sort(function (a, b) { return (b.like_num || 0) - (a.like_num || 0); });
        }
        return arr;
    }

    /** 全部文章按当前排序（不受搜索框影响：勾选可能包含被搜索隐藏的文章） */
    function orderedArticles() {
        return sortArticles(allArticles);
    }

    /** 汇总当前公众号文章中带有的合集列表，刷新工具栏「合集筛选」下拉框 */
    function refreshAlbumFilterOptions(preferAlbumId) {
        const sel = document.getElementById("album-filter-select");
        if (!sel) return;

        const map = new Map(); // id -> {id, title, count}
        let untagged = 0;
        allArticles.forEach(function (a) {
            const albs = Array.isArray(a.albums) ? a.albums : [];
            if (!albs.length) {
                untagged++;
                return;
            }
            const seenInArt = new Set();
            albs.forEach(function (alb) {
                const aid = String((alb && (alb.id || alb.album_id || alb.title)) || "").trim();
                const atitle = String((alb && alb.title) || aid).trim();
                if (!aid || seenInArt.has(aid)) return;
                seenInArt.add(aid);
                if (!map.has(aid)) {
                    map.set(aid, { id: aid, title: atitle, count: 0 });
                }
                map.get(aid).count++;
            });
        });

        const albums = [...map.values()].sort(function (a, b) { return b.count - a.count; });
        let html = `<option value="">全部合集</option>`;
        if (albums.length) {
            html += albums.map(function (alb) {
                return `<option value="${escapeHtml(alb.id)}">${escapeHtml(alb.title)} (${alb.count})</option>`;
            }).join("");
            if (untagged > 0) {
                html += `<option value="__none__">未归入合集 (${untagged})</option>`;
            }
        } else {
            html += `<option value="__collect__">按合集采集…</option>`;
        }
        sel.innerHTML = html;

        const targetId = preferAlbumId !== undefined ? String(preferAlbumId || "") : selectedAlbumId;
        if (targetId && (targetId === "__none__" || map.has(targetId))) {
            selectedAlbumId = targetId;
            sel.value = targetId;
        } else {
            selectedAlbumId = "";
            sel.value = "";
        }
        syncCustomSelect("album-filter-select");
    }

    /** 汇总当前公众号文章中的自然年份，刷新工具栏「时间筛选」下拉框 */
    function getAvailableYears(list) {
        const yearCounts = new Map();
        (list || allArticles).forEach(function (a) {
            const raw = Number(a.update_time || 0);
            if (!raw) return;
            const ts = raw > 100000000000 ? Math.floor(raw / 1000) : raw;
            const d = new Date(ts * 1000);
            if (isNaN(d.getTime())) return;
            const yr = d.getFullYear();
            if (yr >= 2000 && yr <= 2100) {
                yearCounts.set(yr, (yearCounts.get(yr) || 0) + 1);
            }
        });
        return [...yearCounts.entries()].sort(function (a, b) { return b[0] - a[0]; });
    }

    function refreshDateFilterOptions(preferVal) {
        const sel = document.getElementById("date-filter-select");
        if (!sel) return;

        const years = getAvailableYears(allArticles);
        let html = `<option value="">全部时间</option>`;
        years.forEach(function ([yr, cnt]) {
            html += `<option value="year:${yr}">${yr} 年 (${cnt})</option>`;
        });
        html += `<option value="days:365">近一年</option>`;
        html += `<option value="days:180">近半年</option>`;
        html += `<option value="days:90">近 90 天</option>`;
        const customLabel = (customDateFrom || customDateTo)
            ? `${customDateFrom || "最早"} ~ ${customDateTo || "今天"}`
            : "自定义日期…";
        html += `<option value="custom">${escapeHtml(customLabel)}</option>`;
        sel.innerHTML = html;

        const target = preferVal !== undefined ? String(preferVal || "") : selectedDateFilter;
        const exists = target && Array.prototype.some.call(sel.options, function (o) { return o.value === target; });
        selectedDateFilter = exists ? target : "";
        sel.value = selectedDateFilter;
        syncCustomSelect("date-filter-select");
    }

    function matchesDateFilter(a) {
        if (!selectedDateFilter) return true;
        const raw = Number(a.update_time || 0);
        if (!raw) return false; // 置顶推文无时间戳，按时间筛选时排除
        const ts = raw > 100000000000 ? Math.floor(raw / 1000) : raw;
        if (selectedDateFilter.startsWith("year:")) {
            const yr = parseInt(selectedDateFilter.slice(5), 10);
            if (!yr) return true;
            const startTs = Math.floor(new Date(yr, 0, 1, 0, 0, 0).getTime() / 1000);
            const endTs = Math.floor(new Date(yr, 11, 31, 23, 59, 59).getTime() / 1000);
            return ts >= startTs && ts <= endTs;
        }
        if (selectedDateFilter.startsWith("days:")) {
            const days = parseInt(selectedDateFilter.slice(5), 10) || 365;
            const startTs = Math.floor(Date.now() / 1000) - days * 86400;
            return ts >= startTs;
        }
        if (selectedDateFilter === "custom") {
            const startTs = customDateFrom ? Math.floor(new Date(customDateFrom + "T00:00:00").getTime() / 1000) : 0;
            const endTs = customDateTo ? Math.floor(new Date(customDateTo + "T23:59:59").getTime() / 1000) : (Math.floor(Date.now() / 1000) + 86400);
            return ts >= startTs && ts <= endTs;
        }
        return true;
    }

    function openCustomDateFilterModal() {
        const pad = function (n) { return String(n).padStart(2, "0"); };
        const now = new Date();
        const defFrom = customDateFrom || `${now.getFullYear()}-01-01`;
        const defTo = customDateTo || `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;

        Modal.open({
            title: "自定义时间筛选",
            content: `
                <div style="display:grid;grid-template-columns:84px 1fr;gap:12px;align-items:center;font-size:13px;">
                    <label style="font-weight:600;color:#111827;">起始日期</label>
                    <input type="date" id="cf-date-from" class="archive-input archive-input-sm" value="${escapeHtml(defFrom)}">
                    <label style="font-weight:600;color:#111827;">结束日期</label>
                    <input type="date" id="cf-date-to" class="archive-input archive-input-sm" value="${escapeHtml(defTo)}">
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary archive-btn-sm" id="cf-date-clear-btn">清除筛选</button>
                <button class="archive-btn archive-btn-primary archive-btn-sm" id="cf-date-apply-btn">应用筛选</button>
            `,
            onOpen: function () {
                const applyBtn = document.getElementById("cf-date-apply-btn");
                const clearBtn = document.getElementById("cf-date-clear-btn");
                if (clearBtn) {
                    clearBtn.addEventListener("click", function () {
                        customDateFrom = "";
                        customDateTo = "";
                        selectedDateFilter = "";
                        refreshDateFilterOptions("");
                        renderTable(false);
                        Modal.close();
                    });
                }
                if (applyBtn) {
                    applyBtn.addEventListener("click", function () {
                        const f = (document.getElementById("cf-date-from")?.value || "").trim();
                        const t = (document.getElementById("cf-date-to")?.value || "").trim();
                        if (f && t && f > t) {
                            showToast("起始日期不能晚于结束日期", "warning");
                            return;
                        }
                        customDateFrom = f;
                        customDateTo = t;
                        selectedDateFilter = (f || t) ? "custom" : "";
                        refreshDateFilterOptions(selectedDateFilter);
                        renderTable(false);
                        Modal.close();
                    });
                }
            }
        });
    }

    function filteredArticles() {
        const kw = (document.getElementById("article-keyword")?.value || "").trim().toLowerCase();
        let list = allArticles;
        if (selectedAlbumId === "__none__") {
            list = list.filter(function (a) {
                return !Array.isArray(a.albums) || a.albums.length === 0;
            });
        } else if (selectedAlbumId) {
            list = list.filter(function (a) {
                return Array.isArray(a.albums) && a.albums.some(function (alb) {
                    const aid = String((alb && (alb.id || alb.album_id || alb.title)) || "").trim();
                    return aid === selectedAlbumId;
                });
            });
        }
        if (selectedDateFilter) {
            list = list.filter(matchesDateFilter);
        }
        if (kw) {
            list = list.filter(function (a) {
                return (a.title || "").toLowerCase().includes(kw);
            });
        }
        return sortArticles(list);
    }

    /**
     * 渲染文章表格
     * @param appendOnly true 时只追加"尚未渲染过"的行（全量加载时避免整表重建）
     */
    function renderTable(appendOnly) {
        const listEl = document.getElementById("article-list");
        const kw = (document.getElementById("article-keyword")?.value || "").trim();
        const sortVal = currentSortValue();
        // 非默认从新到旧、有搜索词、有合集筛选或有时间筛选时必须全量重渲染
        if (!appendOnly || kw || selectedAlbumId || selectedDateFilter || sortVal !== "newest") {
            const list = (kw || selectedAlbumId || selectedDateFilter || sortVal !== "newest") ? filteredArticles() : allArticles;
            if (!list.length) {
                const emptyText = kw
                    ? `没有匹配「${escapeHtml(kw)}」的文章`
                    : ((selectedAlbumId || selectedDateFilter) ? "当前筛选条件下暂无文章" : "暂无文章");
                listEl.innerHTML = `<div class="archive-empty" style="padding:24px 0;"><p>${emptyText}</p></div>`;
                return;
            }
            listEl.innerHTML = buildTableHTML(list);
            bindRowEvents(listEl);
            updateExportButton();
            return;
        }

        // 增量模式：只把新增的行接在表格后面
        const renderedCount = listEl.querySelectorAll("tr[data-idx]").length;
        if (allArticles.length === renderedCount) return;
        const newRows = allArticles.slice(renderedCount);
        const tbody = listEl.querySelector("tbody");
        // 兜底：列表区当前可能不是表格（加载占位符 / 直连引导卡片等替换过 innerHTML），
        // 此时 tbody 为 null，增量追加会抛 TypeError，退回全量重建保证渲染成功
        if (!tbody) {
            renderTable(false);
            return;
        }
        // 修复：不能把 <tr> 赋给 <div>.innerHTML，浏览器 HTML5 解析器遇到非 table 上下文会强行剔除 <tr><td> 标签导致排版错乱。
        // 改用 insertAdjacentHTML("beforeend", ...) 在 <tbody> 原生上下文中无损解析追加！
        tbody.insertAdjacentHTML("beforeend", buildRowsHTML(newRows, renderedCount));
        bindRowEvents(listEl);
    }

    function buildTableHTML(list) {
        const showStats = hasEngagementData();
        // 表格包在固定高度容器里：几千篇文章时页面不会无限拉长，框内上下滚动，表头吸顶
        return `
            <div class="article-scroll-wrap">
            <table class="article-table">
                <thead><tr>
                    <th style="width:34px;"><input type="checkbox" class="checkbox-lg" id="head-check-all" title="全选/取消"></th>
                    <th style="width:52px;">序号</th>
                    <th>文章标题</th>
                    <th style="width:105px;">发布时间</th>
                    ${showStats ? '<th style="width:115px;">互动数据</th>' : ''}
                    <th style="width:230px;">操作</th>
                </tr></thead>
                <tbody>${buildRowsHTML(list, 0, showStats)}</tbody>
            </table>
            </div>`;
    }

    function buildRowsHTML(list, startIndex, showStats) {
        const renderStats = typeof showStats === "boolean" ? showStats : hasEngagementData();
        return list.map(function (a, i) {
            const idx = startIndex + i;
            const link = a.link || "";
            const isDl = downloadedLinks.has(normalizeLink(link));
            const checked = selectedLinks.has(normalizeLink(link)) ? " checked" : "";
            let statsHtml = '<span style="color:var(--archive-text-secondary);font-size:12px;">-</span>';
            if (a.read_num || a.like_num || a.looking_num) {
                const rStr = a.read_num >= 10000 ? (a.read_num / 10000).toFixed(1) + 'w' : (a.read_num || 0);
                const lStr = a.like_num >= 10000 ? (a.like_num / 10000).toFixed(1) + 'w' : (a.like_num || 0);
                statsHtml = `<span style="font-size:11.5px;color:var(--archive-text-secondary);display:inline-flex;gap:8px;align-items:center;">
                    <span title="阅读量" style="font-weight:600;color:var(--archive-text);display:inline-flex;align-items:center;gap:3px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"></path><circle cx="12" cy="12" r="3"></circle></svg>${rStr}</span>
                    ${a.like_num ? `<span title="点赞数" style="color:#ef4444;font-weight:600;display:inline-flex;align-items:center;gap:3px;"><svg width="12" height="12" viewBox="0 0 24 24" fill="currentColor"><path d="M14 9V5a3 3 0 0 0-3-3l-4 9v11h11.28a2 2 0 0 0 2-1.7l1.38-9a2 2 0 0 0-2-2.3zM7 22H4a2 2 0 0 1-2-2v-7a2 2 0 0 1 2-2h3"></path></svg>${lStr}</span>` : ''}
                </span>`;
            }
            const albumBadges = Array.isArray(a.albums) && a.albums.length
                ? a.albums.map(function (alb) {
                    const aid = String((alb && (alb.id || alb.album_id || alb.title)) || "").trim();
                    const atitle = String((alb && alb.title) || aid).trim();
                    return `<span class="album-pill" data-album-id="${escapeHtml(aid)}" title="点击按此合集筛选">${escapeHtml(atitle)}</span>`;
                }).join("")
                : "";
            return `
                <tr data-idx="${idx}" data-link="${escapeHtml(link)}">
                    <td><input type="checkbox" class="checkbox-lg row-check"${checked}></td>
                    <td>${idx + 1}</td>
                    <td class="t-title">
                        <a href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer" title="${escapeHtml(a.title)}">${escapeHtml(a.title || "无标题")}</a>${isDl ? '<span class="dl-badge">已下载</span>' : ''}${albumBadges}
                    </td>
                    <td class="t-date">${escapeHtml(formatTime(a.update_time))}</td>
                    ${renderStats ? `<td class="t-date">${statsHtml}</td>` : ''}
                    <td class="t-actions">
                        <button class="archive-btn archive-btn-secondary one-dl" data-fmt="md">MD</button>
                        <button class="archive-btn archive-btn-secondary one-dl" data-fmt="docx">Word</button>
                        <button class="archive-btn archive-btn-secondary one-dl" data-fmt="html">HTML</button>
                        <button class="archive-btn archive-btn-secondary one-dl" data-fmt="pdf">PDF</button>
                        <a class="archive-btn archive-btn-secondary" href="${escapeHtml(link)}" target="_blank" rel="noopener noreferrer">原文</a>
                    </td>
                </tr>`;
        }).join("");
    }

    /**
     * 表格行事件委托：勾选、单篇下载、表头全选
     */
    function bindRowEvents(scope) {
        // 勾选框（委托到表格容器，增量追加的行也能响应）
        scope.onchange = function (e) {
            if (e.target.classList && e.target.classList.contains("row-check")) {
                const tr = e.target.closest("tr");
                const link = normalizeLink(tr?.dataset.link);
                if (e.target.checked) selectedLinks.add(link);
                else selectedLinks.delete(link);
                updateExportButton();
            } else if (e.target.id === "head-check-all") {
                const checkAll = e.target.checked;
                scope.querySelectorAll("tr[data-link]").forEach(function (tr) {
                    const cb = tr.querySelector(".row-check");
                    if (!cb) return;
                    cb.checked = checkAll;
                    const link = normalizeLink(tr.dataset.link);
                    if (checkAll) selectedLinks.add(link);
                    else selectedLinks.delete(link);
                });
                updateExportButton();
            }
        };

        // 单篇多格式下载 & 合集徽章点击筛选（委托点击）
        scope.onclick = function (e) {
            const pill = e.target.closest(".album-pill");
            if (pill && pill.dataset.albumId) {
                const aid = pill.dataset.albumId;
                selectedAlbumId = (selectedAlbumId === aid) ? "" : aid;
                const sel = document.getElementById("album-filter-select");
                if (sel) sel.value = selectedAlbumId;
                renderTable(false);
                return;
            }
            const btn = e.target.closest(".one-dl");
            if (!btn) return;
            const tr = btn.closest("tr");
            const link = normalizeLink(tr?.dataset.link);
            const article = allArticles.find(function (a) { return normalizeLink(a.link) === link; });
            if (!article) return;
            downloadOne(article, btn.dataset.fmt, btn);
        };
    }

    /* ================= 下载与导出 ================= */

    /**
     * 单篇下载：走同步接口 /download-one，命中本地缓存时秒回
     */
    let singleDownloading = false; // 同一时间只允许一个单篇下载，避免与批量导出写同目录冲突

    async function downloadOne(article, format, btn) {
        if (window.License && !window.License.isActivated()) {
            window.License.openModal(() => downloadOne(article, format, btn));
            return;
        }
        if (singleDownloading) { showToast("正在下载另一篇，请稍候", "info"); return; }
        // 批量导出进行中时不允许单篇下载：两者可能写同一个文章目录，产生文件冲突
        if (exportTimer) { showToast("批量导出进行中，请等导出完成后再单篇下载", "warning"); return; }

        const oldText = btn.textContent;
        btn.disabled = true;
        btn.textContent = "…";
        singleDownloading = true;

        // 【进度条】后端在同步响应期间把阶段进度（抓正文/下图片/生成格式）写进任务表，
        // 这里并发轮询同一个 task_id，等待期间就能画出真实进度条。
        const taskId = "single_" + Date.now() + "_" + Math.floor(Math.random() * 10000);
        const prog = openMiniProgress(`单篇导出 ${format.toUpperCase()}：${article.title || "文章"}`);
        const pollTimer = setInterval(async function () {
            try {
                const { ok, data } = await fetchJSON(`/api/articles/download-status/${taskId}`);
                if (!ok || !data || data.error) return;
                if (data.current) prog.setText(data.current);
                prog.setPercent(singleStagePercent(data));
            } catch (e) { /* 轮询失败不影响导出本身 */ }
        }, 300);

        try {
            const namingMode = document.getElementById("naming-mode")?.value || "date_title";
            const { ok, data } = await postJSON("/api/articles/download-one", {
                url: article.link,
                title: article.title || "article",
                review_id: article.id || article.aid || "",
                format: format,
                account_name: currentAccountName,
                // 单篇下载同样遵循当前配图模式选择
                image_mode: document.getElementById("image-mode").value,
                publish_time: article.update_time || 0,
                task_id: taskId
            });

            if (!ok) {
                prog.fail(data.error || "下载失败");
                showToast(data.error || "下载失败", "error");
                return;
            }

            // 按当前命名模式计算浏览器保存文件名
            const rawTitle = String(data.title || article.title || "article").replace(/[\\/*?:"<>|]/g, "_").trim() || "article";
            const ext = "." + format;
            let saveFilename = rawTitle + ext;
            if (namingMode === "date_title" && article.update_time) {
                const d = new Date((Number(article.update_time) > 100000000000 ? Number(article.update_time) : Number(article.update_time) * 1000));
                if (!isNaN(d.getTime())) {
                    const ds = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
                    saveFilename = `${ds}_${rawTitle}${ext}`;
                }
            }

            // 文件已生成：带进度地拉回本地（流式读取，实时显示已收字节）
            prog.setText("文件已生成，正在下载到本地…");
            prog.setPercent(96);
            await downloadWithProgress(data.download_url, saveFilename, function (received, total) {
                if (total) prog.setPercent(96 + 4 * Math.min(1, received / total));
            });
            prog.finish(data.cached ? "缓存命中，已完成" : "导出完成");
            showToast((data.cached ? "缓存命中，" : "") + `「${data.title}」${format.toUpperCase()} 下载已开始`, "success");

            // 标记"已下载"徽章
            downloadedLinks.add(normalizeLink(article.link));
            const tr = btn.closest("tr");
            const titleCell = tr?.querySelector(".t-title");
            if (titleCell && !titleCell.querySelector(".dl-badge")) {
                const badge = document.createElement("span");
                badge.className = "dl-badge";
                badge.textContent = "已下载";
                titleCell.appendChild(badge);
            }
        } catch (err) {
            prog.fail("下载异常：" + (err.message || err));
            showToast("下载异常：" + (err.message || err), "error");
        } finally {
            clearInterval(pollTimer);
            singleDownloading = false;
            btn.disabled = false;
            btn.textContent = oldText;
        }
    }

    function triggerBrowserDownload(url, filename) {
        const a = document.createElement("a");
        a.href = url;
        if (filename) a.download = filename;
        document.body.appendChild(a);
        a.click();
        a.remove();
    }

    /* ================= 通用轻量进度条（单篇下载 / ZIP 打包下载 / 数据导出共用） ================= */

    const MINI_PROGRESS_ID = "mini-progress-card";
    let miniProgressTimer = null;
    let miniProgressToken = 0;

    function formatBytes(n) {
        const v = Number(n) || 0;
        if (v < 1024) return v + " B";
        if (v < 1024 * 1024) return (v / 1024).toFixed(1) + " KB";
        if (v < 1024 * 1024 * 1024) return (v / 1024 / 1024).toFixed(1) + " MB";
        return (v / 1024 / 1024 / 1024).toFixed(2) + " GB";
    }

    function ensureMiniProgressCard() {
        let card = document.getElementById(MINI_PROGRESS_ID);
        if (card) return card;
        card = document.createElement("div");
        card.id = MINI_PROGRESS_ID;
        card.style.cssText = [
            "position:fixed", "left:22px", "bottom:22px", "z-index:9001",
            "width:400px", "max-width:calc(100vw - 44px)", "padding:12px 14px",
            "border-radius:12px", "background:var(--archive-card-bg, #ffffff)",
            "border:1px solid var(--archive-border, #e5e7eb)",
            "box-shadow:0 12px 32px rgba(0,0,0,.18)", "font-size:12.5px", "display:none"
        ].join(";");
        card.innerHTML = `
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px;margin-bottom:8px;">
                <span id="mp-title" style="font-weight:700;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;"></span>
                <span style="display:flex;align-items:center;gap:8px;flex-shrink:0;">
                    <span id="mp-timer" style="font-variant-numeric:tabular-nums;color:var(--archive-text-secondary);">00:00</span>
                    <button id="mp-close" class="archive-btn archive-btn-secondary archive-btn-sm" style="padding:2px 8px;">关闭</button>
                </span>
            </div>
            <div style="height:8px;border-radius:5px;background:var(--archive-bg,#f1f5f9);border:1px solid var(--archive-border,#e5e7eb);overflow:hidden;">
                <div id="mp-bar" style="height:100%;width:0%;background:var(--archive-primary,#2563eb);transition:width .3s ease;"></div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;margin-top:6px;">
                <span id="mp-text" style="color:var(--archive-text-secondary);overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">准备中…</span>
                <b id="mp-percent" style="font-variant-numeric:tabular-nums;color:var(--archive-success,#10b981);">0%</b>
            </div>`;
        document.body.appendChild(card);
        card.querySelector("#mp-close").addEventListener("click", function () {
            card.style.display = "none";
        });
        return card;
    }

    /**
     * 打开左下角轻量进度条（与右下角批量导出面板互不遮挡）。
     * @returns {{setText:Function,setPercent:Function,finish:Function,fail:Function,close:Function}}
     */
    function openMiniProgress(title) {
        const card = ensureMiniProgressCard();
        const titleEl = card.querySelector("#mp-title");
        const timerEl = card.querySelector("#mp-timer");
        const barEl = card.querySelector("#mp-bar");
        const textEl = card.querySelector("#mp-text");
        const pctEl = card.querySelector("#mp-percent");
        const startTs = Date.now();
        const token = ++miniProgressToken;

        const tick = function () {
            const sec = Math.floor((Date.now() - startTs) / 1000);
            timerEl.textContent = String(Math.floor(sec / 60)).padStart(2, "0") + ":" + String(sec % 60).padStart(2, "0");
        };

        card.style.display = "block";
        titleEl.textContent = title || "正在处理…";
        textEl.textContent = "准备中…";
        barEl.style.width = "0%";
        barEl.style.background = "var(--archive-primary, #2563eb)";
        pctEl.textContent = "0%";
        if (miniProgressTimer) clearInterval(miniProgressTimer);
        miniProgressTimer = setInterval(tick, 500);
        tick();

        const alive = function () { return token === miniProgressToken; };
        const stopTimer = function () {
            if (miniProgressTimer) { clearInterval(miniProgressTimer); miniProgressTimer = null; }
        };

        return {
            setText: function (t) { if (alive()) textEl.textContent = t || ""; },
            setPercent: function (p) {
                if (!alive()) return;
                const v = Math.max(0, Math.min(100, Math.round(p)));
                barEl.style.width = v + "%";
                pctEl.textContent = v + "%";
            },
            finish: function (t) {
                if (!alive()) return;
                stopTimer();
                barEl.style.width = "100%";
                barEl.style.background = "var(--archive-success, #10b981)";
                pctEl.textContent = "100%";
                textEl.textContent = t || "已完成";
                setTimeout(function () { if (alive()) card.style.display = "none"; }, 6000);
            },
            fail: function (t) {
                if (!alive()) return;
                stopTimer();
                barEl.style.background = "var(--archive-danger, #ef4444)";
                textEl.textContent = t || "失败";
            },
            close: function () {
                if (!alive()) return;
                stopTimer();
                card.style.display = "none";
            }
        };
    }

    /**
     * 带进度的文件下载：流式读取响应体，实时回报已收字节数。
     * 不支持流式读取、或包体过大（>1.5GB，避免整包进内存）时回退浏览器原生下载。
     */
    async function downloadWithProgress(url, filename, onProgress) {
        let resp;
        try {
            resp = await fetch(url, { credentials: "same-origin" });
        } catch (e) {
            triggerBrowserDownload(url, filename);
            return { fallback: true };
        }
        if (!resp.ok || !resp.body || !resp.body.getReader) {
            triggerBrowserDownload(url, filename);
            return { fallback: true };
        }
        const total = Number(resp.headers.get("Content-Length") || 0);
        if (total > 1.5 * 1024 * 1024 * 1024) {
            triggerBrowserDownload(url, filename);
            return { fallback: true };
        }
        const reader = resp.body.getReader();
        const chunks = [];
        let received = 0;
        while (true) {
            const { done, value } = await reader.read();
            if (done) break;
            chunks.push(value);
            received += value.length;
            if (onProgress) onProgress(received, total);
        }
        const blob = new Blob(chunks, { type: "application/octet-stream" });
        const blobUrl = URL.createObjectURL(blob);
        triggerBrowserDownload(blobUrl, filename);
        setTimeout(function () { URL.revokeObjectURL(blobUrl); }, 20000);
        return { fallback: false, bytes: received };
    }

    /** 单篇下载各阶段 → 百分比（对应后端 progress_cb 上报的阶段名） */
    function singleStagePercent(t) {
        const stage = (t && t.stage) || "prepare";
        if (stage === "cached" || stage === "done") return 100;
        if (stage === "images") {
            const total = t.stage_total || 0;
            return 30 + (total ? Math.min(1, (t.stage_done || 0) / total) : 0) * 40; // 30→70
        }
        if (stage === "videos") {
            const total = t.stage_total || 0;
            return 72 + (total ? Math.min(1, (t.stage_done || 0) / total) : 0) * 10; // 72→82
        }
        return { prepare: 3, fetch: 8, fetched: 30, export: 86 }[stage] || 5;
    }

    /** 轮询任务直到结束；onUpdate(t) 每轮回调。返回最终任务对象。 */
    function pollTaskUntilDone(taskId, onUpdate, intervalMs) {
        return new Promise(function (resolve, reject) {
            const timer = setInterval(async function () {
                try {
                    const { ok, data } = await fetchJSON(`/api/articles/download-status/${taskId}`);
                    if (!ok || !data || data.error) return; // 任务尚未注册 / 单轮抖动：下一轮再试
                    if (onUpdate) onUpdate(data);
                    if (data.status === "completed") { clearInterval(timer); resolve(data); }
                    else if (data.status === "failed" || data.status === "cancelled") {
                        clearInterval(timer);
                        reject(new Error(data.stop_reason || data.current || "任务失败"));
                    }
                } catch (e) { /* 单轮失败忽略，下一轮重试 */ }
            }, intervalMs || 400);
        });
    }

    /** 打包并下载导出文件夹 ZIP（服务端打包进度 + 浏览器下载进度都有） */
    async function downloadZipWithProgress(sub, label) {
        const prog = openMiniProgress(`打包下载：${label}`);
        try {
            const { ok, data } = await postJSON("/api/articles/zip-start", {
                account: currentAccountName,
                sub: sub || ""
            });
            if (!ok || !data.task_id) {
                const msg = data.error || "启动打包失败";
                prog.fail(msg);
                showToast(msg, "error");
                return;
            }
            const zipName = data.zip_name;
            await pollTaskUntilDone(data.task_id, function (t) {
                if (t.current) prog.setText(t.current);
                const total = t.stage_total || 0;
                if (total) prog.setPercent(60 * Math.min(1, (t.stage_done || 0) / total));
            });

            const url = `/api/articles/download-zip?account=${encodeURIComponent(currentAccountName)}`
                + `&sub=${encodeURIComponent(sub || "")}&prepared=${encodeURIComponent(zipName)}`;
            prog.setText("打包完成，正在下载压缩包…");
            await downloadWithProgress(url, zipName, function (received, total) {
                if (total) {
                    prog.setPercent(60 + 40 * Math.min(1, received / total));
                    prog.setText(`正在下载 ${formatBytes(received)} / ${formatBytes(total)}`);
                } else {
                    prog.setText(`正在下载 ${formatBytes(received)}`);
                }
            });
            prog.finish("打包下载完成");
            showToast(`「${zipName}」下载已开始`, "success");
        } catch (err) {
            prog.fail("打包下载失败：" + (err.message || err));
            showToast("打包下载失败：" + (err.message || err), "error");
        }
    }

    /**
     * 批量导出选中的文章（按 chips 选定的格式）
     */
    async function exportSelected() {
        if (window.License && !window.License.isActivated()) {
            window.License.openModal(() => exportSelected());
            return;
        }
        if (!selectedLinks.size) { showToast("请先勾选要导出的文章", "warning"); return; }

        const formats = getSelectedFormats();
        if (!formats.length) { showToast("请至少选择一种导出格式", "warning"); return; }

        const linkSet = new Set(selectedLinks);
        // 【导出顺序修复】必须按"页面当前排序"取数，而不是后端返回的原始顺序（从新到旧），
        // 否则用户选了「从旧到新 / 按阅读量」导出结果仍是新到旧。
        const articles = orderedArticles().filter(function (a) { return linkSet.has(normalizeLink(a.link)); });
        if (!articles.length) { showToast("选中文章数据异常，请重新勾选", "error"); return; }

        await startBatchExport(articles, formats);
    }

    /**
     * 启动批量导出（勾选导出 / 按时间范围导出共用）。
     * articles 的数组顺序就是导出顺序：后端按数组顺序逐篇下载，并按该顺序合成合集文件与清单表。
     */
    async function startBatchExport(articles, formats) {
        const namingMode = document.getElementById("naming-mode")?.value || "date_title";
        lastBatchInputArticles = articles.slice();
        lastBatchFormats = formats.slice();
        lastFailedArticles = [];
        const retryBtn = document.getElementById("retry-failed-btn");
        if (retryBtn) retryBtn.style.display = "none";

        const { ok, data } = await postJSON("/api/articles/download", {
            articles: articles, // 传完整对象，保留 id/aid/link/title（review_id 就在里面）
            account_name: currentAccountName,
            formats: formats,
            // 配图模式三档：thumbnail（缩略图）/ original（原图）/ none（无图）
            image_mode: document.getElementById("image-mode").value,
            naming_mode: namingMode,
            sort: currentSortValue(), // 仅用于排查：后端严格按数组顺序处理
        });

        if (!ok || !data.task_id) {
            showToast(data.error || "启动导出失败", "error");
            return;
        }

        showToast(`已开始导出 ${articles.length} 篇文章`, "success");
        startExportPolling(data.task_id);
    }

    function getSelectedFormats() {
        return [...document.querySelectorAll("#format-chips .fmt-chip.active")].map(function (el) {
            return el.dataset.fmt;
        });
    }

    function updateExportButton() {
        const btn = document.getElementById("export-selected-btn");
        if (btn) {
            if (selectedLinks.size > 0) {
                btn.textContent = `批量导出 (${selectedLinks.size})`;
                btn.disabled = false;
            } else {
                btn.textContent = "批量导出";
                btn.disabled = true;
            }
        }

        const linksBtn = document.getElementById("export-links-btn");
        if (linksBtn) {
            linksBtn.textContent = selectedLinks.size > 0 ? `导出链接 (${selectedLinks.size})` : "导出链接";
        }

        const titleLinksBtn = document.getElementById("export-title-links-btn");
        if (titleLinksBtn) {
            titleLinksBtn.textContent = selectedLinks.size > 0 ? `导出标题+链接 (${selectedLinks.size})` : "导出标题+链接";
        }
    }

    /**
     * 导出链接 / 导出标题+链接 弹窗
     * @param {boolean} onlyLinks - true: 仅导出文章URL; false: 导出标题与URL
     */
    function openExportLinksModal(onlyLinks) {
        if (window.License && !window.License.isActivated()) {
            window.License.openModal(() => openExportLinksModal(onlyLinks));
            return;
        }

        let articles = [];
        if (selectedLinks.size > 0) {
            const linkSet = new Set(selectedLinks);
            // 【导出顺序修复】有勾选时同样按当前排序输出，而不是后端原始顺序
            articles = orderedArticles().filter(function (a) { return linkSet.has(normalizeLink(a.link)); });
        } else {
            const list = filteredArticles();
            articles = (list && list.length > 0) ? list : allArticles;
        }

        if (!articles || !articles.length) {
            showToast("当前暂无文章可导出", "warning");
            return;
        }

        const titleText = onlyLinks
            ? `导出文章链接 (共 ${articles.length} 篇)`
            : `导出标题+链接 (共 ${articles.length} 篇)`;

        let exportText = "";
        if (onlyLinks) {
            exportText = articles.map(function (a) {
                return (a.link || "").trim();
            }).filter(Boolean).join("\n");
        } else {
            exportText = articles.map(function (a, idx) {
                const title = (a.title || "无标题").trim();
                const link = (a.link || "").trim();
                return `${idx + 1}. ${title}\n${link}`;
            }).join("\n\n");
        }

        const safeAccount = (currentAccountName || "微信公众号").replace(/[\/\\:*?"<>|]/g, "_");
        const fileName = onlyLinks
            ? `${safeAccount}_文章链接_${articles.length}篇.txt`
            : `${safeAccount}_标题与链接_${articles.length}篇.txt`;

        const copySuccessMsg = onlyLinks
            ? `已成功复制 ${articles.length} 条文章链接到剪贴板！`
            : `已成功复制 ${articles.length} 篇标题与链接到剪贴板！`;

        Modal.open({
            title: titleText,
            content: `
                <div style="padding:4px 0;">
                    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px;font-size:13px;color:#515154;">
                        <span>${selectedLinks.size > 0 ? `已选 <b>${articles.length}</b> 篇文章` : `已收录当前视图全部 <b>${articles.length}</b> 篇文章`}</span>
                        <span style="font-size:12px;color:#86868b;">可直接全选复制，或点击下方按钮保存</span>
                    </div>
                    <textarea id="export-links-textarea" readonly style="width:100%;height:300px;font-family:Consolas, Monaco, monospace, sans-serif;font-size:12px;line-height:1.6;padding:10px 12px;background:#f9fafb;border:1px solid #d1d5db;border-radius:4px;box-sizing:border-box;resize:vertical;color:#1d1d1f;white-space:pre;word-break:break-all;"></textarea>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-primary archive-btn-sm" id="btn-copy-links-content">复制全部到剪贴板</button>
                <button class="archive-btn archive-btn-secondary archive-btn-sm" id="btn-download-links-txt">下载 TXT 文本</button>
                <button class="archive-btn archive-btn-secondary archive-btn-sm" onclick="Modal.close()">关闭</button>
            `,
            onOpen: function () {
                const textarea = document.getElementById("export-links-textarea");
                if (textarea) {
                    textarea.value = exportText;
                    textarea.focus();
                    textarea.select();
                }

                const copyBtn = document.getElementById("btn-copy-links-content");
                if (copyBtn) {
                    copyBtn.addEventListener("click", function () {
                        copyTextContent(exportText, copySuccessMsg);
                    });
                }

                const dlBtn = document.getElementById("btn-download-links-txt");
                if (dlBtn) {
                    dlBtn.addEventListener("click", function () {
                        try {
                            const blob = new Blob([exportText], { type: "text/plain;charset=utf-8" });
                            const blobUrl = URL.createObjectURL(blob);
                            triggerBrowserDownload(blobUrl, fileName);
                            showToast(`「${fileName}」已开始下载`, "success");
                            setTimeout(function () { URL.revokeObjectURL(blobUrl); }, 10000);
                        } catch (err) {
                            showToast("下载文件失败：" + (err.message || err), "error");
                        }
                    });
                }
            }
        });
    }

    function copyTextContent(text, successMsg) {
        const done = function () {
            showToast(successMsg, "success");
        };
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done).catch(function () {
                fallbackCopyText(text, done);
            });
        } else {
            fallbackCopyText(text, done);
        }
    }

    function fallbackCopyText(text, done) {
        const ta = document.createElement("textarea");
        ta.value = text;
        ta.style.position = "fixed";
        ta.style.opacity = "0";
        document.body.appendChild(ta);
        ta.select();
        try {
            document.execCommand("copy");
            done();
        } catch (e) {
            showToast("自动复制受限，请在文本框内按 Ctrl+A 全选复制", "warning");
        }
        ta.remove();
    }

    /**
     * 统一设置当前表格视图所有行的勾选状态（全选/取消共用）
     */
    function setAllRowsChecked(checked) {
        document.querySelectorAll("#article-list tr[data-link]").forEach(function (tr) {
            const cb = tr.querySelector(".row-check");
            if (!cb) return;
            cb.checked = checked;
            const link = normalizeLink(tr.dataset.link);
            if (checked) selectedLinks.add(link);
            else selectedLinks.delete(link);
        });
        const head = document.getElementById("head-check-all");
        if (head) head.checked = checked;
        updateExportButton();
    }

    /**
     * 渲染合集文件下载链接（后端把本次成功下载的文章合并成了一份合集）
     * @param {Object|null} collectionFiles 形如 {md: "账号/xx_合集_xx.md", html: "..."} 的相对路径表
     */
    function renderCollectionLinks(collectionFiles) {
        const wrap = document.getElementById("collection-links");
        const grid = document.getElementById("collection-links-grid");
        if (!wrap || !grid) return;
        const files = collectionFiles || {};
        const entries = Object.entries(files);
        if (!entries.length) { wrap.style.display = "none"; grid.innerHTML = ""; return; }

        const FMT_LABELS = { md: "Markdown", html: "HTML", txt: "纯文本", docx: "Word", pdf: "PDF", xlsx: "Excel 清单" };
        grid.innerHTML = entries.map(([fmtKey, relPath]) => {
            const base = fmtKey.replace(/_vol\d+$/, "");
            const label = (FMT_LABELS[base] || base.toUpperCase()) + (/_vol\d+$/.test(fmtKey) ? " 卷" + fmtKey.split("_vol")[1] : "");
            // inline=1：让后端把 ../images/xxx 内嵌成 base64 再回传。
            // 合集文档的图片放在共享 images/ 目录里，单文件下载不会带上目录，
            // 不内嵌的话用户打开就是满屏裂图（本轮「图片都没有了」的直接原因之一）。
            // 对 xlsx/pdf/docx 等非文本格式，后端会自动跳过内嵌，无副作用。
            const url = `/api/articles/serve-file/${relPath.split("/").map(encodeURIComponent).join("/")}?inline=1`;
            return `<a class="archive-btn archive-btn-primary archive-btn-sm" href="${url}" download>⬇ 下载 ${label} 合集</a>`;
        }).join("");
        wrap.style.display = "block";
    }

    /**
     * 渲染"整包 ZIP"下载区：分篇独立文章（按格式各一个）+ 整个合集文件夹。
     * 浏览器不能直接下载一个目录，因此后端 /api/articles/download-zip 会先把目录压成 ZIP
     * 再以附件回传；这里只负责按后端记录的清单（bundle.sub_dirs）渲染按钮。
     * @param {Object|null} bundle 形如 {folder: "账号/【X】文章合集_日期", name, sub_dirs:[{path,label}]}
     */
    function renderBundleLinks(bundle) {
        const wrap = document.getElementById("bundle-links");
        const singleGrid = document.getElementById("bundle-single-grid");
        const folderGrid = document.getElementById("bundle-folder-grid");
        if (!wrap || !singleGrid || !folderGrid) return;

        const subs = (bundle && bundle.sub_dirs) || [];
        // 没有可打包内容就整块隐藏，避免出现点了报错的死按钮
        if (!bundle || !bundle.folder || !subs.length) {
            wrap.style.display = "none";
            singleGrid.innerHTML = "";
            folderGrid.innerHTML = "";
            return;
        }

        // ── 分篇 ZIP：每个真实存在的「单篇独立文章_X」目录一个按钮 ──
        singleGrid.innerHTML = subs.map(function (s) {
            return `<button class="archive-btn archive-btn-secondary archive-btn-sm zip-dl-btn"`
                 + ` data-sub="${escapeHtml(s.path)}" data-label="${escapeHtml(s.label)} 分篇 ZIP">`
                 + `⬇ ${escapeHtml(s.label)} 分篇 ZIP</button>`;
        }).join("");

        // ── 合集 ZIP：整个导出文件夹（含 images / 合并总文档 / 目录清单 / xlsx 表）──
        folderGrid.innerHTML =
            `<button class="archive-btn archive-btn-primary archive-btn-sm zip-dl-btn" data-sub="" data-label="整个合集文件夹 ZIP">⬇ 整个合集文件夹 ZIP</button>`;

        // 【进度条】服务端打包 + 浏览器下载全程显示进度（原来是裸 <a download>，打包期间毫无反馈）
        wrap.querySelectorAll(".zip-dl-btn").forEach(function (b) {
            b.addEventListener("click", function () {
                downloadZipWithProgress(b.dataset.sub || "", b.dataset.label || "ZIP");
            });
        });

        wrap.style.display = "block";
    }

    /* ── 导出进度面板的富信息渲染（步骤条 / 篇目看板 / 日志终端）── */

    // 五个阶段：与后端真实流程一一对应（准备 → 逐篇下载 → 校验 → 排版 → 打包）
    const EXPORT_STEPS = ["准备任务", "逐篇下载", "完整性校验", "多格式排版", "合集打包"];

    /**
     * 渲染五步阶段条
     * @param {number} activeIdx 当前进行到第几步（0-4）；传 5 表示全部完成
     */
    function renderExportSteps(activeIdx) {
        const box = document.getElementById("task-steps");
        if (!box) return;
        box.innerHTML = EXPORT_STEPS.map(function (label, i) {
            // i < activeIdx → 已完成（绿点）；i === activeIdx → 进行中（蓝点高亮）
            const cls = i < activeIdx ? "done" : (i === activeIdx ? "active" : "");
            const arrow = i > 0 ? '<span class="step-arrow">→</span>' : "";
            return `${arrow}<span class="export-step ${cls}">`
                 + `<span class="step-dot"></span><span>${i + 1}. ${label}</span></span>`;
        }).join("");
    }

    /**
     * 渲染篇目进度看板：已处理的每篇一个小胶囊（成功绿 / 失败红），未处理的灰色占位
     * @param {number} total   本次导出总篇数
     * @param {Array}  results 后端返回的逐篇结果 [{title, success, error}]
     */
    function renderExportBoard(total, results) {
        const box = document.getElementById("task-board");
        const cnt = document.getElementById("task-board-count");
        if (!box) return;
        const list = results || [];
        if (cnt) cnt.textContent = `已处理 ${list.length}/${total} 篇`;

        // 已完成的只展示最近 80 条，避免几百篇时 DOM 过大卡顿
        const chips = list.slice(-80).map(function (r) {
            const cls = r.success ? "ok" : "fail";
            const mark = r.success ? "[OK]" : "[FAIL]";
            const tip = escapeHtml(r.error || r.title || "");
            return `<span class="export-board-chip ${cls}" title="${tip}">${mark} ${escapeHtml(r.title || "")}</span>`;
        });

        // 未处理的用灰色占位胶囊补齐；数量太多时只画 40 个，其余折叠成一行文字
        const pending = Math.max(0, total - list.length);
        const showPending = Math.min(pending, 40);
        for (let i = 0; i < showPending; i++) chips.push('<span class="export-board-chip">• 待处理</span>');
        if (pending > showPending) {
            chips.push(`<span class="export-board-chip">… 另有 ${pending - showPending} 篇待处理</span>`);
        }
        box.innerHTML = chips.join("");
    }

    /** 追加一行日志并滚动到底部（cls: "" 普通 / "ok" 成功 / "err" 失败 / "sys" 系统） */
    function pushExportLog(text, cls) {
        const d = new Date();
        const hh = String(d.getHours()).padStart(2, "0");
        const mm = String(d.getMinutes()).padStart(2, "0");
        const ss = String(d.getSeconds()).padStart(2, "0");
        exportLogs.push({ cls: cls || "", text: `[${hh}:${mm}:${ss}] ${text}` });
        if (exportLogs.length > 300) exportLogs.splice(0, exportLogs.length - 300); // 上限，防长时间运行内存膨胀
        renderExportLog();
    }

    /** 把日志数组渲染进终端框，并自动滚到最新一行 */
    function renderExportLog() {
        const box = document.getElementById("task-log");
        if (!box) return;
        box.innerHTML = exportLogs.map(function (l) {
            return `<div class="log-line ${l.cls}">${escapeHtml(l.text)}</div>`;
        }).join("");
        box.scrollTop = box.scrollHeight; // 自动向下滚动
    }

    /**
     * 轮询导出任务进度：驱动步骤条 / 百分比 / 篇目看板 / 实时日志；完成后提供合集下载与打开文件夹
     */
    function startExportPolling(taskId) {
        currentTaskId = taskId;
        if (window.setRouteTaskRunning) window.setRouteTaskRunning("articles", true);

        const card = document.getElementById("export-task-card");
        const statusEl = document.getElementById("task-status-text");
        const percentEl = document.getElementById("task-percent");
        const currentEl = document.getElementById("task-current");
        const barEl = document.getElementById("task-bar");
        const spinnerEl = document.getElementById("task-spinner");
        const timerEl = document.getElementById("task-timer");
        const doneActions = document.getElementById("task-done-actions");
        const cancelBtn = document.getElementById("cancel-task-btn");

        // 重置为"进行中"外观：右下角悬浮面板重新弹出，各区块回到初始状态
        card.style.display = "block";
        card.scrollTop = 0;
        doneActions.style.display = "none";
        const collWrap = document.getElementById("collection-links");
        const bundleWrap = document.getElementById("bundle-links");
        const retryWrap = document.getElementById("retry-failed-btn");
        if (collWrap) collWrap.style.display = "none";
        if (bundleWrap) bundleWrap.style.display = "none";
        if (retryWrap) retryWrap.style.display = "none";
        barEl.style.width = "0%";
        barEl.classList.add("animating");   // 进度条流动高光：进行中
        spinnerEl.classList.remove("done");
        statusEl.textContent = "正在导出";
        currentEl.textContent = "正在准备导出…";
        percentEl.textContent = "0%";
        cancelBtn.textContent = "终止任务";
        timerEl.textContent = "00:00";

        exportLogs = []; exportLogCurrent = ""; exportLogResults = 0;
        renderExportSteps(0);
        renderExportBoard(0, []);
        pushExportLog("导出任务已启动，等待后端响应…", "sys");

        const startTs = Date.now();  // 记录开始时间：用计时徽章证明"还在跑，没卡死"
        const updateTimer = function () {
            const sec = Math.floor((Date.now() - startTs) / 1000);
            const mm = String(Math.floor(sec / 60)).padStart(2, "0");
            const ss = String(sec % 60).padStart(2, "0");
            timerEl.textContent = `${mm}:${ss}`;
        };
        updateTimer();

        if (exportTimer) clearInterval(exportTimer);

        exportTimer = setInterval(async function () {
            // 每轮先刷新计时：即使接口偶有抖动，秒数在走也能证明没卡死
            updateTimer();
            try {
                const { ok, data } = await fetchJSON(`/api/articles/download-status/${taskId}`);
                if (!ok || !data || data.error) { // 任务不存在等异常：停止轮询并收起面板
                    clearInterval(exportTimer); exportTimer = null;
                    if (window.setRouteTaskRunning) window.setRouteTaskRunning("articles", false);
                    card.style.display = "none";
                    return;
                }
                const t = data.task || data;
                const total = t.total || 0;
                const done = t.completed || 0;
                const failed = t.failed || 0;
                const results = t.results || [];
                const processed = done + failed;
                const cur = t.current || "";

                // ── 百分比：下载完但还在生成合集时停 99%，真正结束才 100% ──
                let pct = total ? Math.round(processed / total * 100) : 0;
                if (t.status === "running" && total > 0 && processed >= total) pct = 99;
                if (["completed", "cancelled", "failed"].includes(t.status)) pct = 100;
                percentEl.textContent = pct + "%";
                barEl.style.width = pct + "%";

                if (cur) currentEl.textContent = cur;

                // ── 步骤条推进：按后端真实阶段换算 ──
                let stepIdx = 0;
                if (processed > 0) stepIdx = 1;          // 已有篇目下完 → 逐篇下载中
                if (total > 0 && processed >= total) stepIdx = 2;  // 全部下完 → 完整性校验
                if (cur.indexOf("合集") >= 0) stepIdx = 3;         // 正在生成合集 → 多格式排版
                if (t.status === "completed") stepIdx = 5;         // 全部完成 → 五步全绿
                renderExportSteps(stepIdx);

                // ── 看板 + 日志：results 增量写日志，避免每轮重复刷屏 ──
                renderExportBoard(total, results);
                if (results.length > exportLogResults) {
                    for (let i = exportLogResults; i < results.length; i++) {
                        const r = results[i];
                        pushExportLog(
                            r.success ? `[OK] 完成：${r.title}` : `[FAIL] 失败：${r.title}（${r.error || "未知错误"}）`,
                            r.success ? "ok" : "err"
                        );
                    }
                    exportLogResults = results.length;
                }
                if (cur && cur !== exportLogCurrent) {
                    pushExportLog(cur, "sys");
                    exportLogCurrent = cur;
                }

                if (["completed", "cancelled", "failed"].includes(t.status)) {
                    clearInterval(exportTimer); exportTimer = null;
                    if (window.setRouteTaskRunning) window.setRouteTaskRunning("articles", false);
                    barEl.classList.remove("animating"); // 停止流动高光
                    percentEl.textContent = "100%";
                    barEl.style.width = "100%";
                    spinnerEl.classList.add("done");     // 转圈定格为完成色
                    cancelBtn.textContent = "关闭";      // 结束后按钮变"关闭"，只收起面板

                    // 收集失败篇目，提供一键重试
                    lastFailedArticles = [];
                    const seenFailIdx = new Set();
                    results.forEach(function (r) {
                        if (r.success) return;
                        let matchedIdx = (typeof r.index === "number" && r.index >= 0 && r.index < lastBatchInputArticles.length) ? r.index : -1;
                        if (matchedIdx < 0 && r.link) {
                            const rKey = normalizeLink(r.link);
                            matchedIdx = lastBatchInputArticles.findIndex(function (a) { return normalizeLink(a.link) === rKey; });
                        }
                        if (matchedIdx >= 0 && !seenFailIdx.has(matchedIdx)) {
                            seenFailIdx.add(matchedIdx);
                            lastFailedArticles.push(lastBatchInputArticles[matchedIdx]);
                        }
                    });
                    const retryBtn = document.getElementById("retry-failed-btn");
                    if (retryBtn) {
                        if (lastFailedArticles.length > 0) {
                            retryBtn.textContent = `重试失败的 ${lastFailedArticles.length} 篇文章`;
                            retryBtn.style.display = "";
                            doneActions.style.display = "block";
                        } else {
                            retryBtn.style.display = "none";
                        }
                    }

                    if (t.status === "completed") {
                        statusEl.textContent = "导出完成";
                        currentEl.textContent = `成功 ${done} 篇${failed ? `，失败 ${failed} 篇` : ""}`;
                        renderExportSteps(5);
                        doneActions.style.display = "block";
                        pushExportLog(`导出完成：成功 ${done} 篇${failed ? `，失败 ${failed} 篇` : ""}`, "ok");
                        showToast(`导出完成，共 ${done} 篇`, "success");
                        // 渲染合集文件下载链接（Markdown/HTML/Word/PDF 合并为一份）
                        renderCollectionLinks(t.collection_files);
                        // 渲染整包 ZIP 下载（分篇独立文章按格式打包 + 整个导出文件夹打包）
                        renderBundleLinks(t.export_bundle);
                        // 导出完成后刷新"已下载"标记（从下载历史取最新数据）
                        loadDownloadedIndex();
                        // 恢复所有行上可能新增的"已下载"徽章
                        refreshDownloadBadges();
                    } else if (t.status === "cancelled") {
                        statusEl.textContent = "已停止";
                        currentEl.textContent = "导出已停止" + (t.stop_reason ? `（${t.stop_reason}）` : "");
                        pushExportLog("任务已被用户停止" + (t.stop_reason ? `（${t.stop_reason}）` : ""), "err");
                        showToast("导出已停止", "info");
                    } else {
                        statusEl.textContent = "导出失败";
                        currentEl.textContent = "导出失败" + (t.stop_reason ? `：${t.stop_reason}` : "");
                        pushExportLog("导出失败：" + (t.stop_reason || "未知原因"), "err");
                        showToast("导出失败", "error");
                    }
                }
            } catch (err) { /* 网络抖动忽略本轮 */ }
        }, 1000);
    }

    /**
     * 从下载历史建立"已下载"链接索引
     */
    async function loadDownloadedIndex() {
        try {
            const { data } = await fetchJSON("/api/articles/history?limit=0");
            const history = data.history || [];
            downloadedLinks = new Set(history
                .filter(function (h) { return h.success !== false && h.link; })
                .map(function (h) { return normalizeLink(h.link); }));
        } catch (err) { /* 历史加载失败不影响主流程 */ }
    }

    /**
     * 按 downloadedLinks 重刷表格里的"已下载"徽章
     */
    function refreshDownloadBadges() {
        document.querySelectorAll("#article-list tr[data-link]").forEach(function (tr) {
            const isDl = downloadedLinks.has(normalizeLink(tr.dataset.link));
            const titleCell = tr.querySelector(".t-title");
            if (!titleCell) return;
            const exist = titleCell.querySelector(".dl-badge");
            if (isDl && !exist) {
                const badge = document.createElement("span");
                badge.className = "dl-badge";
                badge.textContent = "已下载";
                titleCell.appendChild(badge);
            } else if (!isDl && exist) {
                exist.remove();
            }
        });
    }

    /* ================= 导出文章数据（按时间范围） ================= */

    function openExportDataModal() {
        if (window.License && !window.License.isActivated()) {
            window.License.openModal(() => openExportDataModal());
            return;
        }
        if (!allArticles.length) { showToast("当前暂无文章数据，请先同步推文", "warning"); return; }

        const base = orderedArticles(); // 顺序 = 页面当前排序，导出文件与表格保持一致
        const selectedCount = selectedLinks.size;
        const yearOptionsHtml = getAvailableYears(base).map(function ([yr, cnt]) {
            return `<option value="year:${yr}">${yr} 全年（1月1日~12月31日，${cnt} 篇）</option>`;
        }).join("");

        Modal.open({
            title: "导出文章数据",
            content: `
                <div style="font-size:13px;line-height:1.7;color:var(--archive-text-secondary);">
                    <p style="margin:0 0 10px;">按时间范围筛选当前公众号已加载的文章，导出成数据表（Excel 含「文章数据 + 发文统计汇总」双表）；也可以直接把这批文章送进批量导出，导出全文合集。</p>
                    <div style="display:grid;grid-template-columns:96px 1fr;gap:10px 12px;align-items:center;">
                        <label style="font-weight:600;color:var(--archive-text);">时间范围</label>
                        <select id="ed-range" class="archive-input archive-input-sm" style="width:100%;">
                            ${yearOptionsHtml}
                            <option value="365">近一年（365 天）</option>
                            <option value="180">近半年（180 天）</option>
                            <option value="90">近 90 天</option>
                            <option value="30">近 30 天</option>
                            <option value="all">全部已加载文章</option>
                            <option value="custom">自定义起止日期</option>
                        </select>
                        <label id="ed-from-label" style="display:none;font-weight:600;color:var(--archive-text);">起始日期</label>
                        <input type="date" id="ed-from" class="archive-input archive-input-sm" style="display:none;width:100%;">
                        <label id="ed-to-label" style="display:none;font-weight:600;color:var(--archive-text);">结束日期</label>
                        <input type="date" id="ed-to" class="archive-input archive-input-sm" style="display:none;width:100%;">
                        <label style="font-weight:600;color:var(--archive-text);">数据范围</label>
                        <select id="ed-scope" class="archive-input archive-input-sm" style="width:100%;">
                            <option value="all">当前公众号全部已加载文章（${base.length} 篇）</option>
                            <option value="selected" ${selectedCount ? "" : "disabled"}>仅已勾选的文章（${selectedCount} 篇）</option>
                        </select>
                        <label style="font-weight:600;color:var(--archive-text);">输出格式</label>
                        <div style="display:flex;gap:16px;align-items:center;">
                            <label style="display:inline-flex;align-items:center;gap:5px;"><input type="checkbox" id="ed-fmt-xlsx" checked> Excel (.xlsx)</label>
                            <label style="display:inline-flex;align-items:center;gap:5px;"><input type="checkbox" id="ed-fmt-csv" checked> CSV (.csv)</label>
                        </div>
                    </div>
                    <div id="ed-stat" style="margin-top:12px;padding:8px 12px;border-radius:8px;background:var(--archive-bg);border:1px solid var(--archive-border);font-size:12.5px;"></div>
                    <p style="margin:8px 0 0;font-size:12px;color:var(--archive-text-secondary);">
                        表格列会按实际有数据的字段自动生成；阅读量 / 点赞量 / 在看数来自「导入数据包」或带互动数据的档案，微信读书通道同步的列表不含这些数字（对应列会省略）。
                        需要去水印 / 企业专属汇报模板 / 全量数据代采？<a href="javascript:void(0)" onclick="if(window.Modal&&Modal.close)Modal.close();window.openCustomServiceModal&&window.openCustomServiceModal();" style="color:var(--archive-accent);font-weight:600;text-decoration:none;">联系作者定制 ›</a>
                    </p>
                    <div id="ed-progress" style="display:none;margin-top:12px;">
                        <div style="height:8px;border-radius:5px;background:var(--archive-bg);border:1px solid var(--archive-border);overflow:hidden;">
                            <div id="ed-bar" style="height:100%;width:0%;background:var(--archive-primary,#2563eb);transition:width .3s ease;"></div>
                        </div>
                        <div style="display:flex;justify-content:space-between;gap:10px;margin-top:6px;font-size:12px;">
                            <span id="ed-prog-text" style="color:var(--archive-text-secondary);"></span>
                            <b id="ed-prog-pct" style="color:var(--archive-success,#10b981);">0%</b>
                        </div>
                    </div>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary archive-btn-sm" onclick="Modal.close()">关闭</button>
                <button id="ed-export-full-btn" class="archive-btn archive-btn-secondary archive-btn-sm">导出这些文章全文</button>
                <button id="ed-export-data-btn" class="archive-btn archive-btn-primary archive-btn-sm">导出数据表</button>
            `,
            onOpen: function () {
const rangeSel = document.getElementById("ed-range");
                const fromEl = document.getElementById("ed-from");
                const toEl = document.getElementById("ed-to");
                const fromLabel = document.getElementById("ed-from-label");
                const toLabel = document.getElementById("ed-to-label");
                const scopeSel = document.getElementById("ed-scope");
                const statEl = document.getElementById("ed-stat");
                const progBox = document.getElementById("ed-progress");
                const barEl = document.getElementById("ed-bar");
                const progText = document.getElementById("ed-prog-text");
                const progPct = document.getElementById("ed-prog-pct");
                const dataBtn = document.getElementById("ed-export-data-btn");
                const fullBtn = document.getElementById("ed-export-full-btn");

                // 默认起止日期：今天 / 一年前（若主列表已选自定义区间则自动回填）
                const pad = function (n) { return String(n).padStart(2, "0"); };
                const now = new Date();
                const yearAgo = new Date(now.getTime() - 365 * 86400 * 1000);
                toEl.value = customDateTo || `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
                fromEl.value = customDateFrom || `${yearAgo.getFullYear()}-${pad(yearAgo.getMonth() + 1)}-${pad(yearAgo.getDate())}`;

                // 自动联动主列表当前时间筛选状态
                if (selectedDateFilter) {
                    const mapped = selectedDateFilter.startsWith("days:")
                        ? selectedDateFilter.slice(5)
                        : selectedDateFilter;
                    if (selectHasOption(rangeSel, mapped)) {
                        rangeSel.value = mapped;
                        const isCustom = mapped === "custom";
                        [fromEl, toEl, fromLabel, toLabel].forEach(function (el) {
                            el.style.display = isCustom ? "" : "none";
                        });
                    }
                }

                function setProgress(pct, text, isError) {
                    progBox.style.display = "block";
                    const v = Math.max(0, Math.min(100, Math.round(pct)));
                    barEl.style.width = v + "%";
                    barEl.style.background = isError ? "var(--archive-danger,#ef4444)" : "var(--archive-primary,#2563eb)";
                    progText.textContent = text || "";
                    progPct.textContent = v + "%";
                }

                /** 按当前弹窗选项算出要导出的文章列表（保持页面排序） */
                function computeList() {
                    const rangeVal = rangeSel.value;
                    const pool = scopeSel.value === "selected"
                        ? base.filter(function (a) { return selectedLinks.has(normalizeLink(a.link)); })
                        : base;
                    if (rangeVal === "all") {
                        return { list: pool.slice(), label: "全部", missingTime: 0, poolSize: pool.length };
                    }
                    let startTs = 0;
                    let endTs = Math.floor(Date.now() / 1000) + 86400;
                    let label = "";
                    if (rangeVal === "custom") {
                        startTs = fromEl.value ? Math.floor(new Date(fromEl.value + "T00:00:00").getTime() / 1000) : 0;
                        endTs = toEl.value ? Math.floor(new Date(toEl.value + "T23:59:59").getTime() / 1000) : endTs;
                        label = `${fromEl.value || "最早"}_至_${toEl.value || "今天"}`;
                    } else if (rangeVal.startsWith("year:")) {
                        const yr = parseInt(rangeVal.slice(5), 10);
                        startTs = Math.floor(new Date(yr, 0, 1, 0, 0, 0).getTime() / 1000);
                        endTs = Math.floor(new Date(yr, 11, 31, 23, 59, 59).getTime() / 1000);
                        label = `${yr}全年`;
                    } else {
                        const days = parseInt(rangeVal, 10) || 365;
                        startTs = Math.floor(Date.now() / 1000) - days * 86400;
                        label = `近${days}天`;
                    }
                    let missingTime = 0;
                    const list = pool.filter(function (a) {
                        const ts = Number(a.update_time || 0);
                        if (!ts) { missingTime++; return false; } // 置顶推文没有发布时间，不计入时间范围
                        return ts >= startTs && ts <= endTs;
                    });
                    return { list: list, label: label, missingTime: missingTime, poolSize: pool.length };
                }

                function refreshStat() {
                    const r = computeList();
                    const extra = r.missingTime ? `；另有 ${r.missingTime} 篇没有发布时间（置顶推文），未计入` : "";
                    statEl.innerHTML = `符合条件 <b style="color:var(--archive-text);">${r.list.length}</b> 篇`
                        + `（候选 ${r.poolSize} 篇${extra}）`
                        + `；导出顺序：<b style="color:var(--archive-text);">${SORT_LABELS[currentSortValue()] || "从新到旧"}</b>`;
                    return r;
                }

                rangeSel.addEventListener("change", function () {
                    const custom = rangeSel.value === "custom";
                    [fromEl, toEl, fromLabel, toLabel].forEach(function (el) {
                        el.style.display = custom ? "" : "none";
                    });
                    refreshStat();
                });
                fromEl.addEventListener("change", refreshStat);
                toEl.addEventListener("change", refreshStat);
                scopeSel.addEventListener("change", refreshStat);
                refreshStat();

// 导出数据表（Excel / CSV）
                dataBtn.addEventListener("click", async function () {
                    const r = computeList();
                    if (!r.list.length) { showToast("该范围内没有文章可导出", "warning"); return; }
                    const fmts = [];
                    if (document.getElementById("ed-fmt-xlsx").checked) fmts.push("xlsx");
                    if (document.getElementById("ed-fmt-csv").checked) fmts.push("csv");
                    if (!fmts.length) { showToast("请至少勾选一种输出格式", "warning"); return; }

                    dataBtn.disabled = true;
                    setProgress(5, `正在生成数据表（${r.list.length} 篇）…`);
                    try {
                        const { ok, data } = await postJSON("/api/articles/export-data", {
                            articles: r.list,
                            account_name: currentAccountName,
                            range_label: r.label,
                            formats: fmts
                        });
                        if (!ok || !data.success) {
                            const msg = data.error || "导出失败";
                            setProgress(0, msg, true);
                            showToast(msg, "error");
                            return;
                        }
                        const entries = Object.entries(data.files || {});
                        for (let i = 0; i < entries.length; i++) {
                            const rel = entries[i][1];
                            const name = rel.split("/").pop();
                            const basePct = 20 + 70 * (i / entries.length);
                            const span = 70 / entries.length;
                            setProgress(basePct, `正在下载 ${name}…`);
                            const url = `/api/articles/serve-file/${rel.split("/").map(encodeURIComponent).join("/")}`;
                            await downloadWithProgress(url, name, function (received, total) {
                                if (total) {
                                    setProgress(basePct + span * Math.min(1, received / total),
                                        `正在下载 ${name}（${formatBytes(received)} / ${formatBytes(total)}）`);
                                }
                            });
                        }
                        setProgress(100, `已导出 ${data.count} 篇数据`);
                        const colInfo = Array.isArray(data.columns) && data.columns.length
                            ? `，列：${data.columns.join("/")}` : "";
                        showToast(`数据表已生成，共 ${data.count} 篇${colInfo}`, "success");
                    } catch (err) {
                        setProgress(0, "导出异常：" + (err.message || err), true);
                        showToast("导出异常：" + (err.message || err), "error");
                    } finally {
                        dataBtn.disabled = false;
                    }
                });

                // 把这批文章送进批量导出（走右下角已有的导出进度面板）
                fullBtn.addEventListener("click", async function () {
                    const r = computeList();
                    if (!r.list.length) { showToast("该范围内没有文章可导出", "warning"); return; }
                    const formats = getSelectedFormats();
                    if (!formats.length) { showToast("请先在工具栏勾选导出格式", "warning"); return; }
                    Modal.close();
                    await startBatchExport(r.list, formats);
                });
            }
        });
    }

    /* ================= 事件绑定 ================= */

    function bindEvents() {
        // 通道切换：微信读书窗口 / MMTLS 原生直连（2026-10-20 恢复双通道可选）
        const channelSelect = document.getElementById("channel-select");
        if (channelSelect) {
            channelSelect.value = currentChannelMode; // 与默认模式保持同步
            channelSelect.addEventListener("change", function (e) {
                currentChannelMode = e.target.value;
                wizardAutoOpened = false; // 切换通道后重置标记，允许新通道首次自动唤起一次向导
                refreshArticlesCredPill(); // 直连凭据徽章仅在 native 模式显示
                // 切换通道后来源徽章清零隐藏，等下一次同步再显示真实来源
                const srcPill = document.getElementById("actual-channel-pill");
                if (srcPill) {
                    srcPill.textContent = "";
                    srcPill.style.display = "none";
                }
                showToast(currentChannelMode === "weread"
                    ? "已切换到微信读书通道"
                    : "已切换到微信客户端直连通道", "info");
            });
        }
        // 直连向导与凭证状态
        const openGuideBtn = document.getElementById("open-driver-guide-btn");
        if (openGuideBtn) {
            openGuideBtn.addEventListener("click", function () {
                openMmtlsGuideModal(currentFakeId, currentAccountName);
            });
        }
        const credPill = document.getElementById("articles-cred-pill");
        if (credPill) {
            credPill.addEventListener("click", function () {
                openMmtlsGuideModal(currentFakeId, currentAccountName);
            });
        }
        // 微信读书账号池：状态条刷新 + 扫码登录/切换账号 + 退出登录
        const wereadLoginBtn = document.getElementById("weread-login-btn");
        if (wereadLoginBtn) {
            wereadLoginBtn.addEventListener("click", openWereadLoginModal);
        }
        const wereadLogoutBtn = document.getElementById("weread-logout-btn");
        if (wereadLogoutBtn) {
            wereadLogoutBtn.addEventListener("click", confirmWereadLogout);
        }
        refreshWereadAccountPill();
        refreshArticlesCredPill();

        // 公众号切换
        document.getElementById("account-select").addEventListener("change", function (e) {
            if (!e.target.value) return;
            switchAccount(e.target.value);
            refreshArticlesCredPill();
            // 切换公众号后隐藏来源徽章，避免显示上一个公众号的通道
            const pill = document.getElementById("actual-channel-pill");
            if (pill) {
                pill.textContent = "";
                pill.style.display = "none";
            }
        });

        // 按公众号合集采集
        const importAlbumBtn = document.getElementById("import-album-btn");
        if (importAlbumBtn) {
            importAlbumBtn.addEventListener("click", function () {
                openImportAlbumModal(currentFakeId, currentAccountName);
            });
        }

        // 导入全量历史文章
        const importBtn = document.getElementById("import-articles-btn");
        if (importBtn) {
            importBtn.addEventListener("click", function () {
                openImportModal(currentFakeId, currentAccountName);
            });
        }

        // 加载全部 / 继续加载 / 重新加载
        document.getElementById("load-all-btn").addEventListener("click", function () {
            if (loadInterrupted && allArticles.length > 0) {
                loadAllArticles(false); // 断点续拉：保留已加载部分，从断点继续
            } else {
                loadAllArticles(allArticles.length > 0); // 有完整数据时强制重来
            }
        });

        // 全选：勾选当前表格可见的所有行
        document.getElementById("select-all-btn").addEventListener("click", function () {
            setAllRowsChecked(true);
        });

        // 取消：清空当前视图的所有勾选
        document.getElementById("deselect-all-btn").addEventListener("click", function () {
            setAllRowsChecked(false);
        });

        // 反选：当前视图勾选状态取反
        document.getElementById("invert-select-btn").addEventListener("click", function () {
            document.querySelectorAll("#article-list tr[data-link]").forEach(function (tr) {
                const cb = tr.querySelector(".row-check");
                if (!cb) return;
                cb.checked = !cb.checked;
                const link = normalizeLink(tr.dataset.link);
                if (cb.checked) selectedLinks.add(link);
                else selectedLinks.delete(link);
            });
            updateExportButton();
        });

        // 排序切换：下拉框选择「从新到旧」或「从旧到新」后立即重排表格
        document.getElementById("sort-order-select").addEventListener("change", function (e) {
            sortOldestFirst = e.target.value === "oldest"; // 选「从旧到新」才需要反转
            saveExportPrefs({ sortOrder: e.target.value }); // 记住排序方向，刷新后保持
            syncCustomSelect("sort-order-select");
            renderTable(false); // 排序变化必须全量重渲染
        });

        // 合集筛选切换
        const albumFilterSel = document.getElementById("album-filter-select");
        if (albumFilterSel) {
            albumFilterSel.addEventListener("change", function (e) {
                if (e.target.value === "__collect__") {
                    e.target.value = selectedAlbumId || "";
                    syncCustomSelect("album-filter-select");
                    openImportAlbumModal(currentFakeId, currentAccountName);
                    return;
                }
                selectedAlbumId = e.target.value || "";
                syncCustomSelect("album-filter-select");
                renderTable(false);
            });
        }

        // 本地即时搜索：输入即过滤（数据已全量在内存，无需请求后端）
        document.getElementById("article-keyword").addEventListener("input", function () {
            renderTable(false);
        });

        // 格式 chips 多选切换
        document.getElementById("format-chips").addEventListener("click", function (e) {
            if (e.target.classList && e.target.classList.contains("fmt-chip")) {
                e.target.classList.toggle("active");
                // 记住当前勾选的格式集合（数组），刷新后按原样恢复
                saveExportPrefs({ formats: getSelectedFormats() });
            }
        });

        // 时间筛选切换
        const dateFilterSel = document.getElementById("date-filter-select");
        if (dateFilterSel) {
            dateFilterSel.addEventListener("change", function (e) {
                if (e.target.value === "custom") {
                    e.target.value = selectedDateFilter || "";
                    syncCustomSelect("date-filter-select");
                    openCustomDateFilterModal();
                    return;
                }
                selectedDateFilter = e.target.value || "";
                syncCustomSelect("date-filter-select");
                renderTable(false);
            });
        }

        // 配图模式切换（缩略图 / 原图 / 无图）：记住选择，刷新后保持
        document.getElementById("image-mode").addEventListener("change", function (e) {
            saveExportPrefs({ imageMode: e.target.value });
            syncCustomSelect("image-mode");
        });

        // 命名模式切换（日期_标题 / 序号_标题 / 纯标题）：记住选择，刷新后保持
        const namingModeEl = document.getElementById("naming-mode");
        if (namingModeEl) {
            namingModeEl.addEventListener("change", function (e) {
                saveExportPrefs({ namingMode: e.target.value });
                syncCustomSelect("naming-mode");
            });
        }

        // 失败篇目一键重试
        const retryFailedBtn = document.getElementById("retry-failed-btn");
        if (retryFailedBtn) {
            retryFailedBtn.addEventListener("click", function () {
                if (!lastFailedArticles.length) {
                    showToast("没有需要重试的失败文章", "info");
                    return;
                }
                const fmts = lastBatchFormats.length ? lastBatchFormats.slice() : getSelectedFormats();
                if (!fmts.length) {
                    showToast("请至少选择一种导出格式", "warning");
                    return;
                }
                startBatchExport(lastFailedArticles.slice(), fmts);
            });
        }

        // 批量导出
        document.getElementById("export-selected-btn").addEventListener("click", exportSelected);

        // 「更多导出 ▾」下拉菜单交互（全局点击监听器只注册一次，避免切换 Tab 重复绑定）
        const moreDrop = document.getElementById("more-export-dropdown");
        const moreToggle = document.getElementById("more-export-toggle");
        if (moreDrop && moreToggle) {
            moreToggle.addEventListener("click", function (e) {
                e.stopPropagation();
                moreDrop.classList.toggle("open");
            });
            if (!window.__moreExportDocBound) {
                window.__moreExportDocBound = true;
                document.addEventListener("click", function () {
                    const d = document.getElementById("more-export-dropdown");
                    if (d) d.classList.remove("open");
                });
            }
        }

        // 导出文章链接
        const linksBtn = document.getElementById("export-links-btn");
        if (linksBtn) {
            linksBtn.addEventListener("click", function () {
                if (moreDrop) moreDrop.classList.remove("open");
                openExportLinksModal(true);
            });
        }

        // 导出标题+链接
        const titleLinksBtn = document.getElementById("export-title-links-btn");
        if (titleLinksBtn) {
            titleLinksBtn.addEventListener("click", function () {
                if (moreDrop) moreDrop.classList.remove("open");
                openExportLinksModal(false);
            });
        }

        // 导出文章数据（按时间范围：近一年 / 近半年 / 自定义）
        const exportDataBtn = document.getElementById("export-data-btn");
        if (exportDataBtn) {
            exportDataBtn.addEventListener("click", function () {
                if (moreDrop) moreDrop.classList.remove("open");
                openExportDataModal();
            });
        }

        // 停止导出 / 关闭面板：同一按钮复用
        document.getElementById("cancel-task-btn").addEventListener("click", function () {
            // 轮询已停止（exportTimer 为空）说明任务已结束，此时按钮是"关闭"：只收起悬浮面板
            if (!exportTimer) {
                document.getElementById("export-task-card").style.display = "none";
                return;
            }
            if (!currentTaskId) return;
            postJSON(`/api/articles/download-cancel/${currentTaskId}`, {})
                .then(function () { showToast("正在停止导出任务", "info"); })
                .catch(function () { showToast("停止失败", "error"); });
        });

        // 清空日志：只清空终端框内容，不影响正在跑的任务
        document.getElementById("clear-log-btn").addEventListener("click", function () {
            exportLogs = [];
            renderExportLog();
        });

        // 打开下载文件夹
        document.getElementById("open-folder-btn").addEventListener("click", function () {
            postJSON("/api/articles/open-folder", { account: currentAccountName })
                .then(function ({ ok, data }) {
                    if (!ok) showToast(data.error || "打开文件夹失败", "error");
                });
        });
    }

    /* ================= MMTLS 原生直连同步向导 ================= */

    /**
     * 刷新「微信读书账号」状态条（工具栏 pill + 登录按钮显隐）
     * 数据源：GET /api/auth/status —— logged_in=true 表示账号池有 active 账号可用
     */
    // 记录当前登录账号的 vid，退出登录时精确移除这一个账号
    let currentWereadVid = "";

    async function refreshWereadAccountPill() {
        const pill = document.getElementById("weread-status-pill");
        const btn = document.getElementById("weread-login-btn");
        const logoutBtn = document.getElementById("weread-logout-btn");
        if (!pill || !btn) return;
        try {
            const { ok, data } = await fetchJSON("/api/auth/status");
            if (ok && data && data.logged_in) {
                const info = data.account_info || {};
                const ps = data.pool_summary || {};
                currentWereadVid = info.vid || "";
                // 账号池可用数：优先 active（正在服役），异常时回退 total
                const poolN = (typeof ps.active === "number") ? ps.active
                    : ((typeof ps.total === "number") ? ps.total : 1);
                pill.innerHTML = `<span style="color:#10b981;font-weight:700;">●</span> 微信读书：${escapeHtml(info.nickname || "已登录")}（账号池 ${poolN} 个可用）`;
                pill.style.color = "var(--archive-success,#10b981)";
                pill.title = "微信读书账号池正常，微信读书通道可直接同步";
                // 登录按钮常显：已登录时作为「切换账号」入口（扫码可为账号池新增账号）
                btn.textContent = "切换账号";
                btn.style.display = "";
                // 已登录才显示「退出登录」
                if (logoutBtn) logoutBtn.style.display = "";
            } else {
                // 注意：logged_in=false 不等于"没登录"。账号因频控进入冷却时也会是 false，
                // 这时要明确显示"冷却中 + 剩余秒数"，否则会被误判成掉登录。
                const info = (data && data.account_info) || {};
                const ps = (data && data.pool_summary) || {};
                const cdUntil = (data && typeof data.cooldown_until === "number") ? data.cooldown_until : 0;
                const cdLeft = cdUntil ? Math.max(0, Math.round(cdUntil - Date.now() / 1000)) : 0;
                if (ps.cooldown > 0 && info.nickname) {
                    currentWereadVid = info.vid || "";
                    const ec = info.last_errcode;
                    const label = ec === -2041
                        ? `需手机激活 -2041，暂停约 ${cdLeft} 秒`
                        : (ec === -2014 ? `服务端限流 -2014，本地计时约 ${cdLeft} 秒` : `接口受限(${ec || 499})，暂停约 ${cdLeft} 秒`);
                    pill.innerHTML = `<span style="color:#f59e0b;font-weight:700;">●</span> 微信读书：${escapeHtml(info.nickname)}（${label}）`;
                    pill.style.color = "var(--archive-warning,#f59e0b)";
                    pill.title = info.last_error || "微信读书接口返回异常，请查看页面提示或点「切换账号」扫码登录其他微信号。";
                    btn.textContent = "切换账号";
                    btn.style.display = "";
                    if (logoutBtn) logoutBtn.style.display = "";
                } else {
                    currentWereadVid = "";
                    pill.innerHTML = `<span style="color:#f59e0b;font-weight:700;">●</span> 微信读书未登录`;
                    pill.style.color = "var(--archive-warning,#f59e0b)";
                    pill.title = "微信读书通道需要至少一个已登录账号，请点击「扫码登录微信读书」";
                    btn.textContent = "扫码登录微信读书";
                    btn.style.display = "";
                    if (logoutBtn) logoutBtn.style.display = "none";
                }
            }
        } catch (e) {
            currentWereadVid = "";
            pill.innerHTML = `<span style="color:#f59e0b;font-weight:700;">●</span> 微信读书状态未知`;
            pill.style.color = "var(--archive-warning,#f59e0b)";
            btn.textContent = "扫码登录微信读书";
            btn.style.display = "";
            if (logoutBtn) logoutBtn.style.display = "none";
        }
    }
    window.refreshWereadAccountPill = refreshWereadAccountPill;

    /**
     * 退出微信读书登录
     * 注意：后端 /api/auth/status 是根据「账号池是否有 active 账号」判定登录态的，
     * 所以退出必须真正把账号从账号池移除，否则界面仍然显示已登录。
     */
    function confirmWereadLogout() {
        Modal.confirm(
            "退出微信读书登录",
            "将把当前账号从本地账号池中移除，之后需要重新扫码才能同步文章。确定退出吗？",
            async function () {
                try {
                    const { ok, data } = await postJSON("/api/auth/logout", { vid: currentWereadVid });
                    if (ok) {
                        showToast(data && data.message ? data.message : "已退出登录", "success");
                        refreshWereadAccountPill();
                    } else {
                        showToast((data && data.error) || "退出失败，请重试", "error");
                    }
                } catch (err) {
                    showToast("退出失败：无法连接后端服务", "error");
                }
            }
        );
    }

    /**
     * 微信读书扫码登录弹窗
     * 流程：POST /api/auth/login 取二维码 → 每 2 秒轮询 GET /api/auth/status
     * 状态机：scanning(待扫码) → scanned(已扫码待确认) → success(入库账号池)
     *         / expired|failed(显示"重新获取二维码"按钮)
     */
    function openWereadLoginModal() {
        let pollTimer = null;
        let stopped = false; // 弹窗已关闭标记，防止关闭后回调还改 DOM
        let currentQrUuid = ""; // 绑定本次二维码 uuid，防止旧账号仍在线时弹窗被秒关

        // 请求一张新二维码（首次打开 & 点击"重新获取"时调用）
        async function startLogin() {
            const box = document.getElementById("weread-qr-box");
            const msg = document.getElementById("weread-login-msg");
            const refreshBtn = document.getElementById("weread-qr-refresh-btn");
            currentQrUuid = "";
            if (refreshBtn) refreshBtn.style.display = "none";
            if (box) box.innerHTML = `<p style="color:#64748b;font-size:13px;line-height:200px;margin:0;">正在获取二维码…</p>`;
            if (msg) msg.textContent = "正在获取二维码…";
            try {
                const { ok, data } = await postJSON("/api/auth/login", {});
                if (stopped) return;
                if (!ok || !data || !data.qrcode_url) {
                    if (msg) msg.textContent = (data && data.error) ? data.error : "获取二维码失败，请重试";
                    if (refreshBtn) refreshBtn.style.display = "";
                    return;
                }
                currentQrUuid = data.uuid || (data.login_state && data.login_state.uuid) || "";
                if (box) box.innerHTML = `<img src="${data.qrcode_url}" alt="微信读书登录二维码" style="width:200px;height:200px;display:block;">`;
                if (msg) msg.textContent = "请使用微信扫描二维码授权登录";
            } catch (e) {
                if (!stopped) {
                    if (msg) msg.textContent = "获取二维码失败: " + (e.message || e);
                    if (refreshBtn) refreshBtn.style.display = "";
                }
            }
        }

        Modal.open({
            title: "扫码登录 / 切换微信读书账号",
            content: `
                <div style="text-align:center;padding:8px 0;">
                    <div id="weread-qr-box" style="display:inline-block;min-width:220px;min-height:220px;border:1px solid var(--archive-border);border-radius:6px;padding:10px;background:#ffffff;box-sizing:border-box;">
                        <p style="color:#64748b;font-size:13px;line-height:200px;margin:0;">正在获取二维码…</p>
                    </div>
                    <p id="weread-login-msg" style="margin:12px 0 0;font-size:13px;color:var(--archive-text-secondary);">正在初始化…</p>
                    <button id="weread-qr-refresh-btn" class="archive-btn archive-btn-secondary archive-btn-sm" style="display:none;margin-top:10px;">重新获取二维码</button>
                </div>`,
            onOpen: function () {
                startLogin();
                // 轮询本次二维码对应的登录状态（切忌只看 data.logged_in，否则切换账号时会秒关弹窗！）
                pollTimer = setInterval(async function () {
                    try {
                        if (!currentQrUuid) return;
                        const { ok, data } = await fetchJSON("/api/auth/status");
                        if (!ok || !data || stopped) return;
                        const ls = data.login_state || {};
                        if (ls.uuid && ls.uuid !== currentQrUuid) return;
                        const msgEl = document.getElementById("weread-login-msg");
                        if (ls.status === "scanned") {
                            if (msgEl) msgEl.textContent = "已扫码，请在手机微信上点击确认登录";
                        } else if (ls.status === "exchanging") {
                            if (msgEl) msgEl.textContent = ls.message || "授权成功，正在初始化微信读书会话…";
                        } else if (ls.status === "success" && ls.uuid === currentQrUuid) {
                            if (msgEl) msgEl.textContent = ls.message || "登录成功！";
                            clearInterval(pollTimer); pollTimer = null;
                            showToast(ls.message || "微信读书登录成功，账号已入账号池", "success");
                            refreshWereadAccountPill();
                            if (window.refreshArchiveAccount) window.refreshArchiveAccount();
                            setTimeout(function () { Modal.close(); }, 800);
                        } else if (ls.status === "expired" || ls.status === "failed") {
                            if (msgEl) msgEl.textContent = ls.message || "二维码已过期，请重新获取";
                            const rb = document.getElementById("weread-qr-refresh-btn");
                            if (rb) rb.style.display = "";
                        }
                    } catch (e) { /* 单次轮询失败忽略，下一轮重试 */ }
                }, 2000);
                const rb = document.getElementById("weread-qr-refresh-btn");
                if (rb) rb.addEventListener("click", startLogin);
            },
            onClose: function () {
                stopped = true;
                if (pollTimer) { clearInterval(pollTimer); pollTimer = null; }
                refreshWereadAccountPill(); // 关窗时同步一次状态条
            }
        });
    }

    async function refreshArticlesCredPill() {
        const pill = document.getElementById("articles-cred-pill");
        if (!pill) return;
        // 直连凭据徽章只在 native 模式下有意义；微信读书模式下隐藏，避免误导
        if (currentChannelMode !== "native") {
            pill.style.display = "none";
            return;
        }
        pill.style.display = "";
        try {
            const { ok, data } = await fetchJSON("/api/wechat/credential/info");
            if (ok && data && data.available) {
                const mins = Math.max(1, Math.round((data.remaining_seconds || 0) / 60));
                pill.innerHTML = `<span style="color:#10b981;font-weight:700;">●</span> 凭据已就绪 (约 ${mins} 分钟)`;
                pill.style.color = "var(--archive-success, #10b981)";
                pill.style.borderColor = "rgba(16, 185, 129, 0.4)";
                pill.title = "MMTLS 直连凭据正常有效，点击打开向导";
            } else {
                pill.innerHTML = `<span style="color:#f59e0b;font-weight:700;">●</span> 直连待激活 (点击打开向导)`;
                pill.style.color = "var(--archive-warning, #f59e0b)";
                pill.style.borderColor = "rgba(245, 158, 11, 0.4)";
                pill.title = "未在电脑微信中滑动或凭据已过期，点击打开向导";
            }
        } catch (e) {}
    }

    function openMmtlsGuideModal(targetFakeId, targetName, isExpired) {
        const currentAcc = accountsList.find(function (a) { return a.fakeid === (targetFakeId || currentFakeId); });
        let curName = targetName || (currentAcc ? currentAcc.nickname : currentAccountName) || "目标公众号";
        if (curName.includes("miniprogram") || curName === "unknown") {
            curName = (currentAcc && currentAcc.nickname && !currentAcc.nickname.includes("miniprogram")) ? currentAcc.nickname : "公众号";
        }
        const curFid = targetFakeId || currentFakeId || "";
        let pollTimer = null;

        Modal.open({
            title: "MMTLS 原生协议直连同步向导",
            content: `
                <div style="font-size:13px;line-height:1.7;color:var(--archive-text-secondary);max-height:72vh;overflow-y:auto;padding-right:6px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;background:var(--archive-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px 14px;margin-bottom:14px;flex-wrap:wrap;gap:8px;">
                        <div>
                            <div style="font-size:12px;color:var(--archive-text-secondary);">当前同步公众号：</div>
                            <div style="font-size:16px;font-weight:700;color:var(--archive-text);">${escapeHtml(curName)}</div>
                        </div>
                        <div id="modal-guide-cred-badge" style="font-size:11.5px;font-family:ui-monospace,monospace;padding:4px 10px;border-radius:2px;background:rgba(245,158,11,0.12);color:var(--archive-warning,#f59e0b);border:1px solid rgba(245,158,11,0.3);font-weight:700;">
                            [STATUS] 正在初始化嗅探监听…
                        </div>
                    </div>

                    ${isExpired ? `
                    <div id="modal-guide-expired-alert" style="background:rgba(239,68,68,0.08);border:1px solid rgba(239,68,68,0.3);border-radius:2px;padding:10px 14px;margin-bottom:12px;font-size:12.5px;color:var(--archive-danger,#ef4444);display:flex;align-items:center;gap:8px;">
                        <span style="font-weight:700;font-family:ui-monospace,monospace;">[ALERT]</span>
                        <div>微信会话通信密钥已自然过期 (微信每隔约30~60分钟自动刷新)，已自动启动捕获，在电脑微信中轻点一下文章即可重新激活！</div>
                    </div>
                    ` : ''}

                    <!-- 三步卡片 -->
                    <div style="display:grid;grid-template-columns:1fr;gap:10px;margin-bottom:14px;">
                        <!-- 步骤 1 -->
                        <div style="display:flex;gap:12px;background:var(--archive-card-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px 14px;align-items:flex-start;">
                            <div style="width:24px;height:24px;border-radius:2px;background:var(--archive-primary);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:12px;flex-shrink:0;">1</div>
                            <div style="flex:1;">
                                <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:4px;flex-wrap:wrap;gap:6px;">
                                    <div style="font-weight:700;color:var(--archive-text);">纯自研本地靶向嗅探已自动就绪</div>
                                    <span id="modal-driver-status-pill" style="font-size:11px;font-family:ui-monospace,monospace;color:var(--archive-primary,#2563eb);font-weight:700;">[LISTENING] 正在监听微信流量</span>
                                </div>
                                <div style="font-size:12px;color:var(--archive-text-secondary);margin-bottom:8px;">
                                    系统已就绪，正在静默等待电脑微信产生的文章通信流量。
                                </div>
                                <button id="modal-restart-sniff-btn" class="archive-btn archive-btn-secondary archive-btn-sm" style="font-size:12px;">重新启动嗅探监听</button>
                            </div>
                        </div>

                        <!-- 步骤 2 -->
                        <div style="display:flex;gap:12px;background:var(--archive-card-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px 14px;align-items:flex-start;">
                            <div style="width:24px;height:24px;border-radius:2px;background:var(--archive-primary);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:12px;flex-shrink:0;">2</div>
                            <div style="flex:1;">
                                <div style="font-weight:700;color:var(--archive-text);margin-bottom:4px;">在电脑微信中轻点该公众号文章</div>
                                <div style="font-size:12px;color:var(--archive-text-secondary);line-height:1.6;">
                                    打开电脑微信，在搜索栏进入 <b>「${escapeHtml(curName)}」</b> 公众号，<b>点开任意一篇文章</b>（或进入主页向下滚动滚轮）。
                                </div>
                                <div style="margin-top:6px;font-size:11.5px;color:var(--archive-text-secondary);background:var(--archive-bg);padding:6px 10px;border-radius:2px;border:1px dashed var(--archive-border);">
                                    [说明] 关键机制：只要在电脑微信中点开一次推文，系统将在 <b>0.1 秒内自动截获最新密钥</b>并恢复网络，免除繁琐配置！
                                </div>
                            </div>
                        </div>

                        <!-- 步骤 3 -->
                        <div style="display:flex;gap:12px;background:var(--archive-card-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px 14px;align-items:flex-start;">
                            <div style="width:24px;height:24px;border-radius:2px;background:var(--archive-primary);color:#fff;display:flex;align-items:center;justify-content:center;font-weight:700;font-size:12px;flex-shrink:0;">3</div>
                            <div style="flex:1;">
                                <div style="font-weight:700;color:var(--archive-text);margin-bottom:4px;">激活并立即全量同步</div>
                                <div id="modal-step3-desc" style="font-size:12px;color:var(--archive-text-secondary);margin-bottom:8px;">
                                    捕获到通信密钥后，即可全量无损同步所有历史文章（含阅读量、点赞数）。
                                </div>
                                <button id="modal-sync-now-btn" class="archive-btn archive-btn-primary" style="width:100%;padding:9px;font-size:13px;font-weight:700;">我已在微信打开文章，立即全量同步推文</button>
                            </div>
                        </div>
                    </div>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary" onclick="Modal.close()">关闭</button>
            `,
            onOpen: function () {
                // 自动启动本地靶向嗅探器（超时 180 秒）
                fetchJSON("/api/wechat/credential/start", {
                    method: "POST",
                    body: JSON.stringify({ timeout: 180 })
                }).catch(function () {});

                const restartBtn = document.getElementById("modal-restart-sniff-btn");
                if (restartBtn) {
                    restartBtn.addEventListener("click", async function () {
                        restartBtn.disabled = true;
                        restartBtn.textContent = "正在重启嗅探...";
                        try {
                            const r = await fetchJSON("/api/wechat/credential/start", {
                                method: "POST",
                                body: JSON.stringify({ timeout: 180 })
                            });
                            if (r.ok) {
                                showToast("本地靶向嗅探已就绪，正在监听微信流量", "success");
                            } else {
                                showToast("启动嗅探失败", "error");
                            }
                        } catch (e) {
                            showToast("调起嗅探失败: " + e.message, "error");
                        } finally {
                            restartBtn.disabled = false;
                            restartBtn.textContent = "重新启动嗅探监听";
                            checkCred();
                        }
                    });
                }

                const syncNowBtn = document.getElementById("modal-sync-now-btn");
                if (syncNowBtn) {
                    syncNowBtn.addEventListener("click", function () {
                        Modal.close();
                        if (targetFakeId && targetFakeId !== currentFakeId) {
                            switchAccount(targetFakeId);
                        } else {
                            loadAllArticles(true);
                        }
                    });
                }

                async function checkCred() {
                    try {
                        const [infoRes, statusRes] = await Promise.all([
                            fetchJSON("/api/wechat/credential/info"),
                            fetchJSON("/api/wechat/credential/status")
                        ]);
                        const badge = document.getElementById("modal-guide-cred-badge");
                        const pill = document.getElementById("modal-driver-status-pill");
                        const desc = document.getElementById("modal-step3-desc");
                        if (!badge) return;

                        const info = infoRes.data || {};
                        const stat = statusRes.data || {};

                        if (info.available || stat.phase === "captured") {
                            const expAlert = document.getElementById("modal-guide-expired-alert");
                            if (expAlert) expAlert.style.display = "none";
                            const mins = Math.max(1, Math.round((info.remaining_seconds || 0) / 60));
                            badge.innerHTML = `[ONLINE] 微信直连凭据已就绪 (剩余约 ${mins} 分钟)`;
                            badge.style.background = "rgba(16,185,129,0.12)";
                            badge.style.color = "var(--archive-success,#10b981)";
                            badge.style.borderColor = "rgba(16,185,129,0.35)";
                            if (pill) {
                                pill.textContent = "[ACTIVE] 凭据已激活就绪";
                                pill.style.color = "var(--archive-success,#10b981)";
                            }
                            if (desc) {
                                desc.innerHTML = `<span style="color:var(--archive-success,#10b981);font-weight:600;">[OK] 凭据已成功捕获！点击下方按钮立即开始全量归档！</span>`;
                            }
                            if (syncNowBtn) {
                                syncNowBtn.textContent = "[凭据已就绪] 立即全量同步推文";
                            }
                        } else if (stat.phase === "listening") {
                            badge.innerHTML = `[LISTENING] 正在监听微信操作 (剩余 ${stat.remaining_seconds || 0}s)`;
                            badge.style.background = "rgba(37,99,235,0.12)";
                            badge.style.color = "var(--archive-primary,#2563eb)";
                            badge.style.borderColor = "rgba(37,99,235,0.3)";
                            if (pill) {
                                pill.textContent = "● 嗅探代理监听中 (port " + (stat.port || 19890) + ")";
                                pill.style.color = "var(--archive-primary,#2563eb)";
                            }
                        } else {
                            badge.innerHTML = "待在微信中点开文章激活";
                            badge.style.background = "rgba(245,158,11,0.12)";
                            badge.style.color = "var(--archive-warning,#f59e0b)";
                            badge.style.borderColor = "rgba(245,158,11,0.3)";
                            if (pill) {
                                pill.textContent = "● 等待微信主页或文章浏览";
                                pill.style.color = "var(--archive-warning,#f59e0b)";
                            }
                        }
                    } catch (e) {}
                }

                checkCred();
                pollTimer = setInterval(checkCred, 1500);
            },
            onClose: function () {
                if (pollTimer) clearInterval(pollTimer);
                refreshArticlesCredPill();
                // 关窗时若仍在嗅探，停止并恢复网络
                fetchJSON("/api/wechat/credential/status").then(function (r) {
                    if (r && r.data && r.data.phase === "listening") {
                        fetchJSON("/api/wechat/credential/stop", { method: "POST" }).catch(function () {});
                    }
                }).catch(function () {});
            }
        });
    }

    window.openMmtlsGuideModal = openMmtlsGuideModal;

    /* ================= 导入全量历史文章模态框 ================= */

    function openImportModal(targetFakeId, targetName) {
        const currentAcc = accountsList.find(function (a) { return a.fakeid === (targetFakeId || currentFakeId); });
        const curName = targetName || (currentAcc ? currentAcc.nickname : currentAccountName);
        const curFid = targetFakeId || currentFakeId;

        Modal.open({
            title: "导入全量历史文章数据包",
            content: `
                <div style="font-size:13px;line-height:1.75;color:var(--archive-text-secondary);">
                    <p style="margin:0 0 10px;">
                        支持导入公众号历史文章数据包（Excel / JSON / CSV），自动清洗去重、解析<b>阅读量、点赞量、在看数</b>并存入本地文章库。
                    </p>
                    <div style="background:var(--archive-bg);border:1px solid var(--archive-border);border-radius:var(--archive-radius);padding:12px;margin-bottom:14px;">
                        <div style="font-weight:700;color:var(--archive-text);margin-bottom:6px;font-family:ui-monospace,monospace;font-size:12.5px;">[指引] 数据包导入流程：</div>
                        <ol style="margin:0 0 0 18px;padding:0;font-size:12.5px;">
                            <li>准备好目标公众号的文章数据包（Excel / JSON / CSV）；</li>
                            <li>在下方选取文件或直接拖入上传；</li>
                            <li>系统秒级完成自动清洗去重，完整解析核心指标并存入本地文章库。</li>
                        </ol>
                    </div>

                    <div class="archive-form-group" style="margin-bottom:12px;">
                        <label style="display:block;font-weight:600;margin-bottom:6px;color:var(--archive-text);">目标公众号：</label>
                        <select id="import-account-select" class="archive-input" style="width:100%;">
                            <option value="">（自动从数据包中识别公众号并智能建档）</option>
                            ${accountsList.map(function(a) {
                                return `<option value="${escapeHtml(a.fakeid)}" ${a.fakeid === curFid ? 'selected' : ''}>${escapeHtml(a.nickname)}</option>`;
                            }).join('')}
                        </select>
                    </div>

                    <div class="archive-form-group">
                        <label style="display:block;font-weight:600;margin-bottom:6px;color:var(--archive-text);">选择导出的数据文件：</label>
                        <input type="file" id="import-file-input" class="archive-input" accept=".xlsx,.xls,.json,.csv" style="width:100%;padding:6px 10px;">
                        <p style="margin:6px 0 0;font-size:12px;color:var(--archive-text-secondary);">
                            支持标准 <b>.xlsx</b>（包含阅读数、点赞数、发布时间）、<b>.json</b>、<b>.csv</b> 格式数据包。
                        </p>
                    </div>

                    <!-- 【粘贴链接导入 · 2026-10-21】没有数据包也能用：
                         直接把文章链接粘进来，系统逐条联网抓标题/发布时间，解析成文章条目入库。
                         与上面的文件导入是两条并列通道，任选其一即可。 -->
                    <div class="archive-form-group" style="margin-top:14px;">
                        <label style="display:block;font-weight:600;margin-bottom:6px;color:var(--archive-text);">或：直接粘贴文章链接（每行一条）</label>
                        <textarea id="import-links-input" class="archive-input" rows="5"
                            placeholder="https://mp.weixin.qq.com/s/xxxxxxxxxxxx&#10;https://mp.weixin.qq.com/s/yyyyyyyyyyyy"
                            style="width:100%;font-family:ui-monospace,monospace;font-size:12.5px;line-height:1.6;resize:vertical;padding:8px 10px;"></textarea>
                        <p style="margin:6px 0 0;font-size:12px;color:var(--archive-text-secondary);">
                            系统会逐条抓取标题与发布时间，解析成文章条目并入上方所选公众号的本地文章库（刷新后依然保留）。
                        </p>
                    </div>

                    <div id="import-status-msg" style="margin-top:12px;font-weight:600;font-size:13px;display:none;"></div>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary" onclick="Modal.close()">取消</button>
                <button id="modal-import-links-btn" class="archive-btn archive-btn-secondary">粘贴链接导入</button>
                <button id="modal-do-import-btn" class="archive-btn archive-btn-primary">立即开始导入入库</button>
            `,
            onOpen: function () {
                const doImportBtn = document.getElementById("modal-do-import-btn");
                const fileInput = document.getElementById("import-file-input");
                const accSelect = document.getElementById("import-account-select");
                const statusMsg = document.getElementById("import-status-msg");
                const linksInput = document.getElementById("import-links-input");
                const linksBtn = document.getElementById("modal-import-links-btn");

                // 【粘贴链接导入】没有数据包时，直接把链接粘进来 → 抓取解析 → 入库
                if (linksBtn && linksInput) {
                    linksBtn.addEventListener("click", async function () {
                        const text = (linksInput.value || "").trim();
                        if (!text) {
                            Toast.show("请先粘贴至少一条文章链接", "warning");
                            return;
                        }
                        // 归属公众号优先用下拉框所选；下拉没选（空值）则回退到当前打开的公众号
                        const targetFid = (accSelect && accSelect.value) || currentFakeId || "";
                        const accObj = accountsList.find(function (a) { return a.fakeid === targetFid; });
                        const targetName = accObj ? accObj.nickname : (curName || currentAccountName);

                        linksBtn.disabled = true;
                        linksBtn.textContent = "正在解析链接...";
                        statusMsg.style.display = "block";
                        statusMsg.style.color = "var(--archive-primary, #2563eb)";
                        statusMsg.textContent = "正在逐条抓取文章信息，链接较多时需要一点时间，请稍候...";

                        try {
                            const resp = await fetch("/api/articles/import-links", {
                                method: "POST",
                                headers: { "Content-Type": "application/json" },
                                body: JSON.stringify({
                                    fakeid: targetFid,
                                    account_name: targetName,
                                    urls: text
                                })
                            });
                            const resData = await resp.json().catch(() => ({}));

                            if (resp.ok && resData.success) {
                                Toast.show(resData.message || "链接导入成功", "success");
                                Modal.close();
                                // 刷新公众号下拉后再切换，确保新导入建档的公众号立即出现在下拉框中
                                const goFid = resData.fakeid || targetFid;
                                if (typeof window.onArticlesReactivated === "function") {
                                    await window.onArticlesReactivated();
                                }
                                if (goFid) switchAccount(goFid);
                            } else {
                                // 失败时把逐条失败原因也列出来，方便用户排查是哪条链接有问题
                                const failList = (resData.failed || []).map(function (f) {
                                    return "· " + (f.url || "") + " — " + (f.error || "未知原因");
                                }).join("\n");
                                statusMsg.style.color = "var(--archive-danger, #e53e3e)";
                                statusMsg.innerHTML = "链接导入失败：" + escapeHtml(resData.error || resData.message || "未知错误") +
                                    (failList ? "<br><span style='font-weight:400;font-size:12px;white-space:pre-wrap;'>" +
                                        escapeHtml(failList) + "</span>" : "");
                            }
                        } catch (err) {
                            statusMsg.style.color = "var(--archive-danger, #e53e3e)";
                            statusMsg.textContent = "链接导入请求失败: " + err.message;
                        } finally {
                            linksBtn.disabled = false;
                            linksBtn.textContent = "粘贴链接导入";
                        }
                    });
                }

                if (doImportBtn && fileInput) {
                    doImportBtn.addEventListener("click", async function () {
                        const file = fileInput.files && fileInput.files[0];
                        if (!file) {
                            Toast.show("请先选择要导入的数据文件", "warning");
                            return;
                        }

                        doImportBtn.disabled = true;
                        doImportBtn.textContent = "正在解析并导入...";
                        statusMsg.style.display = "block";
                        statusMsg.style.color = "var(--archive-primary, #2563eb)";
                        statusMsg.textContent = `正在读取并合并文章数据 (${(file.size / 1024).toFixed(1)} KB)...`;

                        try {
                            const formData = new FormData();
                            formData.append("file", file);
                            if (accSelect && accSelect.value) {
                                formData.append("fakeid", accSelect.value);
                            }

                            const resp = await fetch("/api/articles/import-batch", {
                                method: "POST",
                                body: formData
                            });
                            const resData = await resp.json().catch(() => ({}));

                            if (resp.ok && resData.success) {
                                Toast.show(resData.message || "导入成功", "success");
                                Modal.close();
                                // 刷新公众号下拉后再切换，确保新导入建档的公众号立即出现在下拉框中
                                const targetFid = resData.fakeid || (accSelect && accSelect.value) || currentFakeId;
                                if (typeof window.onArticlesReactivated === "function") {
                                    await window.onArticlesReactivated();
                                }
                                if (targetFid) {
                                    switchAccount(targetFid);
                                }
                            } else {
                                statusMsg.style.color = "var(--archive-danger, #e53e3e)";
                                statusMsg.textContent = "导入失败: " + (resData.error || resData.message || "未知错误");
                            }
                        } catch (err) {
                            statusMsg.style.color = "var(--archive-danger, #e53e3e)";
                            statusMsg.textContent = "上传解析失败: " + err.message;
                        } finally {
                            doImportBtn.disabled = false;
                            doImportBtn.textContent = "立即开始导入";
                        }
                    });
                }
            }
        });
    }

    /* ================= 按公众号合集采集入库模态框 ================= */

    function openImportAlbumModal(targetFakeId, targetName) {
        const curFid = targetFakeId || currentFakeId || "";
        const curAcc = accountsList.find(function (a) { return String(a.fakeid) === String(curFid); });
        const curName = targetName || (curAcc ? curAcc.nickname : currentAccountName) || "";

        Modal.open({
            title: "按微信公众号合集采集",
            content: `
                <div style="font-size:13px;line-height:1.75;color:var(--archive-text-secondary);">
                    <div style="background:rgba(16,185,129,0.08);border:1px solid rgba(16,185,129,0.4);border-radius:8px;padding:10px 12px;margin-bottom:12px;">
                        <b style="color:var(--archive-text);">免登录采集原理：</b>微信读书与历史列表接口本身不返回公众号合集标签；但通过粘贴<b>合集链接</b>或<b>合集内任意一篇文章链接</b>，可免登录自动翻页拉取该合集全部文章，并给当前公众号文章打上合集分类，随后在工具栏「合集筛选」里一键筛选导出。
                    </div>

                    <div class="archive-form-group" style="margin-bottom:12px;">
                        <label style="display:block;font-weight:600;margin-bottom:6px;color:var(--archive-text);">归属公众号：</label>
                        <select id="album-import-account-select" class="archive-input" style="width:100%;">
                            <option value="">（自动根据链接识别公众号并匹配/建档）</option>
                            ${accountsList.map(function (a) {
                                return `<option value="${escapeHtml(a.fakeid)}" ${String(a.fakeid) === String(curFid) ? "selected" : ""}>${escapeHtml(a.nickname)}</option>`;
                            }).join("")}
                        </select>
                    </div>

                    <div class="archive-form-group">
                        <label style="display:block;font-weight:600;margin-bottom:6px;color:var(--archive-text);">粘贴合集链接或合集内任意一篇推文链接（支持多行）：</label>
                        <textarea id="album-import-urls" class="archive-input" rows="4"
                            placeholder="合集链接示例：https://mp.weixin.qq.com/mp/appmsgalbum?__biz=xxx&action=getalbum&album_id=xxx&#10;或直接粘贴该合集里的任意一篇文章链接：https://mp.weixin.qq.com/s/xxxxxxxxx"
                            style="width:100%;font-family:ui-monospace,monospace;font-size:12.5px;line-height:1.6;resize:vertical;padding:8px 10px;"></textarea>
                        <div style="margin-top:6px;display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;">
                            <span style="font-size:12px;">微信打开合集 → 右上角「…」→ 复制链接；或直接贴单篇文章链接点右侧「探测合集」</span>
                            <button type="button" id="album-modal-scan-btn" class="archive-btn archive-btn-secondary archive-btn-sm"><svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>探测合集</button>
                        </div>
                    </div>

                    <div id="album-modal-detected-box" style="display:none;margin-top:12px;padding:10px 12px;background:var(--archive-bg);border:1px solid rgba(16,185,129,0.45);border-radius:8px;">
                        <div id="album-modal-detected-title" style="font-weight:700;color:var(--archive-text);margin-bottom:6px;"></div>
                        <div id="album-modal-detected-list" style="display:flex;flex-direction:column;gap:5px;max-height:160px;overflow-y:auto;"></div>
                    </div>

                    <div id="album-import-status" style="margin-top:12px;font-weight:600;font-size:13px;display:none;"></div>
                </div>
            `,
            footer: `
                <button class="archive-btn archive-btn-secondary" onclick="Modal.close()">取消</button>
                <button id="album-modal-go-btn" class="archive-btn archive-btn-primary" style="background:#059669;border-color:#059669;">采集并入库</button>
            `,
            onOpen: function () {
                const urlsEl = document.getElementById("album-import-urls");
                const accSel = document.getElementById("album-import-account-select");
                const scanBtn = document.getElementById("album-modal-scan-btn");
                const goBtn = document.getElementById("album-modal-go-btn");
                const detBox = document.getElementById("album-modal-detected-box");
                const detTitle = document.getElementById("album-modal-detected-title");
                const detList = document.getElementById("album-modal-detected-list");
                const statusEl = document.getElementById("album-import-status");

                scanBtn.addEventListener("click", async function () {
                    const txt = (urlsEl.value || "").trim();
                    if (!txt) { showToast("请先粘贴文章链接或合集链接", "warning"); return; }
                    scanBtn.disabled = true;
                    scanBtn.textContent = "探测中…";
                    statusEl.style.display = "none";
                    try {
                        const { ok, data } = await postJSON("/api/articles/scan-albums", { target: txt });
                        const albs = (ok && data && Array.isArray(data.albums)) ? data.albums : [];
                        if (!albs.length) {
                            detBox.style.display = "none";
                            statusEl.style.display = "block";
                            statusEl.style.color = "var(--archive-warning, #d97706)";
                            statusEl.textContent = (data && data.error) || "未从该链接中检测到公众号合集，请尝试直接粘贴合集链接。";
                            return;
                        }
                        detTitle.textContent = `检测到 ${albs.length} 个合集（勾选需要采集入库的合集）：`;
                        detList.innerHTML = albs.map(function (a, i) {
                            const cnt = a.article_count ? `（约 ${a.article_count} 篇）` : "";
                            return `<label style="display:flex;align-items:flex-start;gap:7px;cursor:pointer;">
                                <input type="checkbox" class="album-modal-check" checked data-url="${escapeHtml(a.url || "")}" style="margin-top:3px;">
                                <span style="color:var(--archive-text);font-weight:600;">《${escapeHtml(a.title || ("合集_" + (i + 1)))}》<span style="font-weight:400;color:var(--archive-text-secondary);">${cnt}</span></span>
                            </label>`;
                        }).join("");
                        detBox.style.display = "block";
                    } catch (err) {
                        statusEl.style.display = "block";
                        statusEl.style.color = "var(--archive-danger, #dc2626)";
                        statusEl.textContent = "探测失败：" + (err.message || err);
                    } finally {
                        scanBtn.disabled = false;
                        scanBtn.innerHTML = `<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/></svg>探测合集`;
                    }
                });

                goBtn.addEventListener("click", async function () {
                    const checked = [...document.querySelectorAll(".album-modal-check:checked")]
                        .map(el => el.dataset.url)
                        .filter(Boolean);
                    const rawText = (urlsEl.value || "").trim();
                    const submitUrls = checked.length ? checked : rawText;
                    if (!submitUrls || (Array.isArray(submitUrls) && !submitUrls.length)) {
                        showToast("请先粘贴合集链接或文章链接", "warning");
                        return;
                    }

                    const targetFid = (accSel && accSel.value) || "";
                    const accObj = accountsList.find(function (a) { return String(a.fakeid) === String(targetFid); });
                    const targetAccName = accObj ? accObj.nickname : (targetFid ? curName : "");

                    goBtn.disabled = true;
                    goBtn.textContent = "正在翻页采集…";
                    statusEl.style.display = "block";
                    statusEl.style.color = "#059669";
                    statusEl.textContent = "正在解析合集并翻页拉取全部文章，篇数较多时需要几秒，请稍候…";

                    try {
                        const { ok, data } = await postJSON("/api/articles/import-album", {
                            urls: submitUrls,
                            fakeid: targetFid,
                            account_name: targetAccName
                        });
                        if (ok && data && data.success) {
                            showToast(data.message || "合集采集成功", "success");
                            const firstAlbId = (data.albums && data.albums[0] && data.albums[0].id) || "";
                            const goFid = data.fakeid || targetFid || currentFakeId;
                            Modal.close();
                            // 刷新公众号列表（兼容自动建档的新号）并切换到目标号 + 自动选中刚采集的合集筛选
                            await initAccountSelect(goFid);
                            if (firstAlbId) {
                                refreshAlbumFilterOptions(firstAlbId);
                                renderTable(false);
                            }
                        } else {
                            statusEl.style.color = "var(--archive-danger, #dc2626)";
                            statusEl.textContent = (data && (data.error || data.message)) || "合集采集失败";
                        }
                    } catch (err) {
                        statusEl.style.color = "var(--archive-danger, #dc2626)";
                        statusEl.textContent = "采集请求异常：" + (err.message || err);
                    } finally {
                        goBtn.disabled = false;
                        goBtn.textContent = "采集并入库";
                    }
                });
            }
        });
    }

    window.openImportArticlesModal = openImportModal;

    // 预加载"已下载"索引（供表格徽章使用）
    loadDownloadedIndex();
})();
