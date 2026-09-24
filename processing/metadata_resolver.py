# -*- coding: utf-8 -*-

"""SPE、同名 JSON、manifest 和文件名元数据合并与冲突报告。"""

from __future__ import annotations

import csv
import re
from pathlib import Path
from typing import Any

from processing.spectrum_models import MetadataConflict


INSTRUMENT_FIELDS = (
    "exposure_seconds",
    "frame_count",
    "exposures_per_frame",
    "frame_combination",
)


def _as_float(value):
    try:
        if value in (None, ""):
            return None
        return float(value)
    except (TypeError, ValueError):
        return None


def _as_int(value):
    try:
        if value in (None, ""):
            return None
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _normalize_mode(value):
    text = str(value or "").strip().lower()
    aliases = {
        "avg": "average",
        "average": "average",
        "sum": "sum",
        "none": "none",
        "": None,
    }
    return aliases.get(text, text or None)


def parse_filename_metadata(path: Path) -> dict[str, Any]:
    stem = Path(path).stem
    metadata: dict[str, Any] = {}

    match = re.match(r"^\s*(\d{1,3})-(\d{1,3})(?:-|$)", stem)
    if match:
        metadata["experiment_type_number"] = int(match.group(1))
        metadata["round_number"] = int(match.group(2))

    if re.search(r"(?:^|[-_\s])NIR\s*BG(?:$|[-_\s])", stem, re.I):
        metadata["background_type"] = "NIR BG"
    elif re.search(r"(?:^|[-_\s])IR\s*BG(?:$|[-_\s])", stem, re.I):
        metadata["background_type"] = "IR BG"

    # 偏振标签在 JSON/manifest 缺失时可由标准文件名恢复。只接受
    # 偏振标签按独立词组匹配，使普通样品名中的相同字母组合保持为样品文本。
    polarization_matches = {
        match.group(1).upper()
        for match in re.finditer(
            r"(?:^|[-_\s])([SP]{3}|LCP|RCP)(?=$|[-_\s])",
            stem,
            re.I,
        )
    }
    if len(polarization_matches) == 1:
        metadata["polarization"] = next(iter(polarization_matches))

    # 同时支持完整组合格式和简洁格式：1s(5 exp per frame, avg)×3 / 1s×3
    summary = re.search(
        r"(?P<exposure>\d+(?:\.\d+)?)s"
        r"(?:\((?P<epf>\d+)\s*(?:exp(?:osures)?\s*per\s*frame|exposures per frame)"
        r"\s*,\s*(?P<mode>avg|average|sum)\))?"
        r"[×x](?P<frames>\d+)",
        stem,
        re.I,
    )
    if summary:
        metadata["exposure_seconds"] = float(summary.group("exposure"))
        metadata["exposures_per_frame"] = int(summary.group("epf") or 1)
        metadata["frame_combination"] = _normalize_mode(summary.group("mode")) or "none"
        metadata["frame_count"] = int(summary.group("frames"))

    # 角度词组通常位于独立的连字符字段中，例如
    # "...-polarizer 15deg"、"...-hwp 30deg" 或 "...-15deg"。
    # waveplate type 的匹配范围限定在连字符分段内，使样品名与波片类型各自独立解析。
    angle = re.search(
        r"(?:^|[-_])(?:(?P<type>[A-Za-z][A-Za-z0-9 ]*?)\s+)?"
        r"(?P<angle>-?\d+(?:\.\d+)?)deg(?:$|[-_\s])",
        stem,
        re.I,
    )
    if angle:
        metadata["target_angle_deg"] = float(angle.group("angle"))
        if angle.group("type"):
            metadata["waveplate_type"] = angle.group("type").strip()

    return metadata


def load_manifest_row(spe_path: Path) -> dict[str, Any]:
    spe_path = Path(spe_path)
    manifest = spe_path.parent / "acquisition_manifest.csv"
    if not manifest.exists():
        return {}
    try:
        with manifest.open("r", encoding="utf-8-sig", newline="") as handle:
            rows = list(csv.DictReader(handle))
    except Exception:
        return {}

    candidates = []
    for row in rows:
        spe_value = str(row.get("spe_file", "")).strip()
        if not spe_value:
            continue
        candidate = Path(spe_value)
        if candidate.name.lower() == spe_path.name.lower():
            candidates.append(row)
    return dict(candidates[-1]) if candidates else {}


def _different(field: str, left, right) -> bool:
    if left in (None, "") or right in (None, ""):
        return False
    if field == "exposure_seconds":
        try:
            return abs(float(left) - float(right)) > max(1e-6, abs(float(left)) * 1e-4)
        except Exception:
            return str(left) != str(right)
    if field in {"frame_count", "exposures_per_frame"}:
        return _as_int(left) != _as_int(right)
    if field == "frame_combination":
        return _normalize_mode(left) != _normalize_mode(right)
    return str(left).strip() != str(right).strip()


def resolve_metadata(
    spe_metadata: dict[str, Any],
    sidecar_json: dict[str, Any],
    manifest_row: dict[str, Any],
    filename_metadata: dict[str, Any],
    default_nir_wavelength_nm: float,
) -> tuple[dict[str, Any], list[MetadataConflict]]:
    resolved: dict[str, Any] = {}
    conflicts: list[MetadataConflict] = []

    # SPE 直接读取值具有最高优先级。SPE 缺失时依次使用 JSON、manifest、文件名。
    for field in INSTRUMENT_FIELDS:
        spe_value = spe_metadata.get(field)
        json_key = "frames_to_store" if field == "frame_count" else field
        json_value = sidecar_json.get(json_key)
        manifest_key = "frames_to_store" if field == "frame_count" else field
        manifest_value = manifest_row.get(manifest_key)
        filename_value = filename_metadata.get(field)

        candidates = [spe_value, json_value, manifest_value, filename_value]
        chosen = next((value for value in candidates if value not in (None, "")), None)

        if field == "exposure_seconds":
            chosen = _as_float(chosen)
        elif field in {"frame_count", "exposures_per_frame"}:
            chosen = _as_int(chosen)
        elif field == "frame_combination":
            chosen = _normalize_mode(chosen)
        resolved[field] = chosen

        values = [
            value
            for value in (spe_value, json_value, manifest_value, filename_value)
            if value not in (None, "")
        ]
        if len(values) >= 2 and any(_different(field, values[0], value) for value in values[1:]):
            conflicts.append(
                MetadataConflict(
                    field=field,
                    spe_value=spe_value,
                    json_value=json_value,
                    manifest_value=manifest_value,
                    filename_value=filename_value,
                    chosen_value=chosen,
                    message="仪器采集参数不一致，已按 SPE 直接读取值优先处理。",
                )
            )

    # 实验语义信息优先 JSON，其次 manifest、文件名、SPE 名称推断。
    semantic_fields = {
        "background_type": "background_type",
        "experiment_type_number": "experiment_type_number",
        "round_number": "round_number",
        "polarization": "polarization",
        "sample": "sample",
        "grating": "grating",
        "ir_center_wavenumber_cm": "ir_center_wavenumber_cm",
        "target_angle_deg": "target_angle_deg",
        "actual_angle_deg": "actual_angle_deg",
        "waveplate_type": "waveplate_type",
        "waveplate_serial_number": "waveplate_serial_number",
    }
    for target, key in semantic_fields.items():
        value = sidecar_json.get(key)
        if value in (None, ""):
            value = manifest_row.get(key)
        if value in (None, ""):
            value = filename_metadata.get(key)
        if value in (None, ""):
            value = spe_metadata.get(key)
        resolved[target] = value

    nir_value = (
        sidecar_json.get("nir_wavelength_nm")
        or sidecar_json.get("near_ir_wavelength_nm")
        or manifest_row.get("nir_wavelength_nm")
        or default_nir_wavelength_nm
    )
    resolved["nir_wavelength_nm"] = _as_float(nir_value) or float(default_nir_wavelength_nm)

    resolved["exposure_source"] = spe_metadata.get("exposure_source", "")
    resolved["frame_combination_source"] = spe_metadata.get(
        "frame_combination_source", ""
    )
    resolved["metadata_sources"] = {
        "spe": bool(spe_metadata),
        "json": bool(sidecar_json),
        "manifest": bool(manifest_row),
        "filename": bool(filename_metadata),
    }
    return resolved, conflicts
