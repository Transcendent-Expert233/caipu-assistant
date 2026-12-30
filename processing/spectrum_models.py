# -*- coding: utf-8 -*-

"""光谱数据分析模块的统一数据结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from processing.time_normalization import clear_normalization_metadata


@dataclass
class MetadataConflict:
    field: str
    spe_value: Any = None
    json_value: Any = None
    manifest_value: Any = None
    filename_value: Any = None
    chosen_value: Any = None
    message: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "field": self.field,
            "spe_value": self.spe_value,
            "json_value": self.json_value,
            "manifest_value": self.manifest_value,
            "filename_value": self.filename_value,
            "chosen_value": self.chosen_value,
            "message": self.message,
        }


@dataclass
class SpectrumRecord:
    source_path: Path
    display_name: str
    wavelength_nm: np.ndarray
    ir_wavenumber_cm: np.ndarray
    raw_frames: np.ndarray
    metadata: dict[str, Any] = field(default_factory=dict)
    conflicts: list[MetadataConflict] = field(default_factory=list)
    error: str = ""
    selected: bool = True

    cosmic_masks: np.ndarray | None = None
    cleaned_frames: np.ndarray | None = None
    normalized_frames: np.ndarray | None = None
    final_spectrum: np.ndarray | None = None
    project_experiment: object = None  # Runtime DB-backed ownership, never an Excel input

    @property
    def frame_count(self) -> int:
        if self.raw_frames is None:
            return 0
        return int(self.raw_frames.shape[0])

    @property
    def point_count(self) -> int:
        if self.raw_frames is None or self.raw_frames.ndim != 2:
            return 0
        return int(self.raw_frames.shape[1])

    @property
    def is_valid(self) -> bool:
        return not bool(self.error)

    def spectrum_for_stage(self) -> np.ndarray | None:
        if self.final_spectrum is not None:
            return np.asarray(self.final_spectrum, dtype=float)
        if self.normalized_frames is not None:
            return np.nanmean(self.normalized_frames, axis=0)
        if self.cleaned_frames is not None:
            return np.nanmean(self.cleaned_frames, axis=0)
        if self.raw_frames is not None and self.raw_frames.ndim == 2:
            return np.nanmean(self.raw_frames, axis=0)
        return None

    def copy_with_spectrum(
        self,
        spectrum: np.ndarray,
        stage_name: str,
        metadata_updates: dict[str, Any] | None = None,
    ) -> "SpectrumRecord":
        metadata = dict(self.metadata)
        metadata["processing_stage"] = stage_name
        if metadata_updates:
            metadata.update(metadata_updates)

        copied = SpectrumRecord(
            source_path=Path(self.source_path),
            display_name=self.display_name,
            wavelength_nm=np.asarray(self.wavelength_nm, dtype=float).copy(),
            ir_wavenumber_cm=np.asarray(self.ir_wavenumber_cm, dtype=float).copy(),
            raw_frames=np.asarray(self.raw_frames, dtype=float).copy(),
            metadata=metadata,
            conflicts=list(self.conflicts),
            error=self.error,
            selected=self.selected, project_experiment=self.project_experiment,
        )
        copied.cosmic_masks = (
            None if self.cosmic_masks is None else np.asarray(self.cosmic_masks).copy()
        )
        copied.cleaned_frames = (
            None if self.cleaned_frames is None else np.asarray(self.cleaned_frames).copy()
        )
        copied.normalized_frames = (
            None if self.normalized_frames is None else np.asarray(self.normalized_frames).copy()
        )
        copied.final_spectrum = np.asarray(spectrum, dtype=float).copy()
        return copied


@dataclass
class AnalysisSession:
    imported_records: list[SpectrumRecord] = field(default_factory=list)
    cosmic_cleaned_records: list[SpectrumRecord] = field(default_factory=list)
    time_normalized_records: list[SpectrumRecord] = field(default_factory=list)
    background_corrected_records: list[SpectrumRecord] = field(default_factory=list)
    smoothed_records: list[SpectrumRecord] = field(default_factory=list)
    reference_normalized_records: list[SpectrumRecord] = field(default_factory=list)
    current_records: list[SpectrumRecord] = field(default_factory=list)
    settings: dict[str, Any] = field(default_factory=dict)
    revision: int = 0

    def _bump_revision(self) -> None:
        self.revision += 1
        self.settings["current_revision"] = self.revision

    def clear_pipeline_history(self) -> None:
        """清空内存中的流程阶段，建立一条独立的数据分析分支。"""
        self.imported_records = []
        self.cosmic_cleaned_records = []
        self.time_normalized_records = []
        self.background_corrected_records = []
        self.smoothed_records = []
        self.reference_normalized_records = []
        self.current_records = []
        self.settings["current_stage"] = ""

    def set_stage(self, stage: str, records: list[SpectrumRecord]) -> None:
        records = list(records)
        if stage == "imported":
            self.imported_records = records
            for record in records:
                clear_normalization_metadata(record.metadata)
                record.cosmic_masks = None
                record.cleaned_frames = None
                record.normalized_frames = None
                record.final_spectrum = None
                if record.is_valid:
                    record.metadata["processing_stage"] = "imported"
            self.cosmic_cleaned_records = []
            self.time_normalized_records = []
            self.background_corrected_records = []
            self.smoothed_records = []
            self.reference_normalized_records = []
        elif stage == "cosmic_cleaned":
            # 该阶段以宇宙射线修复后的 frame 为唯一有效结果，因此同步清除
            # 时间归一化数组和对应的派生元数据。
            for record in records:
                clear_normalization_metadata(record.metadata)
                record.normalized_frames = None
                record.final_spectrum = None
                if record.is_valid:
                    record.metadata["processing_stage"] = "cosmic_cleaned"
            self.cosmic_cleaned_records = records
            self.time_normalized_records = []
            self.background_corrected_records = []
            self.smoothed_records = []
            self.reference_normalized_records = []
        elif stage == "time_normalized":
            for record in records:
                if record.is_valid:
                    record.metadata["processing_stage"] = "cosmic_time_normalized"
            self.time_normalized_records = records
            self.background_corrected_records = []
            self.smoothed_records = []
            self.reference_normalized_records = []
        elif stage == "background_corrected":
            self.background_corrected_records = records
            self.smoothed_records = []
            self.reference_normalized_records = []
        elif stage == "smoothed":
            self.smoothed_records = records
            self.reference_normalized_records = []
        elif stage == "reference_normalized":
            self.reference_normalized_records = records
        self.current_records = records
        self.settings["current_stage"] = stage
        self._bump_revision()

    def set_current_records(
        self,
        records: list[SpectrumRecord],
        stage: str | None = None,
    ) -> None:
        """更新当前传递记录，并在给定 stage 时同步记录实际处理阶段。"""
        self.current_records = list(records)
        if stage is not None:
            self.settings["current_stage"] = str(stage)
        self._bump_revision()

    def invalidate_from_stage(
        self,
        stage: str,
        input_records: list[SpectrumRecord],
        input_stage: str | None = None,
    ) -> None:
        """清除指定阶段及其下游结果，并把当前数据重置为该阶段的输入。"""
        stage = str(stage or "")
        order = ["background_corrected", "smoothed", "reference_normalized"]
        if stage in order:
            index = order.index(stage)
            if index <= 0:
                self.background_corrected_records = []
            if index <= 1:
                self.smoothed_records = []
            if index <= 2:
                self.reference_normalized_records = []
        self.current_records = list(input_records or [])
        if input_stage is not None:
            self.settings["current_stage"] = str(input_stage)
        self.settings["result_invalidated_from_stage"] = stage
        self._bump_revision()

    def valid_current_records(self) -> list[SpectrumRecord]:
        return [record for record in self.current_records if record.is_valid]
