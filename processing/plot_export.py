# -*- coding: utf-8 -*-

"""将当前一维光谱批量输出为 PNG，不改变 GUI 使用的 Matplotlib 后端。"""

from __future__ import annotations

from utils.windows_paths import disk, fit_stem, resolved, utf16_units
from processing.figure_export import save_figure
from pathlib import Path
import hashlib

import numpy as np
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

from processing.plot_style import configure_matplotlib_chinese, wrap_spectrum_title
from processing.axis_conversion import spectrum_display_axis, ir_wavenumber_to_sfg_wavelength


def _safe_image_name(
    text: str,
    default_name: str,
    output_folder: Path,
    extension: str = ".png",
) -> str:
    """生成适配 Windows 传统 MAX_PATH 的唯一图片文件名。

    可用文件名长度由输出目录的实际长度动态计算；发生截断时追加内容哈希，
    使完整路径保留安全余量并保持名称唯一。
    """

    import re

    original = str(text or "")
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", original).strip(" .")
    if not cleaned:
        cleaned = default_name

    # 235 字符预算为标准 Windows 路径策略保留目录与扩展名空间。
    folder_text = str(resolved(output_folder))
    available = 235 - utf16_units(folder_text) - 1 - utf16_units(extension)
    available = max(16, available)

    if utf16_units(cleaned) > available:
        digest = hashlib.sha1(original.encode("utf-8", errors="ignore")).hexdigest()[:8]
        suffix = f"__{digest}"
        cleaned = fit_stem(cleaned, suffix, available).rstrip(" ._-") + suffix

    # Windows 保留设备名增加前缀，使生成名称可直接写入文件系统。
    if cleaned.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
        cleaned = f"_{cleaned}"
    return cleaned or default_name


def record_plot_key(record) -> str:
    """Distinguish equal labels even when rows share the same managed workbook."""
    metadata = getattr(record, "metadata", {}) or {}
    key = f"{str(getattr(record, 'source_path', ''))}\0{str(getattr(record, 'display_name', ''))}"
    if "project_workbook_order" in metadata:
        return f"{key}\0{metadata['project_workbook_order']}"
    return key


def draw_peak_annotations(
    axis, record, x, y, points_for_record, x_axis_mode, color,
    *, default_nir=800.0, show_range_names=False,
):
    """以实际寻峰位置和半高交点绘制峰标记及积分面积。"""
    if not points_for_record:
        return
    ir_axis = np.asarray(record.ir_wavenumber_cm, dtype=float)
    finite_axis = np.isfinite(ir_axis) & np.isfinite(x) & np.isfinite(y)
    if np.count_nonzero(finite_axis) >= 2:
        ir_for_interp = ir_axis[finite_axis]
        display_for_interp = x[finite_axis]
        order_interp = np.argsort(ir_for_interp)
        ir_for_interp = ir_for_interp[order_interp]
        display_for_interp = display_for_interp[order_interp]
    else:
        ir_for_interp = np.asarray([], dtype=float)
        display_for_interp = np.asarray([], dtype=float)

    for point in points_for_record:
        point_ir = float(point["x"])
        point_x = point_ir
        if x_axis_mode == "wavelength_nm":
            if ir_for_interp.size >= 2:
                point_x = float(np.interp(point_ir, ir_for_interp, display_for_interp))
            else:
                nir = float((record.metadata or {}).get("nir_wavelength_nm") or default_nir)
                point_x = float(ir_wavenumber_to_sfg_wavelength(point_ir, nir))
        marker_style = {"color": "#b42318", "zorder": 4} if show_range_names else {}
        axis.scatter([point_x], [point["y"]], marker="o", s=24, **marker_style)
        axis.annotate(
            (f'{point.get("range_name", "")}  ' if show_range_names else '') + f'{point_x:.2f}',
            (point_x, point["y"]),
            xytext=(4, 5),
            textcoords="offset points",
            fontsize=8,
        )

        area = point.get("half_area") or {}
        left_ir = area.get("left_ir")
        right_ir = area.get("right_ir")
        required = [
            left_ir, right_ir, area.get("baseline_left_ir"), area.get("baseline_right_ir"),
            area.get("baseline_left_y"), area.get("baseline_right_y"), area.get("half_height_signal"),
        ]
        try:
            valid_area = all(np.isfinite(float(value)) for value in required)
        except Exception:
            valid_area = False
        if not valid_area:
            continue

        left_ir = float(left_ir)
        right_ir = float(right_ir)
        area_low, area_high = sorted((left_ir, right_ir))
        base_left_ir = float(area["baseline_left_ir"])
        base_right_ir = float(area["baseline_right_ir"])
        base_left_y = float(area["baseline_left_y"])
        base_right_y = float(area["baseline_right_y"])
        half_height = float(area["half_height_signal"])
        if base_right_ir == base_left_ir:
            continue

        area_mask = finite_axis & (ir_axis > area_low) & (ir_axis < area_high)
        ir_inside = ir_axis[area_mask]
        y_inside = y[area_mask]
        sort_inside = np.argsort(ir_inside)
        ir_inside = ir_inside[sort_inside]
        y_inside = y_inside[sort_inside]

        ir_segment = np.concatenate(([area_low], ir_inside, [area_high]))
        baseline_segment = base_left_y + (base_right_y - base_left_y) * (
            (ir_segment - base_left_ir) / (base_right_ir - base_left_ir)
        )
        # 左右边界正是半高交点，因此其实际强度 = 局部基线 + 半峰高。
        y_segment = np.concatenate((
            ([baseline_segment[0] + half_height]),
            y_inside,
            ([baseline_segment[-1] + half_height]),
        ))

        if x_axis_mode == "wavelength_nm":
            if ir_for_interp.size >= 2:
                display_segment = np.interp(ir_segment, ir_for_interp, display_for_interp)
            else:
                nir = float((record.metadata or {}).get("nir_wavelength_nm") or default_nir)
                display_segment = np.asarray(
                    ir_wavenumber_to_sfg_wavelength(ir_segment, nir), dtype=float
                )
        else:
            display_segment = ir_segment.copy()

        display_order = np.argsort(display_segment)
        display_segment = display_segment[display_order]
        y_segment = y_segment[display_order]
        baseline_segment = baseline_segment[display_order]
        fill_color = color
        axis.fill_between(
            display_segment, baseline_segment, y_segment,
            color=fill_color, alpha=0.22, linewidth=0.0,
        )

        if show_range_names:
            axis.plot(display_segment, baseline_segment, color=fill_color,
                      linestyle="--", linewidth=0.9)
        search_unit = str(area.get("search_unit") or "ir_wavenumber_cm")
        if search_unit in {"wavelength_nm", "sfg_wavelength_nm"}:
            area_value = area.get("area_wavelength")
            area_text = (
                f"A$_{{1/2}}$ = {float(area_value):.4g} Intensity·nm"
                if area_value is not None and np.isfinite(float(area_value)) else "A$_{1/2}$ = NaN"
            )
        else:
            area_value = area.get("area_ir")
            area_text = (
                f"A$_{{1/2}}$ = {float(area_value):.4g} Intensity·cm$^{{-1}}$"
                if area_value is not None and np.isfinite(float(area_value)) else "A$_{1/2}$ = NaN"
            )

        mid = len(display_segment) // 2
        label_x = float(display_segment[mid])
        label_y = float(y_segment[mid])
        axis.annotate(
            area_text,
            (label_x, label_y),
            xytext=(6, -18),
            textcoords="offset points",
            fontsize=8,
        )



def export_record_plots(
    records,
    output_folder,
    x_lower=None,
    x_upper=None,
    x_high_on_left=False,
    peak_points: dict[str, list[dict]] | None = None,
    figure_size: tuple[float, float] | None = None,
    x_axis_mode: str = "ir_wavenumber_cm",
    y_lower: float | None = None,
    y_upper: float | None = None,
):
    configure_matplotlib_chinese()
    output_folder = Path(output_folder)
    disk(output_folder).mkdir(parents=True, exist_ok=True)
    written = []
    used_filenames = set()

    for index, record in enumerate(records, start=1):
        y = record.spectrum_for_stage()
        if y is None:
            continue
        x = np.asarray(spectrum_display_axis(record, x_axis_mode), dtype=float)
        y = np.asarray(y, dtype=float)
        figsize = (8.2, 5.2) if figure_size is None else tuple(float(v) for v in figure_size)
        figure = Figure(figsize=figsize, dpi=150)
        FigureCanvasAgg(figure)
        axis = figure.add_subplot(111)
        spectrum_line, = axis.plot(x, y, linewidth=1.0)
        if x_axis_mode == "wavelength_nm":
            axis.set_xlabel("SFG Wavelength (nm)")
        else:
            axis.set_xlabel("IR Wavenumber (cm$^{-1}$)")
        axis.set_ylabel("Intensity")
        axis.set_title(wrap_spectrum_title(record.display_name, max_chars=34))
        axis.grid(True, alpha=0.25)
        if x_lower is not None and x_upper is not None:
            axis.set_xlim(float(x_lower), float(x_upper))
        if y_lower is not None and y_upper is not None:
            axis.set_ylim(float(y_lower), float(y_upper))
        if x_axis_mode != "wavelength_nm" and x_high_on_left:
            axis.invert_xaxis()

        points_for_record = (peak_points or {}).get(
            record_plot_key(record),
            (peak_points or {}).get(record.display_name, []),
        )
        draw_peak_annotations(
            axis, record, x, y, points_for_record, x_axis_mode, spectrum_line.get_color()
        )

        figure.tight_layout()
        base_name = _safe_image_name(
            record.display_name,
            f"spectrum_{index:03d}",
            output_folder,
            extension=".png",
        )
        name_key = base_name.casefold()
        if name_key in used_filenames:
            # Windows 文件名按大小写不敏感规则生成唯一名称。
            # 逐级递增后缀，直到获得唯一文件名。
            suffix_index = index
            while name_key in used_filenames:
                base_name = _safe_image_name(
                    f"{record.display_name}__{suffix_index:03d}",
                    f"spectrum_{suffix_index:03d}",
                    output_folder,
                    extension=".png",
                )
                name_key = base_name.casefold()
                suffix_index += 1
        used_filenames.add(name_key)
        filename = base_name + ".png"
        path = output_folder / filename
        path = save_figure(figure, path)
        figure.clear()
        written.append(path)
    return written
