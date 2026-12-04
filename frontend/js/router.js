/**
 * router.js
 * 极简前端路由：只维护 4 个顶部 tab 页面
 */

(function () {
    "use strict";

    // 页面名称到渲染函数的映射
    const ROUTES = {
        accounts: renderAccountsPage,
        articles: renderArticlesPage,
        rss: renderRssPage,
        about: renderAboutPage
    };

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
     * 切换页面内容
     */
    function navigate(pageName) {
        if (!ROUTES[pageName]) {
            pageName = DEFAULT_ROUTE;
        }

        const container = document.getElementById("page-container");
        setActiveTab(pageName);
        container.innerHTML = '<div class="loading-screen"><div class="spinner"></div><p>加载中...</p></div>';

        // 延迟一帧执行渲染，让 loading 先显示出来
        requestAnimationFrame(function () {
            try {
                ROUTES[pageName](container);
            } catch (err) {
                console.error(`渲染页面 ${pageName} 失败:`, err);
                container.innerHTML = `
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
        // tab 点击
        document.querySelectorAll(".archive-tab").forEach(function (tab) {
            tab.addEventListener("click", function (e) {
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

    // 暴露初始化函数供 app.js 调用
    window.initRouter = initRouter;

    // 也暴露一个手动跳转的便捷函数
    window.navigateTo = navigate;
})();
