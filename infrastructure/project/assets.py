"""Immutable numeric files and the SQLite journal for interrupted publishes."""

from utils.windows_paths import children, disk, exists_checked, logical
import json
import os
import re
import stat
from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID, uuid4
from zipfile import BadZipFile

import numpy as np

from .files import (
    ASSET_DIR, ProjectError, canonical_json, file_info, managed_path, require_file,
    sha256_file, sha256_stream, sync_directory,
)
from .repository import utc_now

ARRAY_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9]*\Z")
ARRAY_KINDS = "biufc"


@dataclass(frozen=True)
class AssetRef:
    project_uuid: str
    asset_id: str


@dataclass(frozen=True)
class IntegrityIssue:
    code: str
    relative_path: str
    asset_id: str | None = None


def _array_manifest(arrays):
    return {name: {"shape": list(array.shape), "dtype": array.dtype.str}
            for name, array in arrays.items()}


def _validated_arrays(arrays, file_format):
    if file_format not in ("npz", "npy"):
        raise ProjectError("数组格式须为 npz 或 npy。")
    if not isinstance(arrays, Mapping):
        raise ProjectError("数组须以名称到数值数组的映射传入。")
    if not arrays or (file_format == "npy" and len(arrays) != 1):
        raise ProjectError("NPZ 至少需要一个数组，NPY 需要恰好一个数组。")
    prepared = {}
    for name, value in arrays.items():
        if not isinstance(name, str) or not ARRAY_NAME.fullmatch(name) or name in {"file", "allow_pickle"}:
            raise ProjectError(f"无效的数组名称：{name!r}")
        array = np.asarray(value)
        if array.dtype.kind not in ARRAY_KINDS:
            raise ProjectError(f"数组 {name} 必须使用实数、复数、整数或布尔类型。")
        prepared[name] = array
    return prepared


def _read_arrays(handle, file_format, manifest, *, validate_only=False):
    try:
        return _decode_arrays(handle, file_format, manifest, validate_only=validate_only)
    except (BadZipFile, EOFError, KeyError, ValueError) as exc:
        raise ProjectError(f"无法解析数组文件：{exc}") from exc


def _decode_arrays(handle, file_format, manifest, *, validate_only):
    loaded = np.load(handle, allow_pickle=False)
    if isinstance(loaded, np.lib.npyio.NpzFile):
        with loaded:
            if file_format != "npz" or sorted(loaded.files) != sorted(manifest):
                raise ProjectError("NPZ 中的数组名称与资产索引不符。")
            arrays = {}
            for key, info in manifest.items():
                array = loaded[key]
                _validate_array(key, array, info)
                if not validate_only:
                    arrays[key] = array
            return arrays
    if file_format != "npy" or len(manifest) != 1:
        raise ProjectError("文件格式与资产索引不符。")
    key, info = next(iter(manifest.items()))
    _validate_array(key, loaded, info)
    return {key: loaded} if not validate_only else {}


def _validate_array(key, array, info):
    if (
        array.dtype.kind not in ARRAY_KINDS or list(array.shape) != info["shape"]
        or array.dtype.str != info["dtype"]
    ):
        raise ProjectError(f"数组 {key} 的形状或类型与资产索引不符。")


class ArrayStore:
    def __init__(self, root, project_uuid, repository):
        self.root = root
        self.project_uuid = project_uuid
        self.repository = repository

    def write(self, arrays, *, file_format="npz"):
        arrays = _validated_arrays(arrays, file_format)
        asset_id = str(uuid4())
        relative = f"{ASSET_DIR}/{asset_id}.{file_format}"
        temporary = f"{ASSET_DIR}/.{asset_id}.{file_format}.tmp"
        stage = managed_path(self.root, temporary)
        final = managed_path(self.root, relative)
        manifest = _array_manifest(arrays)
        created = False
        try:
            # The intent becomes durable only after the staged file is readable.
            with self.repository.transaction() as sql:
                if exists_checked(final):
                    raise ProjectError(f"数组目标已存在：{relative}")
                with disk(stage).open("xb") as handle:
                    created = True
                    if file_format == "npz":
                        np.savez_compressed(handle, **arrays)
                    else:
                        np.save(handle, next(iter(arrays.values())), allow_pickle=False)
                    handle.flush()
                    os.fsync(handle.fileno())
                with disk(stage).open("rb") as handle:
                    _read_arrays(handle, file_format, manifest, validate_only=True)
                attributes = disk(stage).stat()
                sha256 = sha256_file(stage)
                sync_directory(stage.parent)
                sql.execute(
                    """INSERT INTO pending_asset_writes
                       (asset_id, temporary_path, relative_path, sha256, file_size, modified_ns,
                        arrays_json, format, created_at)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (asset_id, temporary, relative, sha256, attributes.st_size,
                     attributes.st_mtime_ns, canonical_json(manifest), file_format, utc_now()),
                )
        except BaseException:
            # An uncertain commit must leave the file available for recovery.
            if created and self.repository.connection.execute(
                "SELECT 1 FROM pending_asset_writes WHERE asset_id = ?", (asset_id,)
            ).fetchone() is None:
                disk(stage).unlink(missing_ok=True)
            raise

        return self._publish(asset_id, recover=False)

    def recover(self, asset_id):
        return self._publish(str(UUID(asset_id)), recover=True)

    def _publish(self, asset_id, *, recover):
        with self.repository.transaction() as sql:
            intent = sql.execute(
                "SELECT * FROM pending_asset_writes WHERE asset_id = ?", (asset_id,)
            ).fetchone()
            if intent is None:
                if self._get(asset_id) is not None:
                    return AssetRef(self.project_uuid, asset_id)
                raise ProjectError(f"找不到写入记录：{asset_id}")
            expected = f"{ASSET_DIR}/{asset_id}.{intent['format']}"
            expected_temp = f"{ASSET_DIR}/.{asset_id}.{intent['format']}.tmp"
            if intent["relative_path"] != expected or intent["temporary_path"] != expected_temp:
                raise ProjectError("写入日志路径与数组资产身份不符。")
            stage = managed_path(self.root, expected_temp)
            final = managed_path(self.root, expected)
            if exists_checked(final) and (exists_checked(stage) or not recover):
                raise ProjectError(f"数组目标已存在：{expected}")
            candidate = final if exists_checked(final) else stage
            attributes = disk(require_file(candidate)).stat()
            if attributes.st_size != intent["file_size"]:
                raise ProjectError("暂存数组大小与写入日志不符。")
            if recover or attributes.st_mtime_ns != intent["modified_ns"]:
                if sha256_file(candidate) != intent["sha256"]:
                    raise ProjectError("暂存数组 SHA-256 与写入日志不符。")
                with disk(candidate).open("rb") as handle:
                    _read_arrays(handle, intent["format"], json.loads(intent["arrays_json"]),
                                 validate_only=True)
            if candidate == stage:
                os.replace(disk(stage), disk(final))
            sync_directory(final.parent)
            now = utc_now()
            sql.execute(
                """INSERT INTO data_assets
                (asset_id, asset_type, relative_path, path_key, original_filename, format, file_size,
                 modified_ns, sha256, arrays_json, source_type, created_at, last_verified_at)
                VALUES (?, 'array', ?, ?, ?, ?, ?, ?, ?, ?, 'generated', ?, ?)""",
                (asset_id, expected, expected.casefold(), final.name, intent["format"],
                 disk(final).stat().st_size, disk(final).stat().st_mtime_ns, intent["sha256"],
                 intent["arrays_json"], intent["created_at"], now),
            )
            sql.execute("DELETE FROM pending_asset_writes WHERE asset_id = ?", (asset_id,))
        return AssetRef(self.project_uuid, asset_id)

    def _get(self, asset_id):
        return self.repository.connection.execute(
            "SELECT * FROM data_assets WHERE asset_id = ?", (asset_id,)
        ).fetchone()

    def read(self, ref, *, verify_hash=False):
        if ref.project_uuid != self.project_uuid:
            raise ProjectError("该资产引用属于其他项目。")
        row = self._get(ref.asset_id)
        if row is None or row["asset_type"] != "array" or row["availability_status"] != "available":
            raise ProjectError(f"数组资产不可用：{ref.asset_id}")
        path = self._asset_path(row)
        with disk(require_file(path)).open("rb") as handle:
            info = os.fstat(handle.fileno())
            if info.st_size != row["file_size"]:
                raise ProjectError(f"数组资产大小不符：{row['relative_path']}")
            if verify_hash or info.st_mtime_ns != row["modified_ns"]:
                if sha256_stream(handle) != row["sha256"]:
                    raise ProjectError(f"数组资产 SHA-256 不符：{row['relative_path']}")
                handle.seek(0)
            return _read_arrays(handle, row["format"], json.loads(row["arrays_json"]))

    def _asset_path(self, row):
        relative = row["relative_path"]
        if row["asset_type"] == "array":
            expected = f"{ASSET_DIR}/{row['asset_id']}.{row['format']}"
            if relative != expected:
                raise ProjectError(f"数组资产路径与身份不符：{relative}")
        return managed_path(self.root, relative)

    def inspect(self, *, full=False, progress=None):
        issues = []
        with self.repository.transaction(write=False) as sql:
            registered = set()
            total = 0
            if progress is not None:
                total = sql.execute(
                    "SELECT count(*) FROM data_assets WHERE availability_status <> 'user_removed'"
                ).fetchone()[0]
            for row in sql.execute("SELECT * FROM data_assets WHERE availability_status <> 'user_removed'"):
                registered.add(row["relative_path"])
                if progress is not None:
                    progress(f"校验已登记文件 {len(registered)}/{total} · {row['relative_path']}")
                issue = self._inspect_file(row, full=full)
                if issue is not None:
                    issues.append(issue)
            for row in sql.execute(
                """SELECT a.asset_id, a.asset_type, a.format, a.file_size, a.modified_ns, a.sha256,
                          'available' AS availability_status, r.relative_path
                   FROM removed_spectrum_files r JOIN data_assets a ON a.asset_id=r.asset_id"""
            ):
                registered.add(row["relative_path"])
                if progress is not None:
                    progress(f"校验回收区 · {row['relative_path']}")
                issue = self._inspect_file(row, full=full)
                if issue is not None:
                    issues.append(issue)
            from .spectrum_files import REMOVED_DIR
            retained = managed_path(self.root, REMOVED_DIR)
            if disk(retained).is_dir():
                for path in (logical(found) for found in disk(retained).glob("*/*")):
                    relative = path.relative_to(self.root).as_posix()
                    if relative not in registered:
                        issues.append(IntegrityIssue("orphan_file", relative))
            pending = set()
            for row in sql.execute("SELECT * FROM pending_asset_writes"):
                pending.update((row["relative_path"], row["temporary_path"]))
                issues.append(IntegrityIssue("pending_write", row["relative_path"], row["asset_id"]))
            directory = managed_path(self.root, ASSET_DIR)
            for path in sorted(children(directory)):
                relative = f"{ASSET_DIR}/{path.name}"
                if relative not in registered and relative not in pending:
                    code = "temporary_file" if path.name.endswith(".tmp") else "orphan_file"
                    issues.append(IntegrityIssue(code, relative))

            for table, key in (("acquisition_tasks", "acquisition_task_id"),
                               ("processing_steps", "step_id")):
                for row in sql.execute(f"SELECT {key} FROM {table} WHERE status = 'running'"):
                    issues.append(IntegrityIssue("running_record", table, row[0]))
        return issues

    def _inspect_file(self, row, *, full):
        relative, asset_id = row["relative_path"], row["asset_id"]
        try:
            path = self._asset_path(row)
            info = file_info(path)
            if not stat.S_ISREG(info.st_mode):
                return IntegrityIssue("invalid_path", relative, asset_id)
            if info.st_size != row["file_size"]:
                return IntegrityIssue("size_mismatch", relative, asset_id)
            if (full or info.st_mtime_ns != row["modified_ns"] or
                row["availability_status"] in {"missing", "pending_removal", "modified"}):
                if sha256_file(path) != row["sha256"]:
                    return IntegrityIssue("hash_mismatch", relative, asset_id)
        except FileNotFoundError:
            if row["availability_status"] in {"missing", "pending_removal"}:
                return None
            return IntegrityIssue("missing_file", relative, asset_id)
        except (OSError, ProjectError):
            return IntegrityIssue("invalid_path", relative, asset_id)
        return None
