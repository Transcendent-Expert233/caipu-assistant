"""Disposable, project-local average acquisition previews."""
import json
import os
import time
from pathlib import Path
from tempfile import NamedTemporaryFile
from uuid import UUID
from zipfile import BadZipFile

import numpy as np

from .files import managed_path

CACHE = ".caipu_internal/acquisition_preview"
LIMIT = 40


def _files(directory):
    return sorted(directory.glob("preview_*.npz"), reverse=True)


def load_preview(path):
    with np.load(path, allow_pickle=False) as packet:
        info = json.loads(packet["metadata"].item())
        x, y = packet["wavelength_nm"], packet["intensity"]
        if info["version"] != 1 or x.ndim != 1 or x.shape != y.shape or not x.size:
            raise ValueError("预览缓存格式无效")
        return {**info, "wavelength_nm": x, "intensity": y}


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
    directory = _directory(root)
    identifier = str(UUID(record["spectrum_id"]))
    stamp = time.time_ns()
    target = directory / f"preview_{stamp:020d}_{identifier}.npz"
    metadata = {key: record.get(key) for key in (
        "spectrum_id", "actual_file", "round_number", "target_angle_deg", "nir_wavelength_nm", "experiment_id")}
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
    for path in _files(directory)[LIMIT:]:
        path.unlink(missing_ok=True)


def recent_previews(root, mode):
    for path in _files(managed_path(root, CACHE))[:LIMIT]:
        try:
            record = load_preview(path)
        except (OSError, ValueError, KeyError, EOFError, TypeError, BadZipFile):
            continue
        if record["mode"] == mode:
            yield record


def merge_previews(source, target):
    """Preserve the latest local and incoming caches independently of revisions."""
    import shutil

    files = _files(managed_path(source, CACHE))
    if not files:
        return
    directory = _directory(target)
    keep = sorted({path.name for path in files + _files(directory)}, reverse=True)[:LIMIT]
    for path in files:
        destination = directory / path.name
        if path.name in keep and not destination.exists():
            shutil.copy2(path, destination)
    for path in _files(directory):
        if path.name not in keep:
            path.unlink()
