# -*- coding: utf-8 -*-

"""批量 SPE 导入及统一 SpectrumRecord 构建。"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Callable

from processing.axis_conversion import (
    sfg_wavelength_to_ir_wavenumber,
    sort_spectrum_by_ir_axis,
)
from processing.metadata_resolver import (
    load_manifest_row,
    parse_filename_metadata,
    resolve_display_name,
    resolve_metadata,
)
from processing.spe_reader import (
    SpeReader,
    find_sidecar_json_path,
    load_sidecar_json,
)
from processing.spectrum_models import MetadataConflict, SpectrumRecord


ProgressCallback = Callable[[int, int, str], None]


@dataclass(frozen=True)
class RegisteredSpe:
    path: Path
    spectrum_id: str
    display_name: str
    metadata: dict
    conflicts: tuple[dict, ...]
    project_experiment: object = None


def load_spe_record(
    path,
    default_nir_wavelength_nm: float | None = None,
    reader: SpeReader | None = None,
    manual_override: bool = False,
    registered: RegisteredSpe | None = None,
    *, preserve_detector_order: bool = False,
) -> SpectrumRecord:
    path = Path(path)
    reader = reader or SpeReader()
    try:
        result = reader.read(path)
        if registered is not None:
            metadata = dict(registered.metadata)
            metadata["project_spectrum_id"] = registered.spectrum_id
            conflicts = [MetadataConflict(**item) for item in registered.conflicts]
            display_name = registered.display_name
            sidecar_path = metadata.get("sidecar_json_path", "")
            try:
                known_nir = float(metadata.get("nir_wavelength_nm"))
                valid_nir = math.isfinite(known_nir) and known_nir > 0
            except (TypeError, ValueError):
                valid_nir = False
            if not valid_nir and default_nir_wavelength_nm is not None:
                metadata["nir_wavelength_nm"] = float(default_nir_wavelength_nm)
                metadata["nir_wavelength_source"] = "confirmed_project_default"
        else:
            sidecar_path = find_sidecar_json_path(path)
            sidecar = load_sidecar_json(path, sidecar_path=sidecar_path) if sidecar_path else {}
            manifest = load_manifest_row(path)
            filename_metadata = parse_filename_metadata(path, explicit_only=True)
            metadata, conflicts = resolve_metadata(
                result.spe_metadata,
                sidecar,
                manifest,
                filename_metadata,
                default_nir_wavelength_nm,
                current_spe_path=path,
            )
            display_name = resolve_display_name(
                path,
                sidecar,
                sidecar_identity_mismatch=bool(metadata.get("sidecar_identity_mismatch")),
            )
        nir_value = metadata.get("nir_wavelength_nm")
        if manual_override:
            if default_nir_wavelength_nm is None or float(default_nir_wavelength_nm) <= 0:
                raise ValueError("手动 NIR 覆盖值必须大于 0 nm")
            nir_value = float(default_nir_wavelength_nm)
            metadata["nir_wavelength_nm"] = nir_value
            metadata["nir_wavelength_source"] = "manual_override"
            metadata["nir_wavelength_manual_override"] = True
            for conflict in conflicts:
                if conflict.field == "nir_wavelength_nm":
                    conflict.chosen_value = nir_value
                    conflict.message += " 当前分析采用手动覆盖值。"
        if nir_value is None:
            csv_export_line = result.spe_metadata.get(
                "csv_export_wavelength_laser_line_nm"
            )
            diagnostic = (
                "该文件的 Calibrations/WavelengthMapping 未记录 laserLine 属性。"
            )
            if csv_export_line is not None:
                diagnostic += (
                    f" 文件中另有 CSV 导出设置 WavelengthLaserLine="
                    f"{float(csv_export_line):g} nm；该字段不属于校准映射，"
                    "不能自动作为 NIR Laser Line。"
                )
            raise ValueError(
                "SPE、JSON 和 manifest 均没有有效 NIR Laser Line。"
                + diagnostic
                + " 请确认采集时实际使用的 NIR 波长。"
            )
        nir_nm = float(nir_value)
        ir_axis = sfg_wavelength_to_ir_wavenumber(result.wavelength_nm, nir_nm)
        wavelength_nm, frames = result.wavelength_nm, result.frames
        if not preserve_detector_order:
            ir_axis, wavelength_nm, frames = sort_spectrum_by_ir_axis(ir_axis, wavelength_nm, frames)
        metadata["spe_path"] = str(path)
        metadata["sidecar_json_path"] = str(sidecar_path) if sidecar_path else ""
        return SpectrumRecord(
            source_path=path,
            display_name=display_name,
            wavelength_nm=wavelength_nm,
            ir_wavenumber_cm=ir_axis,
            raw_frames=frames,
            metadata=metadata,
            conflicts=conflicts,
            project_experiment=registered.project_experiment if registered else None,
        )
    except Exception as exc:
        # 错误记录仍保留在导入表中，批量任务可以跳过它继续处理。
        import numpy as np

        return SpectrumRecord(
            source_path=path,
            display_name=path.stem,
            wavelength_nm=np.asarray([], dtype=float),
            ir_wavenumber_cm=np.asarray([], dtype=float),
            raw_frames=np.empty((0, 0), dtype=float),
            metadata={},
            error=f"{type(exc).__name__}: {exc}",
        )


def load_spe_records(
    paths,
    default_nir_wavelength_nm: float | None = None,
    progress: ProgressCallback | None = None,
    manual_override: bool = False,
    *,
    registered_inputs=(),
    confirmed_project_default=None,
) -> list[SpectrumRecord]:
    paths = [Path(path) for path in paths]
    registered = {item.path: item for item in registered_inputs}
    reader = SpeReader()
    records = []
    total = len(paths)
    for index, path in enumerate(paths, start=1):
        if progress:
            progress(index - 1, total, f"正在读取：{path.name}")
        item = registered.get(path)
        fallback = default_nir_wavelength_nm
        if item is not None and not manual_override:
            fallback = confirmed_project_default
        records.append(load_spe_record(path, fallback, reader=reader, manual_override=manual_override,
                                       registered=item))
    if progress:
        progress(total, total, "SPE 文件读取完成")
    return records


def load_registered_spe_records(inputs, default_nir_wavelength_nm=None, progress=None, manual_override=False):
    """Read indexed, possibly multi-experiment inputs using their recorded metadata."""
    inputs = tuple(inputs)
    return load_spe_records(
        [item.path for item in inputs], default_nir_wavelength_nm, progress, manual_override,
        registered_inputs=inputs, confirmed_project_default=default_nir_wavelength_nm,
    )
