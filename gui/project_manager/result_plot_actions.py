"""Shared controls for editable, version-linked result graphics."""

from application.project_service import ProjectService
from application.result_plot import result_plot
from gui.spectrum_analysis.analysis_worker import start_analysis_task
from PySide6.QtWidgets import QMessageBox


def _read_plot(root, requests, settings, progress=None):
    with ProjectService._open_locked(root, recover_files=False, refresh_spectra=False) as data:
        return result_plot(data, requests, **settings)


def open_result_plot(page, binding, requests, settings):
    from gui.project_manager.workspace import ProjectWorkspace

    owner = page
    while owner is not None and not isinstance(owner, ProjectWorkspace):
        owner = owner.parentWidget()
    if owner is None:
        QMessageBox.warning(page, "无法打开自由绘图", "请从项目工作区执行此操作。")
        return
    if not requests or not all(row.get("id") for row in requests):
        QMessageBox.warning(page, "尚无可绘制结果", "请先执行分析或选择已保存结果。")
        return
    idle = binding._idle if hasattr(binding, "_idle") else binding.idle
    if not idle():
        return
    start_analysis_task(page, _read_plot, binding.root, requests, settings,
                        on_result=lambda packet: owner.open_result_plot(*packet),
                        on_error=lambda message: QMessageBox.warning(page, "图形无法转入", message),
                        busy_widgets=(page,))
