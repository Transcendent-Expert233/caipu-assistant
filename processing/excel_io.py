# -*- coding: utf-8 -*-

"""光谱处理结果的 Excel 输出与重新读取。"""

from __future__ import annotations

from processing.position_identity import FIELDS as POSITION_FIELDS
from utils.windows_paths import disk
from contextlib import contextmanager
import json
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from app_info import APP_VERSION
from processing.spectrum_models import MetadataConflict, SpectrumRecord




class WorkbookFormatError(ValueError):
    """A reader rejected corrupt or unsupported workbook content."""


@contextmanager
def workbook_content_errors():
    """Classify reader-format failures without swallowing unrelated code or I/O errors."""
    from struct import error as StructError
    from xml.etree.ElementTree import ParseError
    from zipfile import BadZipFile
    from zlib import error as CompressionError
    from openpyxl.utils.exceptions import InvalidFileException

    try:
        yield
    except WorkbookFormatError:
        raise
    except (BadZipFile, ParseError, InvalidFileException, EOFError, StructError,
            CompressionError, UnicodeError, KeyError, IndexError, AttributeError,
            TypeError, ValueError, SyntaxError) as exc:
        # XLSX readers can expose e.g. zipfile.KeyError for missing OOXML
        # parts or lxml.XMLSyntaxError while streaming an individual sheet.
        # Only classify generic exceptions when the failing frame is a reader.
        trace = exc.__traceback__
        while trace is not None and trace.tb_next is not None:
            trace = trace.tb_next
        module = trace.tb_frame.f_globals.get("__name__", "") if trace is not None else ""
        reader = module.partition(".")[0]
        structured = isinstance(exc, (BadZipFile, ParseError, InvalidFileException, EOFError,
                                      StructError, CompressionError, UnicodeError))
        if not structured and reader not in {"openpyxl", "zipfile", "lxml", "xml", "et_xmlfile",
                                             "pandas", "xlrd", "defusedxml"}:
            raise
        raise WorkbookFormatError(f"工作簿无效或损坏（{type(exc).__name__}）：{exc}") from exc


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
    *POSITION_FIELDS,
    "waveplate_type", "waveplate_controller_model", "waveplate_controller_backend", "waveplate_serial_number",
    "waveplate_controller_source","actual_raw_angle_deg","actual_physical_angle_deg","target_logical_angle_deg","target_physical_angle_deg",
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
    "target_normalization_seconds", "peak_intensity_basis",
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

    from processing.excel_guide import explain
    stage=records[0].metadata.get("processing_stage","") if records else ""
    explain(output_path,"光谱处理结果",stage)
    return output_path


def _parse_metadata_json(value) -> dict[str, Any]:
    if value in (None, "") or (isinstance(value, float) and np.isnan(value)):
        return {}
    try:
        parsed = json.loads(str(value))
        return parsed if isinstance(parsed, dict) else {}
    except Exception:
        return {}


def load_records_from_excel(path, *, include_workbook_locator=False, strict=False, logical_source=None) -> list[SpectrumRecord]:
    path = Path(path)
    with disk(path).open("rb") as input_stream, pd.ExcelFile(input_stream) as workbook:
        path = Path(logical_source) if logical_source is not None else path
        records: list[SpectrumRecord] = []

        if "Summary" in workbook.sheet_names:
            summary_df = workbook.parse(sheet_name="Summary")
            for row_index, row in summary_df.iterrows():
                sheet_name = str(row.get("sheet_name", "")).strip()
                if not sheet_name or sheet_name not in workbook.sheet_names:
                    continue
                frame_df = workbook.parse(sheet_name=sheet_name)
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

                recognized = [name for name in frame_df.columns
                              if str(name).startswith(("Normalized Frame ", "Cleaned Frame ", "Raw Frame "))]
                if strict and "Final Intensity" not in frame_df.columns and len(recognized) != 1:
                    # An export with several separate frames does not declare a final spectrum.
                    continue
                intensity_column = (
                    "Final Intensity"
                    if "Final Intensity" in frame_df.columns
                    else recognized[0] if strict else frame_df.columns[-1]
                )
                intensity = pd.to_numeric(
                    frame_df[intensity_column], errors="coerce"
                ).to_numpy(float)

                metadata = _parse_metadata_json(row.get("metadata_json", ""))
                from processing.position_identity import FIELDS as PF,scalar as coordinate
                conflict=False
                for column in SUMMARY_COLUMNS[3:]:
                    value = row.get(column, "")
                    if value in (None, "") or (
                        isinstance(value, float) and np.isnan(value)
                    ):
                        continue
                    if column in PF and metadata.get(column) not in (None,""):
                        old=metadata[column]
                        if column=="position_targets_mm":
                            try:value=json.loads(value) if isinstance(value,str) else value
                            except ValueError:conflict=True;continue
                        numeric_field=column in ("position_axis","position_point","position_count") or column.endswith(("_mm","_s"))
                        same=(old==value if isinstance(old,(list,dict)) else coordinate(old)==coordinate(value) if numeric_field else str(old)==str(value))
                        if not same:conflict=True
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

                if conflict:metadata.update(linked_device_model="unknown",linked_device_source="conflict")
                if strict:
                    if ir_axis.size < 2 or not (np.isfinite(ir_axis) & np.isfinite(intensity)).all():
                        continue
                    if metadata.get("processing_stage") not in {
                        "imported", "cosmic_cleaned", "cosmic_time_normalized", "time_normalized",
                        "background_corrected", "smoothed", "reference_normalized",
                    }:
                        metadata["processing_stage"] = "unknown"
                    metadata["project_input_source"] = "program_export"
                if include_workbook_locator:
                    metadata["project_excel_x_column"] = "IR Wavenumber (cm-1)"
                    metadata["project_excel_y_column"] = str(intensity_column)
                    metadata["project_excel_sheet"] = sheet_name
                    metadata["project_excel_summary_row"] = int(row_index) + 2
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
            if sheet_name == "说明":
                continue
            frame_df = workbook.parse(sheet_name=sheet_name)
            if frame_df.shape[1] < 2 or (strict and frame_df.shape[1] != 2):
                continue
            x = pd.to_numeric(frame_df.iloc[:, 0], errors="coerce").to_numpy(float)
            y = pd.to_numeric(frame_df.iloc[:, 1], errors="coerce").to_numpy(float)
            valid = np.isfinite(x) & np.isfinite(y)
            if strict and any(word in str(frame_df.columns[0]).casefold() for word in ("wavelength", "波长")):
                continue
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
                metadata={"processing_stage": "unknown" if strict else "imported_excel",
                          "project_input_source": "external_excel"},
            )
            if include_workbook_locator:
                record.metadata["project_excel_x_column"] = f"{frame_df.columns[0]}（按红外波数读取）"
                record.metadata["project_excel_y_column"] = str(frame_df.columns[1])
                record.metadata["project_excel_sheet"] = sheet_name
            record.final_spectrum = y
            records.append(record)
        return records


def load_spectrum_workbooks(paths, progress=None):
    loaded = []
    errors = []
    total = len(paths)
    for index, value in enumerate(paths, start=1):
        path = Path(value)
        if progress:
            progress(index - 1, total, f"正在后台读取 {path.name}（{index}/{total}）")
        try:
            loaded.extend(load_records_from_excel(path))
        except Exception as exc:
            errors.append(f"{path.name}: {type(exc).__name__}: {exc}")
    if progress:
        progress(total, total, "Excel 读取完成")
    return loaded, errors
