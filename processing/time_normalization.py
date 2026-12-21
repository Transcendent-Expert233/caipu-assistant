# -*- coding: utf-8 -*-

"""按采集参数把每个 frame 换算为指定积分时间对应的计数。"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class NormalizationParameters:
    """一次时间归一化实际采用的采集参数。"""

    exposure_seconds: float
    exposures_per_frame: int
    combination_mode: str
    manual_fields: tuple[str, ...] = ()


def _valid_positive_float(value):
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if np.isfinite(parsed) and parsed > 0 else None


def _valid_positive_int(value):
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 1 else None


def normalization_metadata_issues(metadata) -> list[str]:
    """返回源采集元数据中影响时间归一化的缺失项。"""

    metadata = metadata or {}
    issues: list[str] = []

    exposure = _valid_positive_float(metadata.get("exposure_seconds"))
    if exposure is None:
        issues.append("曝光时间")

    exposures_per_frame = _valid_positive_int(metadata.get("exposures_per_frame"))
    if exposures_per_frame is None:
        issues.append("每帧曝光次数")
        return issues

    if exposures_per_frame > 1:
        mode = str(metadata.get("frame_combination") or "").strip().lower()
        if mode not in {"average", "sum"}:
            issues.append("Average/Sum 组合方式")

    return issues


def resolve_normalization_parameters(
    metadata,
    *,
    manual_defaults_enabled: bool = False,
    manual_exposure_seconds: float = 1.0,
    manual_exposures_per_frame: int = 1,
    manual_combination_mode: str = "none",
) -> NormalizationParameters:
    """解析时间归一化参数，并在启用时用人工默认值补齐缺失元数据。

    ``metadata`` 始终保留 SPE/外部文件解析得到的源采集参数。实际用于计算的
    参数通过 :class:`NormalizationParameters` 返回，并由调用方单独记录到
    ``normalization_*`` 元数据字段中。
    """

    metadata = metadata or {}
    manual_fields: list[str] = []

    exposure = _valid_positive_float(metadata.get("exposure_seconds"))
    if exposure is None:
        if not manual_defaults_enabled:
            raise ValueError("缺少有效曝光时间")
        exposure = _valid_positive_float(manual_exposure_seconds)
        if exposure is None:
            raise ValueError("人工曝光时间必须大于 0")
        manual_fields.append("exposure_seconds")

    exposures_per_frame = _valid_positive_int(metadata.get("exposures_per_frame"))
    if exposures_per_frame is None:
        if not manual_defaults_enabled:
            raise ValueError("缺少有效每帧曝光次数")
        exposures_per_frame = _valid_positive_int(manual_exposures_per_frame)
        if exposures_per_frame is None:
            raise ValueError("人工每帧曝光次数必须至少为 1")
        manual_fields.append("exposures_per_frame")

    if exposures_per_frame == 1:
        combination_mode = "none"
    else:
        combination_mode = str(metadata.get("frame_combination") or "").strip().lower()
        if combination_mode not in {"average", "sum"}:
            if not manual_defaults_enabled:
                raise ValueError("每帧曝光次数大于 1 时需要 Average/Sum 组合方式")
            combination_mode = str(manual_combination_mode or "").strip().lower()
            if combination_mode not in {"average", "sum"}:
                raise ValueError("人工组合方式必须选择 Average 或 Sum")
            manual_fields.append("frame_combination")

    return NormalizationParameters(
        exposure_seconds=float(exposure),
        exposures_per_frame=int(exposures_per_frame),
        combination_mode=combination_mode,
        manual_fields=tuple(manual_fields),
    )


def record_normalization_parameters(metadata, parameters: NormalizationParameters) -> None:
    """把本次计算采用的参数记录到独立的 normalization 元数据字段。"""

    metadata["normalization_exposure_seconds"] = float(parameters.exposure_seconds)
    metadata["normalization_exposures_per_frame"] = int(parameters.exposures_per_frame)
    metadata["normalization_frame_combination"] = str(parameters.combination_mode)
    metadata["normalization_manual_fields"] = list(parameters.manual_fields)
    metadata["normalization_used_manual_defaults"] = bool(parameters.manual_fields)


def clear_normalization_metadata(metadata) -> None:
    """清除由时间归一化步骤生成的派生元数据。"""

    for key in (
        "normalization_exposure_seconds",
        "normalization_exposures_per_frame",
        "normalization_frame_combination",
        "normalization_manual_fields",
        "normalization_used_manual_defaults",
        "target_normalization_seconds", "peak_intensity_basis",
    ):
        metadata.pop(key, None)


def normalize_frames_to_target_time(
    frames,
    exposure_seconds: float,
    exposures_per_frame: int,
    combination_mode: str,
    target_seconds: float = 1.0,
):
    frames = np.asarray(frames, dtype=float)
    exposure_seconds = float(exposure_seconds)
    exposures_per_frame = int(exposures_per_frame or 1)
    target_seconds = float(target_seconds)
    mode = str(combination_mode or "none").strip().lower()

    if frames.ndim != 2:
        raise ValueError("时间归一化只接受 shape=(frame, point) 的数组")
    if exposure_seconds <= 0:
        raise ValueError("单次曝光时间必须大于 0")
    if exposures_per_frame < 1:
        raise ValueError("每帧曝光次数必须至少为 1")
    if target_seconds <= 0:
        raise ValueError("目标归一化时间必须大于 0")

    if exposures_per_frame == 1 or mode in {"none", ""}:
        denominator = exposure_seconds
    elif mode == "average":
        # Average 输出已经按曝光次数取平均，每个最终 frame 对应单次曝光时间。
        denominator = exposure_seconds
    elif mode == "sum":
        denominator = exposure_seconds * exposures_per_frame
    else:
        raise ValueError(f"未知 FrameCombination 模式：{combination_mode}")

    normalized = frames / denominator * target_seconds
    final = np.nanmean(normalized, axis=0)
    return normalized, final
