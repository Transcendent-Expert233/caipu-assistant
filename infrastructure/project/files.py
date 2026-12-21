"""Paths and durable file primitives for the project store."""

from utils.windows_paths import disk
import hashlib
import json
import os
import stat
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile

DATABASE_NAME = "project.db"
DESCRIPTOR_NAME = "project.json"
ASSET_DIR = "项目数据资产"
PROJECT_DIRS = ("Experiments", ASSET_DIR, "导出")


class ProjectError(RuntimeError):
    """A project cannot be opened, changed, or validated."""


def canonical_json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def file_info(path):
    info = disk(path).lstat()
    if stat.S_ISLNK(info.st_mode) or (
        getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    ):
        raise ProjectError(f"项目路径包含链接或重解析点：{path}")
    return info


def managed_path(root, relative):
    posix = PurePosixPath(relative)
    windows = PureWindowsPath(relative)
    if (
        not posix.parts or relative != posix.as_posix() or posix.is_absolute()
        or windows.drive or windows.root or "\\" in relative or ".." in posix.parts
        or any(part.endswith((" ", ".")) or PureWindowsPath(part).is_reserved()
               or any(ord(ch) < 32 or ch in '<>:"|?*' for ch in part)
               for part in posix.parts)
    ):
        raise ProjectError(f"无效的项目相对路径：{relative!r}")

    path = root
    for part in posix.parts:
        path = path / part
        try:
            file_info(path)
        except FileNotFoundError:
            break
    return root.joinpath(*posix.parts)


def require_file(path):
    if not stat.S_ISREG(file_info(path).st_mode):
        raise ProjectError(f"需要常规文件：{path}")
    return path


def sync_directory(path):
    # Windows does not expose directory fsync through the Python file APIs.
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_json(path, value):
    path = Path(path)
    payload = canonical_json(value) + "\n"
    disk(path.parent).mkdir(parents=True, exist_ok=True)
    handle = NamedTemporaryFile(mode="w", encoding="utf-8", dir=disk(path.parent),
                                prefix=".caipu-json-", suffix=".tmp", delete=False)
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(disk(temporary), disk(path))
        sync_directory(path.parent)
    finally:
        disk(temporary).unlink(missing_ok=True)


def sha256_stream(handle):
    digest = hashlib.sha256()
    for block in iter(lambda: handle.read(1024 * 1024), b""):
        digest.update(block)
    return digest.hexdigest()


def sha256_file(path):
    with disk(path).open("rb") as handle:
        return sha256_stream(handle)
