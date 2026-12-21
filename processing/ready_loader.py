# -*- coding: utf-8 -*-

"""把 Excel 或原始 SPE 转换为后续步骤可直接使用的最终一维谱。"""

from __future__ import annotations

from pathlib import Path

from processing.cosmic_ray import correct_cosmic_rays, detect_cosmic_rays
from processing.excel_io import load_records_from_excel
from processing.spectrum_importer import load_spe_record
from processing.time_normalization import normalize_frames_to_target_time


def load_ready_records(
    paths,
    default_nir_wavelength_nm: float,
    target_seconds: float = 1.0,
    cosmic_sigma: float = 12.0,
    cosmic_kernel: int = 21,
    cosmic_max_width: int = 15,
    progress=None,
):
    paths = [Path(path) for path in paths]
    records = []
    total = len(paths)
    for index, path in enumerate(paths, start=1):
        if progress:
            progress(index - 1, total, f"正在导入后续处理数据：{path.name}")
        if path.suffix.lower() in {".xlsx", ".xlsm"}:
            records.extend(load_records_from_excel(path))
            continue
        if path.suffix.lower() != ".spe":
            continue
        record = load_spe_record(path, default_nir_wavelength_nm)
        if not record.is_valid:
            records.append(record)
            continue
        exposure = record.metadata.get("exposure_seconds")
        epf = record.metadata.get("exposures_per_frame")
        mode = record.metadata.get("frame_combination")
        if exposure in (None, "") or float(exposure) <= 0:
            record.error = "SPE 无法确认曝光时间，不能直接用于背景扣除。请先在第一阶段处理。"
            records.append(record)
            continue
        if epf in (None, ""):
            epf = 1
        if str(mode or "").lower() not in {"none", "average", "sum"}:
            mode = "none" if int(epf) == 1 else None
        if mode is None:
            record.error = "SPE 无法确认 Sum/Average，不能直接用于背景扣除。请先在第一阶段处理。"
            records.append(record)
            continue
        record.cosmic_masks = detect_cosmic_rays(
            record.raw_frames,
            sigma_threshold=cosmic_sigma,
            kernel_size=cosmic_kernel,
            max_width=cosmic_max_width,
        )
        record.cleaned_frames = correct_cosmic_rays(record.raw_frames, record.cosmic_masks)
        record.normalized_frames, record.final_spectrum = normalize_frames_to_target_time(
            record.cleaned_frames,
            exposure_seconds=float(exposure),
            exposures_per_frame=int(epf),
            combination_mode=str(mode),
            target_seconds=float(target_seconds),
        )
        record.metadata["processing_stage"] = "direct_spe_auto_processed"
        record.metadata.pop("peak_intensity_basis", None)  # New measurement basis replaces any earlier scale.
        record.metadata["target_normalization_seconds"] = float(target_seconds)
        records.append(record)
    if progress:
        progress(total, total, "后续处理数据导入完成")
    return records
