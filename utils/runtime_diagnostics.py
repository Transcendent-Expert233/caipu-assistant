# -*- coding: utf-8 -*-

"""记录未捕获异常，并在可用时向用户显示错误信息。"""

from __future__ import annotations

import platform
import sys
import tempfile
import threading
import traceback
from datetime import datetime
from pathlib import Path

from app_info import APP_NAME, APP_VERSION
from utils.app_paths import application_base_dir


def _log_directory() -> Path:
    candidates = [
        application_base_dir() / "logs",
        Path(tempfile.gettempdir()) / f"{APP_NAME}_logs",
    ]
    for folder in candidates:
        try:
            folder.mkdir(parents=True, exist_ok=True)
            probe = folder / ".write_test"
            probe.write_text("ok", encoding="utf-8")
            probe.unlink(missing_ok=True)
            return folder
        except Exception:
            continue
    return Path(tempfile.gettempdir())


def runtime_error_log_path() -> Path:
    return _log_directory() / "runtime_errors.log"


def write_unhandled_exception(exc_type, exc_value, exc_traceback, context="main") -> Path:
    path = runtime_error_log_path()
    timestamp = datetime.now().astimezone().isoformat(timespec="seconds")
    lines = [
        "\n" + "=" * 88,
        f"timestamp: {timestamp}",
        f"context: {context}",
        f"app_name: {APP_NAME}",
        f"app_version: {APP_VERSION}",
        f"python: {sys.version.replace(chr(10), ' ')}",
        f"platform: {platform.platform()}",
        f"executable: {sys.executable}",
        f"cwd: {Path.cwd()}",
        "traceback:",
        "".join(traceback.format_exception(exc_type, exc_value, exc_traceback)).rstrip(),
        "",
    ]
    try:
        with path.open("a", encoding="utf-8") as handle:
            handle.write("\n".join(lines))
    except Exception:
        pass
    return path


def _show_qt_error_dialog(log_path: Path, exc_value) -> None:
    """Show a short dialog only when a QApplication already exists."""

    try:
        from PySide6.QtWidgets import QApplication, QMessageBox

        app = QApplication.instance()
        if app is None:
            return
        QMessageBox.critical(
            None,
            "程序发生未处理异常",
            "程序遇到一个未处理异常。建议记录当前工作状态并重新启动程序后继续。\n\n"
            f"错误：{type(exc_value).__name__}: {exc_value}\n\n"
            f"详细信息已记录到：\n{log_path}",
        )
    except Exception:
        pass


def install_exception_hooks() -> None:
    previous_sys_hook = sys.excepthook

    def sys_hook(exc_type, exc_value, exc_traceback):
        if issubclass(exc_type, (KeyboardInterrupt, SystemExit)):
            previous_sys_hook(exc_type, exc_value, exc_traceback)
            return
        log_path = write_unhandled_exception(
            exc_type, exc_value, exc_traceback, context="sys.excepthook"
        )
        _show_qt_error_dialog(log_path, exc_value)
        previous_sys_hook(exc_type, exc_value, exc_traceback)

    sys.excepthook = sys_hook

    if hasattr(threading, "excepthook"):
        previous_thread_hook = threading.excepthook

        def thread_hook(args):
            log_path = write_unhandled_exception(
                args.exc_type,
                args.exc_value,
                args.exc_traceback,
                context=f"thread:{getattr(args.thread, 'name', '')}",
            )
            # 后台线程异常写入日志；模态错误框仅由 GUI 线程显示。
            try:
                previous_thread_hook(args)
            except Exception:
                pass

        threading.excepthook = thread_hook


def install_qt_message_handler() -> None:
    """忽略 Qt 解码外部图标时的已知 sRGB 配置提示，保留其他诊断。"""

    from PySide6.QtCore import QtMsgType, qFormatLogMessage, qInstallMessageHandler

    def handle_message(level, context, message):
        if (
            level == QtMsgType.QtWarningMsg
            and message == "libpng warning: iCCP: known incorrect sRGB profile"
        ):
            return
        if previous_handler is not None:
            previous_handler(level, context, message)
        elif sys.stderr is not None:
            print(qFormatLogMessage(level, context, message), file=sys.stderr, flush=True)

    previous_handler = None
    previous_handler = qInstallMessageHandler(handle_message)
