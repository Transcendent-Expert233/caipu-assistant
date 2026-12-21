"""Shared ordering for project metadata and spectrum selection."""

import re
from datetime import datetime, timezone

ORDER_OPTIONS = (
    ("title", "名称升序"), ("title_desc", "名称降序"),
    ("recent", "时间从新到旧"), ("earliest", "时间从旧到新"),
)


def normalize_order(mode):
    return {"acquired_recent": "recent", "acquired_earliest": "earliest"}.get(mode, mode if mode in
            {"title", "title_desc", "recent", "earliest"} else "title")


def natural(text):
    return tuple((1, int(part)) if part.isdecimal() else (0, part)
                 for part in re.split(r"([0-9]+)", (text or "").casefold()))


def compare_names(left, right):
    left, right = natural(left), natural(right)
    return (left > right) - (left < right)


def acquired_time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds") if parsed.tzinfo else None
    except (ValueError, OverflowError):
        return None


PROCESSING_CATEGORIES = (
    ("cosmic_cleaned", "宇宙射线处理"), ("time_normalized", "时间归一化与帧平均"),
    ("background_corrected", "背景扣除"), ("smoothed", "光谱平滑与缩放"),
    ("reference_normalized", "参考样品归一化"), ("peak", "区间寻峰"),
    ("unknown", "导入光谱 / 阶段未知"),
)
ANALYSIS_CATEGORIES = (("ellipse", "椭圆偏振分析"), ("qwp", "QWP 旋性判定"),
                       ("chi2", "有效 χ² 计算"), ("fit", "非线性峰拟合"))


def category_key(row):
    kind, stage = row.get("kind"), row.get("stage")
    if kind == "workbook":
        if stage in ("historical_fit","historical_polarization","chi2"):
            return (row.get("workbook_profile",{}).get("facets") or [{"historical_fit":"fit","historical_polarization":"ellipse","chi2":"chi2"}[stage]])[0]
        if stage == "peak":
            return "peak"
        if stage == "spectra":
            stage = row.get("locator_stage") or row.get("history_stage") or "unknown"
        else:
            return "other"
    if kind == "peak":
        return "peak"
    if kind in {"processing", "workbook"}:
        stage = "time_normalized" if stage == "cosmic_time_normalized" else stage
        return stage if stage in dict(PROCESSING_CATEGORIES) else "unknown"
    return kind


def order_rows(rows, mode):
    mode = mode if mode in {"category", "category_desc"} else normalize_order(mode)
    rows.sort(key=lambda row: str(row["id"]))
    if mode in {"category", "category_desc"}:
        priorities = {key: index for index, key in enumerate(("spectrum", "unknown", "cosmic_cleaned",
            "time_normalized", "background_corrected", "smoothed", "reference_normalized", "peak",
            "ellipse", "qwp", "chi2", "fit", "plot", "other"))}
        # Stable passes keep category priority and ID ties ascending in both modes.
        rows.sort(key=lambda row: natural(row.get("listed_name", row["title"])), reverse=mode == "category_desc")
        rows.sort(key=lambda row: priorities.get(category_key(row), 99))
        return
    if mode in {"title", "title_desc"}:
        rows.sort(key=lambda row: natural(row.get("listed_name", row["title"])), reverse=mode == "title_desc")
        return
    field = "business_time"
    rows.sort(key=lambda row: natural(row["title"]))
    known = [row for row in rows if row.get(field)]
    known.sort(key=lambda row: row[field], reverse=mode.endswith("recent"))
    rows[:] = known + [row for row in rows if not row.get(field)]
