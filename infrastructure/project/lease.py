"""Process-wide serialization for access and directory replacement."""

from utils.windows_paths import logical
from utils.windows_paths import disk, exists_checked, resolved
import errno
import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .files import ProjectError, file_info, require_file, sync_directory


def project_path(path):
    path = logical(path).expanduser().absolute()
    return resolved(path.parent, strict=True) / path.name


def companion(path, purpose):
    key = hashlib.sha256(path.name.casefold().encode("utf-8")).hexdigest()[:24]
    return path.parent / f".caipu-{purpose}-{key}"


@contextmanager
def _companion_gate(path, timeout):
    """Serialize opening a companion file against retiring its pathname."""
    if os.name == "nt":
        try:
            import win32event
        except ImportError as exc:
            raise ProjectError("缺少 pywin32，请安装程序依赖。") from exc

        key = hashlib.sha256(str(path).casefold().encode("utf-8")).hexdigest()
        mutex = win32event.CreateMutex(None, False, f"Global\\CaipuProjectLease-{key}")
        try:
            status = win32event.WaitForSingleObject(mutex, max(0, int(timeout * 1000)))
            acquired = status in (win32event.WAIT_OBJECT_0, win32event.WAIT_ABANDONED)
            try:
                yield acquired
            finally:
                if acquired:
                    win32event.ReleaseMutex(mutex)
        finally:
            mutex.Close()
        return

    import fcntl

    # On POSIX the parent directory is stable even while the project is moved.
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    break
                time.sleep(0.05)
            else:
                yield True
                break
    finally:
        os.close(fd)


class ProjectLease:
    def __init__(self, path, *, timeout=0):
        self.root = path
        self.timeout = timeout
        self.handle = None

    def __enter__(self):
        path = companion(self.root, "lock")
        deadline = time.monotonic() + self.timeout
        while True:
            with _companion_gate(path, max(0, deadline - time.monotonic())) as acquired:
                if acquired:
                    if exists_checked(path) or disk(path).is_symlink():
                        require_file(path)
                    self.handle = disk(path).open("a+b")
                    locked = False
                    try:
                        if os.fstat(self.handle.fileno()).st_size == 0:
                            self.handle.write(b"0")
                            self.handle.flush()
                        locked = self._try_lock()
                        if locked:
                            return self
                    finally:
                        if not locked:
                            self.__exit__()
            if time.monotonic() >= deadline:
                raise ProjectError(f"项目正在使用，请先关闭并重试：{self.root}")
            time.sleep(0.05)

    def recycle_companion(self, send_to_trash):
        """Close the held lease and recycle its exact file while openings are gated."""
        path = companion(self.root, "lock")
        with _companion_gate(path, 15) as acquired:
            if not acquired:
                raise ProjectError("项目锁暂时无法清理，请稍后检查。")
            if self.handle is None:
                raise ProjectError("项目锁已释放。")
            require_file(path)
            self.__exit__()
            send_to_trash(path)
            if exists_checked(path) or disk(path).is_symlink():
                raise OSError("项目锁文件仍在原位置。")

    def _try_lock(self):
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            return False

    def __exit__(self, exc_type=None, exc=None, traceback=None):
        if self.handle is not None:
            self.handle.close()
            self.handle = None


def rename_without_replacement(source, target):
    """Publish on the same filesystem without replacing a concurrent destination."""
    import ctypes
    import sys

    try:
        if os.name == "nt":
            os.rename(disk(source), disk(target))
            return
        libc = ctypes.CDLL(None, use_errno=True)
        paths = (os.fsencode(source), os.fsencode(target))
        if sys.platform == "darwin" and hasattr(libc, "renamex_np"):
            rename = libc.renamex_np
            rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
            result = rename(*paths, 0x00000004)  # RENAME_EXCL
        elif sys.platform.startswith("linux") and hasattr(libc, "renameat2"):
            rename = libc.renameat2
            rename.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
            result = rename(-100, paths[0], -100, paths[1], 1)  # AT_FDCWD, RENAME_NOREPLACE
        else:
            raise ProjectError("当前平台不支持禁止覆盖的项目发布操作。")
        if result:
            error = ctypes.get_errno()
            if error in {errno.ENOSYS, errno.EINVAL, errno.EOPNOTSUPP}:
                raise ProjectError("目标文件系统不支持禁止覆盖的项目发布，请更换导出位置。")
            raise OSError(error, os.strerror(error), target)
    except FileExistsError as exc:
        raise ProjectError(f"目标位置已存在，请选择新的名称或位置：{target}") from exc


def recover_swap(root):
    """Roll back an interrupted uncommitted swap, or finish committed cleanup."""
    import json
    import shutil
    from .files import DESCRIPTOR_NAME, managed_path

    work = companion(root, "update")
    if not exists_checked(work) and not disk(work).is_symlink():
        return False
    file_info(work)
    if exists_checked(root) or disk(root).is_symlink():
        file_info(root)
    journal = require_file(managed_path(work, "journal.json"))
    state = json.loads(disk(journal).read_text(encoding="utf-8"))
    if state.get("target") != root.name or type(state.get("committed")) is not bool:
        raise ProjectError(f"项目更新记录无法识别，请保留并检查：{work}")
    staging_name = state.get("staging")
    if (
        not isinstance(staging_name, str) or not staging_name.startswith(".caipu-stage-")
        or Path(staging_name).name != staging_name
    ):
        raise ProjectError(f"项目更新暂存位置无法识别，请保留并检查：{work}")
    staging_dir = managed_path(root.parent, staging_name)
    old = managed_path(work, "previous")
    new = managed_path(work, "incoming")
    if exists_checked(old):
        if state["committed"]:
            if not disk(root).is_dir():
                raise ProjectError(f"更新已提交但项目目录缺失，回滚副本位于：{old}")
        else:
            if exists_checked(root):
                if exists_checked(new):
                    raise ProjectError(f"发现多个项目副本，请保留并检查：{work}")
                current = require_file(managed_path(root, DESCRIPTOR_NAME))
                if json.loads(disk(current).read_text(encoding="utf-8")).get("project_uuid") != state["project_uuid"]:
                    raise ProjectError(f"当前位置有不同项目，回滚副本位于：{old}")
                os.rename(disk(root), disk(new))
            os.rename(disk(old), disk(root))
            sync_directory(root.parent)
            sync_directory(work)
    if not disk(root).is_dir():
        raise ProjectError(f"项目目录缺失，请保留并检查：{work}")
    for directory in (new, old):
        if exists_checked(directory):
            shutil.rmtree(disk(directory, force=True))
    if disk(staging_dir).is_dir():
        shutil.rmtree(disk(staging_dir, force=True))
    disk(journal).unlink()
    disk(work).rmdir()
    sync_directory(root.parent)
    return True
