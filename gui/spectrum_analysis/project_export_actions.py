"""Shared project export controls for the five spectrum-processing pages."""

from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QCheckBox, QComboBox, QGroupBox, QHBoxLayout, QLabel, QMessageBox, QPushButton

from application.project_exports import export_parent, export_processing
from gui.widgets.action_icons import decorate
from gui.widgets.button_styles import style_primary_action_button, style_workflow_export_button
from gui.widgets.file_dialogs import get_existing_directory
from infrastructure.project.files import ProjectError


_STAGES = ("time_normalized", "background_corrected", "smoothed", "reference_normalized", "peak")
# Only used for a newly generated free-plot figure or its portable renderer.
_FIGURE_TITLES = dict(zip(_STAGES, ("Time-normalized Spectra", "Background-corrected Spectra",
                                    "Smoothed Spectra", "Reference-normalized Spectra", "Peak Analysis")))


def current_results(page):
    binding = page.session.project_processing
    index = binding.tab.steps.indexOf(page)
    if index == 4:
        return "peak", page.processed_records
    stage = _STAGES[index]
    return stage, getattr(page.session, stage + "_records")


def confirm_step(page):
    binding = getattr(page.session, "project_processing", None)
    if binding is None:
        return True
    stage, records = current_results(page)
    identifiers = [record.metadata.get("project_result_id") for record in records]
    if not identifiers or not all(identifiers):
        QMessageBox.warning(page, "尚无可确认的结果", "请执行当前步骤并等待结果保存。")
        return False
    if binding.view_only:
        return True
    try:
        steps = {binding.processing._result_row(key)["step_id"] for key in identifiers}
        if len(steps) != 1:
            raise ProjectError("请先明确选择同一处理批次中的结果。")
        step, = steps
        binding.data.save_draft("processing_confirmation", step, {"stage": stage, "results": identifiers})
    except (OSError, ProjectError) as exc:
        QMessageBox.warning(page, "保存本步结果失败", str(exc))
        return False
    update_result_status(page)
    return True


def update_result_status(page):
    if not hasattr(page, "_result_status"):
        return
    active = page.export_button.isEnabled()
    for button in page._result_buttons:
        button.setEnabled(active)
    if not active:
        page._result_status.hide()
        return
    page._result_status.show()
    binding = page._result_binding
    if binding.view_only:
        page._result_status.setText("正在查看历史结果")
        return
    if not hasattr(page.session, "project_processing"):
        return
    _, records = current_results(page)
    ids = [record.metadata.get("project_result_id") for record in records]
    if not ids or not ids[0]:
        page._result_status.hide()
        return
    step = binding.processing._result_row(ids[0])["step_id"]
    confirmed = (binding.data.load_draft("processing_confirmation", step) or {}).get("results") == ids
    partial = binding.processing.run_info(step)["status"] == "partial"
    state = "部分完成" if partial else "已完成" if confirmed else "已计算"
    action = "已确认" if partial and confirmed else "待确认" if not confirmed else ""
    page._result_status.setText(f"{state} · {action} {len(ids)} 条有效结果".replace("·  ", "· "))
    from .step_feedback import _sync_operation_state
    _sync_operation_state(page.result_state_label)


def _transfer_step(page):
    from gui.project_manager.result_plot_actions import open_result_plot

    if not confirm_step(page):
        return
    stage, records = current_results(page)
    requests = [{"kind": "peak" if stage == "peak" else "processing",
                 "id": record.metadata.get("project_result_id")} for record in records]
    open_result_plot(page, page._result_binding, requests, {"title": _FIGURE_TITLES[stage]})


class _EnabledChange(QObject):
    def __init__(self, page):
        super().__init__(page)
        self.page = page

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.EnabledChange:
            update_result_status(self.page)
        return False


def add_project_export_actions(binding, page, output_checkbox, callback):
    from gui.widgets.export_options import hide_location_row
    hide_location_row(output_checkbox)
    page.export_button.setText("保存并导出至默认文件夹")
    decorate(page.export_button, "export_result_light")
    row = binding._containing_layout(page.export_button.parentWidget().layout(), page.export_button)
    if row is None:
        return
    alternate = QPushButton("保存并导出至指定位置")
    show_folder = QPushButton("打开默认导出目录")
    style_workflow_export_button(alternate)
    decorate(alternate, "export_result_light")
    decorate(show_folder, "open_folder")
    index = row.indexOf(page.export_button)
    row.insertWidget(index + 1, show_folder)
    row.insertWidget(index + 2, alternate)
    output_group = page.export_button.parentWidget()
    while output_group is not None and not isinstance(output_group, QGroupBox):
        output_group = output_group.parentWidget()
    holder = binding._containing_layout(output_group.parentWidget().layout(), output_group) if output_group else None
    if holder is not None:
        group = QGroupBox("本步骤结果与下一步")
        actions = QHBoxLayout(group)
        save = QPushButton("保存本步结果")
        style_primary_action_button(save)
        decorate(save, "save_result_light")
        save.clicked.connect(lambda: confirm_step(page))
        page._result_binding = binding
        bridge = QPushButton("转到绘图功能中查看")
        from gui.widgets.button_styles import style_workflow_end_button
        style_workflow_end_button(bridge)
        decorate(bridge, "to_plot")
        bridge.clicked.connect(lambda: _transfer_step(page))
        page._result_buttons = [save, alternate, bridge]
        actions.addWidget(save)
        next_button = getattr(page, "next_button", None)
        if next_button is not None:
            row.removeWidget(next_button)
            next_button.setText("保存并" + next_button.text().replace("继续进行", "继续"))
            decorate(next_button, "save_result")
            actions.addWidget(next_button)
        skip = getattr(page, "skip_button", None)
        if skip is not None:
            row.removeWidget(skip)
            actions.addWidget(skip)
        actions.addWidget(bridge)
        page._result_status = QLabel()
        page._result_status.hide()
        page._result_status.setWordWrap(True)
        actions.addWidget(page._result_status)
        actions.addStretch(1)
        output_group.setTitle("导出设置")
        from gui.widgets.export_options import add_formats
        page._export_python, page._export_image_format = add_formats(output_group.layout(), [page.export_plot_check])
        holder.insertWidget(holder.indexOf(output_group), group)
        page._result_enabled_change = _EnabledChange(page)
        page.export_button.installEventFilter(page._result_enabled_change)
        update_result_status(page)

    def choose():
        if not binding._idle() or not page.export_button.isEnabled():
            if not page.export_button.isEnabled():
                QMessageBox.information(page, "尚无处理结果", "请先执行本步骤，或从历史记录载入结果。")
            return
        project_export(page, "custom", callback)

    def open_folder():
        try:
            folder = export_parent(binding.root, binding.root, mode="default")
            if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))):
                raise ProjectError(f"无法打开文件夹：{folder}")
        except (OSError, ProjectError) as exc:
            QMessageBox.warning(page, "打开默认导出目录", str(exc))

    alternate.clicked.connect(choose)
    show_folder.clicked.connect(open_folder)


def project_export(page, mode, callback):
    page._project_export_mode = mode
    try:
        callback()
    finally:
        page._project_export_mode = "default"


def pick_export_parent(page):
    binding = getattr(page.session, "project_processing", None)
    mode = getattr(page, "_project_export_mode", "default")
    path = binding.root / "导出"
    if not binding._idle():
        return None
    if mode == "custom":
        chosen = get_existing_directory(page, "选择导出位置", str(path))
        if not chosen:
            return None
        path = Path(chosen)
    try:
        parent = export_parent(binding.root, path, mode=mode)
    except (OSError, ProjectError) as exc:
        QMessageBox.warning(page, "请选择其他导出位置", str(exc))
        return None
    # A cancelled or invalid destination never confirms a pending step.
    return parent if confirm_step(page) else None


def has_extra_output(page):
    return hasattr(page, "_export_python") and (
        page._export_python.isChecked())


def export_failed(page, message):
    binding = getattr(page.session, "project_processing", None)
    if binding and not binding.view_only:
        message = f"本步结果已在项目中保存。外部导出失败，请检查目标位置后重试。\n{message}"
    QMessageBox.critical(page, "输出失败", message)


def project_export_call(page, stage, function, *args):
    binding = getattr(page.session, "project_processing", None)
    if binding is None:
        return function, *args
    output_index = 4 if stage == "peak" else 1
    extra = ([], {}, False, page._export_image_format.currentData() if page.export_plot_check.isChecked() else None)
    if has_extra_output(page):
        requests = [{"kind": "peak" if stage == "peak" else "processing",
                     "id": record.metadata["project_result_id"]} for record in args[0]]
        extra = (requests, {"title": binding.tab.steps.tabText(binding.tab.steps.indexOf(page))},
                 page._export_python.isChecked(), page._export_image_format.currentData() if page.export_plot_check.isChecked() else None)
    return (export_processing, binding.root, stage, getattr(page, "_project_export_mode", "default"),
            args[output_index].parent, function, args, output_index, extra)
