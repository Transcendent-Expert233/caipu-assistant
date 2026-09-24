# -*- coding: utf-8 -*-

"""批量 SPE 导入及统一 SpectrumRecord 构建。"""

from __future__ import annotations

from pathlib import Path
from typing import Callable

from processing.axis_conversion import (
    sfg_wavelength_to_ir_wavenumber,
    sort_spectrum_by_ir_axis,
)
from processing.metadata_resolver import (
    load_manifest_row,
    parse_filename_metadata,
    resolve_metadata,
)
from processing.spe_reader import SpeReader, load_sidecar_json
from processing.spectrum_models import SpectrumRecord


ProgressCallback = Callable[[int, int, str], None]


def load_spe_record(
    path,
    default_nir_wavelength_nm: float,
    reader: SpeReader | None = None,
) -> SpectrumRecord:
    path = Path(path)
    reader = reader or SpeReader()
    try:
        result = reader.read(path)
        sidecar = load_sidecar_json(path)
        manifest = load_manifest_row(path)
        filename_metadata = parse_filename_metadata(path)
        metadata, conflicts = resolve_metadata(
            result.spe_metadata,
            sidecar,
            manifest,
            filename_metadata,
            default_nir_wavelength_nm,
        )
        nir_nm = float(metadata.get("nir_wavelength_nm") or default_nir_wavelength_nm)
        ir_axis = sfg_wavelength_to_ir_wavenumber(result.wavelength_nm, nir_nm)
        ir_axis, wavelength_nm, frames = sort_spectrum_by_ir_axis(
            ir_axis,
            result.wavelength_nm,
            result.frames,
        )
        metadata["spe_path"] = str(path)
        metadata["sidecar_json_path"] = (
            str(path.with_suffix(".json")) if path.with_suffix(".json").exists() else ""
        )
        return SpectrumRecord(
            source_path=path,
            display_name=path.stem,
            wavelength_nm=wavelength_nm,
            ir_wavenumber_cm=ir_axis,
            raw_frames=frames,
            metadata=metadata,
            conflicts=conflicts,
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
    default_nir_wavelength_nm: float,
    progress: ProgressCallback | None = None,
) -> list[SpectrumRecord]:
    paths = [Path(path) for path in paths]
    reader = SpeReader()
    records = []
    total = len(paths)
    for index, path in enumerate(paths, start=1):
        if progress:
            progress(index - 1, total, f"正在读取：{path.name}")
        records.append(
            load_spe_record(path, default_nir_wavelength_nm, reader=reader)
        )
    if progress:
        progress(total, total, "SPE 文件读取完成")
    return records
