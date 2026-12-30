"""Versioned project templates and independently stored machine preferences."""

from utils.windows_paths import disk
from copy import deepcopy
from datetime import datetime
from uuid import UUID
import re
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
    "esp301_resource":"", "esp301_axis":"",
    "lightfield_root": "",
    "elliptec_port": "", "elliptec_address": "0", "elliptec_serial_number": "",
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


class _KnownValues(dict):
    """Only validated, recognized fields are visible to device and catalog callers."""
    def __init__(self, values):
        super().__init__(deepcopy(values))
        self.original = deepcopy(values)


class MachineSettings:
    def __init__(self, path=None):
        self.warning = ""
        self.read_only = False
        self._original = None
        self.path = Path(path) if path is not None else self.default_path()

    @staticmethod
    def default_path():
        parent = (os.getenv("LOCALAPPDATA") if platform == "win32"
                  else os.getenv("XDG_CONFIG_HOME"))
        base = Path(parent) if parent else Path.home() / (
            "AppData/Local" if platform == "win32" else ".config"
        )
        return base / "CaipuAssistant-Public" / "machine.json"

    def _document(self):
        try:
            raw = disk(self.path).read_bytes()
        except FileNotFoundError:
            return {"schema_version": MACHINE_VERSION, "settings": {}}, False
        def reject_constant(value):
            raise ValueError(f"非标准 JSON 数值：{value}")
        def unique(pairs):
            out = {}
            for key, value in pairs:
                if key in out: raise ValueError(f"配置中有重复键：{key}")
                out[key] = value
            return out
        try:
            doc = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=unique, parse_constant=reject_constant)
        except RecursionError as exc:
            raise ProjectError("本机配置嵌套过深，无法安全读取") from exc
        # Also reject parseable documents too deep for later copy/compare/write:
        # the same limit applies on load and every pre-save reread. Traverse only
        # containers, iteratively; keep ordinary arbitrary extension fields intact.
        pending = [(doc, 0)]
        while pending:
            value, depth = pending.pop()
            if depth > 64:
                raise ProjectError("本机配置嵌套超过安全深度，原文件已保留")
            children = value.values() if isinstance(value, dict) else value
            if isinstance(value, (dict, list)):
                pending.extend((child, depth + 1) for child in children if isinstance(child, (dict, list)))
        if not isinstance(doc, dict) or type(doc.get("schema_version")) is not int or doc["schema_version"] != MACHINE_VERSION:
            raise ProjectError("本机配置的结构或版本不受支持")
        if not isinstance(doc.get("settings"), dict):
            raise ProjectError("本机配置缺少有效的 settings 对象")
        return doc, True

    @staticmethod
    def _known(raw):
        values = deepcopy(MACHINE_DEFAULTS); bad = []
        def text(v):
            return isinstance(v, str) and bool(v.strip()) and not any(ord(c)<32 for c in v)
        def location(v):
            if not text(v) or not Path(v).is_absolute(): return False
            name=v[4:] if v.startswith(chr(92)*2+"?"+chr(92)) else v
            return not any(c in name for c in '"<>|*?')
        for key, fallback in MACHINE_DEFAULTS.items():
            if key not in raw: continue
            val = raw[key]
            if isinstance(fallback, list):
                if not isinstance(val,list):
                    bad.append(key); continue
                for i, item in enumerate(val):
                    ok = location(item) if key=="project_locations" else (
                        isinstance(item,dict) and location(item.get("path")) and all(text(item.get(k)) for k in ("name","project_uuid","last_opened")))
                    if ok and key=="recent_projects":
                        try:
                            UUID(item["project_uuid"])
                            datetime.fromisoformat(item["last_opened"].replace("Z","+00:00"))
                        except (ValueError,TypeError):ok=False
                    if ok:
                        # Nested extension fields stay on disk, not in executable preferences.
                        values[key].append(item if key=="project_locations" else {k:item[k] for k in ("path","name","project_uuid","last_opened")})
                    else: bad.append(f"{key}[{i}]")
                continue
            ok = isinstance(val,str) and (val=="" or text(val))
            if ok and val:
                if key.endswith("_root"): ok = location(val)
                elif key=="esp301_axis": ok=val in ("1","2")
                elif key=="esp301_resource": ok=re.fullmatch(r"GPIB\d{1,2}::(?:[0-9]|[12]\d|30)::INSTR",val,re.I) is not None
                elif key=="elliptec_port": ok = re.fullmatch(r"COM[1-9][0-9]*",val,re.I) is not None
                elif key=="elliptec_address": ok = re.fullmatch(r"(?:[0-9]|1[0-5])",val) is not None
                elif key=="kinesis_serial_number": ok = val.isascii() and val.isdigit() and len(val)<=16
                elif key.endswith("serial_number"): ok = re.fullmatch(r"[A-Za-z0-9_-]{1,64}",val) is not None
            if ok: values[key]=val
            else:
                bad.append(key)
                if key=="elliptec_address": values[key]=""
        if any(k in bad for k in ("elliptec_address","elliptec_serial_number")):
            values["elliptec_port"]=""  # Do not select a port for an unconfirmed device identity.
        return values,bad

    def load(self):
        self.read_only=False
        try:
            doc,_=self._document()
            values,bad=self._known(doc["settings"])
            self.warning=("本机配置中以下项目无效，已在本次读取中隔离；请核对并重新设置后再连接设备："+ "、".join(bad)) if bad else ""
        except (ValueError,OSError,ProjectError) as exc:
            self.read_only=True
            self.warning=f"本机配置未加载：{exc}。当前仅使用临时安全默认值，不覆盖原文件。请关闭程序，备份并修复或移走 {self.path} 后重新启动。"
            values=deepcopy(MACHINE_DEFAULTS)
        self._original=deepcopy(values)
        return _KnownValues(values)

    @classmethod
    def _validate(cls,values):
        if not isinstance(values,dict) or set(values)-set(MACHINE_DEFAULTS):
            raise ProjectError("只能修改当前支持的本机设置。")
        _,bad=cls._known(values)
        if bad: raise ProjectError("本机配置值无效，未保存："+ "、".join(bad))

    def initialize(self, template_id="public"):
        if template_id not in TEMPLATE_IDS: raise ProjectError(f"未知的项目模板：{template_id}")
        values=self.load()
        if self.read_only: return values
        try:
            doc,exists=self._document()
            if not exists or values!=values.original or "default_project_library" in doc["settings"]: self.save(values)
        except (OSError,ValueError,ProjectError) as exc:
            self.warning=f"本机配置未保存：{exc}。请检查权限；本次可离线使用。"
        return values

    def save(self,values):
        from .lease import ProjectLease
        try:
            disk(self.path.parent).mkdir(parents=True,exist_ok=True)
            with ProjectLease(self.path.with_name(self.path.name+".write"),timeout=3):
                return self._save_locked(values)
        except (OSError,ValueError,ProjectError) as exc:
            self.warning=f"本机配置未保存：{exc}"
            raise ProjectError(self.warning) from exc

    def _save_locked(self,values):
        if self.read_only:
            raise ProjectError(self.warning or "原配置未经确认，未保存。")
        self._validate(values)
        try:
            doc,existing=self._document()
            previous=deepcopy(doc)
            raw=doc["settings"]; latest,_=self._known(raw)
            original=getattr(values,"original",None)
            if original is None: original=self._original
            updated=[k for k,v in values.items() if original is None or v!=original.get(k)]
            if original is None and raw and updated:
                raise ProjectError("请先读取当前本机配置再修改，未覆盖现有文件。")
            for k in updated:
                if original is not None and latest[k]!=original.get(k) and latest[k]!=values[k]:
                    raise ProjectError(f"本机配置 {k} 已被其他操作修改；请重新读取后再保存。")
                value=deepcopy(values[k])
                if k=="recent_projects" and isinstance(raw.get(k),list):
                    prior={i.get("path"):i for i in raw[k] if isinstance(i,dict) and isinstance(i.get("path"),str)}
                    value=[{**prior.get(i["path"],{}),**i} for i in value]
                raw[k]=value
            raw.pop("default_project_library",None)
            for k,v in MACHINE_DEFAULTS.items(): raw.setdefault(k,deepcopy(v))
            again,present=self._document()
            if again!=previous or existing!=present:
                raise ProjectError("保存期间本机配置已被修改，请重试。")
            write_json(self.path,doc)
            self._original=deepcopy(self._known(raw)[0])
            if isinstance(values,_KnownValues): values.original=deepcopy(dict(values))
        except (OSError,ValueError,ProjectError) as exc:
            self.warning=f"本机配置未保存：{exc}"
            raise ProjectError(self.warning) from exc
