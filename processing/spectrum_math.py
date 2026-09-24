# -*- coding: utf-8 -*-

"""光谱插值、背景扣除、参考归一化和区间寻峰。"""

from __future__ import annotations

import numpy as np

from processing.numerical_compat import trapezoid_integral


def interpolate_to_axis(source_x, source_y, target_x):
    source_x = np.asarray(source_x, dtype=float)
    source_y = np.asarray(source_y, dtype=float)
    target_x = np.asarray(target_x, dtype=float)
    result = np.full(target_x.shape, np.nan, dtype=float)

    if source_x.shape != source_y.shape:
        raise ValueError("插值源横坐标与强度数组长度不一致")
    finite = np.isfinite(source_x) & np.isfinite(source_y)
    if np.count_nonzero(finite) < 2:
        return result

    x0 = source_x[finite]
    y0 = source_y[finite]
    order = np.argsort(x0)
    x = x0[order]
    y = y0[order]
    unique_x, unique_indices = np.unique(x, return_index=True)
    y = y[unique_indices]
    if unique_x.size < 2:
        return result

    valid = (
        np.isfinite(target_x)
        & (target_x >= unique_x.min())
        & (target_x <= unique_x.max())
    )
    result[valid] = np.interp(target_x[valid], unique_x, y)
    return result


def subtract_backgrounds(
    experiment_x,
    experiment_y,
    ir_background=None,
    nir_background=None,
):
    x = np.asarray(experiment_x, dtype=float)
    result = np.asarray(experiment_y, dtype=float).copy()
    if ir_background is not None:
        bg_x, bg_y = ir_background
        result = result - interpolate_to_axis(bg_x, bg_y, x)
    if nir_background is not None:
        bg_x, bg_y = nir_background
        result = result - interpolate_to_axis(bg_x, bg_y, x)
    return result


def divide_by_reference(sample_x, sample_y, reference_x, reference_y, threshold=None):
    sample_x = np.asarray(sample_x, dtype=float)
    sample_y = np.asarray(sample_y, dtype=float)
    reference = interpolate_to_axis(reference_x, reference_y, sample_x)
    finite_abs = np.abs(reference[np.isfinite(reference)])
    if threshold is None:
        threshold = max(
            float(np.nanmax(finite_abs)) * 1e-12 if finite_abs.size else 0.0,
            np.finfo(float).eps,
        )
    threshold = float(threshold)
    valid = np.isfinite(reference) & (np.abs(reference) > threshold)
    result = np.full(sample_y.shape, np.nan, dtype=float)
    result[valid] = sample_y[valid] / reference[valid]
    return result, threshold


def find_highest_point(x, y, lower, upper):
    x = np.asarray(x, dtype=float)
    y = np.asarray(y, dtype=float)
    lower, upper = sorted((float(lower), float(upper)))
    mask = (x >= lower) & (x <= upper) & np.isfinite(y)
    if not np.any(mask):
        return None
    indices = np.flatnonzero(mask)
    local_index = int(np.nanargmax(y[indices]))
    index = int(indices[local_index])
    boundary = index == indices[0] or index == indices[-1]
    return {
        "index": index,
        "x": float(x[index]),
        "y": float(y[index]),
        "at_boundary": bool(boundary),
    }


def calculate_half_peak_area(
    ir_wavenumber_cm,
    wavelength_nm,
    intensity,
    lower,
    upper,
    peak_x=None,
):
    """计算峰在 FWHM（左右半高点）区间内的基线扣除积分面积。

    定义
    ----
    * 在用户给定寻峰区间内，以区间左右端有效数据点之间的直线作为局部基线。
    * 峰高定义为 ``I_peak - baseline_at_peak``。
    * 左右半高点取离峰顶最近的、基线扣除强度等于峰高一半的交点，交点用线性插值。
    * ``area_ir`` 为基线以上强度对红外波数（cm^-1）的积分。
    * ``area_wavelength`` 为同一物理 FWHM 区间对 SFG 波长（nm）的积分，取正面积。

    若寻峰区间没有同时包住左右半高交点，则面积返回 NaN，并在 ``message``
    中说明原因。半高点仅由区间内部的实际阈值交点确定。
    """

    x = np.asarray(ir_wavenumber_cm, dtype=float)
    lam = np.asarray(wavelength_nm, dtype=float)
    y = np.asarray(intensity, dtype=float)
    if x.shape != y.shape or lam.shape != y.shape:
        return {
            "area_ir": np.nan,
            "area_wavelength": np.nan,
            "left_ir": np.nan,
            "right_ir": np.nan,
            "left_wavelength_nm": np.nan,
            "right_wavelength_nm": np.nan,
            "fwhm_ir": np.nan,
            "fwhm_wavelength_nm": np.nan,
            "message": "半峰面积计算失败：横坐标与强度数组长度不一致",
        }

    lower, upper = sorted((float(lower), float(upper)))
    mask = (
        (x >= lower)
        & (x <= upper)
        & np.isfinite(x)
        & np.isfinite(lam)
        & np.isfinite(y)
    )
    indices = np.flatnonzero(mask)
    if indices.size < 3:
        return {
            "area_ir": np.nan,
            "area_wavelength": np.nan,
            "left_ir": np.nan,
            "right_ir": np.nan,
            "left_wavelength_nm": np.nan,
            "right_wavelength_nm": np.nan,
            "fwhm_ir": np.nan,
            "fwhm_wavelength_nm": np.nan,
            "message": "半峰面积计算失败：区间内有效数据点不足",
        }

    x_local = x[indices]
    lam_local = lam[indices]
    y_local = y[indices]
    order = np.argsort(x_local)
    x_local = x_local[order]
    lam_local = lam_local[order]
    y_local = y_local[order]

    if not np.isfinite(x_local[0]) or not np.isfinite(x_local[-1]) or x_local[-1] <= x_local[0]:
        return {
            "area_ir": np.nan,
            "area_wavelength": np.nan,
            "left_ir": np.nan,
            "right_ir": np.nan,
            "left_wavelength_nm": np.nan,
            "right_wavelength_nm": np.nan,
            "fwhm_ir": np.nan,
            "fwhm_wavelength_nm": np.nan,
            "message": "半峰面积计算失败：区间横坐标无有效跨度",
        }

    # 以区间左右端点连线作为局部基线，同时描述缓慢倾斜背景。
    baseline = y_local[0] + (y_local[-1] - y_local[0]) * (
        (x_local - x_local[0]) / (x_local[-1] - x_local[0])
    )
    signal = y_local - baseline

    if peak_x is None or not np.isfinite(float(peak_x)):
        peak_index = int(np.nanargmax(signal))
    else:
        peak_index = int(np.argmin(np.abs(x_local - float(peak_x))))

    peak_height = float(signal[peak_index])
    if not np.isfinite(peak_height) or peak_height <= 0.0:
        return {
            "area_ir": np.nan,
            "area_wavelength": np.nan,
            "left_ir": np.nan,
            "right_ir": np.nan,
            "left_wavelength_nm": np.nan,
            "right_wavelength_nm": np.nan,
            "fwhm_ir": np.nan,
            "fwhm_wavelength_nm": np.nan,
            "message": "半峰面积计算失败：局部基线以上峰高不为正",
        }

    half_height = peak_height / 2.0

    def _crossing(i1, i2):
        s1 = float(signal[i1])
        s2 = float(signal[i2])
        if not (np.isfinite(s1) and np.isfinite(s2)):
            return None
        if s2 == s1:
            fraction = 0.5
        else:
            fraction = (half_height - s1) / (s2 - s1)
        fraction = float(np.clip(fraction, 0.0, 1.0))
        x_cross = float(x_local[i1] + fraction * (x_local[i2] - x_local[i1]))
        lam_cross = float(lam_local[i1] + fraction * (lam_local[i2] - lam_local[i1]))
        return x_cross, lam_cross

    left_cross = None
    for i in range(peak_index - 1, -1, -1):
        if signal[i] <= half_height <= signal[i + 1]:
            left_cross = _crossing(i, i + 1)
            break

    right_cross = None
    for i in range(peak_index, len(signal) - 1):
        if signal[i] >= half_height >= signal[i + 1]:
            right_cross = _crossing(i, i + 1)
            break

    missing = []
    if left_cross is None:
        missing.append("左侧")
    if right_cross is None:
        missing.append("右侧")
    if missing:
        side_text = "和".join(missing)
        return {
            "area_ir": np.nan,
            "area_wavelength": np.nan,
            "left_ir": np.nan if left_cross is None else left_cross[0],
            "right_ir": np.nan if right_cross is None else right_cross[0],
            "left_wavelength_nm": np.nan if left_cross is None else left_cross[1],
            "right_wavelength_nm": np.nan if right_cross is None else right_cross[1],
            "fwhm_ir": np.nan,
            "fwhm_wavelength_nm": np.nan,
            "message": f"半峰面积未计算：寻峰区间内未找到{side_text}半高交点，请适当扩大区间",
        }

    left_x, left_lam = left_cross
    right_x, right_lam = right_cross
    inside = (x_local > left_x) & (x_local < right_x)
    x_segment = np.concatenate(([left_x], x_local[inside], [right_x]))
    lam_segment = np.concatenate(([left_lam], lam_local[inside], [right_lam]))
    signal_segment = np.concatenate(([half_height], signal[inside], [half_height]))

    area_ir = float(trapezoid_integral(signal_segment, x_segment))
    area_wavelength = float(abs(trapezoid_integral(signal_segment, lam_segment)))

    return {
        "area_ir": area_ir,
        "area_wavelength": area_wavelength,
        "left_ir": float(left_x),
        "right_ir": float(right_x),
        "left_wavelength_nm": float(left_lam),
        "right_wavelength_nm": float(right_lam),
        "fwhm_ir": float(right_x - left_x),
        "fwhm_wavelength_nm": float(abs(right_lam - left_lam)),
        # 以下字段仅用于导出谱图中准确重建本次半峰面积的基线与填色区域。
        "baseline_left_ir": float(x_local[0]),
        "baseline_right_ir": float(x_local[-1]),
        "baseline_left_y": float(y_local[0]),
        "baseline_right_y": float(y_local[-1]),
        "half_height_signal": float(half_height),
        "message": "",
    }
