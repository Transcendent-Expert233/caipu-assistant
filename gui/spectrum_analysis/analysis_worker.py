# -*- coding: utf-8 -*-

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any
import weakref

from PySide6.QtCore import QThread, Signal

try:
    from shiboken6 import isValid as _qt_is_valid
except Exception:  # pragma: no cover - 精简 PySide 环境采用基础对象检查
    def _qt_is_valid(obj):
        return obj is not None


# 注册运行中的分析任务，使任务对象在执行期间保持有效。
_ACTIVE_ANALYSIS_WORKERS: set[QThread] = set()


class AnalysisWorker(QThread):
    """在后台线程执行纯数据函数，使 Qt 主线程持续响应界面事件。"""

    result_ready = Signal(object)
    error_occurred = Signal(str)
    progress_changed = Signal(int, int, str)

    def __init__(self, function, *args, parent=None, **kwargs):
        # 所有 AnalysisWorker 都登记到全局集合，由任务完成信号统一释放。
        super().__init__(parent)
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.feedback = (0, 0, "")
        self.task_label = "光谱导入与处理"
        _ACTIVE_ANALYSIS_WORKERS.add(self)
        self.finished.connect(self._unregister_global)

    def _unregister_global(self):
        _ACTIVE_ANALYSIS_WORKERS.discard(self)

    def report(self, current, total, message=""):
        self.feedback = (current, total, message)
        self.progress_changed.emit(current, total, message)

    def run(self):
        try:
            kwargs = dict(self.kwargs)
            if "progress" not in kwargs:
                kwargs["progress"] = self.report
            result = self.function(*self.args, **kwargs)
            self.result_ready.emit(result)
        except Exception as exc:
            # 分析任务统一接受 progress 回调；任务异常直接上报一次，保持单次执行语义。
            self.error_occurred.emit(f"{type(exc).__name__}: {exc}")


def _valid_qt_object(obj) -> bool:
    try:
        return obj is not None and bool(_qt_is_valid(obj))
    except Exception:
        return False


def running_analysis_workers(owner=None):
    """返回仍在运行的分析线程。

    owner=None 时返回程序内全部分析线程；指定 owner 时只返回该页面启动的线程。
    """

    if owner is None:
        workers = list(_ACTIVE_ANALYSIS_WORKERS)
    else:
        workers = list(getattr(owner, "_analysis_workers", []) or [])
    return [worker for worker in workers if worker is not None and worker.isRunning()]


def has_running_analysis_tasks(owner=None) -> bool:
    return bool(running_analysis_workers(owner))


def pending_analysis_tasks():
    """Include completion callbacks still waiting for delivery to the UI."""
    return tuple(_ACTIVE_ANALYSIS_WORKERS)


def start_analysis_task(
    owner,
    function: Callable[..., Any],
    *args,
    on_result: Callable[[Any], None] | None = None,
    on_error: Callable[[str], None] | None = None,
    on_finished: Callable[[], None] | None = None,
    on_progress: Callable[[int, int, str], None] | None = None,
    progress_bar=None,
    busy_widgets: Iterable[Any] = (),
    task_title: str = "",
    **kwargs,
):
    """启动分析任务，并统一管理按钮、进度条和任务生命周期。

    function 负责纯数据计算，界面读取与更新由主线程完成。
    任务对象保持有效直到 ``finished``，随后统一恢复相关界面控件。
    """

    workers = getattr(owner, "_analysis_workers", None)
    if workers is None:
        workers = []
        owner._analysis_workers = workers

    # 分析任务独立于页面对象运行，由任务注册表统一管理生命周期。
    worker = AnalysisWorker(function, *args, parent=None, **kwargs)
    worker.finished.disconnect(worker._unregister_global)
    widget = owner
    while not task_title and widget is not None:
        task_title = getattr(widget, "project_task_title", "")
        widget = getattr(widget, "parent", lambda: None)()
    worker.task_label = task_title or "光谱分析"
    workers.append(worker)
    _ACTIVE_ANALYSIS_WORKERS.add(worker)

    owner_ref = weakref.ref(owner)
    widgets = [widget for widget in busy_widgets if _valid_qt_object(widget)]
    widget_refs = [weakref.ref(widget) for widget in widgets]

    busy_counts = getattr(owner, "_analysis_busy_counts", None)
    if busy_counts is None:
        busy_counts = {}
        owner._analysis_busy_counts = busy_counts
    original_states = getattr(owner, "_analysis_busy_original_states", None)
    if original_states is None:
        original_states = {}
        owner._analysis_busy_original_states = original_states
    for widget in widgets:
        key = id(widget)
        if busy_counts.get(key, 0) == 0:
            original_states[key] = bool(widget.isEnabled())
        busy_counts[key] = busy_counts.get(key, 0) + 1
        widget.setEnabled(False)

    progress_key = None
    progress_counts = getattr(owner, "_analysis_progress_counts", None)
    if progress_counts is None:
        progress_counts = {}
        owner._analysis_progress_counts = progress_counts
    progress_ref = weakref.ref(progress_bar) if progress_bar is not None else None

    if _valid_qt_object(progress_bar):
        progress_key = id(progress_bar)
        progress_counts[progress_key] = progress_counts.get(progress_key, 0) + 1
        progress_bar.setRange(0, 0)
        progress_bar.setValue(0)
        progress_bar.show()

        def update_progress(current, total, message):
            bar = progress_ref() if progress_ref is not None else None
            if not _valid_qt_object(bar):
                return
            total = int(total)
            current = int(current)
            if total > 0:
                bar.setRange(0, total)
                bar.setValue(max(0, min(current, total)))
            else:
                bar.setRange(0, 0)
            if message:
                bar.setFormat(str(message))

        worker.progress_changed.connect(update_progress)

    if on_result is not None:
        def deliver_result(result):
            try:
                on_result(result)
            except Exception as exc:
                # 结果回调异常进入统一错误通道，使 GUI 状态与用户提示保持一致。
                message = f"结果处理回调异常：{type(exc).__name__}: {exc}"
                if on_error is not None:
                    on_error(message)
                else:
                    raise
        worker.result_ready.connect(deliver_result)
    if on_error is not None:
        worker.error_occurred.connect(on_error)

    def finalize():
        owner_obj = owner_ref()
        owner_alive = _valid_qt_object(owner_obj)

        for widget_ref in widget_refs:
            widget = widget_ref()
            if not _valid_qt_object(widget):
                continue
            key = id(widget)
            remaining = max(0, busy_counts.get(key, 1) - 1)
            if remaining:
                busy_counts[key] = remaining
            else:
                busy_counts.pop(key, None)
                widget.setEnabled(bool(original_states.pop(key, True)))

        bar = progress_ref() if progress_ref is not None else None
        if _valid_qt_object(bar) and progress_key is not None:
            remaining_progress = max(0, progress_counts.get(progress_key, 1) - 1)
            if remaining_progress:
                progress_counts[progress_key] = remaining_progress
            else:
                progress_counts.pop(progress_key, None)
                bar.hide()
                bar.setRange(0, 100)
                bar.setFormat("%p%")

        if owner_alive:
            owner_workers = getattr(owner_obj, "_analysis_workers", None)
            if owner_workers is not None:
                try:
                    owner_workers.remove(worker)
                except ValueError:
                    pass

        _ACTIVE_ANALYSIS_WORKERS.discard(worker)

        if on_finished is not None and owner_alive:
            on_finished()
        worker.deleteLater()

    worker.finished.connect(finalize)
    if on_progress is not None:
        # Bound QObject slots receive queued progress in their owning GUI thread.
        worker.progress_changed.connect(on_progress)
    worker.start()
    return worker
