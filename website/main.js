/* ==========================================================================
   博萃 · BoCui (WeChat-Publisher) 官网交互脚本
   特性：OS 自动识别、GitHub Releases 动态增强（带离线回退）、
        格式标本切换、截图灯箱、一键复制、滚动进度与揭示动画
   ========================================================================== */

(function () {
  "use strict";

  const REPO = "yibeigen/WeChat-Publisher";
  const DEFAULT_VERSION = "1.0.4";
  const API_LATEST = `https://api.github.com/repos/${REPO}/releases/latest`;
  const RELEASES_URL = `https://github.com/${REPO}/releases`;

  /* ── 轻提示 Toast ───────────────────────────────────────── */
  const toastEl = document.getElementById("toast");
  let toastTimer = null;

  function showToast(msg) {
    if (!toastEl) return;
    toastEl.textContent = msg;
    toastEl.classList.add("show");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => toastEl.classList.remove("show"), 2400);
  }

  /* ── 复制到剪贴板 ───────────────────────────────────────── */
  function fallbackCopy(text) {
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.setAttribute("readonly", "");
    ta.style.cssText = "position:fixed;opacity:0;top:-9999px;";
    document.body.appendChild(ta);
    ta.select();
    let ok = false;
    try {
      ok = document.execCommand("copy");
    } catch (_) {
      ok = false;
    }
    ta.remove();
    return ok;
  }

  function copyText(text, label, triggerBtn) {
    const onDone = () => {
      showToast(`${label || "内容"}已复制`);
      if (triggerBtn) {
        const orig = triggerBtn.dataset.origText || triggerBtn.textContent;
        triggerBtn.dataset.origText = orig;
        triggerBtn.classList.add("copied");
        triggerBtn.textContent = "已复制";
        setTimeout(() => {
          triggerBtn.classList.remove("copied");
          triggerBtn.textContent = orig;
        }, 1600);
      }
    };

    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard
        .writeText(text)
        .then(onDone)
        .catch(() => {
          if (fallbackCopy(text)) onDone();
          else showToast("复制失败，请手动选中复制");
        });
    } else if (fallbackCopy(text)) {
      onDone();
    } else {
      showToast("复制失败，请手动选中复制");
    }
  }

  document.querySelectorAll("[data-copy]").forEach((btn) => {
    btn.addEventListener("click", () => {
      copyText(btn.getAttribute("data-copy") || "", btn.getAttribute("data-copy-label") || "内容", btn);
    });
  });

  /* ── 顶部滚动阴影 & 阅读进度条 ─────────────────────────── */
  const header = document.getElementById("site-header");
  const progressBar = document.getElementById("read-progress-bar");

  function onScroll() {
    const y = window.scrollY || document.documentElement.scrollTop;
    if (header) header.classList.toggle("scrolled", y > 16);
    if (progressBar) {
      const doc = document.documentElement;
      const max = doc.scrollHeight - doc.clientHeight;
      const pct = max > 0 ? Math.min(100, (y / max) * 100) : 0;
      progressBar.style.width = `${pct.toFixed(1)}%`;
    }
  }
  window.addEventListener("scroll", onScroll, { passive: true });
  onScroll();

  /* ── 移动端菜单 ─────────────────────────────────────────── */
  const menuBtn = document.getElementById("mobile-menu-btn");
  const mobileDrawer = document.getElementById("mobile-drawer");
  if (menuBtn && mobileDrawer) {
    menuBtn.addEventListener("click", () => {
      const isOpen = mobileDrawer.classList.toggle("open");
      menuBtn.setAttribute("aria-expanded", String(isOpen));
    });
    mobileDrawer.querySelectorAll("a").forEach((link) => {
      link.addEventListener("click", () => {
        mobileDrawer.classList.remove("open");
        menuBtn.setAttribute("aria-expanded", "false");
      });
    });
  }

  /* ── 滚动揭示动画 ───────────────────────────────────────── */
  const revealEls = document.querySelectorAll(".reveal");
  if ("IntersectionObserver" in window && revealEls.length) {
    const io = new IntersectionObserver(
      (entries, observer) => {
        entries.forEach((entry) => {
          if (entry.isIntersecting) {
            entry.target.classList.add("is-visible");
            observer.unobserve(entry.target);
          }
        });
      },
      { threshold: 0.12, rootMargin: "0px 0px -36px 0px" }
    );
    revealEls.forEach((el) => io.observe(el));
  } else {
    revealEls.forEach((el) => el.classList.add("is-visible"));
  }

  /* ── 导航高亮（Scrollspy）──────────────────────────────── */
  const navLinks = Array.from(document.querySelectorAll('.site-nav a[href^="#"]'));
  const sectionMap = navLinks
    .map((a) => ({ link: a, el: document.querySelector(a.getAttribute("href")) }))
    .filter((item) => item.el);

  if ("IntersectionObserver" in window && sectionMap.length) {
    const navIO = new IntersectionObserver(
      (entries) => {
        entries.forEach((entry) => {
          if (!entry.isIntersecting) return;
          const match = sectionMap.find((s) => s.el === entry.target);
          if (!match) return;
          navLinks.forEach((a) => a.classList.remove("active"));
          match.link.classList.add("active");
        });
      },
      { rootMargin: "-30% 0px -60% 0px" }
    );
    sectionMap.forEach((s) => navIO.observe(s.el));
  }

  /* ── 出版格式标本切换 Tabs ──────────────────────────────── */
  const formatTabs = document.querySelectorAll(".format-tab[data-format]");
  const formatPanels = document.querySelectorAll(".specimen-panel[data-format-panel]");
  const specimenFile = document.getElementById("specimen-filename");
  const specimenBadge = document.getElementById("specimen-badge");

  const SPECIMEN_META = {
    md: { file: "2026-12-20_把公众号文章做成书.md", badge: "Obsidian / Typora 友好" },
    docx: { file: "2026-12-20_把公众号文章做成书.docx", badge: "原生可编辑排版" },
    html: { file: "2026-12-20_把公众号文章做成书.html", badge: "单文件 · 断网可读" },
    pdf: { file: "2026-12-20_把公众号文章做成书.pdf", badge: "出版级打印珍藏" },
    txt: { file: "2026-12-20_把公众号文章做成书.txt", badge: "适配本地知识库 RAG" },
    bundle: { file: "【作者名】文章合集_20261221/", badge: "超 80 篇自动分卷" },
  };

  formatTabs.forEach((tab) => {
    tab.addEventListener("click", () => {
      const key = tab.getAttribute("data-format");
      formatTabs.forEach((t) => {
        const active = t === tab;
        t.classList.toggle("active", active);
        t.setAttribute("aria-selected", String(active));
      });
      formatPanels.forEach((p) => {
        p.classList.toggle("active", p.getAttribute("data-format-panel") === key);
      });
      const meta = SPECIMEN_META[key];
      if (meta && specimenFile) specimenFile.textContent = meta.file;
      if (meta && specimenBadge) specimenBadge.textContent = meta.badge;
    });
  });

  /* ── 下载中心 OS 切换与自动识别 ─────────────────────────── */
  const osTabs = document.querySelectorAll(".os-tab[data-os]");
  const osPanels = document.querySelectorAll(".download-panel[data-os-panel]");

  function selectOS(os) {
    osTabs.forEach((tab) => {
      const active = tab.getAttribute("data-os") === os;
      tab.classList.toggle("active", active);
      tab.setAttribute("aria-selected", String(active));
    });
    osPanels.forEach((panel) => {
      panel.classList.toggle("active", panel.getAttribute("data-os-panel") === os);
    });
  }

  osTabs.forEach((tab) => {
    tab.addEventListener("click", () => selectOS(tab.getAttribute("data-os")));
  });

  function detectOS() {
    const ua = (navigator.userAgent || "").toLowerCase();
    const plat = ((navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || "").toLowerCase();
    if (plat.includes("mac") || ua.includes("macintosh") || ua.includes("mac os x")) return "macos";
    return "windows";
  }

  const detectedOS = detectOS();
  selectOS(detectedOS);

  const heroCta = document.getElementById("hero-primary-cta");
  const heroOsNote = document.getElementById("hero-os-note");

  function updateHeroDownloadHint(version) {
    if (heroCta) {
      heroCta.textContent =
        detectedOS === "macos" ? `免费下载 macOS 版 · v${version}` : `免费下载 Windows 版 · v${version}`;
    }
    if (heroOsNote) {
      heroOsNote.innerHTML =
        detectedOS === "macos"
          ? `已为你识别 macOS · 支持 Apple Silicon 与 Intel · <a href="#download" data-switch-os="windows">查看 Windows 版</a>`
          : `已为你识别 Windows · 提供安装版与免安装绿色版 · <a href="#download" data-switch-os="macos">查看 macOS 版</a>`;
      const sw = heroOsNote.querySelector("[data-switch-os]");
      if (sw) {
        sw.addEventListener("click", () => selectOS(sw.getAttribute("data-switch-os")));
      }
    }
  }
  updateHeroDownloadHint(DEFAULT_VERSION);

  /* ── 图片放大灯箱 Lightbox ──────────────────────────────── */
  const lightbox = document.getElementById("lightbox");
  const lbImg = document.getElementById("lightbox-img");
  const lbCaption = document.getElementById("lightbox-caption");
  const lbClose = document.getElementById("lightbox-close");

  function openLightbox(src, caption) {
    if (!lightbox || !lbImg) return;
    lbImg.src = src;
    lbImg.alt = caption || "预览图";
    if (lbCaption) lbCaption.textContent = caption || "";
    lightbox.classList.add("open");
    lightbox.setAttribute("aria-hidden", "false");
    document.body.style.overflow = "hidden";
  }

  function closeLightbox() {
    if (!lightbox) return;
    lightbox.classList.remove("open");
    lightbox.setAttribute("aria-hidden", "true");
    document.body.style.overflow = "";
  }

  document.querySelectorAll("[data-lightbox-src]").forEach((trigger) => {
    const fire = (e) => {
      e.preventDefault();
      openLightbox(trigger.getAttribute("data-lightbox-src"), trigger.getAttribute("data-lightbox-caption") || "");
    };
    trigger.addEventListener("click", fire);
    if (!trigger.matches("button, a")) {
      trigger.setAttribute("tabindex", "0");
      trigger.setAttribute("role", "button");
      trigger.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") fire(e);
      });
    }
  });

  if (lbClose) lbClose.addEventListener("click", closeLightbox);
  if (lightbox) {
    lightbox.addEventListener("click", (e) => {
      if (e.target === lightbox) closeLightbox();
    });
  }
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && lightbox && lightbox.classList.contains("open")) {
      closeLightbox();
    }
  });

  /* ── GitHub Releases 动态信息增强（失败时静默使用内置 v1.0.4 链接）─ */
  function formatBytes(bytes) {
    if (!bytes || bytes <= 0) return "";
    const mb = bytes / (1024 * 1024);
    return mb >= 1 ? `${mb.toFixed(1)} MB` : `${Math.round(bytes / 1024)} KB`;
  }

  function hydrateReleaseFromGitHub() {
    // file:// 离线打开或受限网络时不阻塞页面，仅静默尝试增强
    if (typeof fetch !== "function") return;
    const ctrl = typeof AbortController === "function" ? new AbortController() : null;
    const timer = ctrl ? setTimeout(() => ctrl.abort(), 5000) : null;

    fetch(API_LATEST, {
      headers: { Accept: "application/vnd.github.v3+json" },
      signal: ctrl ? ctrl.signal : undefined,
    })
      .then((res) => (res.ok ? res.json() : null))
      .then((data) => {
        if (!data || !data.tag_name) return;
        const ver = String(data.tag_name).replace(/^v/i, "").trim();
        if (!ver) return;

        document.querySelectorAll("[data-release-version]").forEach((el) => {
          el.textContent = `v${ver}`;
        });
        updateHeroDownloadHint(ver);

        if (data.published_at) {
          const d = new Date(data.published_at);
          if (!Number.isNaN(d.getTime())) {
            const dateStr = `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
            const dateEl = document.getElementById("release-date-label");
            if (dateEl) dateEl.textContent = `发布于 ${dateStr}`;
          }
        }

        const assets = Array.isArray(data.assets) ? data.assets : [];
        const matchers = {
          "win-setup": (n) => /Setup-.*\.exe$/i.test(n),
          "win-zip": (n) => /Windows-.*\.zip$/i.test(n),
          "mac-arm-dmg": (n) => /macOS.*arm64.*\.dmg$/i.test(n),
          "mac-arm-zip": (n) => /macOS.*arm64.*\.zip$/i.test(n),
          "mac-x64-dmg": (n) => /macOS.*(x86_64|intel).*\.dmg$/i.test(n),
          "mac-x64-zip": (n) => /macOS.*(x86_64|intel).*\.zip$/i.test(n),
        };

        Object.entries(matchers).forEach(([key, testFn]) => {
          const asset = assets.find((a) => testFn(a.name || ""));
          if (!asset) return;
          const link = document.querySelector(`[data-asset-link="${key}"]`);
          const nameEl = document.querySelector(`[data-asset-name="${key}"]`);
          const sizeEl = document.querySelector(`[data-asset-size="${key}"]`);
          if (link && asset.browser_download_url) link.href = asset.browser_download_url;
          if (nameEl && asset.name) nameEl.textContent = asset.name;
          if (sizeEl && asset.size) sizeEl.textContent = formatBytes(asset.size);
        });

        const allRel = document.getElementById("all-releases-link");
        if (allRel) allRel.href = data.html_url || RELEASES_URL;
      })
      .catch(() => {
        // 保持内置静态回退链接与版本文案不变
      })
      .finally(() => {
        if (timer) clearTimeout(timer);
      });
  }

  hydrateReleaseFromGitHub();
})();
