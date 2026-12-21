"""Keep user-visible path identity separate from a Windows file-system argument."""
import errno
import os
from pathlib import Path, PureWindowsPath
from urllib.parse import quote

_PREFIX = "\\\\?\\"
_UNC = _PREFIX + "UNC\\"


def utf16_units(value):
    return len(str(value).encode("utf-16-le", "surrogatepass")) // 2


def logical(value):
    """Strip only standard drive/UNC transport prefixes; never normalize Unicode."""
    if os.name != "nt":
        return Path(value)
    raw = os.fspath(value).replace("/", "\\")
    if raw.upper().startswith(_UNC.upper()):
        raw = "\\\\" + raw[len(_UNC):]
    elif raw.startswith(_PREFIX):
        raw = raw[len(_PREFIX):]
        if len(raw) < 3 or raw[1:3] != ":\\" or not raw[0].isascii() or not raw[0].isalpha():
            raise ValueError("不支持此 Windows 设备路径。")
    elif raw.startswith("\\\\.\\"):
        raise ValueError("不支持此 Windows 设备路径。")
    return Path(raw)


def external(value):
    """Normalize an external GUI/CLI choice without resolving symlinks or case."""
    path = logical(value).expanduser().absolute()
    if os.name == "nt" and ".." in path.parts:
        # Ordinary Win32 applies lexical dot-segment normalization before
        # opening files. Do that here, not on managed relative paths, before
        # converting to the extended file API that treats '..' literally.
        return Path(os.path.normpath(path))
    return path


def disk(value, *, force=False):
    """Native file APIs only; Qt, SQLite, Shell and COM have separate contracts."""
    path = logical(value)
    if os.name != "nt":
        return path
    absolute = path.absolute()
    # Short ordinary paths keep their original Win32 semantics; in particular
    # hardware APIs do not receive this adapter. Leave enough space for globs,
    # temp names and SQLite journals near the traditional boundary.
    if not force and utf16_units(absolute) < 224:
        return path
    if not absolute.is_absolute() or ".." in absolute.parts:
        raise ValueError("较深目录需使用不含上级跳转的绝对路径。")
    for part in absolute.parts[1:]:
        if (part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
                or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part)):
            raise ValueError(f"不支持的 Windows 文件名：{part!r}")
    text = str(absolute)
    return Path(_UNC + text[2:] if text.startswith("\\\\") else _PREFIX + text)


def resolved(value, *, strict=False):
    return logical(disk(value).resolve(strict=strict))


def children(value):
    # Directory enumeration must raise I/O errors rather than report them as
    # a successful empty listing, and return logical children for display/DB.
    folder = logical(value)
    for item in disk(folder).iterdir():
        yield folder / item.name


def exists_checked(value):
    """Only genuine absence counts as missing; propagate sharing/access errors."""
    try:
        disk(value).stat()
    except FileNotFoundError:
        return False
    return True


def sqlite_uri(path):
    """SQLite file: URI with no authority field for a long Windows filename.
    Encode every separator, '?' and '#' rather than treating them as URI syntax.
    Caller retains its original rw/rwc mode and same-directory WAL/SHM.
    """
    native = disk(path)
    if os.name == "nt" and str(native).startswith(_PREFIX):
        return "file:" + quote(str(native), safe="") + "?vfs=win32-longpath&"
    return logical(path).as_uri() + "?"


def component_limit(folder):
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        volume = ctypes.create_unicode_buffer(32768)
        kernel = ctypes.windll.kernel32
        maximum = wintypes.DWORD()
        ancestor = logical(folder)
        while not exists_checked(ancestor) and ancestor != ancestor.parent:
            ancestor = ancestor.parent
        if (kernel.GetVolumePathNameW(str(disk(ancestor)), volume, len(volume))
                and kernel.GetVolumeInformationW(volume.value, None, 0, None,
                    ctypes.byref(maximum), None, None, 0) and maximum.value):
            return maximum.value
    return 255  # conservative local Windows default if the API is unavailable


def fit_stem(stem, suffix, limit):
    budget = limit - utf16_units(suffix)
    if budget < 1:
        raise ValueError("自动命名后缀超过卷允许的单个文件名长度。")
    used = 0
    for i, ch in enumerate(stem):
        used += utf16_units(ch)
        if used > budget:
            return stem[:i]
    return stem


def _read_denial(exc):
    """CRT open can discard WinError 32 and report EACCES. A read-only probe of
    that exact existing pathname can distinguish a sharing violation. Never
    retry a write or create/open a missing file during error reporting.
    """
    if os.name != "nt" or not isinstance(exc, PermissionError) or not getattr(exc, "filename", None):
        return None
    try:
        import ctypes
        from ctypes import wintypes
        api = ctypes.WinDLL("kernel32", use_last_error=True)
        open_file = api.CreateFileW
        open_file.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                              wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
        open_file.restype = wintypes.HANDLE
        h = open_file(str(disk(exc.filename)), 0x80000000, 7, None, 3, 0, None)
        if h == ctypes.c_void_p(-1).value:
            return ctypes.get_last_error()
        api.CloseHandle.argtypes = [wintypes.HANDLE]
        api.CloseHandle(h)
    except (OSError, ValueError, TypeError):
        pass
    return None


def problem(stage, path, exc):
    code = getattr(exc, "winerror", None) or _read_denial(exc)
    if code == 206 or getattr(exc, "errno", None) == errno.ENAMETOOLONG:
        hint = "文件名或路径超过该接口限制"
    elif code in (32, 33):
        hint = "文件正被占用，请关闭正在使用该文件的程序"
    elif code == 5:
        hint = "无访问权限"
    elif isinstance(exc, PermissionError):
        hint = "访问被拒绝，请检查权限或文件占用"
    elif isinstance(exc, FileExistsError):
        hint = "目标已存在"
    elif isinstance(exc, FileNotFoundError):
        hint = "未找到文件或目录"
    else:
        hint = ""
    raw = str(exc)
    # OSError uses repr(filename), so remove both escaped and literal prefixes.
    for prefix in (_UNC, _PREFIX):
        replacement = "\\\\" if prefix == _UNC else ""
        raw = raw.replace(repr(prefix)[1:-1], repr(replacement)[1:-1]).replace(prefix, replacement)
    import re
    raw = re.sub(r"(?i)\.caipu-file-work[\\/]+[0-9a-f-]{36}[\\/]+(?:\d+(?:\.\w+)?|operation\.json)", "（项目内部暂存文件）", raw)
    return f"{stage}：{logical(path)}\n{hint + '；' if hint else ''}{raw}"
