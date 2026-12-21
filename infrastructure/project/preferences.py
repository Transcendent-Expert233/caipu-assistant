"""Versioned project templates and independently stored machine preferences."""

from utils.windows_paths import disk
import json
import os
from pathlib import Path
from sys import platform

from utils.app_paths import resource_path

from .files import ProjectError, canonical_json, write_json

SETTINGS_VERSION = 1
MACHINE_VERSION = 1
TEMPLATE_IDS = ("public",)
# 仅用于读取历史项目的身份，不向新建流程提供此模板。
HISTORICAL_TEMPLATE_IDS = ("lab", "public")
MACHINE_DEFAULTS = {
    "lightfield_root": "",
    "kinesis_root": "",
    "kinesis_serial_number": "",
    "recent_projects": [],
    "project_locations": [],
}
JSON_TYPES = {
    "string": (str,), "boolean": (bool,), "integer": (int,), "number": (int, float),
    "array": (list,), "object": (dict,),
}

def _template_resource(name):
    path = resource_path("project_templates", name + ".json")
    data = json.loads(disk(path).read_text(encoding="utf-8"))
    if data.get("schema_version") != SETTINGS_VERSION or not isinstance(data.get("settings"), dict):
        raise ProjectError(f"内置配置资源版本或格式不正确：{path.name}")
    return data["settings"]


def settings_schema():
    return _template_resource("settings_schema")


def validate_settings(values):
    definitions = settings_schema()
    for key, value in values.items():
        definition = definitions.get(key)
        if definition is None:
            raise ProjectError(f"未定义的项目配置项：{key}")
        if value is None and definition.get("nullable"):
            continue
        if type(value) not in JSON_TYPES[definition["type"]]:
            raise ProjectError(f"项目配置值类型不正确：{key}")
        if definition.get("positive") and value <= 0:
            raise ProjectError(f"项目配置值必须大于零：{key}")
        if "choices" in definition and value not in definition["choices"]:
            raise ProjectError(f"项目配置值超出可选范围：{key}")
    canonical_json(values)


def template_settings(template_id):
    if template_id not in HISTORICAL_TEMPLATE_IDS:
        raise ProjectError(f"未知的项目模板：{template_id}")
    values = _template_resource("public")
    if values.keys() != settings_schema().keys():
        raise ProjectError("项目模板的配置项与配置 Schema 不一致。")
    validate_settings(values)
    return values


class MachineSettings:
    def __init__(self, path=None):
        self.path = Path(path) if path is not None else self.default_path()

    @staticmethod
    def default_path():
        parent = (os.getenv("LOCALAPPDATA") if platform == "win32"
                  else os.getenv("XDG_CONFIG_HOME"))
        base = Path(parent) if parent else Path.home() / (
            "AppData/Local" if platform == "win32" else ".config"
        )
        return base / "CaipuAssistant-Public" / "machine.json"

    def load(self):
        try:
            data = json.loads(disk(self.path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {**MACHINE_DEFAULTS, "recent_projects": []}
        if not isinstance(data, dict) or data.get("schema_version") != MACHINE_VERSION:
            raise ProjectError("本机配置格式或版本不受支持。")
        values = data.get("settings")
        if isinstance(values, dict):
            # Drop only the retired global-directory key; keep recents and device settings.
            values.pop("default_project_library", None)
        self._validate(values)
        return {**MACHINE_DEFAULTS, "recent_projects": [], **values}

    @staticmethod
    def _validate(values):
        if not isinstance(values, dict) or values.keys() - MACHINE_DEFAULTS.keys():
            raise ProjectError("本机配置含有无效配置项。")
        for key, value in values.items():
            valid_type = list if key in {"recent_projects", "project_locations"} else str
            if not isinstance(value, valid_type):
                raise ProjectError(f"本机配置值类型不正确：{key}")

        if any(not isinstance(path, str) or not path
               for path in values.get("project_locations", [])):
            raise ProjectError("本机项目位置记录无效。")
        for item in values.get("recent_projects", []):
            if not isinstance(item, dict) or any(
                not isinstance(item.get(key), str) or not item[key]
                for key in ("path", "name", "project_uuid", "last_opened")
            ):
                raise ProjectError("本机最近使用项目记录无效。")

    def initialize(self, template_id="public"):
        if template_id not in TEMPLATE_IDS:
            raise ProjectError(f"未知的项目模板：{template_id}")
        values = self.load()
        self.save(values)
        return values

    def save(self, values):
        self._validate(values)
        write_json(self.path, {"schema_version": MACHINE_VERSION, "settings": values})
