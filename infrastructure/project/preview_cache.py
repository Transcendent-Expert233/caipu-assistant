"""Disposable, project-local average acquisition previews."""
from processing.position_identity import FIELDS as POSITION_FIELDS
import json
import os
import re
import stat
import sqlite3
import zlib
import shutil
from functools import lru_cache
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID
from zipfile import BadZipFile

import numpy as np

from utils.windows_paths import sqlite_uri
from .files import DATABASE_NAME, DESCRIPTOR_NAME, ProjectError, file_info, managed_path
from .spectrum_repository import registered_preview_rows
from .spectrum_files import pending_publications

CACHE = ".caipu_internal/acquisition_preview"
LIMIT = 40


MODES = {"numbered", "waveplate", "waveplate_ell14", "esp301"}
_OWNED = re.compile(r"preview_([0-9]{20})_([0-9a-f-]{36})\.npz\Z")
_INVALID = (OSError, ValueError, KeyError, EOFError, TypeError, BadZipFile, ProjectError, OverflowError, zlib.error, RecursionError, AttributeError)


def _files(directory):
    return sorted((p for p in directory.glob("preview_*.npz") if _OWNED.fullmatch(p.name)), reverse=True)


def load_preview(path):
    with np.load(path, allow_pickle=False) as packet:
        info = json.loads(packet["metadata"].item())
        x, y = packet["wavelength_nm"], packet["intensity"]
        if (info["version"] != 1 or info["mode"] not in MODES
                or not isinstance(info.get("actual_file"), str) or not info["actual_file"]
                or x.ndim != 1 or x.shape != y.shape or not x.size
                or x.dtype.kind not in "fiu" or y.dtype.kind not in "fiu"
                or not np.any(np.isfinite(x) & np.isfinite(y))):
            raise ValueError("预览缓存格式无效")
        return {**info, "wavelength_nm": x, "intensity": y}


def _validate_identity(record, filename):
    stamp, identifier = _OWNED.fullmatch(filename).groups()
    if (str(UUID(record["spectrum_id"])) != identifier
            or record["timestamp_ns"] != int(stamp)):
        raise ValueError("缓存文件名与光谱身份不符")


@lru_cache(maxsize=640)
def _describe(path, signature):
    # Validate each immutable file (including array CRCs) once per file generation.
    # Retain metadata only. The plot holds arrays for at most ten chosen identities.
    record = load_preview(path)
    _validate_identity(record, path.name)
    record.pop("wavelength_nm")
    record.pop("intensity")
    return record


def load_indexed(row):
    """Read only the exact validated cache generation selected for display."""
    path=row["cache_path"]
    def signature():
        st=file_info(path)
        if not stat.S_ISREG(st.st_mode):
            raise ValueError("预览缓存不是普通文件")
        return st.st_ino,st.st_mtime_ns,st.st_ctime_ns,st.st_size
    if signature()!=row["cache_signature"]:
        raise ValueError("预览缓存已变化")
    record=load_preview(path)
    _validate_identity(record,path.name)
    if record["mode"]!=row["mode"] or signature()!=row["cache_signature"]:
        raise ValueError("所选预览缓存身份已变化")
    return record


def _descriptors(directory):
    records, invalid = [], 0
    for path in _files(directory):
        try:
            st = file_info(path)
            if not stat.S_ISREG(st.st_mode):
                continue
            signature = (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_size)
            info = _describe(path, signature)
            records.append({**info, "cache_path": path, "cache_signature": signature})
        except _INVALID:
            # Not a validated entry we own; never delete arbitrary broken files.
            invalid += 1
    return records, invalid


def _authenticated(root, rows):
    """Filter before counting/truncating. Never open a formal SPE for a preview.

    The database is opened read-only, with the same long-path URI handling as
    the project repository. A plain directory without project metadata is the
    low-level NPZ codec/retention utility, not an actual project.
    """
    if not rows:
        return []
    database=managed_path(root,DATABASE_NAME)
    try:
        if not stat.S_ISREG(file_info(database).st_mode):
            raise ProjectError("项目数据库不是普通文件")
    except FileNotFoundError:
        try:
            file_info(managed_path(root,DESCRIPTOR_NAME))
        except FileNotFoundError:
            return rows
        raise ProjectError("项目数据库缺失，无法核验预览身份")
    connection=sqlite3.connect(f"{sqlite_uri(database)}mode=ro",uri=True,timeout=.25)
    try:
        connection.row_factory=sqlite3.Row
        registered=registered_preview_rows(connection,[r["spectrum_id"] for r in rows])
    finally:
        connection.close()
    valid={}
    for row in registered:
        try:
            info=file_info(managed_path(root,row["spectrum_path"]))
            if (stat.S_ISREG(info.st_mode) and info.st_size==row["file_size"]
                    and row["spectrum_path"].casefold() not in pending_publications(root)):
                valid[row["spectrum_id"]]=row["mode"]
        except (OSError,ProjectError):
            continue
    # Invalid/unknown identities are ignored, never used to displace valid
    # entries or unconditionally deleted as if their ownership were proven.
    return [r for r in rows if valid.get(r["spectrum_id"])==r["mode"]]


def trim_previews(root):
    rows,_=_descriptors(managed_path(root,CACHE))
    _,expired=_partition(_authenticated(root,rows))
    for row in expired:
        row["cache_path"].unlink(missing_ok=True)


def _partition(rows):
    seen, counts, keep, expired = set(), {}, [], []
    for row in rows:  # validated filename order: completion/write time, then identity
        mode = row["mode"]
        key = mode, row["spectrum_id"]
        count = counts.get(mode, 0)
        if key in seen or count >= LIMIT:
            expired.append(row)
        else:
            seen.add(key)
            counts[mode] = count + 1
            keep.append(row)
    return keep, expired


def preview_index(root, mode):
    rows, invalid = _descriptors(managed_path(root, CACHE))
    eligible=_authenticated(root,rows)
    keep,_=_partition(eligible)
    return [row for row in keep if row["mode"]==mode],invalid+len(rows)-len(eligible)


def _directory(root):
    path = managed_path(root, CACHE)
    path.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        try:
            import ctypes
            api = ctypes.windll.kernel32
            attributes = api.GetFileAttributesW(str(path.parent))
            if attributes != -1:
                api.SetFileAttributesW(str(path.parent), attributes | 2)
        except (AttributeError, OSError):
            pass
    return path


def save_preview(root, mode, record):
    if mode not in MODES:
        raise ValueError("未知采谱模式")
    identifier = str(UUID(record["spectrum_id"]))
    if not _authenticated(root,[{"spectrum_id":identifier,"mode":mode}]):
        raise ValueError("缓存光谱尚无可核验的本模式正式登记")
    directory = _directory(root)
    stamp = time.time_ns()
    target = directory / f"preview_{stamp:020d}_{identifier}.npz"
    metadata = {key: record.get(key) for key in (
        *POSITION_FIELDS, "spectrum_id", "actual_file", "round_number", "target_angle_deg", "nir_wavelength_nm", "experiment_id", "waveplate_controller_model","waveplate_serial_number","waveplate_controller_backend","target_logical_angle_deg","target_physical_angle_deg","actual_physical_angle_deg","actual_raw_angle_deg")}
    metadata.update(version=1, mode=mode, timestamp_ns=stamp, unit="wavelength_nm")
    try:
        with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            np.savez_compressed(handle, wavelength_nm=record["wavelength_nm"], intensity=record["intensity"],
                                metadata=json.dumps(metadata, ensure_ascii=False, allow_nan=False))
            handle.flush()
            os.fsync(handle.fileno())
        load_preview(temporary)
        os.replace(temporary, target)
    finally:
        if "temporary" in locals():
            temporary.unlink(missing_ok=True)
    trim_previews(root)


def recent_previews(root, mode):
    for row in preview_index(root, mode)[0]:
        try:
            yield load_indexed(row)
        except _INVALID:
            continue


def merge_previews(source, target):
    """Union valid generations, retain each mode independently, never touch SPE."""
    source_rows, _ = _descriptors(managed_path(source, CACHE))
    directory = _directory(target)
    dest_rows, _ = _descriptors(directory)
    # The incoming staging database will become authoritative on installation.
    # Prove a local candidate against its own project AND against that future
    # catalog. A false mode, removed or unregistered ID cannot beat a healthy
    # copy or occupy a mode's quota just because its stamp/NPZ parses.
    source_rows=_authenticated(source,source_rows)
    dest_rows=_authenticated(target,dest_rows)
    source_rows=_authenticated(target,source_rows)
    distinct = {row["cache_path"].name: row for row in source_rows + dest_rows}
    keep, _ = _partition([distinct[name] for name in sorted(distinct, reverse=True)])
    names = {row["cache_path"].name for row in keep}
    for row in keep:
        path = row["cache_path"]
        destination = directory / path.name
        if path != destination:
            # A selected source row came from a fully validated cache. A valid
            # same-name target would already have won the distinct[] selection.
            # A damaged regular target must not shadow the healthy source just
            # because it occupies that canonical filename. Never follow links
            # or overwrite a directory in the cache.
            try:
                if not stat.S_ISREG(file_info(destination).st_mode):
                    raise ProjectError(f"预览缓存合并目标不是普通文件：{destination}")
            except FileNotFoundError:
                pass
            temporary = None
            try:
                with NamedTemporaryFile(dir=directory, suffix=".tmp", delete=False) as out:
                    temporary = Path(out.name)
                    with path.open("rb") as inp:
                        shutil.copyfileobj(inp, out)
                    out.flush()
                    os.fsync(out.fileno())
                copied = load_preview(temporary)
                _validate_identity(copied, destination.name)
                if copied["mode"] != row["mode"]:
                    raise ValueError("缓存复制期间采谱模式发生变化")
                os.replace(temporary, destination)
            finally:
                if temporary is not None:temporary.unlink(missing_ok=True)
    for row in dest_rows:
        if row["cache_path"].name not in names:
            row["cache_path"].unlink(missing_ok=True)
