# -*- coding: utf-8 -*-

"""实验类型编号识别。

实验类型编号优先读取记录元数据；元数据缺失时，再从标准实验类型文件夹名称
和标准采谱文件名中识别。该模块不依赖 Qt，供各数据分析页面统一使用。
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any


_FOLDER_PATTERN = re.compile(r"^\s*实验类型\s*(\d{1,3})(?:-|$)")
_FILE_PATTERN = re.compile(r"^\s*(\d{1,3})-(\d{1,3})(?:-|$)")


def _positive_int(value: Any) -> int | None:
    try:
        if value in (None, ""):
            return None
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def infer_experiment_type_number(
    *,
    metadata: dict[str, Any] | None = None,
    source_path: str | Path | None = None,
    display_name: str = "",
) -> int | None:
    """从记录信息中识别实验类型编号。"""

    metadata = dict(metadata or {})
    number = _positive_int(metadata.get("experiment_type_number"))
    if number is not None:
        return number

    candidates: list[str] = []
    if source_path:
        try:
            source = Path(source_path)
            folder_match = _FOLDER_PATTERN.match(source.parent.name)
            if folder_match:
                number = _positive_int(folder_match.group(1))
                if number is not None:
                    return number
            candidates.append(source.stem)
        except (TypeError, ValueError, OSError):
            pass

    display_text = str(display_name or "").strip()
    if display_text:
        try:
            candidates.append(Path(display_text).stem)
        except (TypeError, ValueError, OSError):
            candidates.append(display_text)

    for text in candidates:
        match = _FILE_PATTERN.match(str(text))
        if not match:
            continue
        number = _positive_int(match.group(1))
        if number is not None:
            return number
    return None


def record_experiment_type_number(record) -> int | None:
    """返回分析记录对应的实验类型编号。"""

    source_path = getattr(record, "source_path", None)
    if not source_path:
        source_path = getattr(record, "source_file", None)
    return infer_experiment_type_number(
        metadata=getattr(record, "metadata", {}) or {},
        source_path=source_path,
        display_name=str(getattr(record, "display_name", "") or ""),
    )
