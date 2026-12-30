"""Pass catalog object IDs to the existing project workspaces."""

import stat

from PySide6.QtCore import QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QMessageBox,QInputDialog

from application.project_catalog import PLOT_KINDS
from application.project_service import ProjectService
from gui.spectrum_analysis.analysis_worker import has_running_analysis_tasks
from infrastructure.project.files import ProjectError, file_info, managed_path
from utils.windows_paths import logical, problem


def _registered_inputs(root, ids):
    with ProjectService.open_active(root) as data:
        return data.spectra.analysis_inputs(ids, refresh=False)


def dispatch_catalog_action(workspace, action, rows):
    if not rows:
        return
    if workspace.data_job_busy() or has_running_analysis_tasks():
        QMessageBox.information(workspace, "项目正在处理", "请等待当前任务结束。")
        return
    try:
        _dispatch(workspace, action, rows)
    except (OSError, ProjectError, ValueError) as exc:
        QMessageBox.warning(workspace, "打开项目数据", str(exc))


def _dispatch(workspace, action, rows):
    data = workspace.data
    current = rows[0]
    kind, identifier = current["kind"], current["id"]

    def page(key):
        workspace.navigate(key)
        return workspace.pages[key]

    if action == "folder":
        path = managed_path(data.context.root, current["path"])
        try:
            is_directory = stat.S_ISDIR(file_info(path).st_mode)
        except FileNotFoundError:
            is_directory = False  # still allow locating the parent of a missing record
        folder = logical(path if is_directory else path.parent)
        try:
            if not stat.S_ISDIR(file_info(folder).st_mode):
                raise NotADirectoryError(str(folder))
        except OSError as exc:
            raise ProjectError(problem("找不到或无法读取数据目录", folder, exc)) from exc
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
            raise ProjectError(f"目录可访问，但系统文件管理器未能打开：{folder}\n"
                               "可复制以上完整路径；若系统不支持此深度，请从较短的父目录导航。")
        return
    if action == "plot" or (action == "open" and kind == "spectrum"):
        selected = [item for item in rows if item["kind"] in PLOT_KINDS]
        if selected and action=="plot" and any(r["kind"] in {"workbook","peak"} for r in selected):
            choices=["直角坐标绘图","极坐标绘图"]
            if all(r["kind"]=="peak" or r["kind"]=="workbook" and r.get("stage")=="peak" for r in selected):
                choices.append("位移扫描绘图")
            picked,ok=QInputDialog.getItem(workspace,"选择绘图坐标","添加到哪个绘图页？保留该页已有图层。",choices,0,False)
            if not ok:return
            tabs=page("plotting");target=tabs.editors[("cartesian","polar","position")[choices.index(picked)]];tabs.setCurrentWidget(target);target.add_project_rows(selected)
        elif selected:
            page("plotting").add_project_rows(selected)
        return
    if action == "next" and any(item["kind"] != kind for item in rows):
        raise ProjectError("请选择相同类型的数据进行后续分析。")
    if kind == "spectrum" and action == "next":
        root = data.context.root
        ids = [item["id"] for item in rows]
        workspace.run_data_job("准备项目谱", lambda _: _registered_inputs(root, ids),
                               workspace.pages["data"]._deliver_spectra)
        return
    if kind == "peak" and action == "next":
        ellipse = page("ellipse")
        ellipse.project_analysis.load_sources("peak", {item["id"]: None for item in rows}, ellipse._add_project_peaks)
        return
    if kind == "chi2" and action == "next":
        fitting = page("fitting")
        fitting.project_analysis.load_sources("chi2", {item["id"]: None for item in rows}, fitting._add_project_chi2)
        return
    if kind in {"ellipse", "qwp", "chi2", "fit"}:
        analysis = page("ellipse" if kind in {"ellipse", "qwp"} else "fitting")
        analysis.project_analysis.open_result(identifier, "initial" if kind == "fit" and action == "next" else "view")
    elif kind == "plot":
        page("plotting").open_plan(identifier)
    elif kind == "workbook":
        if current["stage"] in ("plot","historical_fit","historical_polarization","chi2_reference"):
            from .workbook_preview import show_preview
            show_preview(workspace,current)
        else:
            path, import_kind, options = data.spectra.workbook_selection(identifier)
            workspace._use_project_workbook(path, import_kind, options)
    elif kind in {"processing", "peak", "step"}:
        detail, _ = data.catalog.details(identifier)
        step = identifier if kind == "step" else detail["step_id"]
        version = None if kind == "step" else identifier
        run = data.processing.run_info(step)
        workflow = page("processing").project_workflow
        if action == "next":
            workflow.branch_from_catalog(step, version)
        elif run["status"] in {"succeeded", "partial", "skipped"}:
            workflow.activate(run["branch_id"], step=step, version=version)
        else:
            workflow.activate(run["branch_id"])
    elif kind == "branch":
        page("processing").project_workflow.activate(identifier)
    elif kind == "task":
        workflow = page("processing").project_workflow
        branches = data.processing.branches(identifier)
        if branches:
            workflow.activate(branches[-1]["branch_id"])
        else:
            workflow._clear_context()
            workflow._reload_combos(identifier)
