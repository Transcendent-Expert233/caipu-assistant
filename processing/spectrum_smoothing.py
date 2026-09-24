# -*- coding: utf-8 -*-

"""光谱平滑算法。

所有算法保持输入数组长度一致，并按连续有限值区段独立处理，使 NaN 区域保持为数据分段边界
把原本无效的背景扣除边界重新“补”出数值。
"""

from __future__ import annotations

import numpy as np

try:
    from scipy.signal import savgol_filter as _scipy_savgol_filter
except Exception:  # pragma: no cover - 使用 NumPy 实现平滑所需运算
    _scipy_savgol_filter = None


SUPPORTED_METHODS = {"moving_average", "savitzky_golay", "fft"}


def _finite_segments(values: np.ndarray):
    finite = np.isfinite(values)
    if not np.any(finite):
        return
    indices = np.flatnonzero(finite)
    start = int(indices[0])
    previous = start
    for value in indices[1:]:
        value = int(value)
        if value != previous + 1:
            yield start, previous + 1
            start = value
        previous = value
    yield start, previous + 1


def _odd_window(window: int, length: int, minimum: int = 1) -> int:
    if length <= 0:
        return 0
    window = max(int(minimum), int(window))
    if window % 2 == 0:
        window += 1
    if window > length:
        window = length if length % 2 == 1 else length - 1
    return max(1, int(window))


def _moving_average_segment(values: np.ndarray, window: int) -> np.ndarray:
    length = int(values.size)
    if length <= 1:
        return values.copy()
    window = _odd_window(window, length)
    if window <= 1:
        return values.copy()
    half = window // 2
    padded = np.pad(values, (half, half), mode="edge")
    kernel = np.ones(window, dtype=float) / float(window)
    return np.convolve(padded, kernel, mode="valid")


def moving_average(values, window: int = 5) -> np.ndarray:
    """中心移动平均。偶数窗口自动提升为下一个可用奇数窗口。"""

    source = np.asarray(values, dtype=float)
    result = np.full(source.shape, np.nan, dtype=float)
    for start, end in _finite_segments(source):
        result[start:end] = _moving_average_segment(source[start:end], window)
    return result


def _savgol_numpy(values: np.ndarray, window: int, polyorder: int) -> np.ndarray:
    """纯 NumPy 的局部多项式最小二乘实现，作为 Savitzky-Golay 的环境适配方案。"""

    length = int(values.size)
    if length <= 2:
        return values.copy()
    window = _odd_window(window, length, minimum=3)
    polyorder = max(0, min(int(polyorder), window - 1))
    if window <= polyorder or window < 3:
        return values.copy()

    half = window // 2
    padded = np.pad(values, (half, half), mode="edge")
    local_x = np.arange(-half, half + 1, dtype=float)
    design = np.vander(local_x, N=polyorder + 1, increasing=True)
    # 在 x=0 处的拟合值等于多项式常数项，因此只需第一行伪逆权重。
    weights = np.linalg.pinv(design)[0]
    output = np.empty(length, dtype=float)
    for index in range(length):
        output[index] = float(np.dot(weights, padded[index:index + window]))
    return output


def savitzky_golay(values, window: int = 11, polyorder: int = 3) -> np.ndarray:
    """Savitzky-Golay 平滑。保持数组长度和 NaN 区域不变。"""

    source = np.asarray(values, dtype=float)
    result = np.full(source.shape, np.nan, dtype=float)
    for start, end in _finite_segments(source):
        segment = source[start:end]
        length = int(segment.size)
        if length <= 2:
            result[start:end] = segment
            continue
        effective_window = _odd_window(window, length, minimum=3)
        effective_polyorder = max(0, min(int(polyorder), effective_window - 1))
        if effective_window <= effective_polyorder or effective_window < 3:
            result[start:end] = segment
            continue
        if _scipy_savgol_filter is not None:
            result[start:end] = _scipy_savgol_filter(
                segment,
                window_length=effective_window,
                polyorder=effective_polyorder,
                mode="interp",
            )
        else:
            result[start:end] = _savgol_numpy(
                segment,
                effective_window,
                effective_polyorder,
            )
    return result


def _fft_segment(values: np.ndarray, cutoff_fraction: float, transition_fraction: float) -> np.ndarray:
    length = int(values.size)
    if length <= 3:
        return values.copy()

    cutoff = float(np.clip(cutoff_fraction, 0.001, 1.0))
    transition = float(np.clip(transition_fraction, 0.0, 1.0))
    if cutoff >= 0.999999:
        return values.copy()

    # 对称延拓可显著减轻非周期谱线在两端直接 FFT 截断造成的振铃。
    reflected = np.concatenate((values[1:][::-1], values, values[-2::-1]))
    spectrum = np.fft.rfft(reflected)
    normalized_frequency = np.linspace(0.0, 1.0, spectrum.size)

    weights = np.ones_like(normalized_frequency)
    if transition <= 0.0:
        weights[normalized_frequency > cutoff] = 0.0
    else:
        stop = min(1.0, cutoff + transition)
        weights[normalized_frequency >= stop] = 0.0
        middle = (normalized_frequency > cutoff) & (normalized_frequency < stop)
        if np.any(middle):
            phase = (normalized_frequency[middle] - cutoff) / max(stop - cutoff, np.finfo(float).eps)
            weights[middle] = 0.5 * (1.0 + np.cos(np.pi * phase))

    filtered = np.fft.irfft(spectrum * weights, n=reflected.size)
    offset = length - 1
    return np.asarray(filtered[offset:offset + length], dtype=float)


def fft_lowpass(values, cutoff_fraction: float = 0.10, transition_fraction: float = 0.05) -> np.ndarray:
    """FFT 低通平滑。

    cutoff_fraction 与 transition_fraction 均以 Nyquist 频率为 1.0 归一化。
    """

    source = np.asarray(values, dtype=float)
    result = np.full(source.shape, np.nan, dtype=float)
    for start, end in _finite_segments(source):
        result[start:end] = _fft_segment(
            source[start:end],
            cutoff_fraction,
            transition_fraction,
        )
    return result


def smooth_spectrum(values, method: str, **parameters) -> tuple[np.ndarray, dict]:
    """统一平滑入口，返回 ``(结果, 实际采用参数)``。"""

    method = str(method).strip().lower()
    if method not in SUPPORTED_METHODS:
        raise ValueError(f"不支持的平滑方法：{method}")

    if method == "moving_average":
        window = int(parameters.get("window", 5))
        if window < 1:
            raise ValueError("移动平均窗口必须至少为 1 个点。")
        result = moving_average(values, window=window)
        return result, {"method": method, "window": window}

    if method == "savitzky_golay":
        window = int(parameters.get("window", 11))
        polyorder = int(parameters.get("polyorder", 3))
        if window < 3:
            raise ValueError("Savitzky-Golay 窗口必须至少为 3 个点。")
        if polyorder < 0:
            raise ValueError("Savitzky-Golay 多项式阶数不能小于 0。")
        if polyorder >= window:
            raise ValueError("Savitzky-Golay 多项式阶数必须小于窗口点数。")
        result = savitzky_golay(values, window=window, polyorder=polyorder)
        return result, {
            "method": method,
            "window": window,
            "polyorder": polyorder,
        }

    cutoff_percent = float(parameters.get("cutoff_percent", 10.0))
    transition_percent = float(parameters.get("transition_percent", 5.0))
    if not (0.1 <= cutoff_percent <= 100.0):
        raise ValueError("FFT 保留低频比例必须在 0.1%–100% 之间。")
    if not (0.0 <= transition_percent <= 100.0):
        raise ValueError("FFT 过渡宽度必须在 0%–100% 之间。")
    result = fft_lowpass(
        values,
        cutoff_fraction=cutoff_percent / 100.0,
        transition_fraction=transition_percent / 100.0,
    )
    return result, {
        "method": method,
        "cutoff_percent": cutoff_percent,
        "transition_percent": transition_percent,
    }
