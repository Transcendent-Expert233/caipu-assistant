"""Presentation projection. Never resolve display strings back to source identities."""
from pathlib import Path
from application.project_catalog import category_label
from utils.local_clock import local_time

def reference(record):
    return (getattr(record, "metadata", {}) or {}).get("analysis_source") or {}

def asset_id(record):
    ref=reference(record)
    return next((ref[k] for k in ("processing","professional","workbook","spectrum") if ref.get(k)),None)

def describe(record, catalog=None, cache=None):
    ref=reference(record); key=asset_id(record); row={}
    if catalog is not None and key:
        if cache is None: cache={}
        if key not in cache:
            found=catalog.sql.execute("SELECT id,kind,title,original,stage,created_at,path,task,branch FROM project_catalog WHERE id=?", (key,)).fetchone()
            cache[key]=dict(found) if found else {}
        row=cache[key]
    path=getattr(record,"workbook_path",None)
    genuine=bool(ref.get("workbook") or (not ref and path and Path(path).suffix.lower() in {".xls",".xlsx",".xlsm"}))
    kind=category_label(row) if row else ("区间寻峰结果" if ref.get("processing") and hasattr(record,"peak_key") else "已登记工作簿" if genuine else "来源信息不完整")
    title=(row.get("original") or row.get("title") or (Path(path).name if path and genuine else "")) if genuine else (getattr(record,"display_name",None) or row.get("title"))
    title=str(title or row.get("title") or "来源信息不完整")
    if title==str(key):title=str(row.get("original") or ("项目专业分析结果" if ref.get("professional") else "项目处理结果" if ref.get("processing") else "来源信息不完整"))
    brief=" · ".join(dict.fromkeys(filter(None,(kind,title))))
    loc=ref.get("locator") or {}
    details=[brief, *filter(None,(row.get("task"),row.get("branch"),local_time(row["created_at"]) if row.get("created_at") else None,loc.get("sheet"),loc.get("channel"),row.get("path"),("版本 / 来源标识："+str(key)) if key else None))]
    return brief,"\n".join(str(v) for v in details)

def source_fields(datum):
    ref=reference(datum)
    from processing.controller_identity import fields
    return {**fields(datum.metadata),"workbook":str(datum.workbook_path) if not ref.get("processing") else "",
            "source_category":("区间寻峰结果" if ref.get("processing") else "寻峰工作簿"),
            "source_version":ref.get("processing") or ref.get("workbook") or ""}
