# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['E:/Tools/Web/WeChat-Publisher/app.py'],
    pathex=[],
    binaries=[],
    datas=[('E:/Tools/Web/WeChat-Publisher/frontend', 'frontend'), ('E:/Tools/Web/WeChat-Publisher/venv312/Lib/site-packages/certifi/cacert.pem', 'certifi')],
    hiddenimports=['jinja2', 'werkzeug', 'werkzeug.serving', 'flask', 'flask_cors', 'requests', 'cryptography', 'openpyxl', 'docx', 'PIL', 'markdownify', 'bs4', 'playwright', 'backend', 'backend.runtime', 'backend.config', 'backend.auth', 'backend.accounts', 'backend.articles', 'backend.updater', 'backend.wechat_credential', 'backend.wechat_auth', 'backend.wechat_album', 'backend.account_pool', 'backend.rss_scheduler', 'backend.article_importer', 'backend.downloader', 'backend.own_export', 'backend.own_export.brand', 'backend.own_export.docx_engine', 'backend.own_export.html_engine', 'backend.own_export.image_engine', 'backend.own_export.md_engine', 'backend.own_export.pdf_engine', 'backend.own_export.txt_engine', 'backend.collection_export', 'backend.collection_export.folder_export', 'backend.wechat_client', 'backend.wechat_client.cert_store', 'backend.wechat_client.profile_ext', 'backend.wechat_client.proxy_manager', 'backend.wechat_client.intercept_proxy', 'backend.wechat_client.sniffer_manager', 'backend.weread_signer'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='WeChat-Publisher',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['E:/Tools/Web/WeChat-Publisher/logo.ico'],
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name='WeChat-Publisher',
)
