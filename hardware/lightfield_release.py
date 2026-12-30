"""Read-only evidence for a lost IPC reply during LightField Shutdown (Windows).

The process handle is pinned at *connection*, never inferred from the absence of
a window or a process name on disconnect. No control/terminate access is used.
All observation failures leave ordinary SDK release and its interlocks intact.
"""
from __future__ import annotations

import ctypes as C
from ctypes import wintypes as W
import os
from pathlib import Path
import time

_VENDOR = {"lightfield.exe", "princetoninstruments.lightfield.exe"}
_ADDIN = {"addinprocess.exe", "addinprocess32.exe"}
_FILETIME_EPOCH = 116444736000000000


def shutdown_pipe_ended(exc):
    """Reject same-text Python exceptions and unrelated .NET failures."""
    try:
        if str(exc.GetType().FullName) != "System.Runtime.Remoting.RemotingException":
            return False
        message = str(exc.Message).casefold()
        stack = str(exc.StackTrace or "")
        return ("ipc" in message
                and any(s in message for s in ("管道已结束", "the pipe has been ended", "the pipe has ended"))
                and "System.Runtime.Remoting.Channels.Ipc.IpcPort.Read(" in stack
                and "PrincetonInstruments.LightField.AddIns.Contracts.ILightFieldAutomationContract.Shutdown(" in stack
                and "PrincetonInstruments.LightField.Automation.Automation.DisposeImpl(" in stack)
    except Exception:
        return False


def pending_ipc_message(detail, state):
    reasons = {"running": "本次 LightField 宿主仍在运行。请确认没有采集，等待该实例正常退出后再重试断开。",
               "abnormal": "本次 LightField 宿主异常退出，不能确认设备已正常释放。请记录此提示，并检查实验室设备状态。",
               "unknown": "无法独立确认本次 LightField 宿主已正常退出。请记录此提示，并核查实验室电脑上的本次实例。"}
    return detail + "\n" + reasons.get(state, reasons["unknown"]) + "请勿启动新采集。"


class _ProcessEntry(C.Structure):
    _fields_ = [("size", W.DWORD), ("usage", W.DWORD), ("pid", W.DWORD),
                ("heap", C.c_size_t), ("module", W.DWORD), ("threads", W.DWORD),
                ("parent", W.DWORD), ("priority", W.LONG), ("flags", W.DWORD),
                ("name", W.WCHAR * 260)]


class _Win:
    def __init__(self):
        kernel = C.WinDLL("kernel32", use_last_error=True)
        def proto(name, result, *args):
            f = getattr(kernel, name)
            f.restype, f.argtypes = result, args
            return f
        entry = C.POINTER(_ProcessEntry)
        dword = C.POINTER(W.DWORD)
        ft = C.POINTER(W.FILETIME)
        self.snapshot = proto("CreateToolhelp32Snapshot", W.HANDLE, W.DWORD, W.DWORD)
        self.first = proto("Process32FirstW", W.BOOL, W.HANDLE, entry)
        self.next = proto("Process32NextW", W.BOOL, W.HANDLE, entry)
        self.open = proto("OpenProcess", W.HANDLE, W.DWORD, W.BOOL, W.DWORD)
        self.image = proto("QueryFullProcessImageNameW", W.BOOL, W.HANDLE, W.DWORD, W.LPWSTR, dword)
        self.times = proto("GetProcessTimes", W.BOOL, W.HANDLE, ft, ft, ft, ft)
        self.wait = proto("WaitForSingleObject", W.DWORD, W.HANDLE, W.DWORD)
        self.code = proto("GetExitCodeProcess", W.BOOL, W.HANDLE, dword)
        self.close = proto("CloseHandle", W.BOOL, W.HANDLE)
        self.windows_dir = proto("GetWindowsDirectoryW", W.UINT, W.LPWSTR, W.UINT)

    def children(self):
        snap = self.snapshot(2, 0)  # TH32CS_SNAPPROCESS
        if not snap or snap == C.c_void_p(-1).value:
            raise OSError("无法读取本次连接的进程快照")
        try:
            row = _ProcessEntry()
            row.size = C.sizeof(row)
            if not self.first(snap, C.byref(row)):
                raise OSError("无法读取本次连接的进程快照")
            hits = {}
            while True:
                name = row.name.casefold()
                if row.parent == os.getpid() and name in _VENDOR | _ADDIN:
                    hits[row.pid] = name
                if not self.next(snap, C.byref(row)):
                    if C.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                        raise OSError("进程快照不完整")
                    return hits
        finally:
            self.close(snap)


def _sdk_host_pid(automation):
    """Optional corroboration for MAF hosts; inspect only local host-typed fields.
    Never invoke a vendor method or inspect the remote application/experiment.
    Do not assume a particular vendor field name or require private SDK metadata.
    """
    try:
        from System.Reflection import BindingFlags as B
        typ = automation.GetType()
        if str(typ.FullName) != "PrincetonInstruments.LightField.Automation.Automation":
            return None
        ids = set()
        for f in typ.GetFields(B.Instance | B.Public | B.NonPublic):
            kind = str(f.FieldType.AssemblyQualifiedName)
            if kind.startswith("System.AddIn.Hosting.AddInProcess, System.AddIn,"):
                proc = f.GetValue(automation)
                if proc is not None and not proc.IsCurrentProcess:
                    ids.add(int(proc.ProcessId))
            elif kind.startswith("System.Diagnostics.Process, System,"):
                proc = f.GetValue(automation)
                if proc is not None:
                    ids.add(int(proc.Id))
        return ids.pop() if len(ids) == 1 else None
    except Exception:
        return None


def _has_lightfield_window(pid):
    # The generic CLR AddInProcess host name alone is not LightField identity.
    try:
        import win32gui
        import win32process
        found = []
        def check(hwnd, _):
            if win32process.GetWindowThreadProcessId(hwnd)[1] == pid and win32gui.IsWindowVisible(hwnd):
                found.append("lightfield" in win32gui.GetWindowText(hwnd).casefold())
            return True
        win32gui.EnumWindows(check, None)
        return any(found)
    except Exception:
        return False


class HostWitness:
    """A read-only, non-recycled handle to the sole matching newly created child."""
    def __init__(self, api, handle, pid, role_verified):
        self.api, self.handle, self.pid = api, handle, pid
        self.role_verified = role_verified
        self.exit_code = None
        self.observation = "未读取退出状态"

    @classmethod
    def before_connect(cls):
        if os.name == "nt":
            try:
                api = _Win()
                return api, api.children(), time.time_ns() // 100 + _FILETIME_EPOCH
            except Exception:
                pass
        return None

    @classmethod
    def bind(cls, before, root, automation):
        if before is None:
            return None
        handle = None
        try:
            api, earlier, started = before
            hosts = api.children()
            # Do not confuse an existing or additional local automation with this one.
            if earlier or len(hosts) != 1:
                return None
            pid, name = next(iter(hosts.items()))
            handle = api.open(0x00100000 | 0x1000, False, pid)  # SYNCHRONIZE | QUERY_LIMITED_INFORMATION
            if not handle:
                return None
            created, ex, kern, user = (W.FILETIME() for _ in range(4))
            if not api.times(handle, *(C.byref(x) for x in (created, ex, kern, user))):
                return None
            birth = (created.dwHighDateTime << 32) | created.dwLowDateTime
            if birth < started or api.wait(handle, 0) != 258:  # WAIT_TIMEOUT == original process still alive
                return None
            buf = C.create_unicode_buffer(32768)
            n = W.DWORD(len(buf))
            if not api.image(handle, 0, buf, C.byref(n)):
                return None
            path = Path(buf.value).resolve()
            if path.name.casefold() != name or api.children() != hosts:
                return None
            sdk_pid = _sdk_host_pid(automation)
            if sdk_pid is not None and sdk_pid != pid:
                return None
            verified = True
            if name in _VENDOR:
                if path.parent != Path(root).resolve():
                    return None
                verified = sdk_pid == pid or _has_lightfield_window(pid)
            else:
                count = api.windows_dir(buf, len(buf))
                if not 0 < count < len(buf):
                    return None
                net = Path(buf.value) / "Microsoft.NET"
                allowed = {(net / arch / "v4.0.30319" / name).resolve() for arch in ("Framework", "Framework64")}
                if path not in allowed:
                    return None
                verified = sdk_pid == pid or _has_lightfield_window(pid)
            witness = cls(api, handle, pid, verified)
            handle = None
            return witness
        except Exception:
            return None
        finally:
            if handle:
                api.close(handle)

    def before_dispose(self):
        # A generic CLR host can open its LightField window after the constructor.
        # Only inspect the same *still-live* process captured at connect, never adopt a new one.
        try:
            if not self.role_verified and self.handle and self.api.wait(self.handle, 0) == 258:
                self.role_verified = _has_lightfield_window(self.pid) and self.api.wait(self.handle, 0) == 258
        except Exception:
            pass

    def status(self, milliseconds=0):
        self.exit_code = None
        self.observation = "身份未确认或句柄不可用"
        try:
            if not self.role_verified or not self.handle:
                return "unknown"
            wait = self.api.wait(self.handle, milliseconds)
            self.observation = f"WaitForSingleObject={wait}"
            if wait == 258:
                return "running"
            code = W.DWORD()
            if wait == 0 and self.api.code(self.handle, C.byref(code)):
                self.exit_code = int(code.value)
                return "clean" if self.exit_code == 0 else "abnormal"
            if wait == 0:
                self.observation = "进程已终止但退出码读取失败"
        except Exception:
            pass
        return "unknown"

    def close(self):
        if self.handle:
            self.api.close(self.handle)
            self.handle = None
