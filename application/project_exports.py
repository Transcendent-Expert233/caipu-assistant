"""Publish project analysis exchange copies without registering new data assets."""

from utils.windows_paths import disk, resolved
from datetime import datetime
from pathlib import Path
import shutil

from app_info import APP_VERSION
from application.project_analysis import KINDS
from application.project_processing import STAGES
from infrastructure.project.files import ASSET_DIR, DATABASE_NAME, ProjectError, managed_path, write_json
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_files import REMOVED_DIR, WORKBOOK_DIR, WORK_DIR
from infrastructure.project.spectrum_repository import log
from utils.output_paths import unique_timestamped_output_dir

EXPORT_DIR = "导出"
EXPORT_MANIFEST = "export_manifest.json"
EXCHANGE_FILES = {
    "time_normalized": "时间归一化与帧平均结果.xlsx",
    "background_corrected": "背景扣除结果.xlsx",
    "smoothed": "光谱平滑与缩放结果.xlsx",
    "reference_normalized": "参考样品归一化结果.xlsx",
    "peak": "区间寻峰结果.xlsx",
}
PROFESSIONAL_FILES = {
    "ellipse": {"polarization_analysis_results.xlsx": "椭圆偏振分析结果.xlsx",
                "handedness_results.xlsx": "QWP旋性判断结果.xlsx"},
    "qwp": {"polarization_analysis_results.xlsx": "QWP旋性判断结果.xlsx",
            "handedness_results.xlsx": "QWP旋性明细.xlsx"},
    "chi2": {"sample_effective_chi2.xlsx": "有效χ²计算结果.xlsx"},
    "fit": {"fitting_results.xlsx": "非线性拟合结果.xlsx"},
}
EXPORT_LABELS = {**{key: value[0] for key, value in STAGES.items()},
                 **KINDS, "chi2": "有效χ²计算结果", "fit": "非线性拟合结果", "ellipse": "椭圆偏振分析结果"}
PLOT_EXPORTS = {"plot_image": "自由绘图图片", "plot_excel": "自由绘图数据", "plot_python": "Matplotlib绘图工程",
                "plot_multiple": "自由绘图组合导出"}
EXPORT_LABELS.update(PLOT_EXPORTS)
PROTECTED = {"Experiments", ASSET_DIR, "分析结果", WORKBOOK_DIR, REMOVED_DIR, WORK_DIR, "Backups"}


def is_analysis_export(path):
    return (disk(path / EXPORT_MANIFEST)).is_file() or (
        path.name == EXPORT_DIR and (disk(path.parent / DATABASE_NAME)).is_file()
    )


def export_parent(root, parent, *, mode):
    root = resolved(Path(root), strict=True)
    if mode == "default":
        folder = managed_path(root, EXPORT_DIR)
        disk(folder).mkdir(exist_ok=True)
        parent = folder
    path = resolved(Path(parent).expanduser(), strict=True)
    if not disk(path).is_dir():
        raise ProjectError("请选择用于保存导出结果的文件夹。")
    try:
        relative = path.relative_to(root)
    except ValueError:
        return path
    if relative.parts and (relative.parts[0].startswith(".") or
                           relative.parts[0].casefold() in {name.casefold() for name in PROTECTED}):
        raise ProjectError("此文件夹保存项目源数据。请选择“导出”或普通文件夹。")
    return path


def _new_directory(parent, stage):
    when = datetime.now()
    while True:
        destination = unique_timestamped_output_dir(parent, EXPORT_LABELS[stage], when=when)
        try:
            disk(destination).mkdir()
            return destination
        except FileExistsError:
            continue


def _explain_workbook(path, stage):
    from processing.excel_guide import explain
    explain(path, EXPORT_LABELS[stage], stage)


def _professional_sheet_description(name, stage):
    known = {"summary": "结果概要、通道或来源及报告单位",
             "oscillatorparameters": "振子的峰位、HWHM、Gaussian σ 和约束",
             "polarizationparameters": "各通道振幅和相位",
             "handedness": "±45° 旋性判断、均值和旋性指数",
             "fitinput": "参与计算的峰值及机械角、等效检偏角"}
    fallback = {"ellipse": "椭圆参数、峰值或用于绘图的角分布数据",
                "qwp": "参与旋性判断的峰数据和 ±45° 分组",
                "fit": "实验 χ²、拟合 χ²、残差和光谱坐标",
                "chi2": "各通道的有效 χ² 和光谱坐标"}
    return known.get(name.replace("_", "").casefold(), fallback[stage])


def export_processing(root, stage, mode, parent, function, args, output_index, plot_output=None, progress=None):
    # Open SQLite on the worker thread. The workspace holds the project lease.
    from application.project_service import ProjectService

    with ProjectService._open_locked(root, recover_files=False) as data:
        versions = [record.metadata.get("project_result_id") for record in args[0]]
        versions = list(dict.fromkeys(version for version in versions if version))
        steps = list(dict.fromkeys(data.processing._result_row(version)["step_id"] for version in versions))
        def build(output):
            worker_args = list(args)
            worker_args[output_index] = disk(output)
            from processing.figure_export import image_output
            code = bool(plot_output and plot_output[2])
            fmt = plot_output[3] if plot_output else None
            if code and not fmt:
                from inspect import signature
                index = list(signature(function).parameters).index("export_plots")
                worker_args[index] = True
            with image_output(fmt, code=code, write_images=not code or bool(fmt)) as packages:
                function(*worker_args, progress=progress)
            if plot_output and plot_output[2] and not packages:
                from application.project_plot_exports import append_plot_outputs
                append_plot_outputs(root, None, *plot_output[:3], None, output, progress)

        return _publish_export(data, stage, mode, parent, build, versions, steps,
                               {name: EXCHANGE_FILES[stage] for name in
                                ("processing_results.xlsx", "peak_search_results.xlsx")})


def export_professional(root, stage, mode, parent, versions, writer, progress=None):
    from application.project_service import ProjectService

    with ProjectService._open_locked(root, recover_files=False) as data:
        if not versions:
            raise ProjectError("请先完成分析或打开相应的历史结果。")
        for version in versions:
            data.analysis.result(version)
        return _publish_export(data, stage, mode, parent, lambda output: writer(disk(output), progress),
                               versions, [], PROFESSIONAL_FILES[stage])


def _publish_export(data, stage, mode, parent, writer, versions, steps, excel_names, *, manifest_fields=None):
    root = data.context.root
    output = None
    ok = False
    try:
        parent = export_parent(root, parent, mode=mode)
        output = _new_directory(parent, stage)
        if output.is_relative_to(resolved(root)) or stage in KINDS or stage in PLOT_EXPORTS:
            write_json(output / EXPORT_MANIFEST, {
                "artifact_type": "analysis_export", "project_uuid": data.context.project_uuid,
                "export_type": stage, "source_step_ids": steps, "source_result_versions": versions,
                "created_at": utc_now(), "app_version": APP_VERSION, "mode": mode,
                **(manifest_fields or {}),
            })
        writer(output)
        for generated in disk(output).rglob("*.xlsx"):
            _explain_workbook(generated, stage)
        for original, localized in excel_names.items():
            legacy = output / original
            if disk(legacy).is_file():
                disk(legacy).rename(disk(output / localized))
        images = output / "images"
        if disk(images).is_dir():
            disk(images).rename(disk(output / "图片"))
        ok = True
        return output
    except Exception:
        if output is not None:
            shutil.rmtree(disk(output, force=True), ignore_errors=True)
        raise
    finally:
        label = "默认位置" if mode == "default" else "指定位置"
        destination = str(output) if output is not None else str(parent)
        origin = (f"版本 {', '.join(versions)}" if stage in KINDS or stage in PLOT_EXPORTS
                  else f"步骤 {', '.join(steps)}")
        plot_id = (manifest_fields or {}).get("plot_id")
        if plot_id:
            origin += f" · 绘图 {plot_id}"
        with data._repository.transaction() as sql:
            log(sql, "export_analysis",
                f"{EXPORT_LABELS[stage]} · {label} · {'成功' if ok else '失败'} · "
                f"{destination} · {len(versions)} 个版本 · {origin}",
                entity_id=steps[0] if steps else None, category="export",
                level="INFO" if ok else "WARNING")
