# -*- coding: utf-8 -*-

"""Small helpers for crash-safe user-editable JSON files."""

from __future__ import annotations

from utils.windows_paths import disk
import json
import os
import shutil
from datetime import datetime
from pathlib import Path


def atomic_write_json(path, data) -> Path:
    """Write JSON through a same-directory temporary file and atomically replace it."""

    path = Path(path)
    disk(path.parent).mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with disk(temporary).open("w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
            handle.flush()
            try:
                os.fsync(handle.fileno())
            except OSError:
                pass
        os.replace(disk(temporary), disk(path))
    finally:
        try:
            if disk(temporary).exists():
                disk(temporary).unlink()
        except OSError:
            pass
    return path


def backup_corrupt_file(path, label="corrupt") -> Path | None:
    """Preserve an unreadable user file before replacing it with defaults."""

    path = Path(path)
    if not disk(path).exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    candidate = path.with_name(f"{path.stem}.{label}-{stamp}{path.suffix}")
    index = 2
    while disk(candidate).exists():
        candidate = path.with_name(
            f"{path.stem}.{label}-{stamp}__{index:03d}{path.suffix}"
        )
        index += 1
    shutil.copy2(disk(path), disk(candidate))
    return candidate
