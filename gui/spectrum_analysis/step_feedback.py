"""Shared display for processing and export outcomes."""

from gui.widgets import theme
from PySide6.QtCore import QTimer
from PySide6.QtGui import QIcon
from .analysis_worker import start_analysis_task
from .common_widgets import session_revision


def show_feedback(label, state, text):
    label.setText(text)
    theme.mark(label, "caipuStepState", state)
    QTimer.singleShot(0, label, lambda: _sync_operation_state(label))


def _sync_operation_state(label):
    page = label.parentWidget()
    while page is not None and getattr(page, "result_state_label", None) is not label:
        page = page.parentWidget()
    if page is None:
        return
    state = label.property("caipuStepState") or "idle"
    session = page.session
    if hasattr(page, "normalize_button"):
        loaded = any(record.is_valid for record in session.imported_records)
        complete = bool(session.time_normalized_records) and (state == "success" or "导出失败" in label.text())
        operations = [
            (getattr(page, "project_source_button", None), loaded),
            (getattr(page, "load_files_button", None), loaded),
            (getattr(page, "load_folder_button", None), loaded),
            (page.cosmic_process_button, bool(session.cosmic_cleaned_records) and "部分完成" not in label.text()),
            (page.normalize_button, complete),
        ]
    else:
        valid = bool(getattr(page, "_result_valid", getattr(page, "processed_records", ())))
        complete = valid and (state == "success" or "导出失败" in label.text())
        loaded = any(record.is_valid for record in getattr(page, "records", ()))
        operations = [(getattr(page, "refresh_button", None), loaded),
                      (getattr(page, "process_button", None), complete)]
    for button, done in operations:
        if button is None:
            continue
        if button.property("caipuOriginalToolTip") is None:
            button.setProperty("caipuOriginalToolTip", button.toolTip())
            button._caipu_original_icon = button.icon()
        theme.mark(button, "caipuProcessingComplete", "true" if done else "false")
        button.setIcon(theme.status_icon("succeeded") if done else button._caipu_original_icon)
        original = button.property("caipuOriginalToolTip") or ""
        detail = "\n当前有效步骤已完成。" if done else ""
        if button is getattr(page, "cosmic_process_button", None) and not done and "检测已完成" in label.text():
            detail = "\n检测已完成，等待人工核验与正式修复。"
        button.setToolTip(original + detail)
    tab = page.parentWidget()
    while tab is not None and not hasattr(tab, "steps"):
        tab = tab.parentWidget()
    if tab is not None:
        index = tab.steps.indexOf(page)
        if index >= 0:
            marker = "running" if state == "running" else "failed" if state == "error" and not complete else "succeeded" if complete else "partial" if state == "attention" else None
            message = label.text()
            binding = getattr(page.session, "project_processing", None)
            if index and marker is None and binding is not None and binding.branch_id and not binding.view_only and not (
                    binding.pending_raw or binding.pending_versions or binding.pending_excel):
                stage = ("time_normalized", "background_corrected", "smoothed", "reference_normalized", "peak")[index]
                run = next((row for row in binding.processing.runs(binding.branch_id) if row["stage"] == stage), None)
                if run and run["status"] == "skipped":
                    marker, message = "partial", "当前流程已跳过此步骤"
            result = getattr(page, "_result_status", None)
            if result is not None and result.isVisible() and result.text():
                message += " · " + result.text()
            tab.steps.setTabIcon(index, theme.status_icon(marker) if marker else QIcon())
            tab.steps.setTabToolTip(index, message)


def show_preview(label):
    if label.property("caipuStepState") in {None, "idle", "preview"}:
        show_feedback(label, "preview", "预览已生成 · 尚未执行")


def start_step_task(owner, *worker_args, on_result, on_error, exporting=False, **options):
    label = owner.result_state_label
    revision = session_revision(owner.session)
    operation = "导出" if exporting else "执行"
    show_feedback(label, "running", operation + "中…")

    def error(message):
        if session_revision(owner.session) == revision:
            show_feedback(label, "error", operation + "失败")
        on_error(message)

    def deliver(result):
        current = session_revision(owner.session) == revision
        if exporting:
            if current and label.property("caipuStepState") == "running":
                show_feedback(label, "success", "已导出")
            on_result(result)
            return
        on_result(result)
        if not current:
            if label.property("caipuStepState") == "running":
                show_feedback(label, "attention", "当前输入已变更 · 待重新执行")
            return
        status = getattr(result, "status", None)
        if status in {"failed", "aborted"}:
            show_feedback(label, "error", "执行失败" if status == "failed" else "执行已中止")
        elif status == "partial" and label.property("caipuStepState") == "success":
            show_feedback(label, "attention", "部分完成 · 请核查结果")
        elif label.property("caipuStepState") == "idle":
            show_feedback(label, "attention", "未生成结果 · 请核查输入")
        elif label.property("caipuStepState") == "running":
            show_feedback(label, "attention", "当前输入已变更 · 待重新执行")

    return start_analysis_task(owner, *worker_args, on_result=deliver, on_error=error, **options)
