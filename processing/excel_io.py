# -*- coding: utf-8 -*-

"""光谱处理结果的 Excel 输出与重新读取。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app_info import APP_VERSION
from processing.spectrum_models import MetadataConflict, SpectrumRecord




_NORMALIZATION_SUMMARY_KEYS = {
    "exposure_seconds": "normalization_exposure_seconds",
    "exposures_per_frame": "normalization_exposures_per_frame",
    "frame_combination": "normalization_frame_combination",
}


def _summary_metadata_value(metadata: dict[str, Any], column: str):
    """返回 Summary 表中应展示的采集/处理参数。"""

    normalization_key = _NORMALIZATION_SUMMARY_KEYS.get(column)
    if normalization_key and normalization_key in metadata:
        return metadata.get(normalization_key, "")
    return metadata.get(column, "")

SUMMARY_COLUMNS = [
    "sheet_name",
    "display_name",
    "source_file",
    "processing_stage",
    "app_version",
    "background_type",
    "experiment_type_number",
    "round_number",
    "polarization",
    "sample",
    "grating",
    "od_value",
    "filter_value",
    "ir_center_wavenumber_cm",
    "target_angle_deg",
    "actual_angle_deg",
    "waveplate_type",
    "nir_wavelength_nm",
    "nir_wavelength_source",
    "nir_wavelength_spe_nm",
    "nir_wavelength_json_nm",
    "nir_wavelength_manifest_nm",
    "nir_wavelength_conflict",
    "exposure_seconds",
    "exposures_per_frame",
    "frame_combination",
    "frame_count",
    "used_frame_count_after_review",
    "excluded_frame_count",
    "target_normalization_seconds",
]


def _safe_json(value: Any) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except Exception:
        return str(value)


def export_records_to_excel(
    records: list[SpectrumRecord],
    output_path,
    include_processed_frames: bool = True,
    include_raw_frames: bool = False,
    include_final_spectrum: bool = True,
) -> Path:
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    summary_rows = []
    conflict_rows = []
    cosmic_rows = []

    with pd.ExcelWriter(output_path, engine="openpyxl") as writer:
        for index, record in enumerate(records, start=1):
            sheet_name = f"S{index:03d}"
            data = {
                "IR Wavenumber (cm-1)": np.asarray(record.ir_wavenumber_cm),
                "SFG Wavelength (nm)": np.asarray(record.wavelength_nm),
            }

            if include_raw_frames and record.raw_frames is not None:
                for frame_index, frame in enumerate(record.raw_frames, start=1):
                    data[f"Raw Frame {frame_index}"] = frame

            used_frame_numbers = record.metadata.get("used_frame_indices_after_review", []) or []

            if include_processed_frames and record.cleaned_frames is not None:
                for position, frame in enumerate(record.cleaned_frames):
                    original_number = (
                        int(used_frame_numbers[position])
                        if position < len(used_frame_numbers)
                        else position + 1
                    )
                    data[f"Cleaned Frame {original_number}"] = frame

            if include_processed_frames and record.normalized_frames is not None:
                for position, frame in enumerate(record.normalized_frames):
                    original_number = (
                        int(used_frame_numbers[position])
                        if position < len(used_frame_numbers)
                        else position + 1
                    )
                    data[f"Normalized Frame {original_number}"] = frame

            final = record.spectrum_for_stage()
            if include_final_spectrum and final is not None:
                data["Final Intensity"] = final

            pd.DataFrame(data).to_excel(writer, sheet_name=sheet_name, index=False)

            metadata = dict(record.metadata)
            metadata["app_version"] = APP_VERSION
            summary = {
                "sheet_name": sheet_name,
                "display_name": record.display_name,
                "source_file": str(record.source_path),
            }
            for column in SUMMARY_COLUMNS[3:]:
                summary[column] = _summary_metadata_value(metadata, column)
            summary["frame_count"] = record.frame_count
            summary["metadata_json"] = _safe_json(metadata)
            summary_rows.append(summary)

            for conflict in record.conflicts:
                row = {"display_name": record.display_name}
                row.update(conflict.as_dict())
                conflict_rows.append(row)

            if record.cosmic_masks is not None:
                excluded_indices = set(
                    int(value)
                    for value in (record.metadata.get("excluded_frame_indices", []) or [])
                    if str(value).lstrip("-").isdigit()
                )
                for frame_index, mask in enumerate(record.cosmic_masks, start=1):
                    positions = np.flatnonzero(mask)
                    cosmic_rows.append(
                        {
                            "display_name": record.display_name,
                            "frame": frame_index,
                            "excluded_from_processing": (frame_index - 1) in excluded_indices,
                            "point_count": int(positions.size),
                            "point_indices": ",".join(str(int(value)) for value in positions),
                        }
                    )

        pd.DataFrame(summary_rows).to_excel(writer, sheet_name="Summary", index=False)
        pd.DataFrame(conflict_rows).to_excel(
            writer, sheet_name="MetadataConflicts", index=False
        )
        pd.DataFrame(cosmic_rows).to_excel(
            writer, sheet_name="CosmicRayLog", index=False
        )

    return output_path


def _parse_metadata_json(value) -> dict[str, Any]:
    if value in (None, "") or (isinstance(value, float) and np.isnan(value)):
        return {}
    try:
        parsed = json.loads(str(value))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def load_records_from_excel(path) -> list[SpectrumRecord]:
    path = Path(path)
    workbook = pd.ExcelFile(path)
    records: list[SpectrumRecord] = []

    if "Summary" in workbook.sheet_names:
        summary_df = pd.read_excel(path, sheet_name="Summary")
        for _, row in summary_df.iterrows():
            sheet_name = str(row.get("sheet_name", "")).strip()
            if not sheet_name or sheet_name not in workbook.sheet_names:
                continue
            frame_df = pd.read_excel(path, sheet_name=sheet_name)
            if "IR Wavenumber (cm-1)" not in frame_df.columns:
                continue
            ir_axis = pd.to_numeric(
                frame_df["IR Wavenumber (cm-1)"], errors="coerce"
            ).to_numpy(float)
            if "SFG Wavelength (nm)" in frame_df.columns:
                wavelength = pd.to_numeric(
                    frame_df["SFG Wavelength (nm)"], errors="coerce"
                ).to_numpy(float)
            else:
                wavelength = np.full(ir_axis.shape, np.nan)

            intensity_column = (
                "Final Intensity"
                if "Final Intensity" in frame_df.columns
                else frame_df.columns[-1]
            )
            intensity = pd.to_numeric(
                frame_df[intensity_column], errors="coerce"
            ).to_numpy(float)

            metadata = _parse_metadata_json(row.get("metadata_json", ""))
            for column in SUMMARY_COLUMNS[3:]:
                value = row.get(column, "")
                if value in (None, "") or (
                    isinstance(value, float) and np.isnan(value)
                ):
                    continue
                normalization_key = _NORMALIZATION_SUMMARY_KEYS.get(column)
                if normalization_key and normalization_key in metadata:
                    metadata[normalization_key] = value
                else:
                    metadata[column] = (
                        str(value)
                        if column in {"app_version", "od_value", "filter_value"}
                        else value
                    )

            display_name = str(row.get("display_name", sheet_name))
            source_file = str(row.get("source_file", path))
            record = SpectrumRecord(
                source_path=Path(source_file),
                display_name=display_name,
                wavelength_nm=wavelength,
                ir_wavenumber_cm=ir_axis,
                raw_frames=np.asarray([intensity], dtype=float),
                metadata=metadata,
            )
            record.final_spectrum = intensity
            records.append(record)
        return records

    # 普通 workbook 以每个可读取工作表作为一张独立光谱。
    for sheet_name in workbook.sheet_names:
        frame_df = pd.read_excel(path, sheet_name=sheet_name)
        if frame_df.shape[1] < 2:
            continue
        x = pd.to_numeric(frame_df.iloc[:, 0], errors="coerce").to_numpy(float)
        y = pd.to_numeric(frame_df.iloc[:, 1], errors="coerce").to_numpy(float)
        valid = np.isfinite(x) & np.isfinite(y)
        if np.count_nonzero(valid) < 2:
            continue
        x = x[valid]
        y = y[valid]
        record = SpectrumRecord(
            source_path=path,
            display_name=sheet_name,
            wavelength_nm=np.full(x.shape, np.nan),
            ir_wavenumber_cm=x,
            raw_frames=np.asarray([y], dtype=float),
            metadata={"processing_stage": "imported_excel"},
        )
        record.final_spectrum = y
        records.append(record)
    return records
