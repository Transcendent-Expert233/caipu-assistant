# -*- coding: utf-8 -*-

"""LightField 专用执行线程。

所有 .NET LightField Automation 调用都由一个长期驻留的 Python 线程执行。
PySide 主线程专注界面事件，Automation 对象始终由固定工作线程持有和调用。
"""

from __future__ import annotations

import queue
import threading
from typing import Any, Callable


def pending_release_details(controller):
    """Pure Python state; older adapters that do not expose it have no recorded release failure."""
    value = getattr(controller, "pending_release_message", "")
    return value if isinstance(value, str) else ""


class _Task:
    def __init__(self, function: Callable[..., Any], args: tuple, kwargs: dict):
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.finished = threading.Event()
        self.result = None
        self.exception = None


class LightFieldService:
    """为 ``LightFieldController`` 提供固定线程代理。"""

    _STOP_SENTINEL = object()

    def __init__(self, controller):
        self._controller = controller
        self._queue = queue.Queue()
        self._shutdown_lock = threading.Lock()
        self._shutdown_requested = False
        self._worker_ident = None
        self._thread = threading.Thread(
            target=self._worker_loop,
            name="LightFieldAutomationThread",
            daemon=True,
        )
        self._thread.start()

    # ------------------------------------------------------------------
    # 状态属性只读取 Python 字段，不直接访问 .NET 对象。
    # ------------------------------------------------------------------

    @property
    def is_connected(self):
        return bool(self._controller.is_connected)

    @property
    def is_acquiring(self):
        return bool(self._controller.is_acquiring)

    @property
    def pending_release_message(self):
        return pending_release_details(self._controller)

    @property
    def raw_controller(self):
        return self._controller

    # ------------------------------------------------------------------
    # 调度
    # ------------------------------------------------------------------

    def _worker_loop(self):
        self._worker_ident = threading.get_ident()

        while True:
            task = self._queue.get()
            try:
                if task is self._STOP_SENTINEL:
                    return

                try:
                    task.result = task.function(*task.args, **task.kwargs)
                except BaseException as exc:  # 保留原始异常给调用方处理
                    task.exception = exc
                finally:
                    task.finished.set()
            finally:
                self._queue.task_done()

    def call_sync(self, function, *args, **kwargs):
        """在 LightField 专用线程执行函数，并等待返回值。"""

        if threading.get_ident() == self._worker_ident:
            return function(*args, **kwargs)

        with self._shutdown_lock:
            if self._shutdown_requested:
                raise RuntimeError("LightField 专用线程已经关闭")

            task = _Task(function, args, kwargs)
            self._queue.put(task)

        task.finished.wait()

        if task.exception is not None:
            raise task.exception

        return task.result

    def shutdown(self, wait=True, timeout=3.0):
        """停止专用线程；只应在主窗口最终关闭时调用。"""

        with self._shutdown_lock:
            if not self._shutdown_requested:
                self._shutdown_requested = True
                self._queue.put(self._STOP_SENTINEL)

        if wait and threading.get_ident() != self._worker_ident:
            self._thread.join(timeout=float(timeout))

    # ------------------------------------------------------------------
    # 与原控制器同名的代理方法
    # ------------------------------------------------------------------

    def connect(self, lightfield_root):
        return self.call_sync(self._controller.connect, lightfield_root)

    def disconnect(self):
        return self.call_sync(self._controller.disconnect)

    def retire_exited_session(self, record):
        return self.call_sync(self._controller.retire_exited_session, record)

    def get_saved_experiments(self):
        return self.call_sync(self._controller.get_saved_experiments)

    def load_experiment(self, experiment_name):
        return self.call_sync(
            self._controller.load_experiment,
            experiment_name,
        )

    def get_grating_options(self):
        return self.call_sync(self._controller.get_grating_options)

    def set_grating_by_text(self, grating_display_text):
        return self.call_sync(
            self._controller.set_grating_by_text,
            grating_display_text,
        )

    def set_center_wavelength_nm(self, wavelength_nm):
        return self.call_sync(
            self._controller.set_center_wavelength_nm,
            wavelength_nm,
        )

    def set_center_by_ir_wavenumber(
        self,
        ir_wavenumber_cm,
        nir_wavelength_nm,
    ):
        return self.call_sync(
            self._controller.set_center_by_ir_wavenumber,
            ir_wavenumber_cm,
            nir_wavelength_nm,
        )

    def begin_output_session(self,task):
        return self.call_sync(self._controller.begin_output_session,task)

    def remember_output_stage(self,task,stage,created_parent):
        return self.call_sync(self._controller.remember_output_stage,task,stage,created_parent)

    def check_output_idle(self):
        return self.call_sync(self._controller.check_output_idle)

    def finish_output_session(self,task):
        return self.call_sync(self._controller.finish_output_session,task)

    def acquire_numbered_spectrum(self, request, log_callback=None):
        return self.call_sync(
            self._controller.acquire_numbered_spectrum,
            request,
            log_callback,
        )

    def stop_acquisition(self):
        # 该方法直接设置 Controller 内受锁保护的 Python STOP 标志，使阻塞任务可立即观察停止请求。
        # 否则正在执行 acquire_numbered_spectrum 时队列无法及时处理 STOP。
        return self._controller.stop_acquisition()
