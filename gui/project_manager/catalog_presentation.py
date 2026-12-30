"""User-facing labels and summaries for indexed project objects."""

import re

from application.project_catalog import CATALOG_KINDS, stage_label, category_label
from .widgets import local_time

ACQUISITION_MODES = {
    "numbered": "普通采谱",
    "esp301":"ESP301 电动位移台联动采谱",
    "waveplate": "PRM1Z8 电动波片架联动采谱",
    "legacy_import": "导入采集记录",
}


def acquisition_label(value):
    return ACQUISITION_MODES.get(value, value)


def readable_log(text):
    return re.sub(r"(?<![\w/.-])(numbered|waveplate|legacy_import)(?![\w/.-])",
                  lambda match: acquisition_label(match[0]), text)


def object_title(row):
    if row["kind"] == "acquisition":
        return acquisition_label(row["title"])
    if row["kind"] == "step":
        return stage_label(row["title"])
    return row["title"]


def note_lines(metadata):
    notes = [f"{local_time(note['created_at'])}  {note['body']}" for note in metadata.get("备注", [])]
    legacy = metadata.get("metadata", {}).get("user", {}).get("note", "")
    if legacy and not any(note["body"].strip() == legacy.strip() for note in metadata.get("备注", [])):
        notes.append(f"旧版备注（时间未记录）  {legacy}")
    return notes


def basic_info(details, metadata, statuses):
    kind = details["kind"]
    status = details.get("status")
    fields = [
        ("名称", object_title(details)), ("数据类型", category_label(details)),
        ("关联实验类型", details.get("experiment")),
        ("开始时间" if kind == "acquisition" else "记录时间", local_time(details.get("created_at"))),
        ("当前状态", statuses.get(status, status)), ("处理任务", details.get("task")),
        ("数据分支", details.get("branch")), ("数据位置", details.get("path")),
        ("来源", details.get("source_path")), ("自定义标签", "、".join(metadata.get("标签", []))),
    ]
    if kind == "acquisition":
        fields.append(("查看关联光谱", "在「关系追溯」中展开下游引用。"))
    if kind == "spectrum":
        raw = details["record"]
        fields.append(("元数据", {"available": "完整", "incomplete": "部分缺失", "conflicts": "存在冲突"}
                       .get(raw["metadata_status"], "待核查")))
        fields.append(("冲突数", raw["conflict_count"]))
    lines = [f"{caption}  {value}" for caption, value in fields if value not in (None, "")]
    notes = note_lines(metadata)
    if notes:
        lines.extend(("", "备注", *notes))
    return "\n".join(lines)
