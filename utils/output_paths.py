# -*- coding: utf-8 -*-

"""为导出目录和辅助文件生成唯一、可预测的路径。"""

from __future__ import annotations

from utils.windows_paths import exists_checked
from datetime import datetime
from pathlib import Path


def unique_timestamped_output_dir(parent, prefix: str, when=None) -> Path:
    """返回带时间戳的唯一导出目录路径。

    基础目录名使用秒级时间戳；同一秒内出现重名时依次追加 ``__002``、
    ``__003`` 等序号。目录创建由调用方负责。
    """

    parent = Path(parent)
    timestamp = (when or datetime.now()).strftime("%Y%m%d_%H%M%S")
    base = parent / f"{str(prefix)}_{timestamp}"
    if not exists_checked(base):
        return base

    index = 2
    while True:
        candidate = parent / f"{str(prefix)}_{timestamp}__{index:03d}"
        if not exists_checked(candidate):
            return candidate
        index += 1

def unique_output_file(parent, stem: str, suffix: str) -> Path:
    """返回唯一文件路径，重名时依次追加 ``__002`` 等序号。

    适用于元数据和摘要等辅助文件；``suffix`` 可带或省略前导句点。
    """

    parent = Path(parent)
    suffix = str(suffix)
    if suffix and not suffix.startswith("."):
        suffix = "." + suffix
    base = parent / f"{str(stem)}{suffix}"
    if not exists_checked(base):
        return base

    index = 2
    while True:
        candidate = parent / f"{str(stem)}__{index:03d}{suffix}"
        if not exists_checked(candidate):
            return candidate
        index += 1

