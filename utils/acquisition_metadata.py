# -*- coding: utf-8 -*-

import csv
import json
import os
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from app_info import APP_VERSION


MANIFEST_FIELDS = [
    "app_version",
    "timestamp",
    "status",
    "spe_file",
    "metadata_file",
    "experiment_type_number",
    "round_number",
    "background_type",
    "polarization",
    "sample",
    "grating",
    "ir_power_mw",
    "ir_power_location",
    "ir_center_wavenumber_cm",
    "nir_power_mw",
    "nir_power_location",
    "delay",
    "shutter_mode",
    "exposure_seconds",
    "exposures_per_frame",
    "frame_combination",
    "frames_to_store",
    "waveplate_serial_number",
    "waveplate_type",
    "target_angle_deg",
    "actual_angle_deg",
    "sequence_index",
    "sequence_total",
    "settling_time_seconds",
    "message",
]


def utc_local_timestamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def write_json_atomic(path, data):
    path = Path(path)
    if isinstance(data, dict):
        data = dict(data)
        data["app_version"] = APP_VERSION
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")

    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)

    os.replace(temporary, path)
    return path


def append_manifest(folder, metadata):
    folder = Path(folder)
    metadata = dict(metadata or {})
    metadata["app_version"] = APP_VERSION
    folder.mkdir(parents=True, exist_ok=True)
    manifest_path = folder / "acquisition_manifest.csv"
    exists = manifest_path.exists()

    row = {field: metadata.get(field, "") for field in MANIFEST_FIELDS}

    with manifest_path.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=MANIFEST_FIELDS)
        if not exists:
            writer.writeheader()
        writer.writerow(row)

    return manifest_path


def _remove_empty_backup_directories(path):
    """删除安全覆盖产生的空目录，不触碰其他目录。"""

    current = Path(path)
    while True:
        try:
            if current.name == "_LightField_safe_overwrite_backup":
                if current.exists() and not any(current.iterdir()):
                    current.rmdir()
                break

            if current.exists() and not any(current.iterdir()):
                parent = current.parent
                current.rmdir()
                current = parent
                continue
        except Exception:
            pass
        break


def create_safe_backups(paths):
    """将待覆盖文件移动到保存目录之外的事务备份目录。

    LightField 在目标目录中只看到本次即将生成的新文件。返回值格式为
    ``{原路径: 备份路径}``，供提交或回滚本次覆盖事务使用。
    """

    existing_sources = [Path(path) for path in paths if Path(path).exists()]
    if not existing_sources:
        return {}

    output_folder = existing_sources[0].parent
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    transaction_id = uuid.uuid4().hex[:8]
    backup_root = (
        output_folder.parent
        / "_LightField_safe_overwrite_backup"
        / f"{output_folder.name}_{timestamp}_{transaction_id}"
    )
    backup_root.mkdir(parents=True, exist_ok=False)

    backup_map = {}

    try:
        for source in existing_sources:
            if source.parent != output_folder:
                raise ValueError("安全覆盖的文件必须位于同一个保存文件夹中")

            backup = backup_root / source.name
            shutil.move(str(source), str(backup))

            if source.exists() or not backup.exists():
                raise RuntimeError(f"无法完整移走待覆盖文件：{source.name}")

            backup_map[str(source)] = str(backup)

    except Exception:
        # 事务失败时按逆序恢复已移动文件，保持覆盖前的数据状态。
        for original_text, backup_text in reversed(list(backup_map.items())):
            original = Path(original_text)
            backup = Path(backup_text)
            if backup.exists() and not original.exists():
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(original))
        _remove_empty_backup_directories(backup_root)
        raise

    return backup_map


def restore_backups(backup_map, remove_new_files=True):
    messages = []
    backup_parents = set()

    for original_text, backup_text in dict(backup_map or {}).items():
        original = Path(original_text)
        backup = Path(backup_text)
        backup_parents.add(backup.parent)

        if remove_new_files and original.exists():
            try:
                original.unlink()
            except Exception as exc:
                messages.append(f"删除失败 {original}: {exc}")

        if backup.exists():
            try:
                original.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(backup), str(original))
                messages.append(f"已恢复原文件：{original.name}")
            except Exception as exc:
                messages.append(f"恢复原文件失败 {original}: {exc}")

    for parent in backup_parents:
        _remove_empty_backup_directories(parent)

    return messages


def discard_backups(backup_map):
    messages = []
    backup_parents = set()

    for backup_text in dict(backup_map or {}).values():
        backup = Path(backup_text)
        backup_parents.add(backup.parent)
        if backup.exists():
            try:
                backup.unlink()
                messages.append(f"已删除覆盖备份：{backup.name}")
            except Exception as exc:
                messages.append(f"删除覆盖备份失败 {backup}: {exc}")

    for parent in backup_parents:
        _remove_empty_backup_directories(parent)

    return messages

def move_aborted_file(path, output_folder):
    path = Path(path)
    if not path.exists():
        return None

    aborted_folder = Path(output_folder) / "aborted"
    aborted_folder.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    target = aborted_folder / f"{path.stem}-aborted-{timestamp}{path.suffix}"

    counter = 1
    while target.exists():
        target = aborted_folder / (
            f"{path.stem}-aborted-{timestamp}-{counter:02d}{path.suffix}"
        )
        counter += 1

    shutil.move(str(path), str(target))
    return target
