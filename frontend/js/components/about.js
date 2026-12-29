/**
 * about.js
 * 关于页面：项目说明、作者名片（点击弹窗查看联系方式与二维码）、免责声明、数据目录
 */

(function () {
    "use strict";

    /* ── 作者公开信息 ───────────────────────────────────────────
       数据来源：作者本人维护的「下载各个平台」项目公开页面（同一作者 yibeigen）。
       统一抽成常量，好处有两层：
         1. 模板字符串里不再散落硬编码，改联系方式只需动这一处；
         2. 二维码图片文件名同理，后面换图不用去 HTML 里翻。 */
    const AUTHOR = {
        name: "艺杯羹",
        handle: "@yibeigen",
        desc: "WeChat-Publisher 作者与维护者，专注微信生态内容归档与知识管理工具。",
        wechat: "peace-83",              // 微信号
        qq: "3057454077",                // QQ 号
        account: "艺杯羹",                // 公众号名称
        site: "https://yibeigen.cn/",
        csdn: "https://blog.csdn.net/qq_46987323?spm=1000.2115.3001.5343",
        // 二维码素材：均由作者设计好的成品图，图内自带说明文字
        qrAccount: "assets/wechat_qr.png",   // 宽幅横幅：左侧二维码 + 右侧「微信搜一搜 艺杯羹」
        qrReward: "assets/reward_qr.png",    // 方形卡片：赞赏码 + 文案 + 落款
    };

    const CUSTOM_SERVICES = [
        {
            title: "全量历史与互动数据代采",
            desc: "突破单号窗口限制，代采公众号全量历史文章及阅读量、点赞、在看等数据报表。",
        },
        {
            title: "企业专属排版与去水印",
            desc: "定制公司汇报级 Word / PDF / 电子书模板、去除页脚水印、按部门/栏目规范归档。",
        },
        {
            title: "多平台爬虫与定时监控",
            desc: "公众号、知乎、小红书、抖音、企微及行业网站定向采集、增量监控与入库对接。",
        },
        {
            title: "AI 知识库语料与工具二开",
            desc: "Dify / FastGPT / 扣子 / 企业 RAG 结构化语料清洗交付，及本软件私有功能二开。",
        },
    ];

    /* ── 复制到剪贴板 ───────────────────────────────────────────
       与 accounts.js / rss.js 里的 copyText 同思路：优先用 Clipboard API，
       失败（非 https 环境或旧浏览器）时退回 textarea + execCommand。 */
    function copyText(text, label) {
        const done = () => showToast(label + "已复制：" + text, "success");
        if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(text).then(done).catch(() => fallbackCopy(text, done));
        } else {
            fallbackCopy(text, done);
        }
    }

    function fallbackCopy(text, done) {
        const textarea = document.createElement("textarea");
        textarea.value = text;
        textarea.style.position = "fixed";
        textarea.style.opacity = "0";
        document.body.appendChild(textarea);
        textarea.select();
        try {
            document.execCommand("copy");
            done();
        } catch (e) {
            showToast("复制失败，请手动选择复制", "error");
        }
        textarea.remove();
    }

    /* ── 图片放大查看层（lightbox）───────────────────────────────
       弹窗里的二维码预览尺寸有限，扫码时往往看不清，所以点图片就能全屏放大。
       实现要点：层级必须高于弹窗遮罩（#modal-overlay 的 z-index 是 1000），否则会被压在下层。 */
    function openImageLightbox(src, title) {
        // 防止重复点击叠加出多层遮罩：先清掉上一个
        closeImageLightbox();

        const box = document.createElement("div");
        box.id = "about-lightbox";
        box.style.cssText =
            "position:fixed;inset:0;z-index:2000;background:rgba(0,0,0,0.86);" +
            "display:flex;flex-direction:column;align-items:center;justify-content:center;" +
            "gap:14px;padding:24px;cursor:zoom-out;";
        box.innerHTML = `
            <img src="${src}" alt="${title}"
                 style="max-width:92vw;max-height:82vh;object-fit:contain;background:#fff;border-radius:12px;padding:12px;box-shadow:0 16px 48px rgba(0,0,0,0.5);">
            <div style="color:#ffffff;font-size:13px;opacity:0.85;">${title} · 点击任意处或按 Esc 关闭</div>
        `;
        box.addEventListener("click", closeImageLightbox);
        document.body.appendChild(box);

        // Esc 关闭：挂在 window 的「捕获阶段」，才能抢在 Modal 自己那个 document 上的
        // Esc 处理之前执行；再 stopPropagation 阻断事件继续往下传，
        // 避免「关掉放大图的同时把整个弹窗也一起关掉」。
        window.addEventListener("keydown", onLightboxKeydown, true);
    }

    function onLightboxKeydown(e) {
        if (e.key === "Escape") {
            closeImageLightbox();
            e.stopPropagation();
        }
    }

    function closeImageLightbox() {
        const box = document.getElementById("about-lightbox");
        if (box) box.remove();
        window.removeEventListener("keydown", onLightboxKeydown, true);
    }

    /* ── 弹窗内部小部件 ─────────────────────────────────────────
       注意：弹窗在 body.wechat-theme 下底色恒为白色（见 wechat-theme.css 的 .modal-dialog），
       所以这里必须用「固定色值」而不是 --archive-text 这类主题变量 ——
       否则暗色模式下文字会变成浅色，糊在白底上看不见。 */
    const TEXT_MAIN = "#1d1d1f";
    const TEXT_SUB = "#86868b";
    const BORDER = "#e5e7eb";

    // 复制按钮（小尺寸、灰底，不与主操作抢视觉）
    const copyBtn = (value, label) => `
        <button type="button" onclick="aboutCopy('${value}','${label}')"
                style="flex-shrink:0;border:1px solid #d8d8dd;background:#f5f5f7;color:${TEXT_MAIN};
                       border-radius:6px;padding:4px 10px;font-size:12px;cursor:pointer;">复制</button>`;

    // 跳转按钮（外链）
    const linkBtn = (href) => `
        <a href="${href}" target="_blank" rel="noopener noreferrer"
           style="flex-shrink:0;color:#2563eb;font-weight:600;font-size:12px;text-decoration:none;">访问 ↗</a>`;

    // 联系方式行：左侧「标签 + 值」，右侧放复制或跳转按钮
    const contactRow = (label, value, action, last) => `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;padding:9px 0;
                    ${last ? "" : `border-bottom:1px solid ${BORDER};`}">
            <div style="display:flex;align-items:center;gap:10px;min-width:0;">
                <span style="flex-shrink:0;width:56px;font-size:13px;color:${TEXT_SUB};">${label}</span>
                <span style="font-weight:600;color:${TEXT_MAIN};font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${value}</span>
            </div>
            ${action}
        </div>`;

    /* 二维码预览卡：统一用「正方形卡片 + object-fit: contain」承载。
       为什么不用裁切（cover）把两张图都填成正方形？因为两张图内容完全不同：
         · wechat_qr.png 是 1710×624 的宽幅横幅，二维码只在左侧一小块，裁切有把码切掉的风险；
         · reward_qr.png 是 1171×1171 的方形卡片。
       contain 保证两张图都完整可见、外框尺寸完全一致（这就是「两个图尽量一样」），
       横幅会被上下留白，但点一下就能全屏放大看清，扫码不受影响。 */
    const qrCard = (src, label, title) => `
        <figure style="margin:0;padding:8px;background:#ffffff;border:1px solid ${BORDER};border-radius:10px;
                       display:flex;flex-direction:column;align-items:center;gap:8px;">
            <!-- role/tabindex 不只是无障碍要求：没有它们，键盘用户根本触发不了这个点击区 -->
            <div role="button" tabindex="0" title="点击放大"
                 onclick="aboutZoomImage('${src}','${title}')"
                 onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();aboutZoomImage('${src}','${title}');}"
                 style="width:100%;aspect-ratio:1 / 1;display:flex;align-items:center;justify-content:center;
                        cursor:zoom-in;">
                <img src="${src}" alt="${title}" style="max-width:100%;max-height:100%;object-fit:contain;display:block;">
            </div>
            <figcaption style="font-size:12px;color:${TEXT_SUB};text-align:center;">${label}</figcaption>
        </figure>`;

    /* ── 打开作者信息弹窗 ────────────────────────────────────── */
    function openAuthorModal() {
        Modal.open({
            title: "作者信息",
            content: `
                <!-- 名片：头像 + 名字 + 一句话简介 -->
                <div style="display:flex;align-items:center;gap:14px;">
                    <img src="assets/avatar.png" alt="作者头像"
                         style="width:56px;height:56px;border-radius:12px;object-fit:cover;border:1px solid ${BORDER};flex-shrink:0;"
                         onerror="this.style.display='none'">
                    <div style="min-width:0;">
                        <div style="font-weight:700;font-size:15px;color:${TEXT_MAIN};">
                            ${AUTHOR.name}
                            <span style="font-weight:500;font-size:12px;color:${TEXT_SUB};">${AUTHOR.handle}</span>
                        </div>
                        <div style="font-size:12px;color:${TEXT_SUB};margin-top:3px;line-height:1.5;">${AUTHOR.desc}</div>
                    </div>
                </div>

                <!-- 联系方式：账号类信息点「复制」直接带走，链接类点「访问」新窗口打开 -->
                <div style="margin-top:16px;">
                    ${contactRow("微信", AUTHOR.wechat, copyBtn(AUTHOR.wechat, "微信号"))}
                    ${contactRow("QQ", AUTHOR.qq, copyBtn(AUTHOR.qq, "QQ 号"))}
                    ${contactRow("公众号", AUTHOR.account, `<span style="flex-shrink:0;font-size:12px;color:${TEXT_SUB};">搜一搜或扫码</span>`)}
                    ${contactRow("CSDN 博客", "博主 CSDN 主页", linkBtn(AUTHOR.csdn))}
                    ${contactRow("个人站点", "yibeigen.cn", linkBtn(AUTHOR.site), true)}
                </div>

                <!-- 二维码：两张图放进等宽等高的方卡里，视觉上保持一致 -->
                <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px;margin-top:18px;">
                    ${qrCard(AUTHOR.qrAccount, "公众号「" + AUTHOR.account + "」", "公众号二维码")}
                    ${qrCard(AUTHOR.qrReward, "赞赏支持作者", "赞赏码")}
                </div>
                <div style="margin-top:10px;font-size:12px;color:${TEXT_SUB};text-align:center;">点击二维码可放大查看</div>
            `,
            // 弹窗关闭时顺手清掉可能还开着的放大层，避免它变成「点不掉」的残留遮罩
            onClose: closeImageLightbox,
        });
    }

    /* ── 打开定制开发与数据采集服务弹窗 ───────────────────────── */
    function openCustomServiceModal() {
        const cardsHtml = CUSTOM_SERVICES.map((item) => `
            <div style="background:#f8fafc;border:1px solid ${BORDER};border-radius:10px;padding:12px 13px;">
                <div style="font-size:13px;font-weight:700;color:${TEXT_MAIN};margin-bottom:4px;">${item.title}</div>
                <div style="font-size:12px;color:#475569;line-height:1.55;">${item.desc}</div>
            </div>`).join("");

        Modal.open({
            title: "定制开发与数据采集服务",
            content: `
                <!-- 顶部作者名片 -->
                <div style="display:flex;align-items:center;gap:14px;">
                    <img src="assets/avatar.png" alt="作者头像"
                         style="width:52px;height:52px;border-radius:12px;object-fit:cover;border:1px solid ${BORDER};flex-shrink:0;"
                         onerror="this.style.display='none'">
                    <div style="min-width:0;">
                        <div style="font-weight:700;font-size:15px;color:${TEXT_MAIN};">
                            ${AUTHOR.name}
                            <span style="font-weight:500;font-size:12px;color:${TEXT_SUB};">${AUTHOR.handle}</span>
                        </div>
                        <div style="font-size:12.5px;color:${TEXT_SUB};margin-top:3px;line-height:1.5;">
                            专注公众号与多平台数据采集、企业归档排版及自动化工具定制
                        </div>
                    </div>
                </div>

                <!-- 4 项核心定制方向 -->
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px;margin-top:16px;">
                    ${cardsHtml}
                </div>

                <!-- 联系方式 -->
                <div style="margin-top:16px;border-top:1px solid ${BORDER};padding-top:6px;">
                    <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:9px 0;border-bottom:1px solid ${BORDER};flex-wrap:wrap;">
                        <div style="display:flex;align-items:center;gap:8px;min-width:0;flex-wrap:wrap;">
                            <span style="flex-shrink:0;width:58px;font-size:13px;color:${TEXT_SUB};">作者微信</span>
                            <span style="font-weight:700;color:${TEXT_MAIN};font-size:13.5px;">${AUTHOR.wechat}</span>
                            <span style="font-size:11.5px;font-weight:600;color:#059669;background:#ecfdf5;border:1px solid #a7f3d0;padding:1px 7px;border-radius:999px;">添加请备注：博萃定制</span>
                        </div>
                        ${copyBtn(AUTHOR.wechat, "作者微信号")}
                    </div>
                    ${contactRow("联系 QQ", AUTHOR.qq, copyBtn(AUTHOR.qq, "QQ 号"), true)}
                </div>

                <!-- 公众号横幅二维码（点击放大） -->
                <div style="margin-top:14px;padding:10px;background:#ffffff;border:1px solid ${BORDER};border-radius:10px;text-align:center;">
                    <div role="button" tabindex="0" title="点击放大二维码"
                         onclick="aboutZoomImage('${AUTHOR.qrAccount}','公众号二维码')"
                         onkeydown="if(event.key==='Enter'||event.key===' '){event.preventDefault();aboutZoomImage('${AUTHOR.qrAccount}','公众号二维码');}"
                         style="cursor:zoom-in;display:inline-block;max-width:100%;">
                        <img src="${AUTHOR.qrAccount}" alt="公众号二维码" style="width:100%;max-width:340px;height:auto;display:block;border-radius:6px;">
                    </div>
                    <div style="margin-top:6px;font-size:12px;color:${TEXT_SUB};">关注公众号「${AUTHOR.account}」或点击二维码放大查看</div>
                </div>
            `,
            onClose: closeImageLightbox,
        });
    }

    /* ── 渲染「关于」页面 ────────────────────────────────────── */
    window.renderAboutPage = function (container) {
        if (!container) container = document.getElementById("page-container");

        container.innerHTML = `
            <div class="archive-section-card">
                <h2 class="archive-section-title">关于 博萃 · 微信公众号文章出版归档</h2>
                <p style="line-height:1.7;">
                    <b>博萃 (BoCui)</b> 是专为微信生态优质内容资产打造的出版级归档与长效知识管理工具。
                    依托 <b>微信读书同步通道</b> 实现公众号历史推文采集与爆款阅读/点赞指标沉淀，
                    同时提供公众号收藏、出版级多格式导出（Markdown / HTML / 纯文本 / Word / PDF / 合集图书打包）、RSS Feed 订阅生成等一体化工作流。
                </p>
                <div style="display:flex;align-items:center;gap:12px;flex-wrap:wrap;margin-top:12px;line-height:1.7;">
                    <span>
                        GitHub：
                        <a href="https://github.com/yibeigen/WeChat-Publisher" target="_blank" rel="noopener noreferrer">yibeigen/WeChat-Publisher</a>
                    </span>
                    <span style="color:var(--archive-border-strong);">|</span>
                    <span>当前版本：<b id="about-current-version">读取中…</b></span>
                    <button type="button" id="about-check-update-btn" class="archive-btn archive-btn-secondary archive-btn-sm">检查更新</button>
                    <span id="about-update-status" style="font-size:12.5px;color:var(--archive-text-secondary);"></span>
                </div>

                <!-- 作者名片入口：整块可点击，点击后弹出联系方式与二维码。
                     做成入口而不是直接把二维码铺在页面上，是为了让「关于」页保持紧凑 ——
                     这些信息平时用不到，需要时再展开即可。 -->
                <div style="margin-top:16px;padding-top:16px;border-top:1px solid var(--archive-border);">
                    <div class="archive-author-card" role="button" tabindex="0"
                         onclick="aboutOpenAuthor()"
                         onkeydown="if(event.key==='Enter'){aboutOpenAuthor();}">
                        <img src="assets/avatar.png" alt="作者头像"
                             style="width:56px;height:56px;border-radius:12px;object-fit:cover;border:1px solid var(--archive-border);"
                             onerror="this.style.display='none'">
                        <div style="flex:1;min-width:180px;">
                            <div style="font-weight:700;">
                                ${AUTHOR.name}
                                <span style="font-weight:500;font-size:12px;color:var(--archive-text-secondary);">${AUTHOR.handle}</span>
                            </div>
                            <div style="font-size:13px;color:var(--archive-text-secondary);margin-top:2px;">
                                ${AUTHOR.desc}
                            </div>
                        </div>
                        <span class="archive-author-more">查看作者信息 ›</span>
                    </div>
                </div>
            </div>

            <div class="archive-section-card">
                <h2 class="archive-section-title">定制开发与数据服务</h2>
                <p style="line-height:1.7;color:var(--archive-text-secondary);margin:0 0 12px;">
                    如果您有企业级批量采集、年终汇报排版或工具私有化定制需求，可直接联系作者沟通方案：
                </p>
                <div style="display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px;margin-bottom:14px;">
                    ${CUSTOM_SERVICES.map((item) => `
                        <div style="padding:11px 13px;border-radius:10px;background:var(--archive-surface-subtle);border:1px solid var(--archive-border);">
                            <div style="font-size:13px;font-weight:700;color:var(--archive-text);margin-bottom:3px;">${item.title}</div>
                            <div style="font-size:12px;color:var(--archive-text-secondary);line-height:1.55;">${item.desc}</div>
                        </div>`).join("")}
                </div>
                <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap;">
                    <button type="button" class="archive-btn archive-btn-primary archive-btn-sm" onclick="aboutCopy('${AUTHOR.wechat}','作者微信号')">复制作者微信 (${AUTHOR.wechat})</button>
                    <button type="button" class="archive-btn archive-btn-secondary archive-btn-sm" onclick="aboutOpenCustom()">查看定制详情 ›</button>
                    <span style="font-size:12px;color:var(--archive-text-muted);">添加微信请备注：博萃定制</span>
                </div>
            </div>

            <div class="archive-section-card">
                <h2 class="archive-section-title">免责声明</h2>
                <p style="line-height:1.7;color:var(--archive-text-secondary);">
                    本工具是个人开发者维护的本地归档软件，<strong style="color:var(--archive-text);">与腾讯公司及微信官方均无任何关联</strong>，
                    未获得其授权、认可或背书，仅用于个人学习研究、资料备份与阅读便利。
                </p>
                <p style="line-height:1.7;color:var(--archive-text-secondary);margin-top:12px;">
                    采集通道基于微信读书开放接口，<strong style="color:var(--archive-text);">所有数据解析与归档均在本地离线环境完成</strong>，
                    不连接任何第三方中转服务器，不提供也不支持任何破解付费内容、绕过权限校验的能力。请勿将本工具用于高频批量抓取、恶意请求、商业采集或二次分发，
                    由此给微信平台或第三方造成的影响由使用者自行承担。
                </p>
                <p style="line-height:1.7;color:var(--archive-text-secondary);margin-top:12px;">
                    归档下来的文章、图片等素材，<strong style="color:var(--archive-text);">著作权均归原公众号及原作者所有</strong>。
                    导出文件仅限个人留存与学习查阅，请勿公开传播、转载或用于任何商业用途；
                    若需转载，请自行取得原作者授权并注明来源。生成的 RSS Feed 同样仅供个人订阅使用。
                </p>
                <p style="line-height:1.7;color:var(--archive-text-secondary);margin-top:12px;">
                    所有数据（公众号列表、下载历史、导出文章）都保存在你本机的 <code>data</code> 目录中，
                    不上传任何服务器，项目方也无法获取你的账号信息与归档内容。
                    本软件按「现状」提供，不承诺可用性、稳定性与数据完整性，
                    因使用本工具（包括账号受限、数据丢失等）产生的任何后果，需由使用者自行承担。
                </p>
                <p style="line-height:1.7;color:var(--archive-text-secondary);margin-top:12px;">
                    使用本工具即表示你已阅读并同意上述条款；请同时遵守《微信公众平台服务协议》《微信软件许可及服务协议》
                    及所在地相关法律法规。若你不同意，请立即停止使用并删除本软件及其产生的数据。
                </p>
            </div>

            <div class="archive-section-card">
                <h2 class="archive-section-title">数据说明</h2>
                <p style="line-height:1.7;color:var(--archive-text-secondary);">
                    公众号列表、下载历史等数据默认保存在应用目录下的 <code>data</code> 文件夹中。
                    导出的文章默认保存在 <code>data/articles_full</code> 文件夹中（按公众号昵称分目录，每篇文章独立文件夹）。
                </p>
            </div>
        `;

        const checkBtn = document.getElementById("about-check-update-btn");
        if (checkBtn) {
            checkBtn.addEventListener("click", function () {
                if (window.Updater) window.Updater.check(true);
            });
        }
        // 回填当前版本号和最近一次检查结果（切回「关于」页时不丢状态）
        if (window.Updater) {
            const cur = window.Updater.getCurrentVersion();
            const verEl = document.getElementById("about-current-version");
            if (cur && verEl) verEl.textContent = `v${cur}`;
            const info = window.Updater.getLatestInfo();
            const stEl = document.getElementById("about-update-status");
            if (info && stEl) {
                if (info.has_update) {
                    stEl.textContent = `发现新版本 v${info.latest_version}`;
                    stEl.style.color = "#d97706";
                } else if (!info.error) {
                    stEl.textContent = "已是最新版本";
                    stEl.style.color = "#10b981";
                }
            } else if (!cur) {
                fetch("/api/version/info")
                    .then((r) => r.json())
                    .then((d) => {
                        const el = document.getElementById("about-current-version");
                        if (el && d && d.current_version) el.textContent = `v${d.current_version}`;
                    })
                    .catch(() => {});
            }
        }
    };

    /* ── 暴露给 HTML 内联事件调用 ───────────────────────────────
       IIFE 内部的函数默认外部看不见，必须显式挂到 window 上，
       模板字符串里的 onclick="aboutXxx(...)" 才找得到。 */
    window.aboutOpenAuthor = openAuthorModal;
    window.aboutOpenCustom = openCustomServiceModal;
    window.openCustomServiceModal = openCustomServiceModal;
    window.aboutZoomImage = openImageLightbox;
    window.aboutCopy = copyText;
})();
