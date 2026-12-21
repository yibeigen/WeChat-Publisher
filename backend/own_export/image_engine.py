# -*- coding: utf-8 -*-
"""
图片处理引擎（WeChat-Publisher 自有实现）

支持三档配图模式：
  - thumbnail（缩略图）：下载后用 Pillow 等比压缩（限宽 1200 / 质量 75），体积小；
  - original（原图）：保留原始字节，画质无损；
  - none（无图）：不下载任何图片，正文保留在线图片链接。

压缩逻辑与主仓库 backend/app/core/image_helper.py 的 compress_image_bytes 对齐。
"""
import io
import logging
from pathlib import Path

logger = logging.getLogger(__name__)

# 缩略图档参数：与主仓库 image_helper 保持一致
THUMB_MAX_WIDTH = 1200
THUMB_QUALITY = 75

# 压缩阈值：小于该尺寸的图片不压缩（压缩反而可能变大或无收益）
_MIN_COMPRESS_BYTES = 60 * 1024


def compress_image_file(file_path: Path, max_width: int = THUMB_MAX_WIDTH, quality: int = THUMB_QUALITY) -> Path:
    """就地压缩图片文件（等比缩放宽超过 max_width 的图，转存为优化 JPEG/WebP）。

    【缩略图破图根治】压缩可能改变扩展名（PNG→JPG 转存后原文件被删除），
    调用方若继续用旧文件名生成引用必然破图。因此本函数返回"最终存在的
    图片路径"：压缩成功返回新路径，跳过/失败返回原路径，调用方一律以
    返回值为准更新正文引用。
    """
    try:
        if not file_path.exists() or file_path.stat().st_size < _MIN_COMPRESS_BYTES:
            return file_path  # 小图无需处理

        from PIL import Image
        im = Image.open(file_path)

        # 动图（GIF/WebP 动图）跳过压缩，避免丢帧
        if getattr(im, "is_animated", False):
            return file_path

        # 等比缩放
        w, h = im.size
        if w > max_width:
            new_h = int(h * max_width / w)
            im = im.resize((max_width, new_h), Image.LANCZOS)

        # 先写入临时文件，避免原图已是 .jpg 时在比较大小之前就把原文件覆盖掉
        final_target = file_path.with_suffix(".jpg")
        tmp_target = file_path.with_name(file_path.stem + ".__cmp__.jpg")
        if im.mode in ("RGBA", "P", "LA"):
            background = Image.new("RGB", im.size, (255, 255, 255))
            if im.mode in ("P", "LA"):
                im = im.convert("RGBA")
            background.paste(im, mask=im.split()[-1])
            im = background
        elif im.mode != "RGB":
            im = im.convert("RGB")

        im.save(tmp_target, format="JPEG", quality=quality, optimize=True)

        # 只有压缩后确实更小才替换原文件
        if tmp_target.exists() and tmp_target.stat().st_size < file_path.stat().st_size:
            tmp_target.replace(final_target)
            if final_target != file_path and file_path.exists():
                file_path.unlink()
            return final_target
        # 压缩无收益：保留原文件，删除临时 jpg
        if tmp_target.exists():
            tmp_target.unlink()
        return file_path
    except Exception as e:
        logger.debug("[own_export.image] 压缩失败 %s: %s", file_path, e)
        return file_path
