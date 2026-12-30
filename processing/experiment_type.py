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
    except (TypeError, ValueError, OverflowError):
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
            if source.suffix.lower() not in {".xlsx", ".xlsm", ".xls"}:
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

    verified=verified_experiment(record)
    if verified: return verified.number
    source_path = getattr(record, "source_path", None)
    if not source_path:
        source_path = getattr(record, "source_file", None)
    return infer_experiment_type_number(
        metadata=getattr(record, "metadata", {}) or {},
        source_path=source_path,
        display_name=str(getattr(record, "display_name", "") or ""),
    )


def record_experiment_identity(record, configured_names=None) -> str:
    """面向用户的实验标识；不改变原始元数据或编号配对。"""
    metadata = getattr(record, "metadata", {}) or {}
    number = record_experiment_type_number(record)
    name = str(metadata.get("experiment_type_name") or "").strip()
    if not name and number is not None:
        names = configured_names or {}
        name = str(names.get(str(number), names.get(number, "")) or "").strip()
    round_number = _positive_int(metadata.get("round_number"))
    source = Path(getattr(record, "source_path", "") or "")
    candidates = [str(getattr(record, "display_name", "") or "")]
    if source.suffix.lower() not in {".xlsx", ".xlsm", ".xls"}:
        candidates.append(source.stem)
    folder = Path(getattr(record, "source_path", "") or "").parent.name
    if not name:
        match = re.match(r"^\s*实验类型\s*\d{1,3}-(.+)$", folder)
        if match:
            name = match.group(1).strip()
    for candidate in candidates:
        match = _FILE_PATTERN.match(candidate)
        if not match:
            continue
        if round_number is None:
            round_number = _positive_int(match.group(2))
        # 只有标准前缀后的首个词组，且无 BG 标志时才作为名称线索。
        if not name:
            tail = candidate[match.end():]
            tail = re.sub(r"^(?:NIR|IR)[\s_-]*BG[-_\s]+", "", tail, flags=re.I)
            token = tail.split("-",1)[0].strip()
            if token and " " not in token and token.lower() not in {"ir", "nir", "bg"}:
                name = token + "（名称推测）"
        break
    parts = ([str(number)] if number is not None else []) + ([name] if name else []) + ([f"第{round_number:02d}轮"] if round_number is not None else [])
    return " · ".join(parts) or "未识别"

# Only instantiated from a joined project database row, never from an Excel/JSON field.
from dataclasses import dataclass
@dataclass(frozen=True)
class ProjectExperiment:
    project: str
    experiment: str
    number: int
    name: str
    source_number: object
    source_name: str
    original: str
    origin_directory: str
    round_number: object

    @property
    def key(self):
        return self.project,self.experiment


def verified_experiment(record):
    value=getattr(record,"project_experiment",None)
    return value if isinstance(value,ProjectExperiment) else None


def experiment_selection_key(record):
    verified=verified_experiment(record)
    return verified.key if verified else record_experiment_type_number(record)
