"""Independent Matplotlib projects, figure images and numeric series exports."""

from utils.windows_paths import disk
from copy import deepcopy
from pathlib import Path
import shutil

import numpy as np
from openpyxl import Workbook

from app_info import APP_VERSION
from application.project_exports import _publish_export
from application.project_plots import paint_series
from infrastructure.project.files import ProjectError, write_json
from processing import plot_render


def portable_source(source):
    if source["kind"] != "external":
        return {key: value for key, value in source.items() if key != "path"}
    return {key: source[key] for key in ("kind", "series", "sha256")} | {"name": Path(source["path"]).name}


def _portable_spec(spec):
    copied = deepcopy(spec)
    for layer in copied["layers"]:
        layer["source"] = portable_source(layer["source"])
    return copied


def _write_python(output, spec, series):
    data = output / "数据"
    disk(data).mkdir()
    manifest = {"format_version": 1, "app_version": APP_VERSION, "spec": _portable_spec(spec), "layers": []}
    for index, layer in enumerate(series, 1):
        filename = f"图层_{index:03}.csv"
        np.savetxt(disk(data / filename), np.column_stack((layer["x"], layer["y"], layer["source_y"])) if layer.get("y_offset") or layer.get("normalization_factor") else np.column_stack((layer["x"], layer["y"])), delimiter=",",
                   header="x,y_display,y_source" if layer.get("y_offset") or layer.get("normalization_factor") else "x,y", comments="", fmt="%.17g", encoding="utf-8")
        manifest["layers"].append({**{key: val for key, val in layer.items() if key not in {"x", "y", "source", "source_y"}},
                                   "source": portable_source(layer["source"]), "data_file": f"数据/{filename}"})
    write_json(output / "plot_manifest.json", manifest)
    shutil.copyfile(disk(Path(plot_render.__file__).with_suffix(".py")), disk(output / "绘图代码.py"))
    disk(output / "使用说明.txt").write_text(
        "需要 Python 3.10 或以上，以及 NumPy 和 Matplotlib（3.6 或以上）。\n"
        "在可正常进入的目录，运行 python 绘图代码.py。默认将 PNG 写入绘图包目录。\n"
        "Windows 路径很深、终端无法进入时：把本脚本复制到较短路径，"
        "从较短的当前目录运行：python \"C:\\短路径\\绘图代码.py\" "
        "--package-dir \"D:\\实际路径\\绘图包目录\"。\n"
        "示例中的两条路径请换为你的脚本副本和原绘图包目录。也可用 --output 指定图片路径。\n"
        "可用 --format svg、--format pdf 或 --format tiff 更改图片格式。\n"
        "数据目录中的 CSV 是每个图层选定的 X/Y 数值。plot_manifest.json 可以调整坐标、图层和外观。\n"
        "整个文件夹可以一起移动，中文图中文字使用当前电脑可用的字体。\n", encoding="utf-8")


def _write_excel(output, series, spec=None):
    book = Workbook(write_only=True)
    guide = book.create_sheet("说明")
    guide.append(["图层数据", "每张工作表保留图层实际选择的 X/Y 数组、单位及来源"])
    guide.append(["工作表", "图层", "源类别", "对象/版本 ID", "系列", "X 字段", "X 单位", "Y 字段", "Y 单位", "显示"])
    from openpyxl.cell import WriteOnlyCell

    def text_row(sheet, values):
        cells = []
        for value in values:
            cell = WriteOnlyCell(sheet, value=value)
            if isinstance(value, str):
                cell.data_type = "s"
            cells.append(cell)
        sheet.append(cells)

    for index, layer in enumerate(series, 1):
        source = portable_source(layer["source"])
        title = f"图层_{index:03}"
        xf, yf = layer["x_field"], layer["y_field"]
        text_row(guide, [title, layer["label"], source["kind"], source.get("id", source.get("name", "")),
                         source["series"], xf["label"], xf["unit"], yf["label"], yf["unit"], bool(layer["visible"])])
        if source.get("scan"):
            scan = source["scan"]
            trace = book.create_sheet(f"角度来源_{index:03}")
            text_row(trace, ["源版本/工作簿", "峰记录定位", "自动机械角（°）", "使用机械角（°）", "绘图量", "角度解释", "方向","原始峰名称","原始区间下界 / cm⁻¹","原始区间上界 / cm⁻¹","实际检测峰位 / cm⁻¹","绘图峰组 ID","绘图峰组名"])
            for pos,(ref, auto, mechanical) in enumerate(zip(scan["sources"], scan["automatic"], scan["mechanical"])):
                pk=scan.get("original_peaks",[scan["peak"]]*len(scan["sources"]))[pos];g=scan.get("plot_peak_group") or {}
                import json
                text_row(trace, [ref.get("processing") or ref.get("workbook"), json.dumps(ref["locator"], ensure_ascii=False),
                                 auto, mechanical, scan["metric"], scan["settings"]["mode"],
                                 "逆时针" if scan["settings"]["ccw"] else "顺时针",*pk,(scan.get("detected_positions") or [None]*len(scan["sources"]))[pos],g.get("id"),g.get("name")])
        sheet = book.create_sheet(title)
        offset = layer.get("y_offset", 0)
        factor = layer.get("normalization_factor")
        if factor:
            source_unit = layer["source_y_field"]["unit"]
            text_row(sheet, [f"X · {xf['label']} ({xf['unit']})", f"源数据 Y ({source_unit})",
                             "归一化显示 Y（无量纲）", f"归一化因子 ({source_unit})"])
            rows = zip(layer["x"], layer["source_y"], layer["y"], [factor]*len(layer["y"]), strict=True)
        elif offset:
            text_row(sheet, [f"X · {xf['label']} ({xf['unit']})", f"源数据 Y ({yf['unit']})",
                             f"绘图显示 Y（含偏移） ({yf['unit']})", f"垂直偏移 ({yf['unit']})"])
            rows = zip(layer["x"], layer["source_y"], layer["y"], [offset]*len(layer["y"]), strict=True)
        else:
            text_row(sheet, [f"X · {xf['label']} ({xf['unit']})", f"Y · {yf['label']} ({yf['unit']})"])
            rows = zip(layer["x"], layer["y"], strict=True)
        for row in rows:
            sheet.append([float(value) if np.isfinite(value) else None for value in row])
    if spec and spec.get("annotations"):
        import json
        annotations = book.create_sheet("辅助线与标注")
        text_row(annotations, ["绘图设置（不属于实验数据）"])
        for item in spec["annotations"]:
            text_row(annotations, [json.dumps(item, ensure_ascii=False)])
    book.save(disk(output / "绘图数据.xlsx"))
    from processing.excel_guide import explain
    explain(output / "绘图数据.xlsx","自由绘图与来源追溯")


def append_plot_outputs(root, writer, requests, settings, python, image_format, output, progress=None):
    """Append independent numeric plot outputs to an existing export transaction."""
    from application.project_service import ProjectService
    from application.result_plot import result_plot

    if writer is not None:
        writer(output, progress)
    with ProjectService._open_locked(root, recover_files=False, refresh_spectra=False) as data:
        spec, datasets = result_plot(data, requests, source_labels=True, **settings)
    series, mixed = paint_series(spec, datasets)
    # This convenience export belongs to the processing/professional page,
    # not the free-plot editor. Keep its existing GUI-language image labels.
    for entry in series:
        for key in ("x_field", "y_field", "source_y_field"):
            if key in entry:
                entry[key].pop("plot_label", None)
    if mixed:
        raise ProjectError("所选图形的数据单位不同，请分别导出。")
    if python:
        _write_python(output, spec, series)
    if image_format:
        plot_render.save_image(spec, series, disk(output / f"当前数值图.{image_format}"), image_format)


def export_selection(spec, datasets, kind, image_format, data_scope):
    """Validate before prompting/saving. Project only the export view, never the saved plan."""
    kinds = (kind,) if isinstance(kind, str) else tuple(dict.fromkeys(kind))
    if not kinds:
        raise ProjectError("请至少勾选一种导出内容。")
    if any(option not in {"image", "excel", "python"} for option in kinds):
        raise ProjectError("请选择有效的导出内容。")
    if "image" in kinds and image_format not in plot_render.IMAGE_FORMATS:
        raise ProjectError("请选择有效的图片格式。")
    if data_scope not in {"visible", "all"}:
        raise ProjectError("请选择有效的图层范围。")
    if not any(layer["visible"] for layer in spec["layers"]):
        raise ProjectError("先添加或显示一个图层，再导出。")
    if len(spec["layers"]) != len(datasets):
        raise ProjectError("图层与数据不匹配，请重新载入绘图方案。")
    include_hidden = data_scope == "all" and any(k in kinds for k in ("excel", "python"))
    rows = [(layer, ds) for layer, ds in zip(spec["layers"], datasets)
            if include_hidden or layer["visible"]]
    if any(ds is None for _, ds in rows):
        raise ProjectError("所选范围有图层数据不可用，请检查来源或调整范围。")
    return kinds, {**spec, "layers": [layer for layer, _ in rows]}, [ds for _, ds in rows]


def export_plot(data, spec, datasets, kind, mode, parent, *, image_format="png", plan_id=None, data_scope="all"):
    kinds, spec, datasets = export_selection(spec, datasets, kind, image_format, data_scope)
    series, mixed = paint_series(spec, datasets)
    if mixed and not spec["settings"].get("mixed_units"):
        raise ProjectError("同一坐标轴包含不同物理量或单位，请先确认。")
    versions = []
    for layer in series:
        reference = layer["source"]
        if reference.get("scan"):
            versions.extend(ref["processing"] for ref in reference["scan"]["sources"] if ref.get("processing"))
        elif reference["kind"] not in {"spectrum", "workbook", "external"}:
            versions.append(reference["id"])
    versions = list(dict.fromkeys(versions))

    def writer(output):
        if "image" in kinds:
            plot_render.save_image(spec, series, disk(output / f"绘图结果.{image_format}"), image_format)
        if "excel" in kinds:
            _write_excel(output, series, spec)
        if "python" in kinds:
            _write_python(output, spec, series)

    stage = f"plot_{kinds[0]}" if len(kinds) == 1 else "plot_multiple"
    return _publish_export(data, stage, mode, parent, writer, versions, [], {},
                           manifest_fields={"plot_id": plan_id, "formats": list(kinds),
                                            "data_scope": data_scope if {"excel", "python"}.intersection(kinds) else "visible",
                                            "layers": [portable_source(layer["source"]) for layer in series]})
