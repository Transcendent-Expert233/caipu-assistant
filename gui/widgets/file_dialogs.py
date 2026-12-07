# -*- coding: utf-8 -*-

"""全工程统一的原生文件对话框入口。

普通文件打开、保存及单目录选择统一调用 Qt 的平台原生对话框。
Windows 多目录选择使用 Shell IFileOpenDialog，以同时保留原生外观和多选能力。
仅当 Windows Shell 原生接口不可用时，才回退到 Qt 非原生多目录选择窗口。
"""

from __future__ import annotations

import os
import uuid

from PySide6.QtWidgets import QAbstractItemView, QFileDialog, QMessageBox


def _native_options(options=None):
    """确保普通文件对话框不被调用方意外切换为 Qt 自绘样式。"""
    result = QFileDialog.Options() if options is None else QFileDialog.Options(options)
    return result & ~QFileDialog.Option.DontUseNativeDialog


def get_open_file_names(
    parent=None,
    caption="",
    directory="",
    file_filter="",
    selected_filter="",
    options=None,
):
    """打开原生文件对话框，允许选择多个文件。"""
    return QFileDialog.getOpenFileNames(
        parent,
        caption,
        directory,
        file_filter,
        selected_filter,
        _native_options(options),
    )


def get_open_file_name(
    parent=None,
    caption="",
    directory="",
    file_filter="",
    selected_filter="",
    options=None,
):
    """打开原生文件对话框，选择单个文件。"""
    return QFileDialog.getOpenFileName(
        parent,
        caption,
        directory,
        file_filter,
        selected_filter,
        _native_options(options),
    )


def get_save_file_name(
    parent=None,
    caption="",
    directory="",
    file_filter="",
    selected_filter="",
    options=None,
):
    """打开原生保存对话框。"""
    return QFileDialog.getSaveFileName(
        parent,
        caption,
        directory,
        file_filter,
        selected_filter,
        _native_options(options),
    )


def get_existing_directory(
    parent=None,
    caption="",
    directory="",
    options=None,
):
    """打开原生目录选择对话框，选择单个目录。"""
    if options is None:
        # 与 QFileDialog.getExistingDirectory 的 Qt 默认参数保持一致。
        options = QFileDialog.Option.ShowDirsOnly
    return QFileDialog.getExistingDirectory(
        parent,
        caption,
        directory,
        _native_options(options),
    )


def get_existing_directories(parent=None, caption="选择文件夹", directory=""):
    """使用系统原生窗口选择一个或多个文件夹。

    Windows 10/11 通过 IFileOpenDialog + FOS_PICKFOLDERS +
    FOS_ALLOWMULTISELECT 实现。其他平台或 Shell 接口不可用时，使用 Qt
    多选目录窗口作为兼容回退，以免丢失原有的一次选择多个文件夹能力。

    返回路径字符串列表；用户取消时返回空列表。
    """
    if os.name == "nt":
        try:
            return _windows_select_multiple_directories(
                parent=parent,
                caption=caption,
                directory=directory,
            )
        except _NativeDialogCancelled:
            return []
        except Exception as exc:
            QMessageBox.warning(
                parent,
                "Windows 原生文件夹选择窗口不可用",
                "无法启动 Windows 原生多文件夹选择窗口。\n"
                "程序将暂时使用备用文件夹选择窗口，原有多选能力仍会保留。\n\n"
                f"原因：{exc}",
            )

    return _qt_select_multiple_directories(
        parent=parent,
        caption=caption,
        directory=directory,
    )


class _NativeDialogCancelled(Exception):
    """Windows 原生文件对话框由用户取消。"""


def _qt_select_multiple_directories(parent=None, caption="选择文件夹", directory=""):
    """兼容回退：使用 Qt 多选目录窗口。"""
    dialog = QFileDialog(parent, caption, directory)
    dialog.setOption(QFileDialog.Option.DontUseNativeDialog, True)
    dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptOpen)
    dialog.setFileMode(QFileDialog.FileMode.Directory)
    dialog.setOption(QFileDialog.Option.ShowDirsOnly, True)

    for object_name in ("listView", "treeView"):
        view = dialog.findChild(QAbstractItemView, object_name)
        if view is not None:
            view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    if not dialog.exec():
        return []
    return [value for value in dialog.selectedFiles() if value]


def _windows_select_multiple_directories(parent=None, caption="选择文件夹", directory=""):
    """通过 Windows Shell IFileOpenDialog 原生选择多个文件夹。

    不依赖 pywin32/comtypes，直接使用 ctypes 调用 Windows COM 接口，避免
    为此功能增加新的 Python 运行依赖。
    """
    import ctypes
    from ctypes import wintypes

    if os.name != "nt":
        raise OSError("Windows Shell 文件对话框仅适用于 Windows。")

    HRESULT = ctypes.c_long
    ULONG = ctypes.c_ulong
    DWORD = wintypes.DWORD
    HWND = wintypes.HWND
    LPVOID = ctypes.c_void_p
    LPCWSTR = ctypes.c_wchar_p
    WINFUNCTYPE = ctypes.WINFUNCTYPE

    class GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_uint32),
            ("Data2", ctypes.c_uint16),
            ("Data3", ctypes.c_uint16),
            ("Data4", ctypes.c_ubyte * 8),
        ]

        @classmethod
        def from_string(cls, value):
            return cls.from_buffer_copy(uuid.UUID(value).bytes_le)

    def check_hresult(value, operation):
        if value < 0:
            raise OSError(
                f"{operation} 失败（HRESULT 0x{value & 0xFFFFFFFF:08X}）"
            )

    def com_method(instance, index, restype, argtypes):
        vtable = ctypes.cast(
            instance,
            ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)),
        ).contents
        function = WINFUNCTYPE(restype, LPVOID, *argtypes)(vtable[index])
        return function

    def release(instance):
        if instance:
            try:
                com_method(instance, 2, ULONG, [])(instance)
            except Exception:
                pass

    ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    ole32.CoInitializeEx.argtypes = [LPVOID, DWORD]
    ole32.CoInitializeEx.restype = HRESULT
    ole32.CoUninitialize.argtypes = []
    ole32.CoUninitialize.restype = None
    ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID),
        LPVOID,
        DWORD,
        ctypes.POINTER(GUID),
        ctypes.POINTER(LPVOID),
    ]
    ole32.CoCreateInstance.restype = HRESULT
    ole32.CoTaskMemFree.argtypes = [LPVOID]
    ole32.CoTaskMemFree.restype = None

    # CLSID_FileOpenDialog / IID_IFileOpenDialog。
    clsid_file_open_dialog = GUID.from_string(
        "DC1C5A9C-E88A-4DDE-A5A1-60F82A20AEF7"
    )
    iid_file_open_dialog = GUID.from_string(
        "D57C7288-D4AD-4768-BE02-9D969532D960"
    )

    # IFileDialogOptions。
    FOS_NOCHANGEDIR = 0x00000008
    FOS_PICKFOLDERS = 0x00000020
    FOS_FORCEFILESYSTEM = 0x00000040
    FOS_PATHMUSTEXIST = 0x00000800
    FOS_ALLOWMULTISELECT = 0x00000200
    CLSCTX_INPROC_SERVER = 0x00000001
    COINIT_APARTMENTTHREADED = 0x00000002
    RPC_E_CHANGED_MODE = 0x80010106
    RPC_E_CHANGED_MODE_SIGNED = ctypes.c_long(RPC_E_CHANGED_MODE).value
    ERROR_CANCELLED_HRESULT = 0x800704C7
    SIGDN_FILESYSPATH = 0x80058000

    initialized = False
    dialog = LPVOID()
    results = LPVOID()
    selected_paths = []

    init_hr = ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    if init_hr == RPC_E_CHANGED_MODE_SIGNED:
        # 当前 GUI 线程已由其他组件以不同 apartment 模式初始化。
        # 不在不兼容的 apartment 中继续调用 Shell 对话框，交由上层回退。
        raise RuntimeError("当前线程的 COM apartment 与原生文件对话框要求不兼容。")
    check_hresult(init_hr, "初始化 Windows COM")
    initialized = True

    try:
        hr = ole32.CoCreateInstance(
            ctypes.byref(clsid_file_open_dialog),
            None,
            CLSCTX_INPROC_SERVER,
            ctypes.byref(iid_file_open_dialog),
            ctypes.byref(dialog),
        )
        check_hresult(hr, "创建 Windows 原生文件夹选择窗口")

        get_options = com_method(dialog, 10, HRESULT, [ctypes.POINTER(DWORD)])
        set_options = com_method(dialog, 9, HRESULT, [DWORD])
        options = DWORD()
        check_hresult(get_options(dialog, ctypes.byref(options)), "读取文件对话框选项")
        options.value |= (
            FOS_NOCHANGEDIR
            | FOS_PICKFOLDERS
            | FOS_FORCEFILESYSTEM
            | FOS_PATHMUSTEXIST
            | FOS_ALLOWMULTISELECT
        )
        check_hresult(set_options(dialog, options), "设置多文件夹选择选项")

        if caption:
            set_title = com_method(dialog, 17, HRESULT, [LPCWSTR])
            check_hresult(set_title(dialog, str(caption)), "设置文件对话框标题")

        set_ok_label = com_method(dialog, 18, HRESULT, [LPCWSTR])
        check_hresult(set_ok_label(dialog, "选择文件夹"), "设置确认按钮文字")

        if directory:
            # 设置初始目录；如果路径无效则保留 Windows 自身的默认起始位置。
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            shell32.SHCreateItemFromParsingName.argtypes = [
                LPCWSTR,
                LPVOID,
                ctypes.POINTER(GUID),
                ctypes.POINTER(LPVOID),
            ]
            shell32.SHCreateItemFromParsingName.restype = HRESULT
            iid_shell_item = GUID.from_string(
                "43826D1E-E718-42EE-BC55-A1E261C37BFE"
            )
            initial_item = LPVOID()
            try:
                initial_hr = shell32.SHCreateItemFromParsingName(
                    str(directory),
                    None,
                    ctypes.byref(iid_shell_item),
                    ctypes.byref(initial_item),
                )
                if initial_hr >= 0 and initial_item:
                    set_folder = com_method(dialog, 12, HRESULT, [LPVOID])
                    check_hresult(set_folder(dialog, initial_item), "设置文件夹对话框起始目录")
            finally:
                release(initial_item)

        owner_hwnd = None
        if parent is not None:
            owner = parent.window() if hasattr(parent, "window") else parent
            try:
                owner_hwnd = HWND(int(owner.winId()))
            except Exception:
                owner_hwnd = None

        show = com_method(dialog, 3, HRESULT, [HWND])
        show_hr = show(dialog, owner_hwnd)
        if (show_hr & 0xFFFFFFFF) == ERROR_CANCELLED_HRESULT:
            raise _NativeDialogCancelled
        check_hresult(show_hr, "显示 Windows 原生文件夹选择窗口")

        get_results = com_method(dialog, 27, HRESULT, [ctypes.POINTER(LPVOID)])
        check_hresult(
            get_results(dialog, ctypes.byref(results)),
            "读取所选文件夹列表",
        )

        get_count = com_method(results, 7, HRESULT, [ctypes.POINTER(DWORD)])
        get_item_at = com_method(
            results,
            8,
            HRESULT,
            [DWORD, ctypes.POINTER(LPVOID)],
        )
        count = DWORD()
        check_hresult(get_count(results, ctypes.byref(count)), "读取所选文件夹数量")

        for index in range(count.value):
            shell_item = LPVOID()
            check_hresult(
                get_item_at(results, index, ctypes.byref(shell_item)),
                f"读取第 {index + 1} 个文件夹",
            )
            display_name = LPVOID()
            try:
                get_display_name = com_method(
                    shell_item,
                    5,
                    HRESULT,
                    [DWORD, ctypes.POINTER(LPVOID)],
                )
                check_hresult(
                    get_display_name(
                        shell_item,
                        SIGDN_FILESYSPATH,
                        ctypes.byref(display_name),
                    ),
                    f"读取第 {index + 1} 个文件夹路径",
                )
                if display_name:
                    value = ctypes.wstring_at(display_name)
                    if value:
                        selected_paths.append(value)
            finally:
                if display_name:
                    ole32.CoTaskMemFree(display_name)
                release(shell_item)

        return selected_paths
    finally:
        release(results)
        release(dialog)
        if initialized:
            ole32.CoUninitialize()
