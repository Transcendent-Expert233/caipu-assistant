# -*- coding: utf-8 -*-

"""Pure validation helpers for acquisition preflight and watchdogs."""

from __future__ import annotations

import math


LOW_DISK_WARNING_BYTES = 512 * 1024 * 1024


def estimated_acquisition_exposure_seconds(
    exposure_seconds,
    exposures_per_frame,
    frames_to_store,
) -> float:
    exposure = max(0.0, float(exposure_seconds))
    exposures = max(1, int(exposures_per_frame))
    frames = max(1, int(frames_to_store))
    return exposure * exposures * frames


def acquisition_watchdog_seconds(request) -> float:
    """Generous watchdog: long enough for slow readout, finite if LF becomes stuck."""

    explicit = request.get("watchdog_timeout_seconds") if isinstance(request, dict) else None
    if explicit is not None:
        try:
            explicit_value = float(explicit)
            if math.isfinite(explicit_value) and explicit_value > 0:
                return explicit_value
        except Exception:
            pass
    expected = estimated_acquisition_exposure_seconds(
        request.get("exposure_seconds", 1.0),
        request.get("exposures_per_frame", 1),
        request.get("frames_to_store", 1),
    )
    return max(300.0, expected * 3.0 + 120.0)


def _format_duration(seconds: float) -> str:
    seconds = max(0.0, float(seconds))
    if seconds < 120:
        return f"约 {seconds:.0f} 秒"
    if seconds < 7200:
        return f"约 {seconds / 60.0:.1f} 分钟"
    return f"约 {seconds / 3600.0:.2f} 小时"


def acquisition_preflight_warnings(
    *,
    shutter_mode,
    exposure_seconds,
    exposures_per_frame,
    frames_to_store,
    suffix,
    scan_count=1,
    settle_seconds=0.0,
    angles=None,
    free_bytes=None,
    angle_in_filename=True,
) -> list[str]:
    warnings: list[str] = []
    shutter = str(shutter_mode or "").strip().lower()
    if shutter == "alwaysclosed":
        warnings.append(
            "快门模式为 Always Closed。只有在明确要采集暗谱/背景时才应继续。"
        )

    if not str(suffix or "").strip():
        warnings.append(
            "当前文件名没有任何命名后缀，只会保留实验类型与轮次编号；后续仅靠文件名较难区分样品/偏振等信息。"
        )

    count = max(1, int(scan_count))
    per_spectrum = estimated_acquisition_exposure_seconds(
        exposure_seconds, exposures_per_frame, frames_to_store
    )
    total = count * per_spectrum + max(0.0, float(settle_seconds)) * count
    if total >= 3600.0:
        warnings.append(
            f"按当前曝光设置估算，整个任务仅曝光/稳定等待时间就需要 {_format_duration(total)}。"
            "请确认没有误输入曝光时间、帧数或角度数量。"
        )

    exposure_product = max(1, int(exposures_per_frame)) * max(1, int(frames_to_store))
    if exposure_product >= 5000:
        warnings.append(
            f"每个光谱将包含 {exposure_product} 次曝光（每帧曝光次数 × 保存帧数），数量异常大。"
        )

    if count >= 200:
        warnings.append(f"本次联动任务包含 {count} 个角度，请确认角度步长/自定义序列没有误填。")

    if angles is not None:
        finite_angles = [float(value) for value in angles if math.isfinite(float(value))]
        rounded = [round(value, 6) for value in finite_angles]
        duplicate_count = len(rounded) - len(set(rounded))
        if duplicate_count > 0:
            warnings.append(
                f"角度序列中有 {duplicate_count} 个重复角度。程序会按不同轮次重复采集；请确认这是有意的重复测量。"
            )

    if count > 1 and not bool(angle_in_filename):
        warnings.append(
            "联动采谱的文件名当前不会包含动态角度。角度仍会写入 JSON/manifest 元数据，"
            "但仅看 SPE 文件名无法直接判断角度。"
        )

    if free_bytes is not None:
        try:
            free_bytes = int(free_bytes)
        except Exception:
            free_bytes = None
        if free_bytes is not None and free_bytes >= 0 and free_bytes < LOW_DISK_WARNING_BYTES:
            warnings.append(
                f"目标磁盘可用空间不足 {LOW_DISK_WARNING_BYTES / (1024 ** 2):.0f} MB，"
                "长时间采谱可能在中途写盘失败。"
            )

    return warnings
