"""Recycle-only Windows Shell handoff with a per-item receipt (no permanent fallback)."""
def recycle_verified(path):
    import pythoncom
    import pywintypes
    from win32com.server.exception import COMException
    from win32com.shell import shell, shellcon
    from send2trash.win.IFileOperationProgressSink import FileOperationProgressSink
    from utils.windows_paths import exists_checked, logical

    class Receipt(FileOperationProgressSink):
        def __init__(self):
            super().__init__()
            self.proof = None
            self.item_status = None

        def PreDeleteItem(self, flags, item):
            if not flags & shellcon.TSF_DELETE_RECYCLE_IF_POSSIBLE:
                raise COMException(desc="只允许回收，拒绝永久删除。", scode=-2147467260)
            return 0

        def PostDeleteItem(self, flags, item, status, newly_created):
            self.item_status = status
            # Copy-engine success values need not be zero. Do not accept a
            # missing new item or a failed per-item HRESULT as positive proof.
            if not status & 0x80000000 and newly_created:
                try:
                    self.proof = newly_created.GetDisplayName(0x80058000)  # SIGDN_FILESYSPATH
                except pywintypes.com_error:
                    pass

    pythoncom.CoInitialize()
    try:
        receipt = Receipt()
        sink = pythoncom.WrapObject(receipt, shell.IID_IFileOperationProgressSink)
        op = pythoncom.CoCreateInstance(shell.CLSID_FileOperation, None,
                                       pythoncom.CLSCTX_ALL, shell.IID_IFileOperation)
        op.SetOperationFlags(shellcon.FOF_NOCONFIRMATION | shellcon.FOF_NOERRORUI |
                             shellcon.FOF_SILENT | shellcon.FOFX_EARLYFAILURE |
                             0x20000000 | 0x00080000)  # ADDUNDORECORD, RECYCLEONDELETE
        item = shell.SHCreateItemFromParsingName(str(path), None, shell.IID_IShellItem)
        op.DeleteItem(item, sink)
        result = op.PerformOperations()
        if result or op.GetAnyOperationsAborted() or not receipt.proof:
            raise OSError(f"系统未提供完整回收凭据（操作 {result}，单项 {receipt.item_status}）。")
        received = logical(receipt.proof)
        if exists_checked(path) or not exists_checked(received):
            raise OSError("系统返回的回收对象或原位置状态无法确认。")
        return received
    except pywintypes.com_error as exc:
        raise OSError(f"Windows Shell：{exc.strerror}（HRESULT {exc.hresult:#x}）") from exc
    finally:
        pythoncom.CoUninitialize()
