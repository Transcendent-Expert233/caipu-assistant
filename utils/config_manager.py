# -*- coding: utf-8 -*-

import json
from pathlib import Path

from utils.app_paths import app_config_path
from utils.json_storage import atomic_write_json, backup_corrupt_file


DEFAULT_CONFIG = {
    "lightfield_root": r"C:\Program Files\Princeton Instruments\LightField",
    "kinesis_root": r"C:\Program Files\Thorlabs\Kinesis",
    "default_data_root": "",
    "nir_wavelength_nm": 800.0,  # 通用占位值；首次使用请填写实际 NIR 波长
    "kinesis_serial_number": "",

    "default_lightfield_experiment": "",

    "default_center_wavelength_nm": 600.0,  # 通用占位值；采谱前按实际实验设置
    "default_center_ir_wavenumber_cm": 1000.0,  # 通用占位值；采谱前按实际实验设置
    "current_grating_display": "",

    # 普通编号采谱默认值
    "default_shutter_mode": "normal",
    "default_exposure_seconds": 1.0,
    "default_exposures_per_frame": 1,
    "default_frame_combination": "average",
    "default_frames_to_store": 1,
    "default_experiment_type_number": 1,
    "default_experiment_type_name": "",
    "experiment_type_names": {},
    "default_round_mode": "auto",
    "default_auto_round_start_number": 1,
    "default_manual_round_number": 1,
    "default_polarization": "",
    "default_sample": "",
    "default_ir_power_mw": 0.0,
    "default_ir_power_location": "",
    "default_nir_power_mw": 0.0,
    "default_nir_power_location": "",
    "default_delay": 0.0,

    # 电动波片架联动采谱默认值
    "waveplate_angle_mode": "range",
    "waveplate_default_start_angle_deg": 0.0,
    "waveplate_default_end_angle_deg": 0.0,
    "waveplate_default_step_angle_deg": 1.0,
    "waveplate_default_custom_angles": "",
    "waveplate_settle_seconds": 1.0,
    "waveplate_include_angle_structured": True,
    "waveplate_append_angle_free": True,
    "waveplate_type_token": "",
}


class ConfigManager:
    def __init__(self, config_path=None):
        self.config_path = (
            app_config_path("app_config.json")
            if config_path is None
            else Path(config_path)
        )
        self.config = DEFAULT_CONFIG.copy()
        self.last_warning = ""
        self.load()

    def load(self):
        self.last_warning = ""
        if not self.config_path.exists():
            self.save()
            return

        try:
            with self.config_path.open("r", encoding="utf-8") as f:
                loaded = json.load(f)

            if not isinstance(loaded, dict):
                raise ValueError("配置文件顶层必须是 JSON object")
            self.config.update(loaded)

        except Exception as exc:
            backup = None
            try:
                backup = backup_corrupt_file(self.config_path)
            except Exception:
                backup = None
            self.config = DEFAULT_CONFIG.copy()
            self.save()
            backup_text = f"；原文件已备份到 {backup}" if backup is not None else ""
            self.last_warning = (
                "配置文件无法读取，程序已恢复默认设置"
                f"（{type(exc).__name__}: {exc}）{backup_text}"
            )

    def save(self):
        atomic_write_json(self.config_path, self.config)

    def get(self, key, default=None):
        return self.config.get(key, default)

    def set(self, key, value):
        self.config[key] = value
        self.save()

    def update_many(self, mapping):
        """Apply a group of related settings with one atomic file replacement."""

        self.config.update(dict(mapping or {}))
        self.save()
