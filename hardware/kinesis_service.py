# -*- coding: utf-8 -*-

"""Kinesis 专用长期驻留线程代理。"""

from __future__ import annotations

import queue
import threading


class _Task:
    def __init__(self, function, args, kwargs):
        self.function = function
        self.args = args
        self.kwargs = kwargs
        self.finished = threading.Event()
        self.result = None
        self.exception = None


class KinesisService:
    _STOP_SENTINEL = object()

    def __init__(self, controller):
        self._controller = controller
        self._queue = queue.Queue()
        self._shutdown_lock = threading.Lock()
        self._shutdown_requested = False
        self._worker_ident = None
        self._thread = threading.Thread(
            target=self._worker_loop,
            name="KinesisAutomationThread",
            daemon=True,
        )
        self._thread.start()

    @property
    def raw_controller(self):
        return self._controller

    @property
    def is_connected(self):
        return bool(self._controller.is_connected)

    @property
    def is_moving(self):
        return bool(self._controller.is_moving)

    @property
    def serial_number(self):
        return str(self._controller.serial_number)

    @property
    def motion_state(self):
        return str(self._controller.motion_state)

    def _worker_loop(self):
        self._worker_ident = threading.get_ident()
        while True:
            task = self._queue.get()
            try:
                if task is self._STOP_SENTINEL:
                    return
                try:
                    task.result = task.function(*task.args, **task.kwargs)
                except BaseException as exc:
                    task.exception = exc
                finally:
                    task.finished.set()
            finally:
                self._queue.task_done()

    def call_sync(self, function, *args, **kwargs):
        if threading.get_ident() == self._worker_ident:
            return function(*args, **kwargs)

        with self._shutdown_lock:
            if self._shutdown_requested:
                raise RuntimeError("Kinesis 专用线程已经关闭")
            task = _Task(function, args, kwargs)
            self._queue.put(task)

        task.finished.wait()
        if task.exception is not None:
            raise task.exception
        return task.result

    def set_serial_number(self, serial_number):
        return self.call_sync(self._controller.set_serial_number, serial_number)

    def connect(self, kinesis_root):
        return self.call_sync(self._controller.connect, kinesis_root)

    def verify_connection(self):
        """在 Kinesis 专用线程中主动检查控制器是否仍可通信。"""

        return self.call_sync(self._controller.check_connection)

    def home(self, timeout_seconds=120.0):
        return self.call_sync(
            self._controller.home,
            timeout_seconds=timeout_seconds,
        )

    def move_to(
        self,
        angle_deg,
        timeout_seconds=120.0,
        preserve_logical_path=False,
    ):
        return self.call_sync(
            self._controller.move_to,
            angle_deg,
            timeout_seconds=timeout_seconds,
            preserve_logical_path=preserve_logical_path,
        )

    def get_position(self):
        return self.call_sync(self._controller.get_position)

    def disconnect(self):
        return self.call_sync(self._controller.disconnect)

    def stop_motion(self, timeout_seconds=8.0):
        # STOP 独立于普通任务队列发送，使正在执行的异步运动能够立即收到
        # 停止请求；控制器内部还会继续等待并确认机械已经真正静止。
        return self._controller.stop_motion(timeout_seconds=timeout_seconds)

    def shutdown(self, wait=True, timeout=3.0):
        with self._shutdown_lock:
            if self._shutdown_requested:
                return
            self._shutdown_requested = True
            self._queue.put(self._STOP_SENTINEL)

        if wait and threading.get_ident() != self._worker_ident:
            self._thread.join(timeout=float(timeout))
