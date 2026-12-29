/**
 * license.js
 * 软件授权与激活管理模块
 * 
 * 规则：
 * 1. 密钥为: 1588
 * 2. 存储键名: ybg_license_code
 * 3. 关注微信公众号【艺杯羹】，后台回复【文章】免费获取激活密钥
 */

(function () {
    "use strict";

    const LICENSE_STORAGE_KEY = "ybg_license_code";
    const VALID_LICENSE_CODE = "1588";

    const License = {
        STORAGE_KEY: LICENSE_STORAGE_KEY,
        VALID_CODE: VALID_LICENSE_CODE,

        /**
         * 校验当前软件是否已授权激活
         */
        isActivated() {
            try {
                return localStorage.getItem(LICENSE_STORAGE_KEY) === VALID_LICENSE_CODE;
            } catch (e) {
                return false;
            }
        },

        /**
         * 激活码保存
         */
        activate(code) {
            if ((code || "").trim() === VALID_LICENSE_CODE) {
                try {
                    localStorage.setItem(LICENSE_STORAGE_KEY, VALID_LICENSE_CODE);
                } catch (e) {}
                this.updateHeaderBadge();
                return true;
            }
            return false;
        },

        /**
         * 清除授权（供用户重置密钥测试使用）
         */
        clear() {
            try {
                localStorage.removeItem(LICENSE_STORAGE_KEY);
            } catch (e) {}
            this.updateHeaderBadge();
        },

        /**
         * 检查授权状态，未激活则打开激活弹窗，激活后自动回调
         */
        requireActivation(onSuccess) {
            if (this.isActivated()) {
                if (typeof onSuccess === "function") onSuccess();
                return true;
            }
            this.openModal(onSuccess);
            return false;
        },

        /**
         * 打开授权激活弹窗
         */
        openModal(onSuccess) {
            if (typeof Modal === "undefined" || !Modal.open) {
                const code = window.prompt("请输入软件授权密钥（关注微信公众号【艺杯羹】回复【文章】免费获取）：");
                if (this.activate(code)) {
                    if (typeof showToast === "function") showToast("授权激活成功", "success");
                    if (typeof onSuccess === "function") onSuccess();
                } else if (code !== null) {
                    if (typeof showToast === "function") showToast("密钥不正确，请重新获取", "error");
                }
                return;
            }

            const isAlready = this.isActivated();
            const title = isAlready ? "软件授权状态" : "软件授权激活";

            const content = isAlready ? `
                <div style="text-align:center;padding:12px 8px 6px;">
                    <div style="width:52px;height:52px;border-radius:50%;background:#ecfdf5;color:#059669;display:inline-flex;align-items:center;justify-content:center;margin-bottom:12px;font-size:24px;font-weight:bold;">
                        ✓
                    </div>
                    <h4 style="margin:0 0 8px;font-size:16px;color:#1d1d1f;font-weight:700;">已成功激活永久授权</h4>
                    <p style="margin:0 0 16px;font-size:13px;color:#515154;line-height:1.6;">
                        您正在使用的是<b>「博萃 · 微信公众号文章出版归档」</b>全功能授权版。<br>
                        授权状态：<span style="background:#ecfdf5;padding:2px 8px;border-radius:4px;color:#059669;font-weight:700;">永久有效</span>
                    </p>
                    <div style="display:inline-block;padding:8px;background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;margin-bottom:12px;box-shadow:0 2px 8px rgba(0,0,0,0.04);max-width:100%;box-sizing:border-box;">
                        <img src="/assets/wechat_qr.png" alt="微信公众号【艺杯羹】" style="width:100%;max-width:340px;height:auto;display:block;border-radius:6px;">
                    </div>
                    <div style="font-size:12px;color:#6b7280;">微信公众号：<b>艺杯羹</b> · 专注实用高效桌面工具</div>
                    <div style="font-size:11.5px;color:#64748b;margin-top:8px;line-height:1.6;">
                        如需全量数据代采 / 企业去水印排版 / 爬虫与工具定制，可加作者微信 <b>peace-83</b>（备注：博萃定制）
                    </div>
                </div>
            ` : `
                <div style="text-align:center;padding:8px 6px 4px;">
                    <div style="font-size:14px;color:#1d1d1f;line-height:1.6;margin-bottom:14px;">
                        欢迎使用<b>「博萃 · 微信公众号文章出版归档」</b>！<br>
                        首次使用导出推文功能，只需输入免费授权密钥即可解锁。
                    </div>
                    <div style="display:inline-block;padding:8px;background:#ffffff;border:1px solid #e5e7eb;border-radius:10px;box-shadow:0 4px 12px rgba(0,0,0,0.06);margin-bottom:12px;max-width:100%;box-sizing:border-box;">
                        <img src="/assets/wechat_qr.png" alt="微信公众号【艺杯羹】" style="width:100%;max-width:360px;height:auto;display:block;border-radius:6px;">
                    </div>
                    <div style="font-size:13px;color:#4b5563;line-height:1.8;margin-bottom:16px;">
                        使用手机微信扫码关注公众号 <b>【艺杯羹】</b><br>
                        后台回复关键词 <b style="color:#2563eb;font-size:15px;background:#eff6ff;padding:2px 8px;border-radius:4px;border:1px solid #bfdbfe;">文章</b> 即可<b>免费获取激活码</b>！
                    </div>
                    <div style="max-width:320px;margin:0 auto;text-align:left;">
                        <label style="display:block;font-size:12px;color:#6b7280;margin-bottom:6px;font-weight:600;">输入 4 位授权密钥：</label>
                        <div style="display:flex;gap:8px;">
                            <input type="text" id="license-code-input" class="archive-input" placeholder="请输入激活密钥" maxlength="10" autocomplete="off" style="flex:1;text-align:center;font-size:16px;letter-spacing:4px;font-weight:700;color:#1d1d1f;background:#f9fafb;border:1px solid #d1d5db;border-radius:4px;padding:8px 10px;">
                            <button id="license-submit-btn" class="archive-btn archive-btn-primary" style="white-space:nowrap;padding:0 16px;font-weight:700;">立即激活</button>
                        </div>
                        <div id="license-error-msg" style="color:#dc2626;font-size:12px;margin-top:6px;min-height:18px;display:none;"></div>
                    </div>
                </div>
            `;

            const footer = isAlready ? `
                <button class="archive-btn archive-btn-secondary archive-btn-sm" id="license-reauth-btn" style="color:#dc2626;">重新输入密钥</button>
                <button class="archive-btn archive-btn-primary archive-btn-sm" onclick="Modal.close()">确定</button>
            ` : `
                <button class="archive-btn archive-btn-secondary archive-btn-sm" onclick="Modal.close()">暂不激活</button>
            `;

            Modal.open({
                title,
                content,
                footer,
                onOpen: () => {
                    if (isAlready) {
                        const reauthBtn = document.getElementById("license-reauth-btn");
                        if (reauthBtn) {
                            reauthBtn.addEventListener("click", () => {
                                this.clear();
                                Modal.close();
                                setTimeout(() => this.openModal(onSuccess), 100);
                            });
                        }
                        return;
                    }

                    const input = document.getElementById("license-code-input");
                    const submitBtn = document.getElementById("license-submit-btn");
                    const errorMsg = document.getElementById("license-error-msg");

                    const doActivate = () => {
                        const val = (input?.value || "").trim();
                        if (!val) {
                            if (errorMsg) {
                                errorMsg.textContent = "请输入授权密钥";
                                errorMsg.style.display = "block";
                            }
                            input?.focus();
                            return;
                        }

                        if (val === VALID_LICENSE_CODE) {
                            this.activate(val);
                            if (typeof showToast === "function") {
                                showToast("授权激活成功，全部功能已解锁", "success");
                            }
                            Modal.close();
                            if (typeof onSuccess === "function") {
                                onSuccess();
                            }
                        } else {
                            if (errorMsg) {
                                errorMsg.innerHTML = "密钥错误！请关注公众号<b>【艺杯羹】</b>回复<b>【文章】</b>免费获取";
                                errorMsg.style.display = "block";
                            }
                            input?.select();
                            input?.focus();
                        }
                    };

                    if (submitBtn) {
                        submitBtn.addEventListener("click", doActivate);
                    }
                    if (input) {
                        input.addEventListener("keydown", (e) => {
                            if (e.key === "Enter") {
                                e.preventDefault();
                                doActivate();
                            }
                        });
                        setTimeout(() => input.focus(), 120);
                    }
                }
            });
        },

        /**
         * 刷新顶部激活徽章
         */
        updateHeaderBadge() {
            const btn = document.getElementById("archive-license-btn");
            const icon = document.getElementById("archive-license-icon");
            const text = document.getElementById("archive-license-text");
            if (!btn || !text) return;

            if (this.isActivated()) {
                if (icon) icon.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/><path d="m9 12 2 2 4-4"/></svg>`;
                text.textContent = "已激活";
                btn.style.color = "var(--archive-success, #10b981)";
                btn.style.borderColor = "rgba(16,185,129,0.4)";
                btn.title = "软件已激活永久授权（点击查看详情）";
            } else {
                if (icon) icon.innerHTML = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>`;
                text.textContent = "软件激活";
                btn.style.color = "var(--archive-accent, #2563eb)";
                btn.style.borderColor = "rgba(37,99,235,0.4)";
                btn.title = "点击输入授权码激活全部导出功能";
            }
        },

        init() {
            this.updateHeaderBadge();
            const btn = document.getElementById("archive-license-btn");
            if (btn && !btn._licenseBound) {
                btn._licenseBound = true;
                btn.addEventListener("click", () => {
                    this.openModal();
                });
            }
        }
    };

    window.License = License;

    if (document.readyState === "loading") {
        document.addEventListener("DOMContentLoaded", () => License.init());
    } else {
        License.init();
    }
})();
