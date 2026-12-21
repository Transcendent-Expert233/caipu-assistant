# -*- coding: utf-8 -*-

"""一维光谱宇宙射线检测与插值修复。

多 Frame 检测以同一 SPE 内其余 Frame 的稳健参考为基础，联合判断帧间异常、
局部尖锐度和整张谱中的可见性。真实尖峰在多个 Frame 中重复出现时，算法还会
比较候选附近的局部峰面积与峰顶集中程度，识别由正常峰高变化或轻微峰位漂移
产生的差异。对于其余显著候选，用候选区外的两侧峰肩拟合各参照帧，
只有多数参照帧能独立预测候选区的形状时才补充保护真实峰。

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


def _peak_explained_by_shoulders(
    target: np.ndarray,
    peers: np.ndarray,
    left: int,
    right: int,
    noise: float,
) -> bool:
    """只用候选区以外的双侧数据拟合峰形，再检验留出的候选区。"""

    if len(peers) < 2:
        return False

    # 每侧取最多八个像素，以局部峰形估计强度比例、基线和亚像素位移。
    # 缺少任一侧的信息时沿用原判定。两端留一像素供位移插值。
    start = max(1, left - 8)
    stop = min(target.size - 1, right + 9)
    if left - start < 3 or stop - right - 1 < 3:
        return False
    indices = np.arange(start, stop)
    candidate = (indices >= left) & (indices <= right)
    values = target[indices]
    if not np.all(np.isfinite(values)):
        return False

    shoulder_noise = noise
    # 强谱峰的计数波动可能远大于整帧暗背景噪声。用其他帧同一局部区域
    # 的帧间差异估计波动，目标候选自身不参与估计。
    peer_window = peers[:, indices]
    valid_peers = peer_window[np.all(np.isfinite(peer_window), axis=1)]
    if len(valid_peers) >= 3:
        median_profile = np.median(valid_peers, axis=0)
        shoulder_level = max(median_profile[0], median_profile[-1])
        prominence = np.max(median_profile[candidate]) - shoulder_level
        if prominence >= 8 * noise:
            row, col = np.triu_indices(len(valid_peers), k=1)
            differences = np.abs(valid_peers[row] - valid_peers[col])
            local_noise = 1.4826 * np.median(differences) / np.sqrt(2.0)
            noise = max(noise, min(local_noise, 0.025 * prominence))

    # 两侧都要有可辨认的坡度信息。平基线上孤立的尖峰不能靠外推否决。
    if min(np.ptp(target[start:left]), np.ptp(target[right + 1:stop])) < 8 * shoulder_noise:
        return False

    observed = values[~candidate]
    observed_mean = np.mean(observed)
    centered_observed = observed - observed_mean
    support = 0
    required = len(peers) // 2 + 1
    for peer in peers:
        peer_indices = np.arange(start - 1, stop + 1)
        peer_values = peer[peer_indices]
        if not np.all(np.isfinite(peer_values)):
            continue
        best_error = np.inf
        best_prediction = None
        for shift in np.linspace(-1.0, 1.0, 17):
            profile = np.interp(indices - shift, peer_indices, peer_values)
            fit = profile[~candidate]
            fit_mean = np.mean(fit)
            centered_fit = fit - fit_mean
            variance = np.dot(centered_fit, centered_fit)
            if variance <= 0:
                continue
            scale = np.dot(centered_fit, centered_observed) / variance
            if not 0.2 <= scale <= 5.0:
                continue
            error = np.sqrt(np.mean((centered_observed - scale * centered_fit) ** 2))
            if error < best_error:
                best_error = error
                best_prediction = observed_mean + scale * (profile - fit_mean)

        if (
            best_prediction is not None
            and best_error <= 3 * noise
            and np.all(np.abs(values[candidate] - best_prediction[candidate]) <= 5 * noise)
        ):
            support += 1
            if support >= required:
                return True
    return False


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
    target_frame: np.ndarray | None = None,
    peer_frames: np.ndarray | None = None,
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

    resolved_regions: list[tuple[int, int]] = []
    for peak in _candidate_peak_indices(excess):
        if any(start <= peak <= end for start, end in resolved_regions):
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
            if (
                target_frame is not None
                and peer_frames is not None
                and _peak_explained_by_shoulders(
                    target_frame, peer_frames, left, right, global_sigma
                )
            ):
                # 候选区整体已通过独立检验，跳过其中的次级极大值。
                resolved_regions.append((left, right))
                continue
            output[left:right + 1] = True
            resolved_regions.append((left, right))

    return _limit_group_width(output, expansion_excess, max_width)


def _verify_peak_candidates(
    mask: np.ndarray,
    target: np.ndarray,
    peers: np.ndarray,
    reference: np.ndarray,
    global_sigma: float,
    sigma_threshold: float,
) -> np.ndarray:
    """在有跨帧共同峰证据时，用局部波动确认正向尖刺并收窄强异常边界。"""

    if len(peers) < 3:
        return mask

    for left, right in _group_bounds(mask):
        start = max(0, left - 12)
        stop = min(target.size, right + 13)
        if left - start < 4 or stop - right - 1 < 4:
            continue

        local_reference = reference[start:stop]
        local_peers = peers[:, start:stop]
        valid_peers = local_peers[np.all(np.isfinite(local_peers), axis=1)]
        if len(valid_peers) < 3 or not np.all(np.isfinite(local_reference)):
            continue

        peak = start + int(np.argmax(local_reference))
        if peak < left - 4 or peak > right + 4:
            continue
        shoulder = max(np.median(local_reference[:3]), np.median(local_reference[-3:]))
        prominence = reference[peak] - shoulder

        row, col = np.triu_indices(len(valid_peers), k=1)
        differences = np.abs(valid_peers[row] - valid_peers[col])
        noise = max(global_sigma, 1.4826 * np.median(differences) / np.sqrt(2.0))
        if prominence <= 8 * noise:
            continue

        # 用未标记的双侧区间估计偏移。只有目标帧在候选内部显著高出
        # 同一像素上的帧间参考时，才保留该段自动标记。
        window_mask = mask[start:stop]
        difference = target[start:stop] - local_reference
        flank = difference[~window_mask & np.isfinite(difference)]
        if flank.size < 8:
            continue
        excess = difference[left - start:right - start + 1] - np.median(flank)
        if not np.all(np.isfinite(excess)):
            continue

        core_floor = max(4.0, 0.6 * sigma_threshold) * noise
        if np.max(excess) < core_floor:
            mask[left:right + 1] = False
            continue

        # 只收窄高置信候选的外侧边界，保留核心之间的连续电荷扩散区。
        if np.max(excess) >= 2 * core_floor:
            support = np.flatnonzero(excess >= 2 * noise)
            mask[left:left + support[0]] = False
            mask[left + support[-1] + 1:right + 1] = False

    return mask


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

    mask = _visible_cosmic_mask(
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
        target_frame=y,
        peer_frames=other_frames,
    )
    return _verify_peak_candidates(
        mask, y, other_frames, raw_reference, global_sigma, sigma_threshold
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


PEAK_REVIEW_REASON = "待去除点靠近谱峰，请对照其他帧检查峰形"


def cosmic_review_reasons(frames: np.ndarray, masks: np.ndarray) -> dict[str, str]:
    """为已有自动掩码安排核验顺序，键为零基帧号，掩码保持只读。"""
    reasons = {}
    for index in np.flatnonzero(np.any(masks, axis=1)):
        peers = np.delete(frames, index, axis=0)
        if not len(peers) or not np.isfinite(frames[index]).all() or not np.isfinite(peers).all():
            reasons[str(index)] = "请根据当前光谱确认待去除点"
            continue
        ref = np.median(peers, axis=0)
        smooth = _moving_median(ref, 3)
        span = np.ptp(ref)
        delta = frames[index] - ref
        mask = masks[index]
        if np.count_nonzero(~mask) < 2:
            reasons[str(index)] = "可用于修复的点较少，请检查曲线或弃用此帧"
            continue
        preview = correct_cosmic_rays(frames[index:index+1], masks[index:index+1])[0]
        flags = []
        for left, right in _group_bounds(mask):
            lo, hi = max(0, left - 15), min(ref.size, right + 16)
            local = smooth[lo:hi]
            noise = max(1e-12, robust_sigma((ref - smooth)[lo:hi]))
            floor = max(5 * noise, 0.02 * span)
            # 参照谱在候选附近有凸起，或跨候选区有显著斜率。
            inner = smooth[max(0, left-2):min(ref.size, right+3)]
            prominence = np.max(inner) - max(np.median(local[:3]), np.median(local[-3:]))
            if prominence > floor or np.ptp(inner) > max(floor, 0.05 * span):
                flags.append(PEAK_REVIEW_REASON)
            neighbors = np.arange(max(0, left-5), min(ref.size, right+6))
            neighbors = neighbors[~mask[neighbors]]
            usable = ~mask[lo:hi]
            if not np.any(usable):
                flags.append("请检查这一段曲线是否适合修复")
                continue
            baseline = np.median(delta[lo:hi][usable])
            if len(peers) >= 2:
                # 同像素参照帧差分，避免候选帧残留和背景斜率抬高门槛。
                pair_differences = np.diff(peers[:, lo:hi], axis=0)
                spread = 1.4826 * np.median(np.abs(pair_differences)) / np.sqrt(2)
            else:
                spread = robust_sigma(delta[lo:hi][usable])
            limit = max(floor, 5 * spread)
            repaired_excess = preview[left:right+1] - ref[left:right+1] - baseline
            if np.any(delta[neighbors] - baseline > limit) or np.any(repaired_excess > limit):
                flags.append("去除后附近仍有小尖点，请检查两侧")
            if left == 0 or right == ref.size - 1:
                flags.append("待去除点在光谱端部，请检查边缘曲线")
        if flags:
            reasons[str(index)] = "；".join(dict.fromkeys(flags))
    return reasons
