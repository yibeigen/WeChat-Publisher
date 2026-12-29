# -*- coding: utf-8 -*-
"""
collection_export：公众号文章合集导出引擎

1:1 复刻 E:\\Tools\\Web\\下载各个平台 桌面端 exportArticlesLocal 的导出样式
（用户指定的目标格式），把逐篇下载的文章目录合并导出为合集文件夹：

    【{作者}】文章合集_{YYYY-MM-DD}/
    ├── 【{作者}】微信公众号文章合集.{md,html,pdf,docx,txt,xlsx}
    ├── images/                （共享图片目录 art_N_img_M.ext，./images/ 相对引用）
    └── Markdown单篇知识库/    （NN_标题.md 单篇，../images/ 相对引用）

实现见 folder_export.py。图片直接从各篇 media/ 目录复制改名（零联网），
合集文件全部使用相对路径引用图片，整个文件夹可随意拷贝、完全离线阅读。
"""
from pathlib import Path
from typing import Dict, List, Optional, Set

from .folder_export import export_collection_folder

SUPPORTED_FORMATS = {"md", "html", "txt", "pdf", "docx", "xlsx"}


def export_collection(
    art_dirs: List[Path],
    formats: Optional[Set[str]] = None,
    out_dir: Optional[Path] = None,
    author_name: str = "微信公众号",
    image_mode: str = "thumbnail",
    naming_mode: str = "date_title",
) -> Dict[str, str]:
    """把一批文章目录导出为「合集文件夹」，返回 {格式: 绝对路径}。

    分卷文件（>80 篇时 PDF/DOCX 自动分卷）以 pdf_vol2 / docx_vol2 等键返回。
    同步接口，供 Flask 后台线程直接调用。
    """
    return export_collection_folder(
        art_dirs=art_dirs,
        formats=list(formats) if formats else None,
        base_dir=Path(out_dir) if out_dir else None,
        author_name=author_name,
        image_mode=image_mode,
        naming_mode=naming_mode,
    )
