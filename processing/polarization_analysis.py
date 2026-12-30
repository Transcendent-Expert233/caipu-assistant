# -*- coding: utf-8 -*-

"""椭圆偏振光分析的纯数据处理函数。

本模块不依赖 LightField、Kinesis、pythonnet 或 PySide6，可单独进行：
- 读取“区间寻峰”导出的 Excel；
- 机械角度到实际/等效检偏角的换算；
- I(alpha) 的线性最小二乘拟合；
- 理论椭圆数据生成；
- QWP ±45° 旋性比较。
"""

from __future__ import annotations

from utils.windows_paths import disk
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

import numpy as np
import pandas as pd

from processing.metadata_resolver import parse_filename_metadata


from processing.controller_identity import FIELDS as CONTROLLER_FIELDS
from processing.position_identity import FIELDS as POSITION_FIELDS
CONTROLLER_FIELDS=(*CONTROLLER_FIELDS,*POSITION_FIELDS)
PEAK_COLUMN_ALIASES = {**{k:(k,) for k in CONTROLLER_FIELDS},
    "peak_intensity_basis": ("peak_intensity_basis",),
    "target_normalization_seconds": ("target_normalization_seconds", "目标归一化时间（秒）"),
    "processing_stage": ("processing_stage", "处理阶段"),
    "file": ("file", "文件", "display_name", "source_name"),
    "source_file": ("source_file", "来源文件", "source_path"),
    "range_name": ("range_name", "范围名称", "peak_name", "峰区间"),
    "ir_lower": ("ir_lower", "IR 下限", "ir_lower_cm-1"),
    "ir_upper": ("ir_upper", "IR 上限", "ir_upper_cm-1"),
    "peak_ir_wavenumber_cm": (
        "peak_ir_wavenumber_cm",
        "峰位 / cm⁻¹",
        "peak_wavenumber_cm-1",
    ),
    "peak_sfg_wavelength_nm": (
        "peak_sfg_wavelength_nm",
        "SFG 波长 / nm",
        "peak_wavelength_nm",
    ),
    "peak_intensity": ("peak_intensity", "最高强度", "peak_value", "intensity"),
    "half_peak_area_ir": (
        "half_peak_area_ir_cm-1_intensity",
        "半峰面积(IR波数) / Intensity·cm⁻¹",
        "half_peak_area_ir",
    ),
    "half_peak_area_sfg": (
        "half_peak_area_sfg_nm_intensity",
        "半峰面积(SFG波长) / Intensity·nm",
        "half_peak_area_sfg",
    ),
    "target_angle_deg": ("target_angle_deg", "目标角度", "mechanical_angle_deg"),
    "actual_angle_deg": ("actual_angle_deg", "实际角度"),
    "waveplate_type": ("waveplate_type", "波片类型"),
    "experiment_type_number": ("experiment_type_number", "实验类型编号"),
    "background_type": ("background_type", "背景类型"),
    "position_series_role": ("position_series_role",),
    "experiment_type_name": ("experiment_type_name", "实验类型名称"),
    "channel": ("channel", "偏振通道"),
    "round_number": ("round_number", "轮次编号", "round"),
    "polarization": ("polarization", "偏振组合"),
    "sample": ("sample", "样品"),
    "nir_wavelength_nm": ("nir_wavelength_nm", "近红外波长 / nm"),
    "rotation_direction": ("rotation_direction", "旋转方向", "mechanical_direction"),
    "fixed_polarizer_angle_deg": (
        "fixed_polarizer_angle_deg",
        "固定偏振片角度",
        "analyzer_axis_deg",
        "polarizer_axis_deg",
    ),
    "hwp_fast_axis_relative_deg": (
        "hwp_fast_axis_relative_deg",
        "HWP快轴相对偏振片角度",
        "fast_axis_relative_analyzer_deg",
    ),
}


@dataclass
class PeakDatum:
    workbook_path: Path
    workbook_sheet: str
    source_file: str
    display_name: str
    range_name: str
    ir_lower: float | None
    ir_upper: float | None
    peak_ir_wavenumber_cm: float | None
    peak_sfg_wavelength_nm: float | None
    peak_intensity: float
    half_peak_area_ir: float | None = None
    half_peak_area_sfg: float | None = None
    mechanical_angle_deg: float | None = None
    waveplate_type: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    row_number: int = 0
    project_experiment: object = None

    @property
    def source_key(self) -> tuple[str, str]:
        version = self.metadata.get("project_peak_version")
        if version:
            return (version, self.display_name)
        reference = self.metadata.get("analysis_source") or {}
        if reference.get("workbook"):
            return (reference["workbook"], str(reference["locator"]["spectrum_group"]))
        return (str(self.workbook_path), self.source_file or self.display_name)

    @property
    def peak_key(self) -> tuple[str, float | None, float | None]:
        return (
            self.range_name,
            _rounded_or_none(self.ir_lower),
            _rounded_or_none(self.ir_upper),
        )

    @property
    def peak_label(self) -> str:
        if self.ir_lower is None or self.ir_upper is None:
            return self.range_name
        low = min(self.ir_lower, self.ir_upper)
        high = max(self.ir_lower, self.ir_upper)
        return f"{self.range_name} [{low:.3f}–{high:.3f} cm⁻¹]"


@dataclass
class PolarizationFitResult:
    peak_key: tuple[str, float | None, float | None]
    peak_label: str
    source_count: int
    point_count: int
    mechanical_angles_deg: np.ndarray
    analyzer_angles_deg: np.ndarray
    intensities: np.ndarray
    fitted_intensities: np.ndarray
    fit_a0: float
    fit_cos2: float
    fit_sin2: float
    imax: float
    imin_fit: float
    imin_for_ellipse: float
    data_min: float
    long_axis_angle_deg: float
    axis_ratio_b_over_a: float
    r_squared: float
    use_data_min_for_ellipse: bool = False
    status: str = ""
    analysis_metric: str = "peak_height"


@dataclass
class HandednessResult:
    peak_key: tuple[str, float | None, float | None]
    peak_label: str
    plus_count: int
    minus_count: int
    plus_mean: float
    minus_mean: float
    chirality_index: float
    judgement: str
    analysis_metric: str = "peak_height"




ANALYSIS_METRIC_PEAK_HEIGHT = "peak_height"
ANALYSIS_METRIC_HALF_AREA = "half_peak_area"


def analysis_metric_label(metric: str) -> str:
    return "半峰面积（FWHM，IR 波数域）" if metric == ANALYSIS_METRIC_HALF_AREA else "峰高"


def analysis_metric_short_label(metric: str) -> str:
    return "半峰面积" if metric == ANALYSIS_METRIC_HALF_AREA else "峰高"


def analysis_value_for_datum(datum: "PeakDatum", metric: str) -> float | None:
    value = datum.half_peak_area_ir if metric == ANALYSIS_METRIC_HALF_AREA else datum.peak_intensity
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if np.isfinite(value) else None


def _rounded_or_none(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    if not np.isfinite(value):
        return None
    return round(value, 6)




def _clean_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and np.isnan(value):
        return ""
    text = str(value).strip()
    return "" if text.lower() == "nan" else text

def _as_float(value) -> float | None:
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if np.isfinite(value) else None


def _find_column(columns: Iterable[str], logical_name: str) -> str | None:
    normalized = {str(column).strip(): column for column in columns}
    lowered = {str(column).strip().lower(): column for column in columns}
    for alias in PEAK_COLUMN_ALIASES.get(logical_name, (logical_name,)):
        if alias in normalized:
            return normalized[alias]
        if alias.lower() in lowered:
            return lowered[alias.lower()]
    return None


def _select_peak_sheet(path: Path, checkpoint=None) -> tuple[str, pd.DataFrame]:
    with disk(path).open("rb") as input_stream, pd.ExcelFile(input_stream) as workbook:
        best = None
        for sheet in workbook.sheet_names:
            if sheet == "说明":
                continue
            if checkpoint:
                checkpoint()
            frame = workbook.parse(sheet_name=sheet)
            intensity_col = _find_column(frame.columns, "peak_intensity")
            range_col = _find_column(frame.columns, "range_name")
            file_col = _find_column(frame.columns, "file")
            if intensity_col and range_col and file_col:
                return sheet, frame
            if best is None and intensity_col and range_col:
                best = (sheet, frame)
        if best is not None:
            return best
        raise ValueError(
            f"{path.name} 中没有找到区间寻峰结果表。需要至少包含 file、range_name、peak_intensity 列。"
        )


def load_peak_results_excel(path, *, checkpoint=None, logical_source=None) -> list[PeakDatum]:
    """读取区间寻峰结果 Excel，并补全偏振分析所需的角度与波片元数据。

    表格列中的元数据具有最高优先级；缺失项可由标准文件名解析结果补全。
    """

    path = Path(path)
    sheet, frame = _select_peak_sheet(path, checkpoint)
    return _peak_data_from_frame(Path(logical_source) if logical_source is not None else path, sheet, frame, checkpoint)


def peak_data_from_project_rows(path, rows):
    """Interpret in-project peak records with the same column and filename rules as Excel."""
    return _peak_data_from_frame(Path(path), "项目区间寻峰", pd.DataFrame(rows))


def _peak_data_from_frame(path, sheet, frame, checkpoint=None):
    columns = {
        key: _find_column(frame.columns, key)
        for key in PEAK_COLUMN_ALIASES
    }
    results: list[PeakDatum] = []

    for row_index, row in frame.iterrows():
        if checkpoint and row_index % 128 == 0:
            checkpoint()
        intensity = _as_float(row.get(columns["peak_intensity"])) if columns["peak_intensity"] else None
        if intensity is None:
            continue

        display_name = ""
        if columns["file"]:
            display_name = _clean_text(row.get(columns["file"], ""))
        source_file = ""
        if columns["source_file"]:
            source_file = _clean_text(row.get(columns["source_file"], ""))
        if not display_name:
            display_name = Path(source_file).name if source_file else f"Row {row_index + 2}"
        if not source_file:
            source_file = display_name

        filename_metadata = parse_filename_metadata(Path(display_name))
        if not filename_metadata and source_file:
            filename_metadata = parse_filename_metadata(Path(source_file))

        metadata: dict[str, Any] = {}
        for key in (
            "processing_stage", "peak_intensity_basis", "target_normalization_seconds",
            "experiment_type_number",
            "round_number",
            "polarization",
            "sample",
            "nir_wavelength_nm",
            "target_angle_deg",
            "actual_angle_deg",
            "actual_angle_source",
            "waveplate_type", *CONTROLLER_FIELDS,
            "rotation_direction",
            "fixed_polarizer_angle_deg",
            "hwp_fast_axis_relative_deg",
        ):
            column = columns.get(key)
            value = row.get(column) if column else None
            if isinstance(value, float) and np.isnan(value):
                value = None
            if value not in (None, ""):
                metadata[key] = value
            elif key in filename_metadata:
                metadata[key] = filename_metadata[key]

        from .position_identity import geometry,series_fields
        if geometry(metadata):
            # An Excel blank is not evidence of a non-background measurement.
            # A v1.2.8 authored role preserves explicit sample blanks.
            for key in ("background_type","position_series_role","experiment_type_name","channel"):
                col=columns.get(key);v=row.get(col) if col else None
                if not pd.isna(v) and v not in (None,""):metadata[key]=v
            sf=series_fields(metadata);metadata.update(sf)
            if sf["position_series_role"] in ("sample","reference") and "background_type" not in metadata:
                metadata["background_type"]=""
        actual = None if geometry(metadata) else _as_float(metadata.get("actual_angle_deg"))
        target = _as_float(metadata.get("target_angle_deg"))
        mechanical_angle = actual if actual is not None else target
        metadata["mechanical_angle_used_source"] = (
            "actual_angle_readback" if actual is not None else
            "target_angle_fallback" if target is not None else "missing"
        )
        waveplate_type = str(metadata.get("waveplate_type") or "").strip()

        range_name = (
            _clean_text(row.get(columns["range_name"], ""))
            if columns["range_name"]
            else "Peak"
        ) or "Peak"

        results.append(
            PeakDatum(
                workbook_path=path,
                workbook_sheet=sheet,
                source_file=source_file,
                display_name=display_name,
                range_name=range_name,
                ir_lower=_as_float(row.get(columns["ir_lower"])) if columns["ir_lower"] else None,
                ir_upper=_as_float(row.get(columns["ir_upper"])) if columns["ir_upper"] else None,
                peak_ir_wavenumber_cm=(
                    _as_float(row.get(columns["peak_ir_wavenumber_cm"]))
                    if columns["peak_ir_wavenumber_cm"]
                    else None
                ),
                peak_sfg_wavelength_nm=(
                    _as_float(row.get(columns["peak_sfg_wavelength_nm"]))
                    if columns["peak_sfg_wavelength_nm"]
                    else None
                ),
                peak_intensity=float(intensity),
                half_peak_area_ir=(
                    _as_float(row.get(columns["half_peak_area_ir"]))
                    if columns.get("half_peak_area_ir") else None
                ),
                half_peak_area_sfg=(
                    _as_float(row.get(columns["half_peak_area_sfg"]))
                    if columns.get("half_peak_area_sfg") else None
                ),
                mechanical_angle_deg=mechanical_angle,
                waveplate_type=waveplate_type,
                metadata=metadata,
                row_number=int(row_index) + 2,
            )
        )

    if not results:
        raise ValueError(f"{path.name} 中没有可用的有限峰强度数据。")
    return results


def analyzer_angle_from_polarizer_scan(
    mechanical_angle_deg,
    initial_mechanical_angle_deg,
    initial_analyzer_axis_deg,
    positive_mechanical_is_ccw=True,
):
    """把偏振片机械角转换为实际检偏角。

    initial_mechanical_angle_deg 不需要用户单独输入；它应取当前分析角度表的
    第一条机械角。用户只需设置“初始偏振片透光轴与 s 轴夹角”。
    机械角可以连续超过 360°，例如 150→510°。
    """

    sign = 1.0 if bool(positive_mechanical_is_ccw) else -1.0
    mechanical = np.asarray(mechanical_angle_deg, dtype=float)
    return (
        float(initial_analyzer_axis_deg)
        + sign * (mechanical - float(initial_mechanical_angle_deg))
    )


def analyzer_angle_from_hwp_scan(
    mechanical_angle_deg,
    initial_mechanical_angle_deg,
    fixed_analyzer_axis_deg,
    initial_fast_axis_relative_analyzer_deg,
    positive_mechanical_is_ccw=True,
):
    """将 HWP 机械角换算成等效线偏振片检偏角。

    用户只需设置：
    1) 固定偏振片透光轴与 s 轴夹角 beta；
    2) 扫描第一点时 HWP 快轴与偏振片透光轴夹角 delta0。

    扫描第一点机械角 theta0 直接取自角度表。
    phi = beta + delta0 + s(theta-theta0)，输入侧等效检偏角
    alpha_eq = 2phi-beta。机械角可连续超过 360°。
    """

    sign = 1.0 if bool(positive_mechanical_is_ccw) else -1.0
    mechanical = np.asarray(mechanical_angle_deg, dtype=float)
    beta = float(fixed_analyzer_axis_deg)
    delta = float(initial_fast_axis_relative_analyzer_deg)
    theta0 = float(initial_mechanical_angle_deg)
    return beta + 2.0 * delta + 2.0 * sign * (mechanical - theta0)


def normalize_analyzer_angle_deg(angle_deg):
    """线偏振片方向以 180° 为周期，统一映射到 [0, 180)。"""

    return np.mod(np.asarray(angle_deg, dtype=float), 180.0)


def fit_polarization_intensity(
    analyzer_angles_deg,
    intensities,
    peak_key=("Peak", None, None),
    peak_label="Peak",
    mechanical_angles_deg=None,
    source_count=None,
    analysis_metric=ANALYSIS_METRIC_PEAK_HEIGHT,
) -> PolarizationFitResult:
    """拟合 I(alpha)=A+B cos(2alpha)+C sin(2alpha)。

    该形式与 Imax cos²(alpha-psi)+Imin sin²(alpha-psi) 完全等价，
    通过线性最小二乘直接求解该线性参数模型。
    """

    angles = np.asarray(analyzer_angles_deg, dtype=float)
    intensity = np.asarray(intensities, dtype=float)
    valid = np.isfinite(angles) & np.isfinite(intensity)
    angles = angles[valid]
    intensity = intensity[valid]
    if mechanical_angles_deg is None:
        mechanical = angles.copy()
    else:
        mechanical = np.asarray(mechanical_angles_deg, dtype=float)[valid]

    if angles.size < 3:
        raise ValueError("每个峰区间至少需要 3 个有效角度数据点才能拟合。")
    if np.unique(np.round(normalize_analyzer_angle_deg(angles), 8)).size < 3:
        raise ValueError("每个峰区间至少需要 3 个不同的等效检偏角。")

    radians = np.deg2rad(angles)
    design = np.column_stack(
        [
            np.ones_like(radians),
            np.cos(2.0 * radians),
            np.sin(2.0 * radians),
        ]
    )
    coeff, *_ = np.linalg.lstsq(design, intensity, rcond=None)
    a0, bcos, csin = (float(value) for value in coeff)
    fitted = design @ coeff
    modulation = float(np.hypot(bcos, csin))
    imax = a0 + modulation
    imin_fit = a0 - modulation
    data_min = float(np.nanmin(intensity))

    # 椭圆参数默认使用线性拟合得到的 Imin；用户可针对具体峰区间
    # 显式选择“强制 Imin=实测最小值”。
    imin_for_ellipse = float(imin_fit)
    safe_imax = max(0.0, float(imax))
    if safe_imax > 0 and imin_for_ellipse >= 0.0:
        safe_imin = min(float(imin_for_ellipse), safe_imax)
        axis_ratio = float(np.sqrt(safe_imin / safe_imax))
    else:
        axis_ratio = float("nan")

    psi = 0.5 * np.rad2deg(np.arctan2(csin, bcos))
    psi = float(psi % 180.0)

    residual = intensity - fitted
    ss_res = float(np.sum(residual ** 2))
    ss_tot = float(np.sum((intensity - np.mean(intensity)) ** 2))
    r_squared = 1.0 - ss_res / ss_tot if ss_tot > 0 else 1.0

    symbol = "A" if analysis_metric == ANALYSIS_METRIC_HALF_AREA else "I"
    status_parts = []
    if imin_fit < 0:
        status_parts.append(f"拟合 {symbol}min<0，建议勾选“强制 {symbol}min=实测最小值”")
    if safe_imax <= 0:
        status_parts.append(f"{symbol}max≤0，无法得到有效椭圆轴比")
    elif imin_for_ellipse < 0:
        status_parts.append(f"当前 {symbol}min<0，未启用强制替换，因此暂不绘制椭圆")

    return PolarizationFitResult(
        peak_key=peak_key,
        peak_label=peak_label,
        source_count=int(source_count if source_count is not None else angles.size),
        point_count=int(angles.size),
        mechanical_angles_deg=mechanical,
        analyzer_angles_deg=angles,
        intensities=intensity,
        fitted_intensities=np.asarray(fitted, dtype=float),
        fit_a0=a0,
        fit_cos2=bcos,
        fit_sin2=csin,
        imax=float(imax),
        imin_fit=float(imin_fit),
        imin_for_ellipse=float(imin_for_ellipse),
        data_min=data_min,
        long_axis_angle_deg=psi,
        axis_ratio_b_over_a=axis_ratio,
        r_squared=float(r_squared),
        use_data_min_for_ellipse=False,
        status="；".join(status_parts),
        analysis_metric=str(analysis_metric),
    )


def set_imin_data_min_override(result: PolarizationFitResult, enabled: bool):
    """针对一个峰区间切换“椭圆 Imin 是否强制使用实测最小值”。

    只改变椭圆绘图参数，不改变最小二乘拟合得到的 Imax/Imin、长轴角和 R²。
    """

    result.use_data_min_for_ellipse = bool(enabled)
    result.imin_for_ellipse = float(result.data_min if enabled else result.imin_fit)

    safe_imax = max(0.0, float(result.imax))
    if safe_imax > 0.0 and result.imin_for_ellipse >= 0.0:
        safe_imin = min(float(result.imin_for_ellipse), safe_imax)
        result.axis_ratio_b_over_a = float(np.sqrt(safe_imin / safe_imax))
    else:
        result.axis_ratio_b_over_a = float("nan")

    symbol = "A" if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else "I"
    status_parts = []
    if result.imin_fit < 0.0:
        if enabled:
            status_parts.append(f"拟合 {symbol}min<0，已强制使用实测最小值绘制椭圆")
        else:
            status_parts.append(f"拟合 {symbol}min<0，建议勾选“强制 {symbol}min=实测最小值”")
    elif enabled:
        status_parts.append("已按用户设置强制使用实测最小值绘制椭圆")

    if safe_imax <= 0.0:
        status_parts.append(f"{symbol}max≤0，无法得到有效椭圆轴比")
    elif result.imin_for_ellipse < 0.0:
        status_parts.append(f"采用的 {symbol}min 仍<0，暂不绘制椭圆")

    result.status = "；".join(status_parts)
    return result


def evaluate_fitted_intensity(result: PolarizationFitResult, angles_deg):
    angles = np.asarray(angles_deg, dtype=float)
    radians = np.deg2rad(angles)
    return (
        result.fit_a0
        + result.fit_cos2 * np.cos(2.0 * radians)
        + result.fit_sin2 * np.sin(2.0 * radians)
    )


def normalized_ellipse_xy(result: PolarizationFitResult, point_count=721):
    """生成 s=x、p=y 坐标中的归一化理论椭圆。"""

    if not np.isfinite(result.axis_ratio_b_over_a):
        return np.array([]), np.array([])
    t = np.linspace(0.0, 2.0 * np.pi, int(point_count))
    a = 1.0
    b = float(np.clip(result.axis_ratio_b_over_a, 0.0, 1.0))
    u = a * np.cos(t)
    v = b * np.sin(t)
    psi = np.deg2rad(result.long_axis_angle_deg)
    x = u * np.cos(psi) - v * np.sin(psi)
    y = u * np.sin(psi) + v * np.cos(psi)
    return x, y


def compare_qwp_handedness(
    plus_data: list[PeakDatum],
    minus_data: list[PeakDatum],
    confidence_threshold=0.02,
    use_threshold=True,
    analysis_metric=ANALYSIS_METRIC_PEAK_HEIGHT,
) -> list[HandednessResult]:
    """根据 QWP 快轴相对固定偏振片透光轴 ±45° 的所选分析量比较旋性。

    所选分析量可以是峰高或 IR 波数域的 FWHM 半峰面积。采用项目统一约定：
    从探测器一侧迎着入射光看，顺时针为 RCP，逆时针为 LCP。
    对所选分析量 X 定义 C=(X(-45)-X(+45))/(X(-45)+X(+45))：
    C>0 -> RCP，C<0 -> LCP。启用阈值时 |C| 小于阈值判为不确定。
    """

    plus_groups: dict[tuple, list[float]] = {}
    minus_groups: dict[tuple, list[float]] = {}
    labels: dict[tuple, str] = {}
    for datum in plus_data:
        value = analysis_value_for_datum(datum, analysis_metric)
        if value is not None:
            plus_groups.setdefault(datum.peak_key, []).append(float(value))
        labels[datum.peak_key] = datum.peak_label
    for datum in minus_data:
        value = analysis_value_for_datum(datum, analysis_metric)
        if value is not None:
            minus_groups.setdefault(datum.peak_key, []).append(float(value))
        labels[datum.peak_key] = datum.peak_label

    results = []
    for key in sorted(set(plus_groups) & set(minus_groups), key=lambda item: str(item)):
        plus_values = np.asarray(plus_groups[key], dtype=float)
        minus_values = np.asarray(minus_groups[key], dtype=float)
        plus_values = plus_values[np.isfinite(plus_values)]
        minus_values = minus_values[np.isfinite(minus_values)]
        if plus_values.size == 0 or minus_values.size == 0:
            continue
        plus_mean = float(np.mean(plus_values))
        minus_mean = float(np.mean(minus_values))
        denominator = minus_mean + plus_mean
        if abs(denominator) <= np.finfo(float).eps:
            chirality = float("nan")
            judgement = "无法判断（强度和接近 0）"
        else:
            chirality = float((minus_mean - plus_mean) / denominator)
            threshold = abs(float(confidence_threshold)) if use_threshold else 0.0
            if use_threshold and abs(chirality) < threshold:
                judgement = "旋性不确定 / 接近线偏振"
            elif chirality > 0:
                judgement = "RCP / 右旋"
            elif chirality < 0:
                judgement = "LCP / 左旋"
            else:
                judgement = "旋性不确定"
        results.append(
            HandednessResult(
                peak_key=key,
                peak_label=labels.get(key, str(key[0])),
                plus_count=int(plus_values.size),
                minus_count=int(minus_values.size),
                plus_mean=plus_mean,
                minus_mean=minus_mean,
                chirality_index=chirality,
                judgement=judgement,
                analysis_metric=str(analysis_metric),
            )
        )
    return results
