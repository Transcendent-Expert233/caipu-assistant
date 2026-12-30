# -*- coding: utf-8 -*-

"""SPE、同名 JSON、manifest 和文件名元数据合并与冲突报告。"""

from __future__ import annotations

from utils.windows_paths import disk
import csv
import json
from decimal import Decimal, InvalidOperation
import re
import unicodedata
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


FRAME_COMBINATION_REVISION = 1


def _exposure_count(value):
    try:
        count = Decimal(str(value).strip())
        if count.is_finite() and 1 <= count <= 2**63 - 1 and count == count.to_integral_value():
            return int(count)
    except (InvalidOperation, ValueError):
        pass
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


def _identity_stem(value: Any) -> str:
    """Normalize a stored Windows/Unix file reference to a comparable stem."""
    text = str(value or "").strip().strip('"')
    if not text:
        return ""
    # Sidecars written on Windows may be read on another platform. Normalize
    # both separators before extracting the basename.
    leaf = text.replace("\\", "/").rsplit("/", 1)[-1]
    suffix = Path(leaf).suffix.lower()
    if suffix in {".spe", ".json", ".jso"}:
        leaf = leaf[:-len(suffix)]
    return unicodedata.normalize("NFC", leaf).strip().casefold()


def _matches_windows_short_name_alias(alias_stem: str, long_stem: str) -> bool:
    """Recognize a DOS 8.3 short-name alias for its longer sibling name.

    For example, ``11-01-~1`` can identify a longer stem beginning with
    ``11-01-``. This is accepted only when the sidecar is already paired with
    the SPE by the exact same on-disk stem, and the JSON carries an explicit
    long-name identity anchor.
    """
    alias = unicodedata.normalize("NFC", str(alias_stem or "")).strip().casefold()
    long_name = unicodedata.normalize("NFC", str(long_stem or "")).strip().casefold()
    match = re.fullmatch(r"(?P<prefix>[^~]{1,6})~(?P<index>\d+)", alias)
    if not match or len(long_name) <= 8:
        return False
    prefix = match.group("prefix")
    return long_name.startswith(prefix)


def resolve_display_name(
    spe_path: str | Path,
    sidecar_json: dict[str, Any] | None,
    *,
    sidecar_identity_mismatch: bool = False,
) -> str:
    """Use the SPE's own filename, restoring a DOS 8.3 alias only when needed.

    Normal long filenames are authoritative and are never replaced by a JSON
    ``base_name``.  A sidecar is consulted for display identity only when the
    actual SPE leaf is a short ``prefix~N`` alias and its explicit ``base_name``
    and/or ``spe_file`` anchors agree on the same longer name.
    """
    path = Path(spe_path)
    actual_stem = path.stem
    sidecar = sidecar_json if isinstance(sidecar_json, dict) else {}
    if not sidecar or sidecar_identity_mismatch:
        return actual_stem

    # A real long filename should always win.  Do not allow JSON to silently
    # rename it, even if the JSON contains requested_base_name or an old path.
    if len(actual_stem) > 8 or not re.fullmatch(
        r"[^~]{1,6}~\d+", actual_stem, flags=re.IGNORECASE
    ):
        return actual_stem

    anchors: list[tuple[str, str]] = []
    for field in ("base_name", "spe_file"):
        value = sidecar.get(field)
        if value in (None, ""):
            continue
        text = str(value).strip().strip('"').replace("\\", "/")
        leaf = text.rsplit("/", 1)[-1]
        suffix = Path(leaf).suffix.casefold()
        if suffix in {".spe", ".json", ".jso"}:
            leaf = leaf[:-len(suffix)]
        normalized = _identity_stem(leaf)
        if normalized:
            anchors.append((normalized, leaf))

    if not anchors:
        return actual_stem
    actual_normalized = _identity_stem(actual_stem)
    normalized_names = {normalized for normalized, _display in anchors}
    long_candidates = normalized_names - {actual_normalized}
    if len(long_candidates) != 1:
        return actual_stem

    long_stem = next(iter(long_candidates))
    if not _matches_windows_short_name_alias(actual_stem, long_stem):
        return actual_stem
    if any(
        normalized not in {actual_normalized, long_stem}
        for normalized, _display in anchors
    ):
        return actual_stem

    # Prefer the explicit base_name for a human-readable label; spe_file is a
    # fallback for older sidecars that do not contain base_name.
    for field in ("base_name", "spe_file"):
        value = sidecar.get(field)
        if value in (None, ""):
            continue
        text = str(value).strip().strip('"').replace("\\", "/")
        leaf = text.rsplit("/", 1)[-1]
        suffix = Path(leaf).suffix.casefold()
        if suffix in {".spe", ".json", ".jso"}:
            leaf = leaf[:-len(suffix)]
        if leaf and _identity_stem(leaf) == long_stem:
            return leaf
    return actual_stem


def inspect_sidecar_identity(
    sidecar_json: dict[str, Any],
    current_spe_path: str | Path | None,
) -> tuple[bool, list[tuple[str, str]]]:
    """Check whether JSON's own-file references still identify the SPE beside it.

    Only explicit identity anchors are used. requested_base_name is intentionally
    excluded because it records the requested name and can legitimately differ
    from LightField's actual saved name.
    """
    if current_spe_path is None:
        return False, []
    current_stem = _identity_stem(Path(current_spe_path).name)
    if not current_stem:
        return False, []

    references = []
    for field in ("spe_file", "base_name"):
        value = sidecar_json.get(field)
        if value in (None, ""):
            continue
        stored_stem = _identity_stem(value)
        if stored_stem:
            references.append((field, str(value)))

    mismatches = []
    for field, value in references:
        stored_stem = _identity_stem(value)
        if stored_stem == current_stem:
            continue
        if _matches_windows_short_name_alias(current_stem, stored_stem):
            continue
        if _matches_windows_short_name_alias(stored_stem, current_stem):
            continue
        mismatches.append((field, value))
    return bool(mismatches), mismatches


def parse_filename_metadata(path: Path, *, explicit_only=False) -> dict[str, Any]:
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

    od_match = re.search(
        r"(?:^|[-_\s])od\s+([A-Za-z0-9_.]+)(?=$|[-_\s])",
        stem,
        re.I,
    )
    if od_match:
        metadata["od_value"] = od_match.group(1)

    filter_match = re.search(
        r"(?:^|[-_\s])filter\s+([A-Za-z0-9_.]+(?:-\d+(?:\.\d+)?)?)(?=$|[-_\s])",
        stem,
        re.I,
    )
    if filter_match:
        metadata["filter_value"] = filter_match.group(1)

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
        metadata["frame_count"] = int(summary.group("frames"))
        # A short token such as 1s×5 states exposure and frame count only.
        # Legacy direct loading can still apply its historical fallback.
        if summary.group("epf") or not explicit_only:
            metadata["exposures_per_frame"] = int(summary.group("epf") or 1)
            metadata["frame_combination"] = _normalize_mode(summary.group("mode")) or "none"

    # 角度词组通常位于独立的连字符字段中，例如
    # "...-polarizer 15deg"、"...-hwp 30deg" 或 "...-15deg"。
    # waveplate type 的匹配范围限定在连字符分段内，使样品名与波片类型各自独立解析。
    angle = re.search(
        r"(?:^|[-_])(?:(?P<type>[A-Za-z][A-Za-z0-9 ]*?)\s+)?"
        r"(?P<angle>m\d+(?:\.\d+)?|-?\d+(?:\.\d+)?)deg(?:$|[-_\s])",
        stem,
        re.I,
    )
    if angle:
        angle_text = angle.group("angle")
        metadata["target_angle_deg"] = -float(angle_text[1:]) if angle_text.lower().startswith("m") else float(angle_text)
        if angle.group("type"):
            metadata["waveplate_type"] = angle.group("type").strip()

    return metadata


def index_manifest_rows(folder: Path, *, on_error=None) -> dict[str, list[dict[str, Any]]]:
    """Read the source manifest once and index exact on-disk SPE leaf names."""
    manifest = Path(folder) / "acquisition_manifest.csv"
    try:
        with disk(manifest).open("r", encoding="utf-8-sig", newline="") as handle:
            candidates = {}
            for row in csv.DictReader(handle):
                value = str(row.get("spe_file") or "").strip().strip('"')
                name = value.replace("\\", "/").rsplit("/", 1)[-1].casefold()
                if name:
                    candidates.setdefault(name, []).append(dict(row))
            return candidates
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError, csv.Error) as exc:
        if on_error:
            on_error(exc)
        return {}


def merge_manifest_rows(candidates) -> dict[str, Any]:
    """Combine exact-file matches without giving an arbitrary CSV row precedence.

    When multiple rows supply different values, preserve all evidence and omit
    the contested value. Missing cells provide no evidence of disagreement.
    Numeric position values compare exactly (no acquisition tolerance).
    """
    from processing.position_identity import FIELDS as PF
    keys = set(PF)
    numeric = {k for k in keys if k.endswith(("_mm", "_s"))} - {"position_targets_mm"}
    numeric.update(("position_axis", "position_point", "position_count"))
    def comparable(k, v):
        if k == "spe_file":
            return str(v).replace("\\", "/").rsplit("/", 1)[-1].strip().casefold()
        if k in numeric:
            try:
                n = Decimal(str(v).strip())
                if n.is_finite():
                    return n
            except (InvalidOperation, ValueError):
                pass
        if k == "position_targets_mm":
            try:
                x = json.loads(v, parse_float=Decimal, parse_int=Decimal) if isinstance(v,str) else v
                if isinstance(x,list):
                    nums = tuple(Decimal(str(n)) for n in x)
                    if all(n.is_finite() for n in nums):return nums
            except (InvalidOperation, ValueError, TypeError):
                pass
        return str(v).strip()
    by_content = {}
    for row in candidates:
        clean = {k:v for k,v in row.items() if k is not None and k not in ("_manifest_conflicting_fields","_manifest_matched_rows")}
        by_content[json.dumps(clean,ensure_ascii=False,sort_keys=True)] = clean
    rows = [by_content[k] for k in sorted(by_content)]
    if not rows:return {}
    if len(rows)==1:return rows[0]
    out = {}; disagreements = []
    for field in sorted({k for row in rows for k in row}):
        values = [row[field] for row in rows if row.get(field) not in (None,"")]
        if not values:continue
        if all(comparable(field,v)==comparable(field,values[0]) for v in values[1:]):
            out[field]=values[0]
        else:
            disagreements.append(field)
    if disagreements:
        out["_manifest_conflicting_fields"]=disagreements
        out["_manifest_matched_rows"]=rows
    return out


def load_manifest_row(spe_path: Path) -> dict[str, Any]:
    spe_path = Path(spe_path)
    candidates = index_manifest_rows(spe_path.parent).get(spe_path.name.casefold(), [])
    return merge_manifest_rows(candidates)


def resolve_import_display_name(path, sidecar, manifest_rows, *, sidecar_identity_mismatch=False):
    """Use only exact manifest matches as an additional DOS alias identity anchor."""
    path = Path(path)
    sources = list(manifest_rows)
    if not sidecar_identity_mismatch:
        sources.insert(0, sidecar)
    candidates = {}
    for source in sources:
        for field in ("base_name", "spe_file"):
            name = resolve_display_name(path, {field: source.get(field)})
            if name != path.stem:
                candidates.setdefault(_identity_stem(name), name)
    return next(iter(candidates.values())) if len(candidates) == 1 else path.stem


def _different(field: str, left, right) -> bool:
    if left in (None, "") or right in (None, ""):
        return False
    if field in {"exposure_seconds", "nir_wavelength_nm"}:
        try:
            tolerance = max(1e-6, abs(float(left)) * (1e-4 if field == "exposure_seconds" else 1e-7))
            return abs(float(left) - float(right)) > tolerance
        except Exception:
            return str(left) != str(right)
    if field == "exposures_per_frame":
        left_count, right_count = _exposure_count(left), _exposure_count(right)
        if left_count is None or right_count is None:
            return str(left).strip() != str(right).strip()
        return left_count != right_count
    if field == "frame_count":
        return _as_int(left) != _as_int(right)
    if field == "frame_combination":
        return _normalize_mode(left) != _normalize_mode(right)
    return str(left).strip() != str(right).strip()


def resolve_metadata(
    spe_metadata: dict[str, Any],
    sidecar_json: dict[str, Any],
    manifest_row: dict[str, Any],
    filename_metadata: dict[str, Any],
    default_nir_wavelength_nm: float | None,
    current_spe_path: str | Path | None = None,
) -> tuple[dict[str, Any], list[MetadataConflict]]:
    resolved: dict[str, Any] = {}
    conflicts: list[MetadataConflict] = []
    sidecar_identity_mismatch, sidecar_identity_mismatches = inspect_sidecar_identity(
        sidecar_json, current_spe_path
    )
    resolved["sidecar_identity_mismatch"] = sidecar_identity_mismatch
    if sidecar_identity_mismatch:
        actual_name = Path(current_spe_path).name
        identity_details = "; ".join(
            f"{field}={value}" for field, value in sidecar_identity_mismatches
        )
        identity_message = (
            "同名 JSON 的文件身份记录与当前 SPE 文件名不一致："
            f"{identity_details}；当前 SPE={actual_name}。"
            "已忽略该 JSON 中的 background_type，改用与当前文件对应的 "
            "manifest、实际文件名或 SPE 信息；不继承其波片架身份。其他可用采集元数据仍保留。"
        )
        resolved["sidecar_identity_warning"] = identity_message
        conflicts.append(
            MetadataConflict(
                field="sidecar_identity",
                json_value=identity_details,
                filename_value=actual_name,
                chosen_value="当前 SPE 文件对应来源",
                message=identity_message,
            )
        )

    exposure_counts = {
        _exposure_count(source["exposures_per_frame"])
        for source in (spe_metadata, sidecar_json, manifest_row, filename_metadata)
        if source.get("exposures_per_frame") not in (None, "")
    }
    single_exposure = exposure_counts == {1}
    resolved["frame_combination_revision"] = FRAME_COMBINATION_REVISION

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
        elif field == "exposures_per_frame":
            chosen = _exposure_count(chosen)
        elif field == "frame_count":
            chosen = _as_int(chosen)
        elif field == "frame_combination":
            chosen = "none" if single_exposure else _normalize_mode(chosen)
        resolved[field] = chosen

        values = [
            value
            for value in (spe_value, json_value, manifest_value, filename_value)
            if value not in (None, "")
        ]
        if field == "frame_combination" and single_exposure:
            continue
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

    spe_count = _exposure_count(spe_metadata.get("exposures_per_frame"))
    if (spe_count is not None and spe_count > 1
            and spe_metadata.get("frame_combination_relevance") is False):
        conflicts.append(MetadataConflict(
            field="frame_combination_relevance", spe_value=False,
            chosen_value=resolved["frame_combination"],
            message="SPE XML 记录每帧合并多次曝光，但 Method 的 relevance 为 False，请核验组合方式。",
        ))

    # 实验语义信息优先 JSON，其次 manifest、文件名、SPE 名称推断。
    semantic_fields = {
        "background_type": "background_type",
        "experiment_type_number": "experiment_type_number",
        "experiment_type_name": "experiment_type_name",
        "round_number": "round_number",
        "polarization": "polarization",
        "sample": "sample",
        "grating": "grating",
        "od_value": "od_value",
        "filter_value": "filter_value",
        "ir_center_wavenumber_cm": "ir_center_wavenumber_cm",
        "target_angle_deg": "target_angle_deg",
        "actual_angle_deg": "actual_angle_deg",
        "waveplate_type": "waveplate_type",
        "waveplate_serial_number": "waveplate_serial_number",
    }
    for target, key in semantic_fields.items():
        # 当 sidecar 明确指向另一份 SPE 时，只屏蔽其背景类型标签。
        # 其余采集参数仍可用，但会继续接受与当前文件名/其他来源的冲突核验。
        json_value = (
            None if sidecar_identity_mismatch and target == "background_type"
            else sidecar_json.get(key)
        )
        value = json_value
        if value in (None, ""):
            value = manifest_row.get(key)
        if value in (None, ""):
            value = filename_metadata.get(key)
        if value in (None, ""):
            value = spe_metadata.get(key)
        resolved[target] = value
        # 背景配对所需语义字段：保存来源冲突，不改变可信来源的取值优先级。
        if target in {"background_type", "experiment_type_number", "experiment_type_name", "round_number"}:
            source_values = [json_value, manifest_row.get(key), filename_metadata.get(key), spe_metadata.get(key)]
            def normalized(v):
                if v in (None, ""):
                    return None
                if target in {"experiment_type_number", "round_number"}:
                    try:
                        return float(v)
                    except (TypeError, ValueError):
                        pass
                text = str(v).strip().casefold()
                if target == "background_type":
                    text = re.sub(r"[\s_-]+", "", text)
                return text
            known = {normalized(v) for v in source_values if normalized(v) is not None}
            if len(known) > 1:
                resolved.setdefault("background_pairing_conflicts", []).append(target)
                conflicts.append(MetadataConflict(field=target, json_value=source_values[0], manifest_value=source_values[1], filename_value=source_values[2], spe_value=source_values[3], chosen_value=value, message="背景配对相关元数据来源不一致，请人工核对。"))

    from processing.controller_identity import resolve_identity, MODEL, SOURCE, SERIAL, BACKEND, FIELDS as WAVE_FIELDS
    anchors = [_identity_stem(sidecar_json.get(k)) for k in ("base_name","spe_file") if sidecar_json.get(k)]
    actual_stem = _identity_stem(Path(current_spe_path).name) if current_spe_path is not None else ""
    # An alias cannot validate two different long names sharing a prefix.
    trusted = bool(actual_stem and anchors and not sidecar_identity_mismatch and len(set(anchors)-{actual_stem})<=1)
    identity = resolve_identity(sidecar_json,manifest_row,trusted)
    from .position_identity import resolved as position_identity, FIELDS as POSITION_FIELDS
    fields = set(manifest_row.get("_manifest_conflicting_fields", ()))
    if fields:
        names = "、".join(sorted(fields))
        conflicts.append(MetadataConflict(field="manifest_identity",manifest_value=names,
            message="同一 SPE 有多条采集清单记录且存在冲突；不任意采用最后一行，原记录保留待核查。"))
        resolved["manifest_conflicting_fields"] = sorted(fields)
    wave_fields = set(WAVE_FIELDS)|{"waveplate_controller","waveplate_type","actual_angle_deg","target_angle_deg"}
    if fields & wave_fields:
        identity = {MODEL:"unknown",SOURCE:"conflict",BACKEND:"",SERIAL:""}
    resolved.update(identity)
    position = position_identity(sidecar_json,manifest_row,trusted,identity)
    if fields & (set(POSITION_FIELDS)|wave_fields) and (position or fields & set(POSITION_FIELDS)):
        position = {"linked_device_model":"unknown","linked_device_source":"conflict"}
    resolved.update(position)
    if position.get("linked_device_source")=="conflict":
        conflicts.append(MetadataConflict(field="linked_device_model",chosen_value="unknown",message="位移联动记录的文件绑定或设备/位置声明不一致，来源及位置待核实。"))
    if identity[SOURCE]=="conflict":
        conflicts.append(MetadataConflict(field=MODEL,chosen_value="unknown",message="波片架身份声明不一致，保留原记录，型号待核实。"))
    # Laser Line 是逐文件属性。SPE 原始 XML 优先，JSON/manifest 用于恢复和交叉核验。
    nir_spe = _as_float(spe_metadata.get("nir_wavelength_nm"))
    nir_json = _as_float(sidecar_json.get("nir_wavelength_nm") or sidecar_json.get("near_ir_wavelength_nm"))
    nir_manifest = _as_float(manifest_row.get("nir_wavelength_nm"))
    valid = lambda value: value is not None and value > 0
    nir_candidates = [nir_spe, nir_json, nir_manifest]
    nir_value = next((value for value in nir_candidates if valid(value)), None)
    if valid(nir_spe):
        nir_source = "SPE"
    elif valid(nir_json):
        nir_source = str(
            sidecar_json.get("nir_wavelength_source") or "JSON"
        )
    elif valid(nir_manifest):
        nir_source = str(
            manifest_row.get("nir_wavelength_source") or "Manifest"
        )
    else:
        nir_source = ""
    if nir_value is None and default_nir_wavelength_nm is not None:
        fallback = _as_float(default_nir_wavelength_nm)
        if valid(fallback):
            nir_value = fallback
            nir_source = "configured_default"
    resolved["nir_wavelength_nm"] = nir_value
    resolved["nir_wavelength_source"] = nir_source
    resolved["nir_wavelength_spe_nm"] = nir_spe
    resolved["nir_wavelength_json_nm"] = nir_json
    resolved["nir_wavelength_manifest_nm"] = nir_manifest
    resolved["nir_wavelength_conflict"] = bool(
        (valid(nir_spe) and valid(nir_json) and _different("nir_wavelength_nm", nir_spe, nir_json))
        or (valid(nir_spe) and valid(nir_manifest) and _different("nir_wavelength_nm", nir_spe, nir_manifest))
        or (valid(nir_json) and valid(nir_manifest) and _different("nir_wavelength_nm", nir_json, nir_manifest))
    )
    if resolved["nir_wavelength_conflict"]:
        conflicts.append(MetadataConflict(
            field="nir_wavelength_nm", spe_value=nir_spe, json_value=nir_json,
            manifest_value=nir_manifest, chosen_value=nir_value,
            message="Laser Line 不一致，自动模式优先采用 SPE；请核对原始设置。"
        ))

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
