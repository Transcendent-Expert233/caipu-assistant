# -*- coding: utf-8 -*-

"""有效二阶非线性极化率模方计算与多通道复数振子联动拟合。

本模块不依赖 Qt，可单独进行数值测试。界面层只负责收集参数和显示结果。
"""

from __future__ import annotations

from utils.windows_paths import disk
from processing.figure_export import save_figure
from dataclasses import dataclass, field
import json
import math
import re
from pathlib import Path
from typing import Any, Callable

import numpy as np
import pandas as pd

from app_info import APP_VERSION
from processing.axis_conversion import (
    ir_wavenumber_to_sfg_wavelength,
    sfg_wavelength_to_ir_wavenumber,
    spectrum_display_axis,
)
from processing.plot_style import configure_matplotlib_chinese, wrap_spectrum_title


ProgressCallback = Callable[[int, int, str], None] | None

# 本模块使用实验中约定的有效二阶非线性极化率数值单位。
# χeff^(2) 已包含相干长度，因此其量纲为 m^2/V。
EFFECTIVE_CHI2_UNIT = "10^-42 m^4/V^2"
EFFECTIVE_CHI_UNIT = "10^-21 m^2/V"
OSCILLATOR_AMPLITUDE_UNIT = "10^-21 m^2/V*cm^-1"
SPECTRAL_UNIT = "cm^-1"
REFERENCE_INPUT_CHI2 = "chi2"
REFERENCE_INPUT_CHI = "chi"
REFERENCE_INPUT_UNITS = {
    REFERENCE_INPUT_CHI2: EFFECTIVE_CHI2_UNIT,
    REFERENCE_INPUT_CHI: EFFECTIVE_CHI_UNIT,
}
CHI2_VALUE_COLUMN = f"Effective Chi2 Squared ({EFFECTIVE_CHI2_UNIT})"
EFFECTIVE_CHI2_PLOT_UNIT = r"$10^{-42}\,\mathrm{m}^4/\mathrm{V}^2$"

MODEL_EQUATION_TEXT = (
    "|chi_eff|^2 = |chi_NR + sum_q chi_q|^2; "
    "Lorentzian: chi_q=A_q exp(i phi_q)/(omega_q-omega-i Gamma_q); "
    "Voigt: Lorentzian susceptibility averaged over a Gaussian distribution of resonance centers "
    "with standard deviation sigma_q"
)


@dataclass
class Chi2ChannelRecord:
    channel: str
    display_name: str
    source_path: Path
    ir_wavenumber_cm: np.ndarray
    wavelength_nm: np.ndarray
    chi2: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)

    def copy(self) -> "Chi2ChannelRecord":
        return Chi2ChannelRecord(
            channel=str(self.channel),
            display_name=str(self.display_name),
            source_path=Path(self.source_path),
            ir_wavenumber_cm=np.asarray(self.ir_wavenumber_cm, dtype=float).copy(),
            wavelength_nm=np.asarray(self.wavelength_nm, dtype=float).copy(),
            chi2=np.asarray(self.chi2, dtype=float).copy(),
            metadata=dict(self.metadata or {}),
        )


@dataclass
class ReferenceChi2Spec:
    mode: str = "constant"  # constant / excel
    input_quantity: str = REFERENCE_INPUT_CHI2  # chi2 / chi
    constant_value: float = 1.0
    excel_path: Path | None = None
    coordinate_mode: str = "ir_wavenumber_cm"  # ir_wavenumber_cm / wavelength_nm


def reference_input_unit(input_quantity: str) -> str:
    """返回参考样品输入量采用的固定数值单位。"""
    key = str(input_quantity or "").strip().lower()
    if key not in REFERENCE_INPUT_UNITS:
        raise ValueError("参考样品输入量必须选择 |χeff^(2)| 或 |χeff^(2)|^2")
    return REFERENCE_INPUT_UNITS[key]


def reference_input_to_chi2(values, input_quantity: str) -> np.ndarray:
    """将参考样品的模或模方数值统一转换为 |χeff^(2)|^2 数值。"""
    array = np.asarray(values, dtype=float)
    if np.any(np.isfinite(array) & (array < 0)):
        raise ValueError("参考样品的模或模方数值不能为负")
    key = str(input_quantity or "").strip().lower()
    if key == REFERENCE_INPUT_CHI2:
        return array
    if key == REFERENCE_INPUT_CHI:
        return np.square(array)
    raise ValueError("参考样品输入量必须选择 |χeff^(2)| 或 |χeff^(2)|^2")


@dataclass
class FitResult:
    success: bool
    message: str
    channels: list[str]
    oscillator_results: list[dict[str, Any]]
    channel_results: dict[str, dict[str, Any]]
    curves: dict[str, dict[str, np.ndarray]]
    metrics: dict[str, dict[str, float]]
    global_rmse: float
    global_r2: float
    # nfev 表示 SciPy 最终精修阶段的函数评估次数，与优化器终止状态对应。
    nfev: int = 0
    cost: float = float("nan")
    termination_status: int = 0
    termination_reason: str = ""
    optimality: float = float("nan")
    total_nfev: int = 0
    multi_start_used: bool = False
    multi_start_runs: int = 1
    best_start_index: int = 1


_ALLOWED_STAGES = {
    "time_normalized",
    "cosmic_time_normalized",
    "background_corrected",
    "smoothed",
    "reference_normalized",
}


def _emit(progress: ProgressCallback, current: int, total: int, message: str) -> None:
    if progress is not None:
        progress(int(current), int(total), str(message))


def _finite_xy(x, y) -> tuple[np.ndarray, np.ndarray]:
    x = np.asarray(x, dtype=float).reshape(-1)
    y = np.asarray(y, dtype=float).reshape(-1)
    n = min(x.size, y.size)
    x = x[:n]
    y = y[:n]
    valid = np.isfinite(x) & np.isfinite(y)
    x = x[valid]
    y = y[valid]
    if x.size == 0:
        return x, y
    order = np.argsort(x)
    x = x[order]
    y = y[order]
    # 重复横坐标合并为均值节点，为插值和拟合提供严格单值的自变量网格。
    unique_x, inverse = np.unique(x, return_inverse=True)
    if unique_x.size != x.size:
        sums = np.zeros(unique_x.size, dtype=float)
        counts = np.zeros(unique_x.size, dtype=float)
        np.add.at(sums, inverse, y)
        np.add.at(counts, inverse, 1.0)
        y = sums / np.maximum(counts, 1.0)
        x = unique_x
    return x, y


def _interpolate_no_extrapolation(source_x, source_y, target_x) -> np.ndarray:
    source_x, source_y = _finite_xy(source_x, source_y)
    target_x = np.asarray(target_x, dtype=float)
    output = np.full(target_x.shape, np.nan, dtype=float)
    if source_x.size < 2:
        return output
    valid_target = np.isfinite(target_x)
    if not np.any(valid_target):
        return output
    values = np.interp(target_x[valid_target], source_x, source_y)
    inside = (
        (target_x[valid_target] >= float(source_x[0]))
        & (target_x[valid_target] <= float(source_x[-1]))
    )
    values[~inside] = np.nan
    output[valid_target] = values
    return output


def suggest_peak_center(
    records: list[Chi2ChannelRecord],
    lower: float,
    upper: float,
    existing_centers: list[float] | None = None,
) -> float:
    """从当前 χ² 数据中给新振子提供一个简单、稳健的峰位初值。

    各通道先在共同波数网格上做强度尺度归一化，再平均并轻度平滑；
    优先选择局部显著极大值，并避开已经存在的振子中心。该值只是初值，
    不替代后续的全局拟合。
    """

    lower = float(lower)
    upper = float(upper)
    if not np.isfinite(lower) or not np.isfinite(upper) or lower >= upper:
        return 3000.0
    span = upper - lower
    records = list(records or [])
    existing = [float(v) for v in (existing_centers or []) if np.isfinite(v)]

    usable = []
    steps = []
    for record in records:
        x, y = _finite_xy(record.ir_wavenumber_cm, record.chi2)
        mask = (x >= lower) & (x <= upper)
        x = x[mask]
        y = y[mask]
        if x.size < 4:
            continue
        diffs = np.diff(x)
        diffs = diffs[np.isfinite(diffs) & (diffs > 0)]
        if diffs.size:
            steps.append(float(np.nanmedian(diffs)))
        usable.append((x, y))

    if not usable:
        # 有效局部峰数量不足时，在可用范围内补充均匀分布的候选中心，并与已有中心保持间隔。
        candidates = np.linspace(lower + 0.2 * span, upper - 0.2 * span, max(3, len(existing) + 3))
        if not existing:
            return float(candidates[len(candidates) // 2])
        return float(max(candidates, key=lambda value: min(abs(value - c) for c in existing)))

    if steps:
        step = max(min(steps), span / 2000.0)
        n_grid = int(np.clip(round(span / step) + 1, 240, 1800))
    else:
        n_grid = 600
    grid = np.linspace(lower, upper, n_grid)

    normalized_curves = []
    for x, y in usable:
        interp = _interpolate_no_extrapolation(x, y, grid)
        finite = interp[np.isfinite(interp)]
        if finite.size < 4:
            continue
        low = float(np.nanpercentile(finite, 10.0))
        high = float(np.nanpercentile(finite, 95.0))
        scale = high - low
        if not np.isfinite(scale) or scale <= 0:
            scale = float(np.nanmax(finite) - np.nanmin(finite))
        if not np.isfinite(scale) or scale <= 0:
            continue
        normalized_curves.append((interp - low) / scale)

    if not normalized_curves:
        return float((lower + upper) / 2.0)

    stack = np.vstack(normalized_curves)
    # 跨通道均值只使用有限值；所有通道均缺失的数据点保持 NaN。
    valid_counts = np.sum(np.isfinite(stack), axis=0)
    signal = np.full(stack.shape[1], np.nan, dtype=float)
    has_data = valid_counts > 0
    if np.any(has_data):
        signal[has_data] = (
            np.nansum(stack[:, has_data], axis=0)
            / valid_counts[has_data]
        )
    finite_mask = np.isfinite(signal)
    if np.count_nonzero(finite_mask) < 4:
        return float((lower + upper) / 2.0)
    valid_indices = np.flatnonzero(finite_mask)
    signal[~finite_mask] = np.interp(
        np.flatnonzero(~finite_mask), valid_indices, signal[finite_mask]
    )

    # 轻度平滑，只用于寻找初值，不改变实际拟合数据。
    window = int(np.clip(n_grid // 70, 5, 31))
    if window % 2 == 0:
        window += 1
    kernel = np.ones(window, dtype=float) / float(window)
    smooth = np.convolve(signal, kernel, mode="same")

    local = np.flatnonzero((smooth[1:-1] >= smooth[:-2]) & (smooth[1:-1] > smooth[2:])) + 1
    edge_guard = max(2, window // 2)
    local = local[(local >= edge_guard) & (local < n_grid - edge_guard)]
    min_separation = max(5.0, 0.045 * span)

    scored = []
    prominence_window = max(window * 2, n_grid // 25)
    for idx in local:
        center = float(grid[idx])
        if existing and min(abs(center - old) for old in existing) < min_separation:
            continue
        left = smooth[max(0, idx - prominence_window):idx + 1]
        right = smooth[idx:min(n_grid, idx + prominence_window + 1)]
        if left.size == 0 or right.size == 0:
            continue
        local_floor = max(float(np.nanmin(left)), float(np.nanmin(right)))
        prominence = float(smooth[idx] - local_floor)
        score = prominence + 0.12 * float(smooth[idx])
        scored.append((score, float(smooth[idx]), center))

    if scored:
        scored.sort(reverse=True)
        return scored[0][2]

    # 局部峰不足时，从强度较高且与已有中心保持间隔的位置补充候选峰。
    order = np.argsort(smooth)[::-1]
    for idx in order:
        center = float(grid[int(idx)])
        if not existing or min(abs(center - old) for old in existing) >= min_separation:
            return center
    return float((lower + upper) / 2.0)


def _estimate_peak_amplitude_initial(
    record: Chi2ChannelRecord,
    center: float,
    gamma_initial: float,
    lower: float | None = None,
    upper: float | None = None,
) -> float:
    """Estimate a channel-specific oscillator A scale from local |chi| contrast.

    Since the input is |chi_eff|^2, the complex oscillator amplitude and phase
    cannot be uniquely recovered from this one real-valued trace.  We therefore
    use the local contrast in |chi_eff| as a scale estimate and multiply it by
    the initial HWHM, matching A's chi_eff * cm^-1 unit.
    """

    x, y = _finite_xy(record.ir_wavenumber_cm, record.chi2)
    if lower is not None:
        range_mask = x >= float(lower)
        x, y = x[range_mask], y[range_mask]
    if upper is not None:
        range_mask = x <= float(upper)
        x, y = x[range_mask], y[range_mask]
    if x.size < 3:
        return 1.0

    valid = y >= 0.0
    x = x[valid]
    y = y[valid]
    if x.size < 3:
        return 1.0

    chi_magnitude = np.sqrt(y)
    diffs = np.diff(x)
    diffs = diffs[np.isfinite(diffs) & (diffs > 0.0)]
    step = float(np.nanmedian(diffs)) if diffs.size else 0.0
    gamma = float(gamma_initial)
    if not np.isfinite(gamma) or gamma <= 0.0:
        gamma = 10.0

    distance = np.abs(x - float(center))
    central_half_width = max(0.5 * gamma, 2.0 * step)
    central = chi_magnitude[distance <= central_half_width]
    sideband = chi_magnitude[
        (distance >= max(1.5 * gamma, 3.0 * step))
        & (distance <= max(4.0 * gamma, 8.0 * step))
    ]

    if central.size:
        # A high percentile is less sensitive than a single maximum to cosmic/noisy points.
        central_level = float(np.nanpercentile(central, 85.0))
    elif x[0] <= center <= x[-1]:
        central_level = float(np.interp(float(center), x, chi_magnitude))
    else:
        central_level = float(np.nanpercentile(chi_magnitude, 90.0))

    if sideband.size >= 3:
        local_baseline = float(np.nanmedian(sideband))
    else:
        local_radius = max(4.0 * gamma, 8.0 * step)
        local = chi_magnitude[distance <= local_radius]
        if local.size >= 4:
            local_baseline = float(np.nanpercentile(local, 25.0))
        else:
            local_baseline = float(np.nanpercentile(chi_magnitude, 25.0))

    contrast = abs(central_level - local_baseline)
    global_range = float(
        np.nanpercentile(chi_magnitude, 95.0)
        - np.nanpercentile(chi_magnitude, 10.0)
    )
    if np.isfinite(global_range) and global_range > 0.0:
        # If this channel has a weak/noisy feature at the common center, retain
        # a conservative fraction of its overall dynamic range as a fallback.
        contrast = max(contrast, 0.10 * global_range)

    if not np.isfinite(contrast) or contrast <= 0.0:
        contrast = max(float(np.nanpercentile(chi_magnitude, 95.0)) * 0.05, 1.0e-7)

    # |chi| contrast has units of effective chi; multiplying by HWHM gives A's unit.
    return float(np.clip(gamma * contrast, 1.0e-6, 1.0e12))


def summarize_amplitude_initials(
    estimates: list[float] | tuple[float, ...],
    *,
    fallback: float = 1.0,
) -> float:
    """Reduce per-channel amplitude estimates to one robust shared oscillator seed.

    Only finite, strictly positive estimates contribute. The median limits the
    influence of a single unusually bright/noisy channel. If no valid estimate
    exists, a finite positive fallback is returned.
    """
    valid = []
    for raw in estimates:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if np.isfinite(value) and value > 0:
            valid.append(value)
    if valid:
        return float(np.median(np.asarray(valid, dtype=float)))
    try:
        fallback_value = float(fallback)
    except (TypeError, ValueError):
        fallback_value = 1.0
    if not np.isfinite(fallback_value) or fallback_value <= 0:
        fallback_value = 1.0
    return fallback_value


def suggest_peak_initials(
    records: list[Chi2ChannelRecord],
    lower: float,
    upper: float,
    existing_centers: list[float] | None = None,
    *,
    gamma_initial: float = 10.0,
    amplitude_records: list[Chi2ChannelRecord] | None = None,
) -> tuple[float, list[float]]:
    """Guess a new oscillator's center and per-channel A initial values.

    The center uses the same cross-channel normalized peak-search routine as
    :func:`suggest_peak_center`.  Amplitudes are estimated independently from
    each channel around that shared center.  The returned amplitude list follows
    ``amplitude_records`` order (or ``records`` order when omitted), allowing
    the GUI to preserve its row-to-record mapping even before all channels are
    selected for fitting.
    """

    center = suggest_peak_center(records, lower, upper, existing_centers)
    source_records = list(records if amplitude_records is None else amplitude_records)
    amplitudes = [
        _estimate_peak_amplitude_initial(
            record, center, gamma_initial, lower=lower, upper=upper
        )
        for record in source_records
    ]
    return float(center), amplitudes


def parse_engineering_number(text: Any) -> float:
    """解析普通小数或科学计数法，例如 0.01 / 1E-2 / 2.4e3。"""
    value = float(str(text).strip())
    if not np.isfinite(value):
        raise ValueError("数值必须是有限实数")
    return value


def validate_unique_channel_labels(labels: list[str], context: str = "当前数据") -> None:
    """确认通道标签能够唯一标识每组实验数据。"""

    cleaned = [str(value).strip() for value in labels]
    seen: dict[str, str] = {}
    duplicates: list[str] = []
    for label in cleaned:
        key = label.casefold()
        if key in seen:
            canonical = seen[key]
            if canonical not in duplicates:
                duplicates.append(canonical)
        else:
            seen[key] = label
    if not duplicates:
        return
    shown = "、".join(duplicates[:6])
    if len(duplicates) > 6:
        shown += " 等"
    raise ValueError(
        f"{context}中存在重复的偏振/通道标签：{shown}。"
        "每个标签需要唯一对应一组实验数据。若相同偏振组合来自不同实验情形，"
        "请为标签加入序号或实验条件进行区分；在 A 区也可以勾选重复标签后使用自动编号，例如 channel-01、channel-02。"
    )


def read_two_column_numeric_excel(path) -> tuple[np.ndarray, np.ndarray, str]:
    """读取第一个具有至少两列有效数值的工作表。允许首行为文字列名。"""
    path = Path(path)
    with disk(path).open("rb") as input_stream, pd.ExcelFile(input_stream) as workbook:
        for sheet_name in workbook.sheet_names:
            if sheet_name == "说明":
                continue
            frame = workbook.parse(sheet_name=sheet_name, header=None)
            if frame.shape[1] < 2:
                continue
            x = pd.to_numeric(frame.iloc[:, 0], errors="coerce").to_numpy(float)
            y = pd.to_numeric(frame.iloc[:, 1], errors="coerce").to_numpy(float)
            x, y = _finite_xy(x, y)
            if x.size >= 2:
                return x, y, str(sheet_name)
    raise ValueError("Excel 中没有找到可用的两列数值数据")


def calculate_effective_chi2(
    spectrum_records,
    channel_labels: list[str],
    reference_specs: list[ReferenceChi2Spec],
    default_nir_wavelength_nm: float = 800.0,
    progress: ProgressCallback = None,
) -> list[Chi2ChannelRecord]:
    """将实验谱与参考样品有效极化率换算为样品 |chi_eff^(2)|^2。

    参考样品可输入 |chi_eff^(2)| 或 |chi_eff^(2)|^2；前者在插值到实验坐标后平方。
    对未经过 reference_normalized 的输入仍允许数值计算，并在 metadata 中记录处理阶段警告。
    """

    records = list(spectrum_records or [])
    labels = [str(value).strip() for value in channel_labels]
    specs = list(reference_specs or [])
    if not records:
        raise ValueError("没有可计算的实验光谱")
    if len(records) != len(labels) or len(records) != len(specs):
        raise ValueError("实验光谱、通道标签和参考极化率设置数量不一致")
    if any(not label for label in labels):
        raise ValueError("每张实验谱都必须设置非空的偏振/通道标签")
    validate_unique_channel_labels(labels, "当前选择")

    output: list[Chi2ChannelRecord] = []
    total = len(records)
    for index, (record, channel, spec) in enumerate(zip(records, labels, specs), start=1):
        _emit(progress, index - 1, total, f"正在计算 {channel} 的样品有效极化率模方")
        intensity = record.spectrum_for_stage()
        if intensity is None:
            raise ValueError(f"{record.display_name} 没有可用的最终光谱")
        intensity = np.asarray(intensity, dtype=float)
        ir_axis = np.asarray(record.ir_wavenumber_cm, dtype=float)
        if intensity.shape != ir_axis.shape:
            raise ValueError(f"{record.display_name} 的光谱与横坐标长度不一致")
        metadata = dict(record.metadata or {})
        nir = float(metadata.get("nir_wavelength_nm") or default_nir_wavelength_nm)
        wavelength = np.asarray(
            spectrum_display_axis(record, "wavelength_nm", default_nir_wavelength_nm),
            dtype=float,
        )
        if wavelength.shape == ir_axis.shape and np.any(~np.isfinite(wavelength)):
            reconstructed = np.asarray(ir_wavenumber_to_sfg_wavelength(ir_axis, nir), dtype=float)
            wavelength = np.where(np.isfinite(wavelength), wavelength, reconstructed)

        chi2_unit = EFFECTIVE_CHI2_UNIT
        input_quantity = str(spec.input_quantity or REFERENCE_INPUT_CHI2).strip().lower()
        input_unit = reference_input_unit(input_quantity)
        input_label = "|χeff^(2)|^2" if input_quantity == REFERENCE_INPUT_CHI2 else "|χeff^(2)|"
        reference_meta: dict[str, Any] = {
            "mode": spec.mode,
            "input_quantity": input_quantity,
            "input_label": input_label,
            "input_unit": input_unit,
            "unit": chi2_unit,
        }
        if spec.mode == "constant":
            reference_value = float(spec.constant_value)
            if not np.isfinite(reference_value) or reference_value < 0:
                raise ValueError(f"{channel} 的参考 {input_label} 常数必须是非负有限数")
            reference_input = np.full(intensity.shape, reference_value, dtype=float)
            reference = reference_input_to_chi2(reference_input, input_quantity)
            reference_meta.update({"constant_value": reference_value})
        elif spec.mode == "excel":
            if not spec.excel_path:
                raise ValueError(f"{channel} 尚未选择参考 {input_label} Excel")
            ref_x, ref_y, ref_sheet = read_two_column_numeric_excel(spec.excel_path)
            if np.any(ref_y < 0):
                raise ValueError(f"{channel} 的参考 {input_label} Excel 中存在负值")
            target_axis = ir_axis if spec.coordinate_mode == "ir_wavenumber_cm" else wavelength
            reference_input = _interpolate_no_extrapolation(ref_x, ref_y, target_axis)
            reference = reference_input_to_chi2(reference_input, input_quantity)
            reference_meta.update(
                {
                    "excel_path": str(Path(spec.excel_path)),
                    "excel_sheet": ref_sheet,
                    "coordinate_mode": spec.coordinate_mode,
                }
            )
        else:
            raise ValueError(f"未知参考样品来源模式：{spec.mode}")

        chi2 = intensity * reference
        stage = str(metadata.get("processing_stage") or "").strip()
        warnings: list[str] = []
        if stage != "reference_normalized":
            warnings.append("input_spectrum_not_reference_normalized")
        if stage and stage not in _ALLOWED_STAGES:
            warnings.append("input_processing_stage_not_verified")
        if np.count_nonzero(np.isfinite(chi2)) < 2:
            raise ValueError(
                f"{channel} 计算后没有足够有效数据；参考 |χeff|² 的坐标范围可能没有覆盖实验谱"
            )
        if np.any(np.isfinite(chi2) & (chi2 < 0)):
            warnings.append("calculated_chi2_contains_negative_values")

        out_meta = dict(metadata)
        out_meta.update(
            {
                "processing_stage": "effective_chi2",
                "app_version": APP_VERSION,
                "channel": channel,
                "source_processing_stage": stage,
                "chi2_reference": reference_meta,
                "chi2_unit": chi2_unit,
                "chi2_calculation_warnings": warnings,
                "nir_wavelength_nm": nir,
            }
        )
        output.append(
            Chi2ChannelRecord(
                channel=channel,
                display_name=str(record.display_name),
                source_path=Path(record.source_path),
                ir_wavenumber_cm=ir_axis.copy(),
                wavelength_nm=wavelength.copy(),
                chi2=chi2,
                metadata=out_meta,
            )
        )
        _emit(progress, index, total, f"已完成 {channel}")
    return output


def _safe_sheet_name(text: str, used: set[str]) -> str:
    value = re.sub(r"[\\/*?:\[\]]", "_", str(text or "Channel")).strip() or "Channel"
    value = value[:31]
    base = value
    index = 2
    while value.casefold() in used:
        suffix = f"_{index}"
        value = (base[: 31 - len(suffix)] + suffix)[:31]
        index += 1
    used.add(value.casefold())
    return value


def export_chi2_workbook(
    records: list[Chi2ChannelRecord],
    output_path,
    progress: ProgressCallback = None,
    *,
    reserve_description_sheet: bool = False,
) -> Path:
    records = list(records or [])
    if not records:
        raise ValueError("没有可导出的样品有效极化率模方结果")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    used: set[str] = {"summary", "说明"}
    from processing.workbook_controllers import controller_cells, literal_columns
    summary_rows = []
    total = len(records)
    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for index, record in enumerate(records, start=1):
            _emit(progress, index - 1, total + 1, f"正在写入 {record.channel}")
            sheet = _safe_sheet_name(record.channel, used)
            pd.DataFrame(
                {
                    "IR Wavenumber (cm-1)": np.asarray(record.ir_wavenumber_cm, dtype=float),
                    "SFG Wavelength (nm)": np.asarray(record.wavelength_nm, dtype=float),
                    CHI2_VALUE_COLUMN: np.asarray(record.chi2, dtype=float),
                }
            ).to_excel(writer, sheet_name=sheet, index=False)
            metadata = dict(record.metadata or {})
            summary_rows.append(
                {
                    "sheet_name": sheet,
                    "channel": record.channel,
                    **controller_cells(metadata),
                    "display_name": record.display_name,
                    "source_file": str(record.source_path),
                    "source_processing_stage": metadata.get("source_processing_stage", ""),
                    "processing_stage": "effective_chi2",
                    "app_version": APP_VERSION,
                    "nir_wavelength_nm": metadata.get("nir_wavelength_nm", ""),
                    "reference_mode": (metadata.get("chi2_reference") or {}).get("mode", ""),
                    "reference_input_quantity": (metadata.get("chi2_reference") or {}).get("input_quantity", ""),
                    "reference_input_unit": (metadata.get("chi2_reference") or {}).get("input_unit", ""),
                    "reference_source": (metadata.get("chi2_reference") or {}).get(
                        "excel_path",
                        (metadata.get("chi2_reference") or {}).get("constant_value", ""),
                    ),
                    "chi2_unit": EFFECTIVE_CHI2_UNIT,
                    "warnings": ";".join(metadata.get("chi2_calculation_warnings") or []),
                    "metadata_json": json.dumps(metadata, ensure_ascii=False, default=str),
                }
            )
            _emit(progress, index, total + 1, f"已写入 {record.channel}")
        pd.DataFrame(summary_rows).to_excel(writer, sheet_name="Summary", index=False)
        literal_columns(writer.sheets["Summary"])
        _emit(progress, total + 1, total + 1, "样品 χ² Excel 导出完成")
    from processing.excel_guide import explain
    explain(output_path,"有效二阶极化率模方","chi2")
    return output_path


def load_chi2_workbook(
    path,
    coordinate_mode: str | None = None,
    channel_label: str | None = None,
    default_nir_wavelength_nm: float = 800.0,
    *, logical_source=None,
) -> list[Chi2ChannelRecord]:
    """读取本程序标准 χ² workbook，或读取普通两列 workbook。

    普通 workbook 需要由界面明确提供 coordinate_mode；每个可用工作表作为一个通道。
    """

    path = Path(path)
    with disk(path).open("rb") as input_stream, pd.ExcelFile(input_stream) as workbook:
        path = Path(logical_source) if logical_source is not None else path
        records: list[Chi2ChannelRecord] = []
        if "Summary" in workbook.sheet_names:
            summary = workbook.parse(sheet_name="Summary")
            if {"sheet_name", "channel"}.issubset(summary.columns):
                for _, row in summary.iterrows():
                    sheet = str(row.get("sheet_name", "")).strip()
                    if not sheet or sheet not in workbook.sheet_names:
                        continue
                    frame = workbook.parse(sheet_name=sheet)
                    if CHI2_VALUE_COLUMN not in frame.columns:
                        if "Effective Chi2 Squared" in frame.columns:
                            raise ValueError(
                                f"{path.name} 的 χ² 数据列没有使用当前固定单位 {EFFECTIVE_CHI2_UNIT}。"
                                "请确认数据的物理定义并将数值换算到该固定单位，再按普通两列 χ² Excel 读取。"
                            )
                        continue
                    y = pd.to_numeric(frame[CHI2_VALUE_COLUMN], errors="coerce").to_numpy(float)
                    if "IR Wavenumber (cm-1)" in frame.columns:
                        ir = pd.to_numeric(frame["IR Wavenumber (cm-1)"], errors="coerce").to_numpy(float)
                    else:
                        ir = np.full(y.shape, np.nan)
                    if "SFG Wavelength (nm)" in frame.columns:
                        wavelength = pd.to_numeric(frame["SFG Wavelength (nm)"], errors="coerce").to_numpy(float)
                    else:
                        wavelength = np.full(y.shape, np.nan)
                    metadata = {}
                    raw_json = row.get("metadata_json", "")
                    try:
                        if raw_json not in (None, "") and not pd.isna(raw_json):
                            parsed = json.loads(str(raw_json))
                            if isinstance(parsed, dict):
                                metadata = parsed
                    except Exception:
                        metadata = {}
                    stored_unit = metadata.get("chi2_unit")
                    if stored_unit in (None, "") or (isinstance(stored_unit, float) and pd.isna(stored_unit)):
                        stored_unit = row.get("chi2_unit", "")
                    if stored_unit not in (None, "") and not pd.isna(stored_unit):
                        stored_unit = str(stored_unit).strip()
                        if stored_unit != EFFECTIVE_CHI2_UNIT:
                            raise ValueError(
                                f"{path.name} 中保存的 χ² 单位为“{stored_unit}”。"
                                f"当前拟合单位为 {EFFECTIVE_CHI2_UNIT}，请先确认并换算原数据后再读取。"
                            )
                    from processing.workbook_controllers import controller_cells, COLUMNS
                    cell_meta = {k: row[k] for k in COLUMNS if k in row and not pd.isna(row[k])}
                    if cell_meta:
                        # An explicit blank/unknown model with a known JSON model
                        # is contradictory, not evidence of a different device.
                        other = controller_cells(cell_meta)
                        old = controller_cells(metadata)
                        if old[ "waveplate_controller_model"] != "unknown" and any(
                            cell_meta.get(k) not in (None, "") and other[k] != old[k]
                            for k in COLUMNS[:3] if old[k]
                        ):
                            metadata.update(controller_cells({}))
                        else:
                            metadata.update(controller_cells({**metadata, **cell_meta}))
                    metadata["chi2_unit"] = EFFECTIVE_CHI2_UNIT
                    nir = float(
                        metadata.get("nir_wavelength_nm")
                        or row.get("nir_wavelength_nm", default_nir_wavelength_nm)
                        or default_nir_wavelength_nm
                    )
                    if not np.any(np.isfinite(ir)) and np.any(np.isfinite(wavelength)):
                        ir = sfg_wavelength_to_ir_wavenumber(wavelength, nir)
                    if not np.any(np.isfinite(wavelength)) and np.any(np.isfinite(ir)):
                        wavelength = ir_wavenumber_to_sfg_wavelength(ir, nir)
                    valid = np.isfinite(ir) & np.isfinite(y)
                    if np.count_nonzero(valid) < 2:
                        continue
                    channel = str(row.get("channel", sheet)).strip() or sheet
                    records.append(
                        Chi2ChannelRecord(
                            channel=channel,
                            display_name=str(row.get("display_name", channel)),
                            source_path=Path(str(row.get("source_file", path))),
                            ir_wavenumber_cm=np.asarray(ir, dtype=float),
                            wavelength_nm=np.asarray(wavelength, dtype=float),
                            chi2=np.asarray(y, dtype=float),
                            metadata={**metadata, "processing_stage": "effective_chi2", "imported_chi2_file": str(path), "chi2_excel_sheet": sheet},
                        )
                    )
                if records:
                    return records

        if coordinate_mode not in {"ir_wavenumber_cm", "wavelength_nm"}:
            raise ValueError("普通两列 χ² Excel 需要先指定第一列是红外波数还是 SFG 波长")

        used_labels: set[str] = set()
        data_sheets = [sheet for sheet in workbook.sheet_names if sheet != "说明"]
        for sheet in data_sheets:
            frame = workbook.parse(sheet_name=sheet, header=None)
            if frame.shape[1] < 2:
                continue
            x = pd.to_numeric(frame.iloc[:, 0], errors="coerce").to_numpy(float)
            y = pd.to_numeric(frame.iloc[:, 1], errors="coerce").to_numpy(float)
            x, y = _finite_xy(x, y)
            if x.size < 2:
                continue
            nir = float(default_nir_wavelength_nm)
            if coordinate_mode == "ir_wavenumber_cm":
                ir = x
                wavelength = ir_wavenumber_to_sfg_wavelength(ir, nir)
            else:
                wavelength = x
                ir = sfg_wavelength_to_ir_wavenumber(wavelength, nir)
            base = str(channel_label or path.stem).strip() or path.stem
            label = base if len(data_sheets) == 1 else f"{base}_{sheet}"
            candidate = label
            suffix = 2
            while candidate.casefold() in used_labels:
                candidate = f"{label}_{suffix}"
                suffix += 1
            used_labels.add(candidate.casefold())
            records.append(
                Chi2ChannelRecord(
                    channel=candidate,
                    display_name=candidate,
                    source_path=path,
                    ir_wavenumber_cm=np.asarray(ir, dtype=float),
                    wavelength_nm=np.asarray(wavelength, dtype=float),
                    chi2=np.asarray(y, dtype=float),
                    metadata={
                        "processing_stage": "effective_chi2",
                        "app_version": APP_VERSION,
                        "imported_chi2_file": str(path),
                        "simple_excel_sheet": str(sheet),
                        "simple_excel_coordinate_mode": coordinate_mode,
                        "nir_wavelength_nm": nir,
                        "chi2_unit": EFFECTIVE_CHI2_UNIT,
                    },
                )
            )
        if not records:
            raise ValueError("没有从 Excel 中读取到可拟合的 χ² 数据")
        return records


def _complex_voigt_response(x_ir, center: float, gamma: float, sigma: float) -> np.ndarray:
    """复数 Voigt susceptibility 线型。

    将中心频率按标准差 ``sigma`` 的 Gaussian 分布进行非均匀展宽，并对
    Lorentzian susceptibility 做解析平均。这里 ``gamma`` 是 Lorentzian HWHM，
    ``sigma`` 是 Gaussian 标准差；当 sigma -> 0 时严格回到
    ``1 / (center - x - i*gamma)``。
    """

    x = np.asarray(x_ir, dtype=float)
    gamma = max(float(gamma), np.finfo(float).eps)
    sigma = float(sigma)
    if not np.isfinite(sigma) or sigma <= max(1e-12, 1e-10 * max(abs(float(center)), 1.0)):
        return 1.0 / (float(center) - x - 1j * gamma)
    try:
        from scipy.special import wofz
    except Exception as exc:  # pragma: no cover - depends on user environment
        raise RuntimeError(
            "Voigt 峰型需要 SciPy 的 scipy.special.wofz。请安装/修复 SciPy 后重试。"
        ) from exc
    z = (x - float(center) + 1j * gamma) / (sigma * math.sqrt(2.0))
    return 1j * math.sqrt(math.pi / 2.0) / sigma * wofz(z)


def chi_model(
    x_ir,
    nr_amplitude: float,
    nr_phase_deg: float,
    oscillators: list[dict[str, float]],
) -> np.ndarray:
    """复数 χ 模型的模方。每个振子可独立选择 Lorentzian 或 Voigt。"""
    x = np.asarray(x_ir, dtype=float)
    chi = complex(float(nr_amplitude)) * np.exp(1j * np.deg2rad(float(nr_phase_deg)))
    complex_curve = np.full(x.shape, chi, dtype=complex)
    for osc in oscillators:
        center = float(osc["center"])
        gamma = max(float(osc["gamma"]), np.finfo(float).eps)
        amplitude = float(osc["amplitude"])
        phase = float(osc["phase_deg"])
        numerator = amplitude * np.exp(1j * np.deg2rad(phase))
        line_shape = str(osc.get("line_shape", "lorentzian")).strip().lower()
        if line_shape == "voigt":
            sigma = max(float(osc.get("sigma", 0.0)), 0.0)
            response = _complex_voigt_response(x, center, gamma, sigma)
        else:
            response = 1.0 / (center - x - 1j * gamma)
        complex_curve = complex_curve + numerator * response
    return np.abs(complex_curve) ** 2

def _validate_fit_config(records: list[Chi2ChannelRecord], config: dict[str, Any]) -> None:
    if not records:
        raise ValueError("没有待拟合 χ² 数据")
    channels = [record.channel for record in records]
    validate_unique_channel_labels(channels, "参与拟合的数据")

    fit_lower = float(config.get("fit_lower"))
    fit_upper = float(config.get("fit_upper"))
    if not (np.isfinite(fit_lower) and np.isfinite(fit_upper) and fit_lower < fit_upper):
        raise ValueError("拟合范围必须满足：下限 < 上限，且两者均为有限数")

    # 旧版配置使用全局振幅/相位 Bounds；新版配置优先读取每个振子的独立 Bounds。
    legacy_amp_lower = float(config.get("amplitude_lower", 0.0))
    legacy_amp_upper = float(config.get("amplitude_upper", 1.0e12))
    legacy_phase_lower = float(config.get("phase_lower_deg", -180.0))
    legacy_phase_upper = float(config.get("phase_upper_deg", 180.0))
    nr_lower = float(config.get("nr_amplitude_lower", 0.0))
    nr_upper = float(config.get("nr_amplitude_upper", 1.0e12))
    if not (np.isfinite(nr_lower) and np.isfinite(nr_upper) and 0 <= nr_lower < nr_upper):
        raise ValueError("非共振振幅 Bounds 必须满足 0 ≤ 下限 < 上限")

    oscillators = list(config.get("oscillators") or [])
    if not oscillators:
        raise ValueError("至少需要添加一个振子")
    if any("amplitude_lower" not in osc or "amplitude_upper" not in osc for osc in oscillators):
        if not (np.isfinite(legacy_amp_lower) and np.isfinite(legacy_amp_upper) and 0 <= legacy_amp_lower < legacy_amp_upper):
            raise ValueError("旧版全局振子振幅 Bounds 必须满足 0 ≤ 下限 < 上限")
    if any("phase_lower_deg" not in osc or "phase_upper_deg" not in osc for osc in oscillators):
        if not (np.isfinite(legacy_phase_lower) and np.isfinite(legacy_phase_upper) and legacy_phase_lower < legacy_phase_upper):
            raise ValueError("旧版全局相位 Bounds 必须满足下限 < 上限")
    for index, osc in enumerate(oscillators, start=1):
        c_lo, c_hi = float(osc["center_lower"]), float(osc["center_upper"])
        c_init = float(osc.get("center_initial", np.nan))
        g_lo, g_hi = float(osc["gamma_lower"]), float(osc["gamma_upper"])
        g_init = float(osc.get("gamma_initial", np.nan))
        if not (np.isfinite(c_lo) and np.isfinite(c_hi) and c_lo < c_hi):
            raise ValueError(f"振子 {index} 的峰位下限必须小于上限")
        if not np.isfinite(c_init):
            raise ValueError(f"振子 {index} 的峰位初值必须是有限数")
        if not (np.isfinite(g_lo) and np.isfinite(g_hi) and 0 < g_lo < g_hi):
            raise ValueError(f"振子 {index} 的 HWHM 必须满足 0 < 下限 < 上限")
        if not np.isfinite(g_init) or g_init <= 0:
            raise ValueError(f"振子 {index} 的 HWHM 初值必须大于 0")
        if osc.get("center_mode") not in {"linked", "free", "fixed"}:
            raise ValueError(f"振子 {index} 的峰位模式无效")
        if osc.get("gamma_mode") not in {"linked", "free", "fixed"}:
            raise ValueError(f"振子 {index} 的 HWHM 模式无效")
        amplitude_mode = str(osc.get("amplitude_mode", "free"))
        phase_mode = str(osc.get("phase_mode", "free"))
        if amplitude_mode not in {"free", "fixed"}:
            raise ValueError(f"振子 {index} 的振幅模式必须为 Free 或 Fixed")
        if phase_mode not in {"free", "fixed"}:
            raise ValueError(f"振子 {index} 的相位模式必须为 Free 或 Fixed")
        a_lo = float(osc.get("amplitude_lower", legacy_amp_lower))
        a_hi = float(osc.get("amplitude_upper", legacy_amp_upper))
        p_lo = float(osc.get("phase_lower_deg", legacy_phase_lower))
        p_hi = float(osc.get("phase_upper_deg", legacy_phase_upper))
        if not (np.isfinite(a_lo) and np.isfinite(a_hi) and 0 <= a_lo < a_hi):
            raise ValueError(f"振子 {index} 的振幅 Bounds 必须满足 0 ≤ 下限 < 上限")
        if not (np.isfinite(p_lo) and np.isfinite(p_hi) and p_lo < p_hi):
            raise ValueError(f"振子 {index} 的相位 Bounds 必须满足下限 < 上限")
        a_init = float(osc.get("amplitude_initial", 1.0))
        p_init = float(osc.get("phase_initial_deg", 0.0))
        if not np.isfinite(a_init) or a_init < 0:
            raise ValueError(f"振子 {index} 的振幅初值必须是大于或等于 0 的有限数")
        if not np.isfinite(p_init):
            raise ValueError(f"振子 {index} 的相位初值必须是有限数")
        if osc.get("center_mode") != "fixed" and not c_lo <= c_init <= c_hi:
            raise ValueError(f"振子 {index} 的峰位初值必须位于 Bounds 内")
        if osc.get("gamma_mode") != "fixed" and not g_lo <= g_init <= g_hi:
            raise ValueError(f"振子 {index} 的 HWHM 初值必须位于 Bounds 内")

        line_shape = str(osc.get("line_shape", "lorentzian")).strip().lower()
        if line_shape not in {"lorentzian", "voigt"}:
            raise ValueError(f"振子 {index} 的峰型无效")
        if line_shape == "voigt":
            s_lo = float(osc.get("sigma_lower", 0.0))
            s_hi = float(osc.get("sigma_upper", 0.0))
            s_init = float(osc.get("sigma_initial", np.nan))
            if not (np.isfinite(s_lo) and np.isfinite(s_hi) and 0 <= s_lo < s_hi):
                raise ValueError(f"振子 {index} 的 Gaussian σ 必须满足 0 ≤ 下限 < 上限")
            if not np.isfinite(s_init) or s_init < 0:
                raise ValueError(f"振子 {index} 的 Gaussian σ 初值必须 ≥ 0")
            if osc.get("sigma_mode") not in {"linked", "free", "fixed"}:
                raise ValueError(f"振子 {index} 的 Gaussian σ 模式无效")
            if osc.get("sigma_mode") != "fixed" and not s_lo <= s_init <= s_hi:
                raise ValueError(f"振子 {index} 的 Gaussian σ 初值必须位于 Bounds 内")

    channel_initials = dict(config.get("channel_initials") or {})
    for channel in channels:
        initial = dict(channel_initials.get(channel) or {})
        nr_amp = float(initial.get("nr_amplitude", 0.0))
        if not np.isfinite(nr_amp) or not nr_lower <= nr_amp <= nr_upper:
            raise ValueError(f"通道 {channel} 的非共振振幅初值必须位于 Bounds 内")
        peak_values = list(initial.get("peaks") or [])
        for peak_index, values in enumerate(peak_values[:len(oscillators)], start=1):
            osc = oscillators[peak_index - 1]
            amplitude = float(values.get("amplitude", osc.get("amplitude_initial", 1.0)))
            phase = float(values.get("phase_deg", osc.get("phase_initial_deg", 0.0)))
            a_lo = float(osc.get("amplitude_lower", legacy_amp_lower))
            a_hi = float(osc.get("amplitude_upper", legacy_amp_upper))
            p_lo = float(osc.get("phase_lower_deg", legacy_phase_lower))
            p_hi = float(osc.get("phase_upper_deg", legacy_phase_upper))
            if not np.isfinite(amplitude) or amplitude < 0:
                raise ValueError(f"通道 {channel} 的 Peak {peak_index} 振幅初值必须是大于或等于 0 的有限数")
            if not np.isfinite(phase):
                raise ValueError(f"通道 {channel} 的 Peak {peak_index} 相位初值必须是有限数")
            if str(osc.get("amplitude_mode", "free")) == "free" and not a_lo <= amplitude <= a_hi:
                raise ValueError(f"通道 {channel} 的 Peak {peak_index} 振幅初值不在该振子的 Bounds 内")
            if str(osc.get("phase_mode", "free")) == "free" and not p_lo <= phase <= p_hi:
                raise ValueError(f"通道 {channel} 的 Peak {peak_index} 相位初值不在该振子的 Bounds 内")


def _termination_reason_zh(status: int, message: str = "") -> str:
    """将 scipy.optimize.least_squares 的终止状态转换为面向用户的中文说明。"""

    mapping = {
        -1: "优化器输入参数无效，未正常开始拟合",
        0: "达到最大模型计算次数（max_nfev），尚未满足收敛阈值",
        1: "梯度已低于收敛阈值（gtol）",
        2: "目标函数改善已低于收敛阈值（ftol）",
        3: "参数步长已低于收敛阈值（xtol）",
        4: "目标函数改善和参数步长均低于收敛阈值（ftol 与 xtol）",
    }
    reason = mapping.get(int(status))
    if reason:
        return reason
    text = str(message or "").strip()
    return text if text else f"优化器以状态码 {int(status)} 结束"


def _multistart_candidate(
    rng: np.random.Generator,
    base: np.ndarray,
    lower: np.ndarray,
    upper: np.ndarray,
    names: list[tuple],
    data_amplitude_scale: float,
) -> np.ndarray:
    """围绕用户初值产生一组物理上相对温和、但能帮助跳出局部极小值的初值。

    峰位主要在当前 bounds 的局部范围内扰动；HWHM 与振幅采用乘法尺度扰动；
    相位覆盖完整允许区间。这样比在 0~1e12 等超宽 bounds 中完全均匀随机更稳定。
    """

    candidate = np.asarray(base, dtype=float).copy()
    for index, key in enumerate(names):
        kind = str(key[0])
        lo = float(lower[index])
        hi = float(upper[index])
        value = float(base[index])
        span = hi - lo
        if not np.isfinite(span) or span <= 0:
            continue

        if kind == "phase":
            # 相位是复数振子模型最容易产生不同局部极小值的参数，搜索时覆盖完整 bounds。
            proposed = float(rng.uniform(lo, hi))
        elif kind == "center":
            proposed = value + float(rng.normal(0.0, 0.10 * span))
        elif kind in {"gamma", "sigma"}:
            if value > 0:
                proposed = value * float(10.0 ** rng.uniform(-0.35, 0.35))
            else:
                proposed = lo + float(rng.uniform(0.20, 0.80)) * span
        elif kind in {"amplitude", "nr_amplitude"}:
            seed = value
            if not np.isfinite(seed) or seed <= 0:
                seed = max(float(data_amplitude_scale), lo + 1e-12)
            proposed = seed * float(10.0 ** rng.uniform(-0.80, 0.80))
        else:
            proposed = value + float(rng.normal(0.0, 0.10 * span))

        lower_inside = float(np.nextafter(lo, hi))
        upper_inside = float(np.nextafter(hi, lo))
        candidate[index] = float(np.clip(proposed, lower_inside, upper_inside))
    return candidate


def fit_global_chi2(
    records: list[Chi2ChannelRecord],
    config: dict[str, Any],
    progress: ProgressCallback = None,
) -> FitResult:
    """对多个偏振/通道执行真正的全局复数 χ 联动拟合。"""

    try:
        from scipy.optimize import least_squares
    except Exception as exc:  # pragma: no cover - depends on user environment
        raise RuntimeError(
            "联动拟合需要 SciPy 的 scipy.optimize.least_squares。"
            "请在运行环境中安装/修复 SciPy 后重试。"
        ) from exc

    records = [record.copy() for record in records]
    _validate_fit_config(records, config)
    channels = [record.channel for record in records]
    oscillators = [dict(item) for item in (config.get("oscillators") or [])]
    channel_initials = dict(config.get("channel_initials") or {})
    # 将各通道振幅/相位初值映射到振子参数规格中，使它们与峰位、HWHM、σ
    # 使用相同的参数注册、Fixed 取值和 Free 优化变量管理接口。
    for peak_index, osc in enumerate(oscillators):
        amplitude_initials = {}
        phase_initials = {}
        for channel in channels:
            channel_values = dict(channel_initials.get(channel) or {})
            peaks = list(channel_values.get("peaks") or [])
            peak_values = peaks[peak_index] if peak_index < len(peaks) else {}
            amplitude_initials[channel] = float(
                peak_values.get("amplitude", osc.get("amplitude_initial", 1.0))
            )
            phase_initials[channel] = float(
                peak_values.get("phase_deg", osc.get("phase_initial_deg", 0.0))
            )
        osc["amplitude_initials"] = amplitude_initials
        osc["phase_initials"] = phase_initials
    fit_lower = float(config["fit_lower"])
    fit_upper = float(config["fit_upper"])
    equal_weight = bool(config.get("equal_channel_weight", True))

    fit_data: dict[str, tuple[np.ndarray, np.ndarray]] = {}
    for record in records:
        x = np.asarray(record.ir_wavenumber_cm, dtype=float)
        y = np.asarray(record.chi2, dtype=float)
        valid = np.isfinite(x) & np.isfinite(y)
        if fit_lower is not None:
            valid &= x >= fit_lower
            valid &= x <= fit_upper
        x = x[valid]
        y = y[valid]
        order = np.argsort(x)
        x, y = x[order], y[order]
        if x.size < max(6, 2 * len(oscillators) + 2):
            raise ValueError(f"{record.channel} 在拟合范围内的有效数据点过少")
        fit_data[record.channel] = (x, y)

    names: list[tuple] = []
    x0: list[float] = []
    lower_bounds: list[float] = []
    upper_bounds: list[float] = []

    def add_parameter(key: tuple, value: float, lower: float, upper: float):
        lower = float(lower)
        upper = float(upper)
        if not lower < upper:
            raise ValueError(f"参数 {key} 的下限必须小于上限")
        value = float(np.clip(float(value), lower + 1e-12, upper - 1e-12))
        names.append(key)
        x0.append(value)
        lower_bounds.append(lower)
        upper_bounds.append(upper)

    # 所有振子参数共用同一套 Linked / Free / Fixed 参数注册机制。
    # 振幅和相位仅允许 Free / Fixed；其初值按通道从 channel_initials 读取。
    def register_mode_parameter(
        kind: str,
        peak_index: int,
        mode: str,
        values: dict,
        default_value: float,
        lower: float,
        upper: float,
        target_channels: list[str] | None = None,
    ):
        mode = str(mode)
        if mode == "linked":
            value = values.get(channels[0], default_value)
            add_parameter((kind, peak_index, None), value, lower, upper)
        elif mode == "free":
            for channel in (target_channels if target_channels is not None else channels):
                add_parameter(
                    (kind, peak_index, channel),
                    values.get(channel, default_value),
                    lower,
                    upper,
                )
        elif mode == "fixed":
            return
        else:
            raise ValueError(f"参数 {kind} 的模式无效：{mode}")

    # 保持前一正式版本原有优化变量的注册顺序，避免仅因统一管理机制而改变
    # scipy 优化器接收到的参数向量排列及 Free 模式的数值行为。
    for peak_index, osc in enumerate(oscillators):
        parameter_specs = [
            ("center", "center_mode", "center_initials", "center_lower", "center_upper"),
            ("gamma", "gamma_mode", "gamma_initials", "gamma_lower", "gamma_upper"),
        ]
        if str(osc.get("line_shape", "lorentzian")).lower() == "voigt":
            parameter_specs.append(
                ("sigma", "sigma_mode", "sigma_initials", "sigma_lower", "sigma_upper")
            )
        for kind, mode_key, value_key, lower_key, upper_key in parameter_specs:
            register_mode_parameter(
                kind=kind,
                peak_index=peak_index,
                mode=osc[mode_key],
                values=dict(osc.get(value_key) or {}),
                default_value=float(osc.get(f"{kind}_initial", 0.0)),
                lower=float(osc[lower_key]),
                upper=float(osc[upper_key]),
            )

    legacy_amp_lower = float(config.get("amplitude_lower", 0.0))
    legacy_amp_upper = float(config.get("amplitude_upper", 1.0e12))
    legacy_phase_lower = float(config.get("phase_lower_deg", -180.0))
    legacy_phase_upper = float(config.get("phase_upper_deg", 180.0))
    nr_amp_lower = float(config.get("nr_amplitude_lower", 0.0))
    nr_amp_upper = float(config.get("nr_amplitude_upper", 1.0e12))

    fix_nr_phase = bool(config.get("fix_nr_phase", True))
    for channel in channels:
        initial = dict(channel_initials.get(channel) or {})
        add_parameter(
            ("nr_amplitude", None, channel),
            initial.get("nr_amplitude", 0.0),
            nr_amp_lower,
            nr_amp_upper,
        )
        if not fix_nr_phase:
            add_parameter(
                ("nr_phase", None, channel),
                initial.get("nr_phase_deg", 0.0),
                legacy_phase_lower,
                legacy_phase_upper,
            )
        peak_values = list(initial.get("peaks") or [])
        for peak_index, osc in enumerate(oscillators):
            register_mode_parameter(
                kind="amplitude",
                peak_index=peak_index,
                mode=str(osc.get("amplitude_mode", "free")),
                values=dict(osc.get("amplitude_initials") or {}),
                default_value=float(osc.get("amplitude_initial", 1.0)),
                lower=float(osc.get("amplitude_lower", legacy_amp_lower)),
                upper=float(osc.get("amplitude_upper", legacy_amp_upper)),
                target_channels=[channel],
            )
            register_mode_parameter(
                kind="phase",
                peak_index=peak_index,
                mode=str(osc.get("phase_mode", "free")),
                values=dict(osc.get("phase_initials") or {}),
                default_value=float(osc.get("phase_initial_deg", 0.0)),
                lower=float(osc.get("phase_lower_deg", legacy_phase_lower)),
                upper=float(osc.get("phase_upper_deg", legacy_phase_upper)),
                target_channels=[channel],
            )

    name_index = {key: idx for idx, key in enumerate(names)}

    def parameter_value(vector, kind: str, peak_index: int | None, channel: str | None):
        if peak_index is not None:
            osc = oscillators[peak_index]
            mode_key = f"{kind}_mode"
            if mode_key in osc:
                mode = str(osc[mode_key])
                if mode == "fixed":
                    values = dict(osc.get(f"{kind}_initials") or {})
                    return float(values.get(channel, osc.get(f"{kind}_initial", 0.0)))
                key = (kind, peak_index, None if mode == "linked" else channel)
                return float(vector[name_index[key]])
        if kind == "nr_phase" and fix_nr_phase:
            return 0.0
        return float(vector[name_index[(kind, peak_index, channel)]])

    scales: dict[str, float] = {}
    for channel, (_, y) in fit_data.items():
        finite = np.abs(y[np.isfinite(y)])
        scale = float(np.nanpercentile(finite, 90)) if finite.size else 1.0
        if not np.isfinite(scale) or scale <= 0:
            scale = float(np.nanstd(y))
        if not np.isfinite(scale) or scale <= 0:
            scale = 1.0
        scales[channel] = scale

    call_counter = {"count": 0}
    active_stage = {"text": "联动拟合"}

    def residual(vector):
        chunks = []
        for channel in channels:
            x, y = fit_data[channel]
            nr_amp = parameter_value(vector, "nr_amplitude", None, channel)
            nr_phase = parameter_value(vector, "nr_phase", None, channel)
            model_oscillators = []
            for peak_index, _osc in enumerate(oscillators):
                model_oscillators.append(
                    {
                        "center": parameter_value(vector, "center", peak_index, channel),
                        "gamma": parameter_value(vector, "gamma", peak_index, channel),
                        "sigma": (
                            parameter_value(vector, "sigma", peak_index, channel)
                            if str(_osc.get("line_shape", "lorentzian")).lower() == "voigt"
                            else 0.0
                        ),
                        "line_shape": str(_osc.get("line_shape", "lorentzian")).lower(),
                        "amplitude": parameter_value(vector, "amplitude", peak_index, channel),
                        "phase_deg": parameter_value(vector, "phase", peak_index, channel),
                    }
                )
            model = chi_model(x, nr_amp, nr_phase, model_oscillators)
            chunk = model - y
            if equal_weight:
                chunk = chunk / scales[channel]
            chunks.append(chunk)
        call_counter["count"] += 1
        if progress is not None and call_counter["count"] % 40 == 0:
            progress(0, 0, f"{active_stage['text']}：累计模型评估 {call_counter['count']} 次")
        return np.concatenate(chunks)

    base_x0 = np.asarray(x0, dtype=float)
    lower_array = np.asarray(lower_bounds, dtype=float)
    upper_array = np.asarray(upper_bounds, dtype=float)
    total_data_points = sum(int(values[0].size) for values in fit_data.values())
    if total_data_points <= int(base_x0.size):
        raise ValueError(
            "拟合自由参数数量不少于有效数据点数量，模型欠约束。"
            f"当前有效数据点 {total_data_points}，自由参数 {int(base_x0.size)}。"
            "请扩大拟合范围、减少振子数量或增加 Linked/Fixed 约束。"
        )
    max_nfev = int(config.get("max_nfev", 5000))
    xtol = float(config.get("xtol", 1e-10))
    ftol = float(config.get("ftol", 1e-10))
    gtol = float(config.get("gtol", 1e-10))
    multi_start = bool(config.get("multi_start", True))

    total_nfev = 0
    multi_start_runs = 1
    best_start_index = 1
    final_start = base_x0

    if multi_start and base_x0.size:
        # 固定使用 8 组初值（包含用户当前初值），不额外增加界面参数。
        # 随机种子固定，使相同数据/设置可以复现实验结果。
        multi_start_runs = 8
        rng = np.random.default_rng(20260729)
        all_abs_y = np.concatenate([np.abs(values[1][np.isfinite(values[1])]) for values in fit_data.values()])
        if all_abs_y.size:
            p90 = float(np.nanpercentile(all_abs_y, 90.0))
            data_amplitude_scale = math.sqrt(max(p90, 1e-24))
        else:
            data_amplitude_scale = 1.0
        candidates = [base_x0]
        for _ in range(multi_start_runs - 1):
            candidates.append(
                _multistart_candidate(
                    rng, base_x0, lower_array, upper_array, names, data_amplitude_scale
                )
            )

        # 多初值搜索用于筛选候选解；最佳候选点随后统一使用 1e-10 终止精度完成最终精修。
        search_nfev = min(max_nfev, max(250, min(1500, max_nfev // 3)))
        search_xtol = max(xtol, 1e-7)
        search_ftol = max(ftol, 1e-7)
        search_gtol = max(gtol, 1e-7)
        best_result = None
        best_cost = float("inf")
        for start_index, candidate in enumerate(candidates, start=1):
            active_stage["text"] = f"多初值搜索 {start_index}/{multi_start_runs}"
            _emit(progress, 0, 0, f"正在进行多初值搜索：第 {start_index}/{multi_start_runs} 组")
            try:
                search_result = least_squares(
                    residual,
                    candidate,
                    bounds=(lower_array, upper_array),
                    max_nfev=search_nfev,
                    x_scale="jac",
                    xtol=search_xtol,
                    ftol=search_ftol,
                    gtol=search_gtol,
                )
            except Exception:
                # 单个候选初值求解失败时继续评估其余候选点。
                continue
            total_nfev += int(getattr(search_result, "nfev", 0) or 0)
            cost = float(getattr(search_result, "cost", float("inf")))
            if np.isfinite(cost) and cost < best_cost:
                best_cost = cost
                best_result = search_result
                best_start_index = start_index
        if best_result is not None:
            final_start = np.asarray(best_result.x, dtype=float)
        _emit(
            progress,
            0,
            0,
            f"多初值搜索完成：最佳为第 {best_start_index}/{multi_start_runs} 组，正在最终精修",
        )

    active_stage["text"] = "最终联动拟合"
    _emit(progress, 0, 0, "正在执行最终联动拟合")
    result = least_squares(
        residual,
        final_start,
        bounds=(lower_array, upper_array),
        max_nfev=max_nfev,
        x_scale="jac",
        xtol=xtol,
        ftol=ftol,
        gtol=gtol,
    )
    total_nfev += int(result.nfev)
    vector = np.asarray(result.x, dtype=float)

    oscillator_results: list[dict[str, Any]] = []
    for peak_index, osc in enumerate(oscillators):
        line_shape = str(osc.get("line_shape", "lorentzian")).lower()
        row = {
            "peak_index": peak_index + 1,
            "name": str(osc.get("name") or f"Peak {peak_index + 1}"),
            "line_shape": line_shape,
            "center_mode": osc["center_mode"],
            "gamma_mode": osc["gamma_mode"],
            "sigma_mode": osc.get("sigma_mode", "fixed") if line_shape == "voigt" else "n/a",
            "amplitude_mode": osc.get("amplitude_mode", "free"),
            "amplitude_lower": float(osc.get("amplitude_lower", config.get("amplitude_lower", 0.0))),
            "amplitude_upper": float(osc.get("amplitude_upper", config.get("amplitude_upper", 1.0e12))),
            "phase_mode": osc.get("phase_mode", "free"),
            "phase_lower_deg": float(osc.get("phase_lower_deg", config.get("phase_lower_deg", -180.0))),
            "phase_upper_deg": float(osc.get("phase_upper_deg", config.get("phase_upper_deg", 180.0))),
            "center_by_channel": {},
            "gamma_by_channel": {},
            "sigma_by_channel": {},
        }
        for channel in channels:
            row["center_by_channel"][channel] = parameter_value(vector, "center", peak_index, channel)
            row["gamma_by_channel"][channel] = parameter_value(vector, "gamma", peak_index, channel)
            row["sigma_by_channel"][channel] = (
                parameter_value(vector, "sigma", peak_index, channel)
                if line_shape == "voigt"
                else 0.0
            )
        oscillator_results.append(row)

    curves: dict[str, dict[str, np.ndarray]] = {}
    metrics: dict[str, dict[str, float]] = {}
    channel_results: dict[str, dict[str, Any]] = {}
    all_y = []
    all_model = []
    for channel in channels:
        x, y = fit_data[channel]
        nr_amp = parameter_value(vector, "nr_amplitude", None, channel)
        nr_phase = parameter_value(vector, "nr_phase", None, channel)
        fitted_peaks = []
        for peak_index, osc in enumerate(oscillators):
            fitted_peaks.append(
                {
                    "name": str(osc.get("name") or f"Peak {peak_index + 1}"),
                    "line_shape": str(osc.get("line_shape", "lorentzian")).lower(),
                    "center": parameter_value(vector, "center", peak_index, channel),
                    "gamma": parameter_value(vector, "gamma", peak_index, channel),
                    "sigma": (
                        parameter_value(vector, "sigma", peak_index, channel)
                        if str(osc.get("line_shape", "lorentzian")).lower() == "voigt"
                        else 0.0
                    ),
                    "amplitude": parameter_value(vector, "amplitude", peak_index, channel),
                    "phase_deg": parameter_value(vector, "phase", peak_index, channel),
                }
            )
        model = chi_model(x, nr_amp, nr_phase, fitted_peaks)
        residual_raw = model - y
        rmse = float(np.sqrt(np.mean(residual_raw ** 2)))
        ss_res = float(np.sum((y - model) ** 2))
        ss_tot = float(np.sum((y - np.mean(y)) ** 2))
        r2 = float(1.0 - ss_res / ss_tot) if ss_tot > 0 else float("nan")
        curves[channel] = {
            "x_ir": x,
            "observed": y,
            "fitted": model,
            "residual": residual_raw,
        }
        metrics[channel] = {"rmse": rmse, "r2": r2}
        channel_results[channel] = {"nr_amplitude": nr_amp, "nr_phase_deg": nr_phase, "peaks": fitted_peaks}
        all_y.append(y)
        all_model.append(model)

    y_all = np.concatenate(all_y)
    model_all = np.concatenate(all_model)
    global_rmse = float(np.sqrt(np.mean((model_all - y_all) ** 2)))
    ss_res = float(np.sum((y_all - model_all) ** 2))
    ss_tot = float(np.sum((y_all - np.mean(y_all)) ** 2))
    global_r2 = float(1.0 - ss_res / ss_tot) if ss_tot > 0 else float("nan")
    _emit(progress, 1, 1, "联动拟合完成")
    return FitResult(
        success=bool(result.success),
        message=str(result.message),
        channels=channels,
        oscillator_results=oscillator_results,
        channel_results=channel_results,
        curves=curves,
        metrics=metrics,
        global_rmse=global_rmse,
        global_r2=global_r2,
        nfev=int(result.nfev),
        cost=float(result.cost),
        termination_status=int(getattr(result, "status", 0)),
        termination_reason=_termination_reason_zh(
            int(getattr(result, "status", 0)), str(getattr(result, "message", ""))
        ),
        optimality=float(getattr(result, "optimality", float("nan"))),
        total_nfev=int(total_nfev),
        multi_start_used=bool(multi_start),
        multi_start_runs=int(multi_start_runs),
        best_start_index=int(best_start_index),
    )


def export_fit_package(
    result: FitResult,
    records: list[Chi2ChannelRecord],
    config: dict[str, Any],
    output_dir,
    figure_size: tuple[float, float] | None = None,
    x_axis_mode: str = "ir_wavenumber_cm",
    high_wavenumber_on_left: bool = False,
    export_excel: bool = True,
    export_images: bool = True,
    export_json: bool = True,
    line_colors: dict[str, dict[str, str]] | None = None,
    progress: ProgressCallback = None,
) -> dict[str, Any]:
    """按固定的有效二阶非线性极化率单位导出拟合参数、曲线和图片。"""

    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    configure_matplotlib_chinese()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    excel_path = output_dir / "fitting_results.xlsx" if export_excel else None
    from processing.workbook_controllers import controller_cells, literal_columns
    record_lookup = {record.channel: record for record in records}
    source_lookup = {channel: controller_cells(record.metadata or {}) for channel, record in record_lookup.items()}
    used = {"summary", "oscillatorparameters", "polarizationparameters", "说明"}
    sheet_names = {channel: _safe_sheet_name(f"Fit_{channel}", used) for channel in result.channels}
    total = len(result.channels) + 2

    chi2_unit = EFFECTIVE_CHI2_UNIT
    nr_unit = EFFECTIVE_CHI_UNIT
    osc_unit = OSCILLATOR_AMPLITUDE_UNIT
    spectral_unit = SPECTRAL_UNIT
    unit_metadata = {
        "chi2_unit": chi2_unit,
        "nr_amplitude_unit": nr_unit,
        "oscillator_amplitude_unit": osc_unit,
        "spectral_unit": spectral_unit,
    }

    summary_rows = []
    for channel in result.channels:
        metric = result.metrics[channel]
        summary_rows.append(
            {
                "channel": channel,
                "sheet_name": sheet_names[channel],
                **source_lookup[channel],
                **unit_metadata,
                "R2": metric.get("r2"),
                "RMSE": metric.get("rmse"),
                "Global R2": result.global_r2,
                "Global RMSE": result.global_rmse,
                "fit_success": result.success,
                "termination_status": result.termination_status,
                "termination_reason": result.termination_reason,
                "final_nfev": result.nfev,
                "total_nfev": result.total_nfev,
                "optimality": result.optimality,
                "multi_start_used": result.multi_start_used,
                "multi_start_runs": result.multi_start_runs,
                "best_start_index": result.best_start_index,
                "cost": result.cost,
                "app_version": APP_VERSION,
                "model_equation": MODEL_EQUATION_TEXT,
            }
        )

    center_key = f"Center ({spectral_unit})"
    gamma_key = f"HWHM Gamma ({spectral_unit})"
    sigma_key = f"Gaussian Sigma ({spectral_unit})"
    oscillator_rows = []
    for osc in result.oscillator_results:
        for channel in result.channels:
            oscillator_rows.append(
                {
                    "Peak": osc["peak_index"],
                    "Name": osc["name"],
                    "Line Shape": osc.get("line_shape", "lorentzian"),
                    "Channel": channel,
                    center_key: osc["center_by_channel"][channel],
                    gamma_key: osc["gamma_by_channel"][channel],
                    sigma_key: osc.get("sigma_by_channel", {}).get(channel, 0.0),
                    "Center Mode": osc["center_mode"],
                    "Gamma Mode": osc["gamma_mode"],
                    "Sigma Mode": osc.get("sigma_mode", "n/a"),
                    "Amplitude Mode": osc.get("amplitude_mode", "free"),
                    "Amplitude Lower": osc.get("amplitude_lower", config.get("amplitude_lower", 0.0)),
                    "Amplitude Upper": osc.get("amplitude_upper", config.get("amplitude_upper", 1.0e12)),
                    "Phase Mode": osc.get("phase_mode", "free"),
                    "Phase Lower (deg)": osc.get("phase_lower_deg", config.get("phase_lower_deg", -180.0)),
                    "Phase Upper (deg)": osc.get("phase_upper_deg", config.get("phase_upper_deg", 180.0)),
                }
            )

    parameter_rows = []
    for channel in result.channels:
        channel_result = result.channel_results[channel]
        parameter_rows.append(
            {
                "Channel": channel,
                "Parameter": "Non-resonant",
                "Amplitude": channel_result["nr_amplitude"],
                "Amplitude Unit": nr_unit,
                "Phase (deg)": channel_result["nr_phase_deg"],
            }
        )
        for peak in channel_result["peaks"]:
            parameter_rows.append(
                {
                    "Channel": channel,
                    "Parameter": peak["name"],
                    "Line Shape": peak.get("line_shape", "lorentzian"),
                    "Amplitude": peak["amplitude"],
                    "Amplitude Unit": osc_unit,
                    "Phase (deg)": peak["phase_deg"],
                    center_key: peak["center"],
                    gamma_key: peak["gamma"],
                    sigma_key: peak.get("sigma", 0.0),
                }
            )

    if export_excel:
        with pd.ExcelWriter(excel_path, engine="openpyxl") as writer:
            pd.DataFrame(summary_rows).to_excel(writer, sheet_name="Summary", index=False)
            pd.DataFrame(oscillator_rows).to_excel(writer, sheet_name="OscillatorParameters", index=False)
            pd.DataFrame(parameter_rows).to_excel(writer, sheet_name="PolarizationParameters", index=False)
            literal_columns(writer.sheets["Summary"])
            for idx, channel in enumerate(result.channels, start=1):
                curve = result.curves[channel]
                record = record_lookup[channel]
                x_ir = np.asarray(curve["x_ir"], dtype=float)
                wavenumber_out = x_ir
                if x_axis_mode == "wavelength_nm":
                    nir = float((record.metadata or {}).get("nir_wavelength_nm") or 800.0)
                    display_x = ir_wavenumber_to_sfg_wavelength(x_ir, nir)
                    display_x_label = "SFG Wavelength (nm)"
                else:
                    display_x = wavenumber_out
                    display_x_label = f"IR Wavenumber ({spectral_unit})"
                sheet = sheet_names[channel]
                frame_data = {
                    f"IR Wavenumber ({spectral_unit})": wavenumber_out,
                    display_x_label: display_x,
                    f"Observed Chi2 ({chi2_unit})": np.asarray(curve["observed"], dtype=float),
                    f"Fitted Chi2 ({chi2_unit})": np.asarray(curve["fitted"], dtype=float),
                    f"Residual ({chi2_unit})": np.asarray(curve["residual"], dtype=float),
                    **source_lookup[channel],
                }
                pd.DataFrame(frame_data).to_excel(writer, sheet_name=sheet, index=False)
                literal_columns(writer.sheets[sheet])
                _emit(progress, idx, total, f"已写入 {channel} 拟合曲线")

    if export_excel:
        from processing.excel_guide import explain
        explain(excel_path,"非线性峰拟合","fit")
    image_paths: list[Path] = []
    if export_images:
        images_dir = output_dir / "images"
        images_dir.mkdir(parents=True, exist_ok=True)
        for idx, channel in enumerate(result.channels, start=1):
            curve = result.curves[channel]
            record = record_lookup[channel]
            x_ir = np.asarray(curve["x_ir"], dtype=float)
            if x_axis_mode == "wavelength_nm":
                nir = float((record.metadata or {}).get("nir_wavelength_nm") or 800.0)
                display_x = ir_wavenumber_to_sfg_wavelength(x_ir, nir)
                x_label = "SFG Wavelength (nm)"
            else:
                display_x = x_ir
                x_label = "IR Wavenumber (cm$^{-1}$)"
            figsize = tuple(figure_size) if figure_size else (8.2, 6.2)
            fig = Figure(figsize=figsize, dpi=150)
            FigureCanvasAgg(fig)
            grid = fig.add_gridspec(2, 1, height_ratios=[3.2, 1.0], hspace=0.08)
            ax = fig.add_subplot(grid[0])
            residual_ax = fig.add_subplot(grid[1], sharex=ax)
            colors = (line_colors or {}).get(channel, {})
            observed_kwargs = {"marker": "o", "markersize": 2.8, "linestyle": "none", "label": "Experimental χ²"}
            fitted_kwargs = {"linewidth": 1.5, "label": "Global fit"}
            if colors.get("observed"):
                observed_kwargs["color"] = colors["observed"]
            if colors.get("fitted"):
                fitted_kwargs["color"] = colors["fitted"]
            ax.plot(display_x, np.asarray(curve["observed"], dtype=float), **observed_kwargs)
            ax.plot(display_x, np.asarray(curve["fitted"], dtype=float), **fitted_kwargs)
            residual_ax.plot(
                display_x,
                np.asarray(curve["residual"], dtype=float),
                linewidth=1.0,
                color=colors.get("residual") or None,
            )
            residual_ax.axhline(0.0, linewidth=0.8)
            chi2_plot_unit = EFFECTIVE_CHI2_PLOT_UNIT
            y_label = "|χ$_{eff}^{(2)}$|²" + (f" ({chi2_plot_unit})" if chi2_plot_unit else "")
            residual_label = "Residual" + (f" ({chi2_plot_unit})" if chi2_plot_unit else "")
            ax.set_ylabel(y_label)
            residual_ax.set_ylabel(residual_label)
            residual_ax.set_xlabel(x_label)
            ax.set_title(wrap_spectrum_title(f"{channel} - Global Fit", max_chars=38))
            ax.legend()
            ax.grid(True, alpha=0.25)
            residual_ax.grid(True, alpha=0.25)
            if x_axis_mode != "wavelength_nm" and high_wavenumber_on_left:
                ax.invert_xaxis()
            safe = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", channel).strip(" .") or f"channel_{idx:03d}"
            image_path = images_dir / f"{safe}_fit.png"
            image_path = save_figure(fig, image_path, bbox_inches="tight")
            fig.clear()
            image_paths.append(image_path)
            _emit(progress, len(result.channels) + 1, total, f"已导出 {channel} 拟合图")

    settings_path = None
    if export_json:
        settings_path = output_dir / "fitting_settings.json"
        serializable_config = json.loads(json.dumps(config, ensure_ascii=False, default=str))
        settings_path.write_text(
            json.dumps(
                {
                    "app_version": APP_VERSION,
                    "fit_success": result.success,
                    "fit_message": result.message,
                    "termination_status": result.termination_status,
                    "termination_reason": result.termination_reason,
                    "final_nfev": result.nfev,
                    "total_nfev": result.total_nfev,
                    "optimality": result.optimality,
                    "multi_start_used": result.multi_start_used,
                    "multi_start_runs": result.multi_start_runs,
                    "best_start_index": result.best_start_index,
                    "global_r2": result.global_r2,
                    "global_rmse": result.global_rmse,
                    "model_equation": MODEL_EQUATION_TEXT,
                    "units": unit_metadata,
                    "channel_controllers": {channel: source_lookup[channel] for channel in result.channels},
                    "config": serializable_config,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    _emit(progress, total, total, "拟合结果导出完成")
    return {"excel": excel_path, "images": image_paths, "settings": settings_path}

