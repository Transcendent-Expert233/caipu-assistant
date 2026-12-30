# -*- coding: utf-8 -*-

from __future__ import annotations

from processing.figure_export import images_enabled, save_figure
from app_info import APP_VERSION

import json
from collections import OrderedDict
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib
from matplotlib.figure import Figure

from processing.plot_export import _safe_image_name
from processing.plot_style import configure_matplotlib_chinese, wrap_spectrum_title
from processing.polarization_analysis import (
    ANALYSIS_METRIC_HALF_AREA,
    ANALYSIS_METRIC_PEAK_HEIGHT,
    PeakDatum,
    analysis_metric_label,
    analysis_metric_short_label,
    analysis_value_for_datum,
    compare_qwp_handedness,
    evaluate_fitted_intensity,
    fit_polarization_intensity,
    load_peak_results_excel,
    normalized_ellipse_xy,
)
from utils.acquisition_naming import sanitize_filename_component


def _mpl_text(value):
    return str(value).replace("cm⁻¹", r"cm$^{-1}$")


def load_peak_workbooks(paths, progress=None):
    loaded = []
    successful_paths = []
    errors = []
    total = len(paths)
    for index, value in enumerate(paths, start=1):
        path = Path(value)
        if progress:
            progress(index - 1, total, f"正在读取 {path.name}")
        try:
            rows = load_peak_results_excel(path)
            loaded.extend(rows)
            successful_paths.append(path)
        except Exception as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
    if progress:
        progress(total, total, "峰值 Excel 读取完成")
    return loaded, successful_paths, errors


from application.analysis_display import source_fields


def fit_selected_peak_data(
    selected_data,
    angle_mapping,
    measurement_mode,
    analysis_metric=ANALYSIS_METRIC_PEAK_HEIGHT,
    progress=None,
):
    groups: OrderedDict[tuple, list[PeakDatum]] = OrderedDict()
    for datum in selected_data:
        groups.setdefault(datum.peak_key, []).append(datum)

    results = []
    input_rows = []
    errors = []
    total = len(groups)
    metric_name = analysis_metric_short_label(analysis_metric)
    for group_index, (key, data) in enumerate(groups.items(), start=1):
        if progress:
            progress(group_index - 1, total, f"正在按{metric_name}拟合 {data[0].peak_label}")
        from processing.controller_identity import guard_curve
        guard_curve(data)
        mechanical = []
        analyzer = []
        values = []
        source_names = []
        missing_metric = 0
        for datum in data:
            if datum.source_key not in angle_mapping:
                continue
            value = analysis_value_for_datum(datum, analysis_metric)
            if value is None:
                missing_metric += 1
                continue
            mech, equiv = angle_mapping[datum.source_key]
            mechanical.append(mech)
            analyzer.append(equiv)
            values.append(value)
            source_names.append(datum.source_key)
            input_rows.append(
                {
                    **source_fields(datum),
                    "source_file": datum.source_file,
                    "display_name": datum.display_name,
                    "range_name": datum.range_name,
                    "ir_lower": datum.ir_lower,
                    "ir_upper": datum.ir_upper,
                    "mechanical_angle_deg": mech,
                    "equivalent_analyzer_angle_deg": equiv,
                    "peak_intensity": datum.peak_intensity,
                    "half_peak_area_ir_cm-1_intensity": datum.half_peak_area_ir,
                    "half_peak_area_sfg_nm_intensity": datum.half_peak_area_sfg,
                    "analysis_metric": analysis_metric,
                    "analysis_value": value,
                    "measurement_mode": measurement_mode,
                }
            )
        if missing_metric and analysis_metric == ANALYSIS_METRIC_HALF_AREA:
            errors.append(
                f"{data[0].peak_label}: 有 {missing_metric} 条数据没有有效半峰面积，已忽略；"
                "请确认区间寻峰时勾选了‘计算半峰面积（FWHM 区间）’。"
            )
        try:
            result = fit_polarization_intensity(
                analyzer,
                values,
                peak_key=key,
                peak_label=data[0].peak_label,
                mechanical_angles_deg=mechanical,
                source_count=len(set(source_names)),
                analysis_metric=analysis_metric,
            )
            results.append(result)
        except Exception as exc:
            errors.append(f"{data[0].peak_label}: {exc}")
    if progress:
        progress(total, total, "椭圆偏振拟合完成")
    return results, input_rows, errors


def calculate_handedness(
    plus,
    minus,
    confidence_threshold,
    use_threshold,
    analysis_metric=ANALYSIS_METRIC_PEAK_HEIGHT,
    progress=None,
):
    if progress:
        progress(0, 1, f"正在比较 QWP ±45° {analysis_metric_short_label(analysis_metric)}")
    from processing.controller_identity import guard_curve
    by_peak = {}
    for datum in [*plus,*minus]:
        by_peak.setdefault(datum.peak_key,[]).append(datum)
    for group in by_peak.values():
        guard_curve(group)
    results = compare_qwp_handedness(
        plus,
        minus,
        confidence_threshold=confidence_threshold,
        use_threshold=use_threshold,
        analysis_metric=analysis_metric,
    )
    if progress:
        progress(1, 1, "旋性判断完成")
    return results


def intensity_normalization_factor(result, fit_values=None):
    """返回绘图归一化因子。

    归一化因子取实验强度与当前拟合曲线的共同最大值，使两者共享同一 0–1 尺度。
    """

    values = []
    measured = np.asarray(result.intensities, dtype=float)
    finite_measured = measured[np.isfinite(measured)]
    if finite_measured.size:
        values.append(float(np.max(finite_measured)))
    if fit_values is None:
        fit_values = np.asarray([result.imax], dtype=float)
    else:
        fit_values = np.asarray(fit_values, dtype=float)
    finite_fit = fit_values[np.isfinite(fit_values)]
    if finite_fit.size:
        values.append(float(np.max(finite_fit)))
    factor = max(values) if values else 1.0
    if not np.isfinite(factor) or factor <= 0.0:
        return 1.0
    return float(factor)


def _scaled(values, factor, normalize):
    array = np.asarray(values, dtype=float)
    return array / float(factor) if normalize else array


def _fit_display_angles(result, minimum_points=721):
    """按该组实际输入的等效检偏角范围生成拟合曲线横坐标。

    拟合模型具有 180° 周期；绘图横坐标保留实验输入的连续等效角范围，
    因而可直接展示 0–360°、负角度或 HWP 扫描产生的更大角度区间。
    """

    measured = np.asarray(result.analyzer_angles_deg, dtype=float)
    finite = measured[np.isfinite(measured)]
    if finite.size == 0:
        return np.linspace(0.0, 180.0, int(minimum_points))
    lower = float(np.min(finite))
    upper = float(np.max(finite))
    if upper <= lower:
        upper = lower + 180.0
    # 约 0.25° 一个拟合点，同时设置最低点数，保证曲线平滑。
    count = max(int(minimum_points), int(np.ceil((upper - lower) * 4.0)) + 1)
    return np.linspace(lower, upper, count)


def _combined_fit_display_range(results):
    finite_groups = []
    for result in results:
        values = np.asarray(result.analyzer_angles_deg, dtype=float)
        values = values[np.isfinite(values)]
        if values.size:
            finite_groups.append(values)
    if not finite_groups:
        return 0.0, 180.0
    merged = np.concatenate(finite_groups)
    lower = float(np.min(merged))
    upper = float(np.max(merged))
    if upper <= lower:
        upper = lower + 180.0
    return lower, upper


def _cycle_color(index):
    colors = list(matplotlib.rcParams.get("axes.prop_cycle").by_key().get("color", []))
    if not colors:
        colors = ["C0"]
    return colors[int(index) % len(colors)]


def draw_polar(figure, result, normalize_intensity=True, fit_color=None):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111, projection="polar")
    measured_angle = np.deg2rad(np.mod(result.analyzer_angles_deg, 360.0))
    fit_angle_deg = np.linspace(0.0, 360.0, 721)
    fit_intensity = evaluate_fitted_intensity(result, fit_angle_deg)
    factor = intensity_normalization_factor(result, fit_intensity)
    ax.scatter(
        measured_angle,
        _scaled(result.intensities, factor, normalize_intensity),
        label=f"实验{analysis_metric_short_label(result.analysis_metric)}",
    )
    ax.plot(
        np.deg2rad(fit_angle_deg),
        _scaled(fit_intensity, factor, normalize_intensity),
        color=fit_color or _cycle_color(0),
        label="拟合",
    )
    ax.set_theta_zero_location("E")
    ax.set_theta_direction(1)
    ax.set_title(_mpl_text(result.peak_label), pad=18)
    if normalize_intensity:
        ax.set_rlabel_position(135)
    # 图例固定在坐标轴外侧，为谱线和散点保留完整绘图区。
    ax.legend(loc="upper left", bbox_to_anchor=(1.05, 1.03), borderaxespad=0.0)
    figure.subplots_adjust(left=0.08, right=0.77, top=0.88, bottom=0.08)


def draw_fit_curve(figure, result, normalize_intensity=True, fit_color=None):
    """绘制完整输入角度范围内的等效检偏角-强度拟合曲线。"""

    configure_matplotlib_chinese()
    ax = figure.add_subplot(111)
    dense_angle = _fit_display_angles(result)
    dense_fit = evaluate_fitted_intensity(result, dense_angle)
    factor = intensity_normalization_factor(result, dense_fit)
    measured_angle = np.asarray(result.analyzer_angles_deg, dtype=float)
    ax.scatter(
        measured_angle,
        _scaled(result.intensities, factor, normalize_intensity),
        label="实验数据",
    )
    ax.plot(
        dense_angle,
        _scaled(dense_fit, factor, normalize_intensity),
        color=fit_color or _cycle_color(0),
        label="拟合曲线",
    )
    ax.set_xlim(float(dense_angle[0]), float(dense_angle[-1]))
    ax.set_xlabel("等效检偏角 / °")
    ax.set_ylabel(
        "归一化分析量" if normalize_intensity else analysis_metric_label(result.analysis_metric)
    )
    ax.set_title(f"{_mpl_text(result.peak_label)}\n$R^2$ = {result.r_squared:.6f}")
    ax.grid(True, alpha=0.25)
    ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), borderaxespad=0.0)
    figure.subplots_adjust(left=0.12, right=0.77, top=0.84, bottom=0.14)


def draw_ellipse(figure, result, ellipse_color=None, axis_color=None):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111)
    x, y = normalized_ellipse_xy(result)
    if x.size:
        ax.plot(x, y, color=ellipse_color or _cycle_color(0), label="理论偏振椭圆")
        psi = np.deg2rad(result.long_axis_angle_deg)
        ax.plot(
            [-np.cos(psi), np.cos(psi)],
            [-np.sin(psi), np.sin(psi)],
            linestyle="--",
            linewidth=1.0,
            color=axis_color or _cycle_color(1),
            label="长轴方向",
        )
    else:
        ax.text(
            0.5,
            0.5,
            ("当前 Amin 无法用于绘制椭圆\n可勾选“强制 Amin=实测最小值”后重试"
             if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA
             else "当前 Imin 无法用于绘制椭圆\n可勾选“强制 Imin=实测最小值”后重试"),
            ha="center",
            va="center",
            transform=ax.transAxes,
        )
    ax.axhline(0.0, linewidth=0.8)
    ax.axvline(0.0, linewidth=0.8)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("s / x")
    ax.set_ylabel("p / y")
    ratio_text = (
        f"{result.axis_ratio_b_over_a:.4f}"
        if np.isfinite(result.axis_ratio_b_over_a)
        else "不可用"
    )
    ax.set_title(
        f"{_mpl_text(result.peak_label)}\n长轴角={result.long_axis_angle_deg:.3f}°, b/a={ratio_text}"
    )
    ax.set_xlim(-1.15, 1.15)
    ax.set_ylim(-1.15, 1.15)
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), borderaxespad=0.0)
    figure.subplots_adjust(left=0.12, right=0.76, top=0.84, bottom=0.12)


def handedness_arrow(result, handedness):
    """Return a short directed segment on the normalized s/x–p/y ellipse."""
    if handedness not in {"RCP / 右旋", "LCP / 左旋"}:
        return (), ()
    x, y = normalized_ellipse_xy(result)
    if len(x) < 90 or not np.isfinite(result.axis_ratio_b_over_a) or result.axis_ratio_b_over_a <= 1e-6:
        return (), ()
    start, stop = (85, 45) if handedness == "RCP / 右旋" else (45, 85)
    return (float(x[start]), float(x[stop])), (float(y[start]), float(y[stop]))


def draw_overlay_polar(figure, results, normalize_intensity=True, line_colors=None):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111, projection="polar")
    dense_angle = np.linspace(0.0, 360.0, 721)
    line_colors = line_colors or {}
    for result_index, result in enumerate(results):
        fit_values = evaluate_fitted_intensity(result, dense_angle)
        factor = intensity_normalization_factor(result, fit_values)
        line = ax.plot(
            np.deg2rad(dense_angle),
            _scaled(fit_values, factor, normalize_intensity),
            color=line_colors.get(tuple(result.peak_key), _cycle_color(result_index)),
            label=_mpl_text(result.peak_label),
        )[0]
        ax.scatter(
            np.deg2rad(np.mod(result.analyzer_angles_deg, 360.0)),
            _scaled(result.intensities, factor, normalize_intensity),
            s=18,
            color=line.get_color(),
        )
    ax.set_theta_zero_location("E")
    ax.set_theta_direction(1)
    metric_name = analysis_metric_short_label(results[0].analysis_metric) if results else "分析量"
    ax.set_title(f"多峰区间{metric_name}角分布重合图")
    legend_columns = 1 if len(results) <= 2 else 2
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.16),
        borderaxespad=0.0,
        ncol=legend_columns,
        fontsize=8,
    )
    figure.subplots_adjust(left=0.08, right=0.95, top=0.86, bottom=0.34)


def draw_overlay_fit(figure, results, normalize_intensity=True, line_colors=None):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111)
    lower, upper = _combined_fit_display_range(results)
    line_colors = line_colors or {}
    for result_index, result in enumerate(results):
        dense_angle = _fit_display_angles(result)
        fit_values = evaluate_fitted_intensity(result, dense_angle)
        factor = intensity_normalization_factor(result, fit_values)
        line = ax.plot(
            dense_angle,
            _scaled(fit_values, factor, normalize_intensity),
            color=line_colors.get(tuple(result.peak_key), _cycle_color(result_index)),
            label=f"{_mpl_text(result.peak_label)}  R²={result.r_squared:.4f}",
        )[0]
        ax.scatter(
            np.asarray(result.analyzer_angles_deg, dtype=float),
            _scaled(result.intensities, factor, normalize_intensity),
            s=18,
            color=line.get_color(),
        )
    ax.set_xlim(lower, upper)
    ax.set_xlabel("等效检偏角 / °")
    metric = results[0].analysis_metric if results else ANALYSIS_METRIC_PEAK_HEIGHT
    ax.set_ylabel("归一化分析量" if normalize_intensity else analysis_metric_label(metric))
    ax.set_title("多峰区间拟合曲线重合图")
    ax.grid(True, alpha=0.25)
    legend_columns = 1 if len(results) <= 2 else 2
    ax.legend(
        loc="upper center",
        bbox_to_anchor=(0.5, -0.18),
        borderaxespad=0.0,
        ncol=legend_columns,
        fontsize=8,
    )
    figure.subplots_adjust(left=0.14, right=0.97, top=0.86, bottom=0.34)


def draw_overlay_ellipse(figure, results, ellipse_colors=None, axis_colors=None):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111)
    plotted = 0
    ellipse_colors = ellipse_colors or {}
    axis_colors = axis_colors or {}
    for result_index, result in enumerate(results):
        x, y = normalized_ellipse_xy(result)
        if not x.size:
            continue
        line = ax.plot(
            x, y,
            color=ellipse_colors.get(tuple(result.peak_key), _cycle_color(2 * result_index)),
            label=_mpl_text(result.peak_label),
        )[0]
        psi = np.deg2rad(result.long_axis_angle_deg)
        ax.plot(
            [-np.cos(psi), np.cos(psi)],
            [-np.sin(psi), np.sin(psi)],
            linestyle="--",
            linewidth=0.8,
            color=axis_colors.get(tuple(result.peak_key), _cycle_color(2 * result_index + 1)),
        )
        plotted += 1
    if plotted == 0:
        ax.text(0.5, 0.5, "所选峰区间均没有可绘制的椭圆", ha="center", va="center", transform=ax.transAxes)
    ax.axhline(0.0, linewidth=0.8)
    ax.axvline(0.0, linewidth=0.8)
    ax.set_aspect("equal", adjustable="box")
    ax.set_xlabel("s / x")
    ax.set_ylabel("p / y")
    ax.set_xlim(-1.15, 1.15)
    ax.set_ylim(-1.15, 1.15)
    ax.set_title("多峰区间理论椭圆重合图")
    handles, labels = ax.get_legend_handles_labels()
    if handles:
        legend_columns = 1 if len(handles) <= 2 else 2
        ax.legend(
            loc="upper center",
            bbox_to_anchor=(0.5, -0.15),
            borderaxespad=0.0,
            ncol=legend_columns,
            fontsize=8,
        )
    figure.subplots_adjust(left=0.16, right=0.96, top=0.86, bottom=0.32)


def _handedness_rows(results, inputs=()):
    rows = []
    for result in results:
        from processing.controller_identity import summary_fields
        selected=[r for r in inputs if r.get("peak_label")==result.peak_label]
        row = {
            **summary_fields(selected), "peak_label": result.peak_label,
            "analysis_metric": result.analysis_metric,
            "plus_45_count": result.plus_count,
            "minus_45_count": result.minus_count,
            "plus_45_mean": result.plus_mean,
            "minus_45_mean": result.minus_mean,
            "chirality_index_C": result.chirality_index,
            "judgement": result.judgement,
        }
        if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA:
            row["A_plus_45"] = result.plus_mean
            row["A_minus_45"] = result.minus_mean
        else:
            row["I_plus_45"] = result.plus_mean
            row["I_minus_45"] = result.minus_mean
        rows.append(row)
    return rows


def export_polarization_excel(
    path,
    fit_results,
    fit_input_rows,
    handedness_results,
    qwp_rows,
    overlay_peak_keys=None,
):
    overlay_peak_keys = set(tuple(key) for key in (overlay_peak_keys or []))
    fit_rows = []
    polar_rows = []
    fit_curve_rows = []
    ellipse_rows = []
    overlay_rows = []
    from processing.controller_identity import MODEL,SERIAL,grouped_label,model
    for result in fit_results:
        inputs=[v for v in fit_input_rows if v.get("range_name")==result.peak_key[0] and v.get("ir_lower")==result.peak_key[1] and v.get("ir_upper")==result.peak_key[2]]
        provenance={MODEL:grouped_label(model(v) for v in inputs),SERIAL:" / ".join(sorted({str(v[SERIAL]) for v in inputs if v.get(SERIAL)}))}
        dense_angle_360 = np.linspace(0.0, 360.0, 721)
        dense_fit_360 = evaluate_fitted_intensity(result, dense_angle_360)
        factor = intensity_normalization_factor(result, dense_fit_360)
        fit_rows.append(
            {
                **provenance, "peak_label": result.peak_label,
                "analysis_metric": result.analysis_metric,
                "point_count": result.point_count,
                "source_count": result.source_count,
                "max_value": result.imax,
                "min_fit": result.imin_fit,
                "min_for_ellipse": result.imin_for_ellipse,
                "Imax": result.imax if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                "Imin_fit": result.imin_fit if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                "Imin_for_ellipse": result.imin_for_ellipse if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                "Amax": result.imax if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else np.nan,
                "Amin_fit": result.imin_fit if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else np.nan,
                "Amin_for_ellipse": result.imin_for_ellipse if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else np.nan,
                "force_min_to_data_min": bool(result.use_data_min_for_ellipse),
                "force_Imin_to_data_min": bool(result.use_data_min_for_ellipse) if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else False,
                "force_Amin_to_data_min": bool(result.use_data_min_for_ellipse) if result.analysis_metric == ANALYSIS_METRIC_HALF_AREA else False,
                "data_min": result.data_min,
                "axis_ratio_b_over_a": result.axis_ratio_b_over_a,
                "long_axis_angle_deg_from_s": result.long_axis_angle_deg,
                "R_squared": result.r_squared,
                "plot_normalization_factor": factor,
                "status": result.status,
            }
        )
        for angle, intensity in zip(dense_angle_360, dense_fit_360):
            polar_rows.append(
                {
                    **provenance, "peak_label": result.peak_label,
                    "equivalent_analyzer_angle_deg": angle,
                    "analysis_metric": result.analysis_metric,
                    "fitted_value": intensity,
                    "normalized_fitted_value": intensity / factor,
                    "fitted_intensity": intensity if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                    "normalized_fitted_intensity": intensity / factor if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                }
            )
        dense_angle_full = _fit_display_angles(result)
        dense_fit_full = evaluate_fitted_intensity(result, dense_angle_full)
        for angle, intensity in zip(dense_angle_full, dense_fit_full):
            fit_curve_rows.append(
                {
                    **provenance, "peak_label": result.peak_label,
                    "equivalent_analyzer_angle_deg": angle,
                    "analysis_metric": result.analysis_metric,
                    "fitted_value": intensity,
                    "normalized_fitted_value": intensity / factor,
                    "fitted_intensity": intensity if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                    "normalized_fitted_intensity": intensity / factor if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                    "R_squared": result.r_squared,
                }
            )
        x, y = normalized_ellipse_xy(result)
        for index, (x_value, y_value) in enumerate(zip(x, y)):
            ellipse_rows.append(
                {**provenance, "peak_label": result.peak_label, "point_index": index, "s_x": x_value, "p_y": y_value}
            )
        if tuple(result.peak_key) in overlay_peak_keys:
            measured_angles = np.asarray(result.analyzer_angles_deg, dtype=float)
            measured = np.asarray(result.intensities, dtype=float)
            for angle, intensity in zip(measured_angles, measured):
                overlay_rows.append(
                    {
                        **provenance, "peak_label": result.peak_label,
                        "data_type": "measured",
                        "equivalent_analyzer_angle_deg": angle,
                        "analysis_metric": result.analysis_metric,
                        "analysis_value": intensity,
                        "normalized_analysis_value": intensity / factor,
                        "intensity": intensity if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                        "normalized_intensity": intensity / factor if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                        "R_squared": result.r_squared,
                    }
                )
            for angle, intensity in zip(dense_angle_full, dense_fit_full):
                overlay_rows.append(
                    {
                        **provenance, "peak_label": result.peak_label,
                        "data_type": "fitted",
                        "equivalent_analyzer_angle_deg": angle,
                        "analysis_metric": result.analysis_metric,
                        "analysis_value": intensity,
                        "normalized_analysis_value": intensity / factor,
                        "intensity": intensity if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                        "normalized_intensity": intensity / factor if result.analysis_metric == ANALYSIS_METRIC_PEAK_HEIGHT else np.nan,
                        "R_squared": result.r_squared,
                    }
                )

    with pd.ExcelWriter(path, engine="openpyxl") as writer:
        app_metric = (fit_results[0].analysis_metric if fit_results else (handedness_results[0].analysis_metric if handedness_results else ANALYSIS_METRIC_PEAK_HEIGHT))
        pd.DataFrame([{"app_version": APP_VERSION, "analysis_metric": app_metric}]).to_excel(
            writer, sheet_name="AppInfo", index=False
        )
        pd.DataFrame(fit_rows).to_excel(writer, sheet_name="FitResults", index=False)
        pd.DataFrame(fit_input_rows).to_excel(writer, sheet_name="SelectedData", index=False)
        pd.DataFrame(polar_rows).to_excel(writer, sheet_name="PolarPlotData", index=False)
        pd.DataFrame(fit_curve_rows).to_excel(writer, sheet_name="FitCurveData", index=False)
        pd.DataFrame(ellipse_rows).to_excel(writer, sheet_name="EllipsePlotData", index=False)
        pd.DataFrame(overlay_rows).to_excel(writer, sheet_name="OverlayPlotData", index=False)
        pd.DataFrame(_handedness_rows(handedness_results,qwp_rows)).to_excel(
            writer, sheet_name="HandednessResults", index=False
        )
        pd.DataFrame(qwp_rows).to_excel(writer, sheet_name="QWPSelectedData", index=False)
    from processing.excel_guide import explain
    explain(path,"椭圆偏振与 QWP 旋性结果")


def draw_handedness_comparison(figure, handedness_results):
    configure_matplotlib_chinese()
    ax = figure.add_subplot(111)
    labels = [_mpl_text(result.peak_label) for result in handedness_results]
    x = np.arange(len(labels), dtype=float)
    width = 0.36
    plus = [result.plus_mean for result in handedness_results]
    minus = [result.minus_mean for result in handedness_results]
    ax.bar(x - width / 2, plus, width, label="QWP +45°")
    ax.bar(x + width / 2, minus, width, label="QWP -45°")
    ax.set_xticks(x)
    ax.set_xticklabels([wrap_spectrum_title(label, 18, 3) for label in labels])
    metric = handedness_results[0].analysis_metric if handedness_results else ANALYSIS_METRIC_PEAK_HEIGHT
    ax.set_ylabel(analysis_metric_label(metric))
    ax.set_title(f"QWP ±45° {analysis_metric_short_label(metric)}比较")
    ax.legend(loc="upper left", bbox_to_anchor=(1.02, 1.0), borderaxespad=0.0)
    figure.subplots_adjust(left=0.12, right=0.78, top=0.90, bottom=0.20)


def export_handedness_plot(path, handedness_results, figure_size=None):
    default_size = (max(6.5, len(handedness_results) * 1.6), 5.2)
    figure = Figure(figsize=default_size if figure_size is None else tuple(float(v) for v in figure_size))
    draw_handedness_comparison(figure, handedness_results)
    save_figure(figure, path, dpi=180)


def export_polarization_package(
    output,
    fit_results,
    fit_input_rows,
    handedness_results,
    qwp_rows,
    export_excel,
    export_polar,
    export_fit_curve,
    export_ellipse,
    export_handedness,
    export_overlay,
    overlay_peak_keys,
    normalize_intensity,
    measurement_mode,
    image_size=None,
    color_overrides=None,
    analysis_metric=ANALYSIS_METRIC_PEAK_HEIGHT,
    progress=None,*,legacy_links=None,
):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=True)
    selected_overlay = [result for result in fit_results if tuple(result.peak_key) in {tuple(k) for k in overlay_peak_keys}]
    color_overrides = color_overrides or {}

    def _colors(category):
        return color_overrides.get(category, {}) or {}

    def _color(category, result):
        return _colors(category).get(tuple(result.peak_key))

    def _figure_size(default):
        return default if image_size is None else tuple(float(v) for v in image_size)

    tasks = int(bool(export_excel))
    tasks += len(fit_results) * (
        int(bool(export_polar)) + int(bool(export_fit_curve)) + int(bool(export_ellipse))
    )
    if export_overlay and selected_overlay:
        tasks += 3
    tasks += int(bool(export_handedness and handedness_results)) + 1
    current = 0

    if export_excel:
        if progress:
            progress(current, tasks, "正在写入分析结果 Excel")
        export_polarization_excel(
            output / "polarization_analysis_results.xlsx",
            fit_results,
            fit_input_rows,
            handedness_results,
            qwp_rows,
            overlay_peak_keys=overlay_peak_keys,
        )
        current += 1

    image_dir = output / "images"
    if any((export_polar, export_fit_curve, export_ellipse, export_overlay, export_handedness and handedness_results)):
        image_dir.mkdir(parents=True, exist_ok=True)

    for index, result in enumerate(fit_results, start=1):
        base_name = sanitize_filename_component(result.peak_label, default=f"Peak_{index}", max_length=120)
        if export_polar:
            if progress:
                progress(current, tasks, f"正在导出{analysis_metric_short_label(result.analysis_metric)}极坐标图 {index}/{len(fit_results)}")
            figure = Figure(figsize=_figure_size((7.4, 5.4)))
            draw_polar(figure, result, normalize_intensity=normalize_intensity, fit_color=_color("polar_fit", result))
            polar_name = _safe_image_name(
                f"{index:02d}-{base_name}-polar", f"Peak_{index:02d}_polar", image_dir
            ) + ".png"
            save_figure(figure, image_dir / polar_name, dpi=180)
            current += 1
        if export_fit_curve:
            if progress:
                progress(current, tasks, f"正在导出拟合曲线图 {index}/{len(fit_results)}")
            figure = Figure(figsize=_figure_size((7.6, 5.2)))
            draw_fit_curve(figure, result, normalize_intensity=normalize_intensity, fit_color=_color("fit_curve", result))
            fit_name = _safe_image_name(
                f"{index:02d}-{base_name}-fit", f"Peak_{index:02d}_fit", image_dir
            ) + ".png"
            save_figure(figure, image_dir / fit_name, dpi=180)
            current += 1
        if export_ellipse:
            if progress:
                progress(current, tasks, f"正在导出理论椭圆图 {index}/{len(fit_results)}")
            figure = Figure(figsize=_figure_size((7.4, 5.4)))
            draw_ellipse(figure, result, ellipse_color=_color("ellipse", result), axis_color=_color("ellipse_axis", result))
            if legacy_links:
                judgement=legacy_links.get(result.peak_key);x,y=handedness_arrow(result,judgement)
                if x:figure.axes[0].annotate(judgement,xy=(x[-1],y[-1]),xytext=(x[0],y[0]),arrowprops={"arrowstyle":"->","color":"#245970"},color="#245970")
            ellipse_name = _safe_image_name(
                f"{index:02d}-{base_name}-ellipse", f"Peak_{index:02d}_ellipse", image_dir
            ) + ".png"
            save_figure(figure, image_dir / ellipse_name, dpi=180)
            current += 1

    if export_overlay and selected_overlay:
        if progress:
            progress(current, tasks, f"正在导出多峰{analysis_metric_short_label(analysis_metric)}角分布重合图")
        figure = Figure(figsize=_figure_size((9.4, 6.8)))
        draw_overlay_polar(figure, selected_overlay, normalize_intensity=normalize_intensity, line_colors=_colors("overlay_polar"))
        overlay_name = "overlay_polar_half_area.png" if analysis_metric == ANALYSIS_METRIC_HALF_AREA else "overlay_polar_intensity.png"
        save_figure(figure, image_dir / overlay_name, dpi=180)
        current += 1

        if progress:
            progress(current, tasks, "正在导出多峰拟合曲线重合图")
        figure = Figure(figsize=_figure_size((9.8, 6.8)))
        draw_overlay_fit(figure, selected_overlay, normalize_intensity=normalize_intensity, line_colors=_colors("overlay_fit"))
        save_figure(figure, image_dir / "overlay_fit_curves.png", dpi=180)
        current += 1

        if progress:
            progress(current, tasks, "正在导出多峰理论椭圆重合图")
        figure = Figure(figsize=_figure_size((9.4, 6.8)))
        draw_overlay_ellipse(figure, selected_overlay, ellipse_colors=_colors("overlay_ellipse"), axis_colors=_colors("overlay_ellipse_axis"))
        save_figure(figure, image_dir / "overlay_ellipses.png", dpi=180)
        current += 1

    if export_handedness and handedness_results:
        if progress:
            progress(current, tasks, "正在导出旋性比较结果")
        export_handedness_plot(
            image_dir / "handedness_comparison.png", handedness_results, figure_size=image_size
        )
        if not export_excel and images_enabled():
            handedness_frame = pd.DataFrame(_handedness_rows(handedness_results,qwp_rows))
            handedness_frame["app_version"] = APP_VERSION
            handedness_frame.to_excel(output / "handedness_results.xlsx", index=False)
            from processing.excel_guide import explain
            explain(output / "handedness_results.xlsx","独立 QWP 旋性判定")
        current += 1

    if progress:
        progress(current, tasks, "正在写入分析设置")
    settings = {
        "app_version": APP_VERSION,
        "measurement_mode": measurement_mode,
        "analysis_metric": analysis_metric,
        "normalize_intensity_plot": bool(normalize_intensity),
        "overlay_peak_keys": [list(key) for key in overlay_peak_keys],
        "angle_convention": "detector side looking toward source; CCW positive; s=x=0deg; p=y=+90deg",
        "fit_peak_count": len(fit_results),
        "handedness_peak_count": len(handedness_results),
        "export_image_size_inches": image_size,
        "export_curve_color_overrides": [
            {"plot": category, "peak_key": list(key), "color": color}
            for category, mapping in color_overrides.items()
            for key, color in mapping.items()
        ],
    }
    (output / "analysis_settings.json").write_text(
        json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    if progress:
        progress(tasks, tasks, "导出完成")
    return output
