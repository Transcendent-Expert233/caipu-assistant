# -*- coding: utf-8 -*-

"""一维光谱宇宙射线检测与插值修复。

多 Frame 检测以同一 SPE 内其余 Frame 的稳健参考为基础，联合判断帧间异常、
局部尖锐度和整张谱中的可见性。真实尖峰在多个 Frame 中重复出现时，算法还会
比较候选附近的局部峰面积与峰顶集中程度，识别由正常峰高变化或轻微峰位漂移
产生的差异，从而降低真实尖锐谱峰峰顶被误判为宇宙射线的概率。

修复值仅由当前 Frame 的相邻有效数据点线性插值得到，保持各 Frame 的实验数据
相互独立。
"""

from __future__ import annotations

import numpy as np

try:
    from scipy.ndimage import median_filter
except Exception:  # pragma: no cover - 使用纯 NumPy 实现中值滤波
    median_filter = None


DEFAULT_SIGMA_THRESHOLD = 10.0
DEFAULT_KERNEL_SIZE = 15
DEFAULT_MAX_WIDTH = 15


def _odd_kernel(kernel_size: int, minimum: int = 3) -> int:
    kernel_size = max(int(minimum), int(kernel_size))
    if kernel_size % 2 == 0:
        kernel_size += 1
    return kernel_size


def _moving_median(values: np.ndarray, kernel_size: int) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    kernel_size = _odd_kernel(kernel_size)
    if median_filter is not None:
        return median_filter(values, size=kernel_size, mode="nearest")

    half = kernel_size // 2
    padded = np.pad(values, (half, half), mode="edge")
    result = np.empty_like(values)
    for index in range(values.size):
        result[index] = np.median(padded[index:index + kernel_size])
    return result


def _moving_max(values: np.ndarray, radius: int = 1) -> np.ndarray:
    """返回局部最大包络，用于吸收 Frame 之间轻微的谱峰位置漂移。"""

    values = np.asarray(values, dtype=float)
    radius = max(0, int(radius))
    if radius == 0 or values.size == 0:
        return values.copy()
    padded = np.pad(values, (radius, radius), mode="edge")
    stacked = [padded[offset:offset + values.size] for offset in range(2 * radius + 1)]
    return np.nanmax(np.vstack(stacked), axis=0)


def robust_sigma(values: np.ndarray, positive_outliers: bool = False) -> float:
    values = np.asarray(values, dtype=float)
    finite = values[np.isfinite(values)]
    if finite.size == 0:
        return 0.0
    center = float(np.median(finite))

    # 宇宙射线是正向离群点。估计噪声时优先使用中位数以下的数据，
    # 采用稳健尺度估计，使极高尖峰保持为离群成分而不抬高背景噪声尺度。
    working = finite[finite <= center] if positive_outliers else finite
    if working.size == 0:
        working = finite
    deviations = np.abs(working - center)
    nonzero = deviations[deviations > 0]
    sigma = 1.4826 * float(np.median(nonzero)) if nonzero.size else 0.0
    if sigma <= 0:
        centered = np.abs(finite - center)
        if centered.size > 3:
            cutoff = np.nanpercentile(centered, 80)
            trimmed = finite[centered <= cutoff]
        else:
            trimmed = finite
        sigma = float(np.nanstd(trimmed))
    return float(sigma)


def _safe_noise_sigma(residual: np.ndarray, original: np.ndarray) -> float:
    sigma = robust_sigma(residual, positive_outliers=True)
    if np.isfinite(sigma) and sigma > 0:
        return float(sigma)

    finite = np.asarray(original, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return 1e-12
    scale = max(
        1.0,
        float(np.nanmedian(np.abs(finite))),
        float(np.nanmax(np.abs(finite))) * 1e-6,
    )
    return scale * 1e-12


def _group_bounds(mask: np.ndarray) -> list[tuple[int, int]]:
    indices = np.flatnonzero(np.asarray(mask, dtype=bool))
    if indices.size == 0:
        return []
    starts = [int(indices[0])]
    ends: list[int] = []
    for previous, current in zip(indices[:-1], indices[1:]):
        if int(current) != int(previous) + 1:
            ends.append(int(previous))
            starts.append(int(current))
    ends.append(int(indices[-1]))
    return list(zip(starts, ends))


def _robust_affine_match(reference: np.ndarray, target: np.ndarray) -> tuple[float, float]:
    """用迭代裁剪拟合 ``target ≈ scale * reference + offset``。"""

    reference = np.asarray(reference, dtype=float)
    target = np.asarray(target, dtype=float)
    finite = np.isfinite(reference) & np.isfinite(target)
    if np.count_nonzero(finite) < 8:
        return 1.0, 0.0

    x = reference[finite]
    y = target[finite]
    mask = np.ones(x.size, dtype=bool)
    scale, offset = 1.0, 0.0
    for _ in range(5):
        if np.count_nonzero(mask) < 8:
            break
        design = np.column_stack((x[mask], np.ones(np.count_nonzero(mask))))
        try:
            solution, *_ = np.linalg.lstsq(design, y[mask], rcond=None)
            scale = float(solution[0])
            offset = float(solution[1])
        except Exception:
            return 1.0, 0.0
        residual = y - (scale * x + offset)
        sigma = _safe_noise_sigma(residual, y)
        center = float(np.nanmedian(residual))
        next_mask = np.abs(residual - center) <= max(4.0 * sigma, 1e-12)
        if np.array_equal(next_mask, mask):
            break
        mask = next_mask

    if not np.isfinite(scale) or scale <= 0:
        scale = 1.0
    scale = float(np.clip(scale, 0.2, 5.0))
    if not np.isfinite(offset):
        offset = 0.0
    return scale, float(offset)


def _robust_display_span(reference: np.ndarray, noise_sigma: float) -> float:
    """估计缩略图中正常谱线的纵向尺度，不让宇宙射线自身参与。"""

    finite = np.asarray(reference, dtype=float)
    finite = finite[np.isfinite(finite)]
    if finite.size == 0:
        return max(20.0 * float(noise_sigma), 1e-12)
    if finite.size >= 20:
        lower, upper = np.nanpercentile(finite, [1.0, 99.0])
    else:
        lower, upper = np.nanmin(finite), np.nanmax(finite)
    return float(max(float(upper - lower), 20.0 * float(noise_sigma), 1e-12))


def _local_peak_values(excess: np.ndarray) -> np.ndarray:
    """提取正向局部极大值，用于估计普通热噪声小峰的高度。"""

    excess = np.asarray(excess, dtype=float)
    if excess.size == 0:
        return np.array([], dtype=float)
    finite = np.isfinite(excess)
    peaks = np.zeros_like(finite, dtype=bool)
    if excess.size == 1:
        peaks[0] = finite[0] and excess[0] > 0
    else:
        peaks[0] = finite[0] and excess[0] > 0 and excess[0] >= excess[1]
        peaks[-1] = finite[-1] and excess[-1] > 0 and excess[-1] >= excess[-2]
        if excess.size > 2:
            peaks[1:-1] = (
                finite[1:-1]
                & (excess[1:-1] > 0)
                & (excess[1:-1] >= excess[:-2])
                & (excess[1:-1] >= excess[2:])
            )
    return excess[peaks]


def _ordinary_heat_peak_scale(excess: np.ndarray, noise_sigma: float) -> float:
    """估计缩略图中通常保留的低强度热噪声小峰上沿。"""

    peaks = _local_peak_values(excess)
    peaks = peaks[np.isfinite(peaks) & (peaks > 0)]
    if peaks.size == 0:
        return float(max(noise_sigma, 1e-12))

    ordered = np.sort(peaks)
    # 排除最高约 2%（至少一个）局部峰后估计普通热噪声上沿，
    # 使少数中等异常峰保持在显著性判定之外。
    if ordered.size >= 20:
        trim_count = max(1, int(np.ceil(ordered.size * 0.02)))
        ordinary = ordered[:-trim_count]
    elif ordered.size >= 6:
        ordinary = ordered[:-1]
    else:
        ordinary = ordered
    if ordinary.size == 0:
        ordinary = ordered

    median = float(np.nanmedian(ordinary))
    mad = 1.4826 * float(np.nanmedian(np.abs(ordinary - median)))
    p95 = float(np.nanpercentile(ordinary, 95.0))
    return float(max(p95, median + 4.5 * mad, 2.5 * noise_sigma, 1e-12))


def _limit_group_width(mask: np.ndarray, score: np.ndarray, max_width: int) -> np.ndarray:
    mask = np.asarray(mask, dtype=bool)
    score = np.asarray(score, dtype=float)
    max_width = max(1, int(max_width))
    output = np.zeros_like(mask, dtype=bool)
    for start, end in _group_bounds(mask):
        width = end - start + 1
        if width <= max_width:
            output[start:end + 1] = True
            continue
        group_score = np.nan_to_num(score[start:end + 1], nan=-np.inf)
        peak = start + int(np.argmax(group_score))
        left = peak - (max_width - 1) // 2
        left = max(start, min(left, end - max_width + 1))
        output[left:left + max_width] = True
    return output


def _candidate_peak_indices(excess: np.ndarray) -> np.ndarray:
    """返回正向局部极大点索引，并按峰高从高到低排列。"""

    excess = np.asarray(excess, dtype=float)
    finite = np.isfinite(excess)
    mask = np.zeros_like(finite, dtype=bool)
    if excess.size == 0:
        return np.array([], dtype=int)
    if excess.size == 1:
        if finite[0] and excess[0] > 0:
            return np.array([0], dtype=int)
        return np.array([], dtype=int)
    mask[0] = finite[0] and excess[0] > 0 and excess[0] >= excess[1]
    mask[-1] = finite[-1] and excess[-1] > 0 and excess[-1] >= excess[-2]
    if excess.size > 2:
        mask[1:-1] = (
            finite[1:-1]
            & (excess[1:-1] > 0)
            & (excess[1:-1] >= excess[:-2])
            & (excess[1:-1] >= excess[2:])
        )
    indices = np.flatnonzero(mask)
    if indices.size:
        indices = indices[np.argsort(excess[indices])[::-1]]
    return indices.astype(int)


def _expand_visible_peak(
    peak: int,
    excess: np.ndarray,
    point_noise: np.ndarray,
    display_span: float,
    max_width: int,
) -> tuple[int, int]:
    """沿已确认宇宙射线的肩部扩展候选区，完整覆盖窄尖峰结构。"""

    point_count = int(excess.size)
    peak_value = max(float(excess[peak]), 0.0)
    left = right = int(peak)
    max_width = max(1, int(max_width))

    def shoulder_threshold(index: int) -> float:
        # 一旦核心被高置信度确认，肩部阈值故意较低；最大宽度负责限制误扩展。
        return float(
            max(
                1.5 * float(point_noise[index]),
                0.006 * peak_value,
                0.0012 * float(display_span),
                1e-12,
            )
        )

    # 允许跨过一个低于阈值的内部点，以覆盖电荷扩散形成的不规则肩部。
    while right - left + 1 < max_width:
        candidates: list[tuple[float, str, int]] = []
        if left > 0:
            index = left - 1
            if excess[index] > shoulder_threshold(index):
                candidates.append((float(excess[index]), "left", 1))
            elif left > 1 and excess[left - 2] > shoulder_threshold(left - 2):
                candidates.append((float(excess[left - 2]), "left", 2))
        if right + 1 < point_count:
            index = right + 1
            if excess[index] > shoulder_threshold(index):
                candidates.append((float(excess[index]), "right", 1))
            elif right + 2 < point_count and excess[right + 2] > shoulder_threshold(right + 2):
                candidates.append((float(excess[right + 2]), "right", 2))
        if not candidates:
            break
        _, side, step = max(candidates, key=lambda item: item[0])
        remaining = max_width - (right - left + 1)
        step = min(step, remaining)
        if side == "left":
            left -= step
        else:
            right += step

    return max(0, left), min(point_count - 1, right)



def _shared_peak_is_consistent(
    peak: int,
    target_feature: np.ndarray,
    peer_features: np.ndarray,
    global_sigma: float,
    display_span: float,
) -> bool:
    """判断候选是否符合多个 Frame 共同存在的真实尖峰形状。"""

    target_feature = np.asarray(target_feature, dtype=float)
    peer_features = np.asarray(peer_features, dtype=float)
    peak = int(peak)
    if target_feature.ndim != 1 or peer_features.ndim != 2:
        return False
    if peer_features.shape[1] != target_feature.size:
        return False
    if not (0 <= peak < target_feature.size):
        return False

    search_radius = 2
    area_radius = 3

    def peak_metrics(feature: np.ndarray) -> tuple[float, float, float, int] | None:
        search_left = max(0, peak - search_radius)
        search_right = min(feature.size, peak + search_radius + 1)
        local_search = feature[search_left:search_right]
        if local_search.size == 0 or not np.any(np.isfinite(local_search)):
            return None
        local_peak = search_left + int(np.nanargmax(local_search))
        left = max(0, local_peak - area_radius)
        right = min(feature.size, local_peak + area_radius + 1)
        region = np.nan_to_num(feature[left:right], nan=0.0)
        area = float(np.sum(region))
        height = float(np.max(region)) if region.size else 0.0
        concentration = height / max(area, 1e-12)
        return area, concentration, height, local_peak

    target_metrics = peak_metrics(target_feature)
    if target_metrics is None:
        return False

    peer_peak_floor = float(
        max(
            5.0 * float(global_sigma),
            0.006 * float(display_span),
            1e-12,
        )
    )
    peer_metrics = []
    target_peak_index = int(target_metrics[3])
    for feature in peer_features:
        metrics = peak_metrics(feature)
        if (
            metrics is not None
            and metrics[2] >= peer_peak_floor
            and abs(int(metrics[3]) - target_peak_index) <= 1
        ):
            peer_metrics.append(metrics)

    required_support = max(1, int(np.ceil(0.60 * peer_features.shape[0])))
    if len(peer_metrics) < required_support:
        return False

    reference_area = float(np.nanmedian([value[0] for value in peer_metrics]))
    reference_concentration = float(
        np.nanmedian([value[1] for value in peer_metrics])
    )
    target_area, target_concentration, _, _ = target_metrics

    # 同一真实峰在不同 Frame 中可以存在明显的强度变化，但局部峰形通常保持一致。
    # 因此面积允许较宽松的变化范围，而峰顶集中程度用于识别叠加在真实峰上的
    # 单像素或少数像素宇宙射线。
    area_ratio = target_area / max(reference_area, 1e-12)
    concentration_ratio = target_concentration / max(
        reference_concentration, 1e-12
    )
    return bool(
        area_ratio <= 2.0
        and concentration_ratio <= 1.25
    )


def _visible_cosmic_mask(
    excess: np.ndarray,
    expansion_excess: np.ndarray,
    sharp_excess: np.ndarray,
    point_noise: np.ndarray,
    global_sigma: float,
    display_span: float,
    sigma_threshold: float,
    max_width: int,
    single_frame: bool = False,
    target_peak_feature: np.ndarray | None = None,
    peer_peak_features: np.ndarray | None = None,
) -> np.ndarray:
    """按人工缩略图判定习惯筛选明显核心，再沿肩部完整扩展。"""

    excess = np.asarray(excess, dtype=float)
    expansion_excess = np.asarray(expansion_excess, dtype=float)
    sharp_excess = np.asarray(sharp_excess, dtype=float)
    point_noise = np.asarray(point_noise, dtype=float)
    target_peak_feature = (
        None
        if target_peak_feature is None
        else np.asarray(target_peak_feature, dtype=float)
    )
    peer_peak_features = (
        None
        if peer_peak_features is None
        else np.asarray(peer_peak_features, dtype=float)
    )
    output = np.zeros_like(excess, dtype=bool)
    if excess.size == 0:
        return output

    heat_scale = _ordinary_heat_peak_scale(excess, global_sigma)

    # 先建立“缩略图上能看出异常”的核心门槛。热噪声小峰即使在 frame 间不同，
    # 候选点同时满足相对整张谱纵向尺度的可见性门槛。
    base_floor = float(
        max(
            float(sigma_threshold) * float(global_sigma),
            3.5 * heat_scale,
            0.035 * float(display_span),
            1e-12,
        )
    )
    sharp_floor = float(
        max(
            5.0 * float(global_sigma),
            0.012 * float(display_span),
            1e-12,
        )
    )
    extreme_floor = float(
        max(
            2.5 * base_floor,
            0.30 * float(display_span),
            1e-12,
        )
    )

    # Frame 级门槛：人工通常先在缩略图中发现某一张 frame 明显异常，才会进入细看。
    # 要么存在同时“帧间突出 + 形貌尖锐”的点，要么存在极端高的帧间异常。
    strong_joint = (excess >= 1.15 * base_floor) & (sharp_excess >= sharp_floor)
    extreme = excess >= extreme_floor
    if not np.any(strong_joint | extreme):
        return output

    accepted_regions: list[tuple[int, int]] = []
    for peak in _candidate_peak_indices(excess):
        if any(start <= peak <= end for start, end in accepted_regions):
            continue
        peak_value = float(excess[peak])
        if peak_value < 0.80 * base_floor:
            break

        # 宽度扩展使用更接近原始 frame-reference 差异的 expansion_excess，
        # 核心确认后沿局部肩部扩展，使尖峰的完整窄结构进入同一候选区。
        left, right = _expand_visible_peak(
            int(peak), expansion_excess, point_noise, display_span, max_width
        )
        region_values = np.maximum(expansion_excess[left:right + 1], 0.0)
        region_noise = np.maximum(point_noise[left:right + 1], 1e-12)
        region_sharp = np.maximum(sharp_excess[left:right + 1], 0.0)
        width = int(right - left + 1)
        total = float(np.sum(region_values))
        integrated_z = float(total / np.sqrt(np.sum(region_noise ** 2)))
        sharp_peak = float(np.max(region_sharp)) if region_sharp.size else 0.0

        shape_visible = sharp_peak >= sharp_floor
        extremely_visible = peak_value >= extreme_floor

        # 多个 Frame 在候选附近重复呈现相同尖峰时，优先把局部峰面积和峰顶
        # 集中程度一致的变化归入真实光谱结构。宇宙射线会额外增加局部面积，
        # 或把能量集中到极少数像素，因此仍可通过后续异常判定。
        if (
            not single_frame
            and target_peak_feature is not None
            and peer_peak_features is not None
            and _shared_peak_is_consistent(
                int(peak),
                target_peak_feature,
                peer_peak_features,
                global_sigma,
                display_span,
            )
        ):
            continue

        # 单像素候选必须同时非常突出且具有尖锐形貌。
        single_pixel_visible = (
            width == 1
            and peak_value >= max(1.8 * base_floor, 0.08 * display_span)
            and shape_visible
        )
        # 多像素候选允许依靠整体面积，但仍要求尖锐形貌；只有极端强异常可绕过形貌门槛。
        multi_pixel_visible = (
            width >= 2
            and peak_value >= base_floor
            and total >= 1.50 * base_floor
            and integrated_z >= max(7.0, 0.80 * float(sigma_threshold))
            and (shape_visible or extremely_visible)
        )
        broad_visible = (
            width >= 3
            and peak_value >= 0.90 * base_floor
            and total >= 2.0 * base_floor
            and integrated_z >= max(6.5, 0.70 * float(sigma_threshold))
            and (shape_visible or extremely_visible)
        )
        if single_pixel_visible or multi_pixel_visible or broad_visible:
            output[left:right + 1] = True
            accepted_regions.append((left, right))

    return _limit_group_width(output, expansion_excess, max_width)


def _detect_multi_frame(
    frames: np.ndarray,
    frame_index: int,
    sigma_threshold: float,
    kernel_size: int,
    max_width: int,
) -> np.ndarray:
    y = np.asarray(frames[frame_index], dtype=float)
    other_frames = np.delete(frames, frame_index, axis=0)
    raw_reference = np.nanmedian(other_frames, axis=0)

    # 先消除不同 frame 的整体强度与基线漂移。
    smooth_y = _moving_median(y, kernel_size)
    smooth_reference = _moving_median(raw_reference, kernel_size)
    scale, offset = _robust_affine_match(smooth_reference, smooth_y)
    expected = scale * raw_reference + offset

    # 对 expected 取 ±1 像素局部最大包络，允许非常小的波长/峰位漂移。
    # 这能显著减少宽谱峰上升沿、下降沿以及峰顶附近的误判。
    expected_upper = _moving_max(expected, radius=1)
    raw_difference = y - expected_upper

    # 去除非常缓慢的 frame 间差异，只留下局域正向异常用于“核心”判定。
    trend_kernel = _odd_kernel(max(31, kernel_size * 3))
    cross_excess = raw_difference - _moving_median(raw_difference, trend_kernel)
    global_sigma = _safe_noise_sigma(cross_excess, y)

    # 用一个较窄中值窗口评估局部尖锐形貌。正常宽谱峰即使幅度略有变化，
    # 在单调边沿上 sharp_excess 也接近零；窄宇宙射线则会明显突出。
    sharp_kernel = _odd_kernel(min(9, max(5, kernel_size // 2)))
    sharp_excess = y - _moving_median(y, sharp_kernel)

    # 多于两张 frame 时使用其余 frame 的逐点 MAD 保护天然波动较大的位置。
    if other_frames.shape[0] >= 2:
        expected_others = scale * other_frames + offset
        temporal_mad = 1.4826 * np.nanmedian(
            np.abs(expected_others - expected), axis=0
        )
    else:
        temporal_mad = np.zeros_like(y, dtype=float)
    point_noise = np.maximum(global_sigma, np.nan_to_num(temporal_mad, nan=0.0))
    point_noise = np.maximum(point_noise, 1e-12)
    display_span = _robust_display_span(expected, global_sigma)

    # 用相同的局部基线提取每张 Frame 的尖峰结构，供候选位置的跨 Frame
    # 峰面积和峰顶集中程度比较使用。该特征只参与检测，不参与修复数值。
    feature_kernel = _odd_kernel(max(9, kernel_size))
    target_peak_feature = np.maximum(
        y - _moving_median(y, feature_kernel), 0.0
    )
    peer_peak_features = np.asarray(
        [
            np.maximum(frame - _moving_median(frame, feature_kernel), 0.0)
            for frame in other_frames
        ],
        dtype=float,
    )

    # 扩展阶段使用未经大尺度去趋势的正向 frame-reference 差异，
    # 可保留宇宙射线较宽的电荷扩散肩部。
    expansion_excess = np.maximum(raw_difference, cross_excess)

    return _visible_cosmic_mask(
        cross_excess,
        expansion_excess,
        sharp_excess,
        point_noise,
        global_sigma,
        display_span,
        sigma_threshold,
        max_width,
        single_frame=False,
        target_peak_feature=target_peak_feature,
        peer_peak_features=peer_peak_features,
    )


def _detect_single_frame(
    y: np.ndarray,
    sigma_threshold: float,
    kernel_size: int,
    max_width: int,
) -> np.ndarray:
    """单 frame 无法帧间核验，因此采用更严格的可见尖峰判定。"""

    y = np.asarray(y, dtype=float)
    baseline = _moving_median(y, kernel_size)
    residual = y - baseline
    sigma = _safe_noise_sigma(residual, y)
    point_noise = np.full_like(y, max(sigma, 1e-12), dtype=float)
    display_span = _robust_display_span(baseline, sigma)
    sharp_kernel = _odd_kernel(min(9, max(5, kernel_size // 2)))
    sharp_excess = y - _moving_median(y, sharp_kernel)
    return _visible_cosmic_mask(
        residual,
        residual,
        sharp_excess,
        point_noise,
        sigma,
        display_span,
        max(float(sigma_threshold), 12.0),
        max_width,
        single_frame=True,
    )


def detect_cosmic_rays(
    frames: np.ndarray,
    sigma_threshold: float = DEFAULT_SIGMA_THRESHOLD,
    kernel_size: int = DEFAULT_KERNEL_SIZE,
    max_width: int = DEFAULT_MAX_WIDTH,
) -> np.ndarray:
    """返回与 ``frames`` 同形状的宇宙射线候选掩码。

    多 Frame 数据同时利用帧间参考、局部尖锐度、逐点波动和真实尖峰一致性；
    单 Frame 数据采用更严格的局部尖峰判定。
    """
    frames = np.asarray(frames, dtype=float)
    if frames.ndim != 2:
        raise ValueError("宇宙射线检测只接受 shape=(frame, point) 的二维数组")

    nframes, npoints = frames.shape
    masks = np.zeros_like(frames, dtype=bool)
    if nframes == 0 or npoints == 0:
        return masks

    kernel_size = _odd_kernel(kernel_size)
    max_width = max(1, int(max_width))
    sigma_threshold = max(2.0, float(sigma_threshold))

    for frame_index in range(nframes):
        if nframes > 1:
            masks[frame_index] = _detect_multi_frame(
                frames,
                frame_index,
                sigma_threshold,
                kernel_size,
                max_width,
            )
        else:
            masks[frame_index] = _detect_single_frame(
                frames[frame_index],
                sigma_threshold,
                kernel_size,
                max_width,
            )

    return masks


def correct_cosmic_rays(frames: np.ndarray, masks: np.ndarray) -> np.ndarray:
    frames = np.asarray(frames, dtype=float)
    masks = np.asarray(masks, dtype=bool)
    if frames.shape != masks.shape:
        raise ValueError("frames 与 masks 形状不一致")

    corrected = frames.copy()
    x = np.arange(frames.shape[1], dtype=float)
    for frame_index in range(frames.shape[0]):
        mask = masks[frame_index]
        if not np.any(mask):
            continue
        good = ~mask & np.isfinite(frames[frame_index])
        if np.count_nonzero(good) < 2:
            raise ValueError(f"Frame {frame_index + 1} 的有效点不足，无法插值")
        corrected[frame_index, mask] = np.interp(
            x[mask], x[good], frames[frame_index, good]
        )
    return corrected


def toggle_mask_point(mask: np.ndarray, point_index: int) -> np.ndarray:
    mask = np.asarray(mask, dtype=bool).copy()
    point_index = int(point_index)
    if 0 <= point_index < mask.size:
        mask[point_index] = not bool(mask[point_index])
    return mask
