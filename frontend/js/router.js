/**
 * router.js
 * 前端路由（支持 stateful 页面 Keep-Alive，切换 Tab 绝不中断进行中的导出/采集任务）
 */

(function () {
    "use strict";

    // 页面名称到渲染函数的映射
    const ROUTES = {
        accounts: renderAccountsPage,
        articles: renderArticlesPage,
        "link-download": renderLinkDownloadPage,
        rss: renderRssPage,
        about: renderAboutPage
    };

    // Keep-Alive 页面：首次进入时渲染一次，切走仅隐藏（display:none），
    // 正在进行的导出任务、进度条、日志、表单输入与筛选状态 100% 保留不中断。
    const KEEP_ALIVE_ROUTES = new Set(["articles", "link-download"]);
    const mountedViews = {}; // pageName -> HTMLElement
    let dynamicView = null;  // 非 keep-alive 页面共用容器（accounts / rss / about）

    const DEFAULT_ROUTE = "accounts";

    /**
     * 设置当前激活的顶部 tab 样式
     */
    function setActiveTab(pageName) {
        document.querySelectorAll(".archive-tab").forEach(function (tab) {
            tab.classList.remove("active");
            if (tab.dataset.page === pageName) {
                tab.classList.add("active");
            }
        });
    }

    /**
     * 在顶部导航 Tab 上显示/隐藏后台任务进行中绿点（用户切到别的菜单也能一眼看到任务还在跑）
     */
    window.setRouteTaskRunning = function (pageName, running) {
        const tab = document.querySelector(`.archive-tab[data-page="${pageName}"]`);
        if (!tab) return;
        let dot = tab.querySelector(".route-busy-dot");
        if (running) {
            if (!dot) {
                dot = document.createElement("span");
                dot.className = "route-busy-dot";
                dot.title = "后台任务运行中";
                dot.style.cssText = "display:inline-block;width:7px;height:7px;border-radius:50%;background:#10b981;margin-left:6px;vertical-align:middle;box-shadow:0 0 0 3px rgba(16,185,129,0.22);";
                tab.appendChild(dot);
            }
        } else if (dot) {
            dot.remove();
        }
    };

    function ensureContainers(root) {
        if (!dynamicView || !root.contains(dynamicView)) {
            dynamicView = document.createElement("div");
            dynamicView.className = "route-view route-view-dynamic";
            root.innerHTML = "";
            root.appendChild(dynamicView);
        }
    }

    function hideAllViews() {
        Object.values(mountedViews).forEach(function (el) {
            el.style.display = "none";
        });
        if (dynamicView) {
            dynamicView.style.display = "none";
        }
    }

    /**
     * 切换页面内容
     */
    function navigate(pageName) {
        if (!ROUTES[pageName]) {
            pageName = DEFAULT_ROUTE;
        }

        const root = document.getElementById("page-container");
        ensureContainers(root);
        setActiveTab(pageName);
        hideAllViews();

        if (KEEP_ALIVE_ROUTES.has(pageName)) {
            let view = mountedViews[pageName];
            if (view && root.contains(view)) {
                view.style.display = "";
                // 已挂载页面切回时触发轻量激活钩子（如 #articles?fake_id=xxx 切号、同步新增公众号）
                if (pageName === "articles" && typeof window.onArticlesReactivated === "function") {
                    try { window.onArticlesReactivated(); } catch (err) { console.error(err); }
                }
                return;
            }
            view = document.createElement("div");
            view.className = "route-view";
            view.dataset.route = pageName;
            root.appendChild(view);
            mountedViews[pageName] = view;
            try {
                ROUTES[pageName](view);
            } catch (err) {
                console.error(`渲染页面 ${pageName} 失败:`, err);
                view.innerHTML = `
                    <div class="archive-section-card">
                        <div class="archive-empty">
                            <p>页面加载失败，请刷新重试</p>
                            <p style="font-size:12px;color:#9ca3af;margin-top:8px;">${err.message}</p>
                        </div>
                    </div>
                `;
            }
            return;
        }

        dynamicView.style.display = "";
        dynamicView.innerHTML = '<div class="loading-screen"><div class="spinner"></div><p>加载中...</p></div>';

        // 延迟一帧执行渲染，让 loading 先显示出来
        requestAnimationFrame(function () {
            try {
                ROUTES[pageName](dynamicView);
            } catch (err) {
                console.error(`渲染页面 ${pageName} 失败:`, err);
                dynamicView.innerHTML = `
                    <div class="archive-section-card">
                        <div class="archive-empty">
                            <p>页面加载失败，请刷新重试</p>
                            <p style="font-size:12px;color:#9ca3af;margin-top:8px;">${err.message}</p>
                        </div>
                    </div>
                `;
            }
        });
    }

    /**
     * 根据当前 URL hash 解析页面名称
     * hash 可能带参数，例如 #articles?fake_id=xxx，需要取 "?" 前面的部分作为页面名
     */
    function getPageFromHash() {
        const hash = window.location.hash.replace("#", "").trim();
        const pageName = hash.split("?")[0];
        return ROUTES[pageName] ? pageName : DEFAULT_ROUTE;
    }

    /**
     * 初始化路由：绑定 tab 点击和 hashchange 事件
     */
    function initRouter() {
        // tab 点击：若当前已在同页不重复触发
        document.querySelectorAll(".archive-tab").forEach(function (tab) {
            tab.addEventListener("click", function () {
                const page = tab.dataset.page;
                if (ROUTES[page]) {
                    window.location.hash = page;
                }
            });
        });

        // hash 变化
        window.addEventListener("hashchange", function () {
            navigate(getPageFromHash());
        });

        // 首次进入
        navigate(getPageFromHash());
    }

    window.initRouter = initRouter;
    window.navigateTo = navigate;
})();
