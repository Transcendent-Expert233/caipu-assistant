"""Waveplate source is independent of the optical element (HWP/QWP)."""
from collections import defaultdict
import math

MODEL = "waveplate_controller_model"
SERIAL = "waveplate_serial_number"
BACKEND = "waveplate_controller_backend"
SOURCE = "waveplate_controller_source"
FIELDS = (MODEL,SERIAL,BACKEND,SOURCE,"target_logical_angle_deg","target_physical_angle_deg",
          "actual_physical_angle_deg","actual_raw_angle_deg")
MODES = {"waveplate":"PRM1Z8","waveplate_ell14":"ELL14K","numbered":"none"}
DRIVERS = {"PRM1Z8":"kinesis","ELL14K":"elliptec","none":"","unknown":""}
LABELS = {"ESP301":"ESP301","unknown":"来源未知","none":"无","ELL14K":"ELL14K","PRM1Z8":"PRM1Z8","mixed":"多来源"}
LEGACY = "Thorlabs ELL14 / Elliptec"


def model(meta):
    value = (meta or {}).get(MODEL)
    return value if isinstance(value,str) and value in DRIVERS else "unknown"


def fields(meta):
    from processing.position_identity import FIELDS as POSITION_FIELDS
    return {k:meta.get(k,"unknown" if k==MODEL else "") for k in FIELDS}|{k:meta[k] for k in POSITION_FIELDS if k in meta}


def resolve_identity(side, manifest, trusted):
    result = {MODEL:"unknown",BACKEND:"",SERIAL:"",SOURCE:"unknown"}
    if not trusted:
        return result
    legacy = str(side.get("waveplate_controller") or "").strip()
    declared = side.get(MODEL)
    if declared is not None and not isinstance(declared,str):
        result[SOURCE]="conflict"
        return result
    detected = ("ELL14K" if legacy==LEGACY and str(side.get("app_version","")).strip() in
                {"ELL14 + LightField 联动采谱 v0.3.3_win7","ELL14 + LightField 联动采谱 v0.3.4_win7"} else None)
    expected = declared or detected
    mismatch = (declared and declared not in DRIVERS or legacy and not detected or
                declared and detected and declared!=detected or
                any(side.get(k) not in (None,"") and manifest.get(k) not in (None,"") and
                    str(side[k])!=str(manifest[k]) for k in (MODEL,BACKEND,SERIAL,"waveplate_controller")) or
                expected and (side.get(BACKEND) or DRIVERS.get(expected))!=DRIVERS.get(expected) or
                manifest.get(MODEL) and expected and manifest[MODEL]!=expected or
                manifest.get(BACKEND) and expected and manifest[BACKEND]!=DRIVERS.get(expected))
    if mismatch:
        result[SOURCE]="conflict"
        return result
    inferred = None
    if not expected:
        from processing.legacy_controller import legacy_source
        inferred = legacy_source(side, manifest)
        if inferred:
            expected = "PRM1Z8"
    if expected not in ("PRM1Z8","ELL14K","none"):
        return result
    result.update({MODEL:expected,BACKEND:DRIVERS[expected],SOURCE:inferred or "verified_sidecar",
                   SERIAL:str(side.get(SERIAL) or "") if expected!="none" else ""})
    for k in FIELDS[4:]:
        try:
            v=float(side[k])
            if math.isfinite(v):result[k]=v
        except (KeyError,ValueError,TypeError):
            pass
    if inferred and side.get("actual_angle_source") == "unavailable":
        result.update(actual_angle_deg=None,actual_physical_angle_deg=None,actual_angle_source="unavailable")
    if detected:
        result.update(controller_script_version=side["app_version"],waveplate_controller=legacy)
    return result


def needs_identity_projection(meta):
    """Re-evaluate only unresolved compatible snapshots; explicit conflicts stay conflicts."""
    return meta.get(MODEL) in (None, "unknown") and meta.get(SOURCE) not in ("conflict",)


def inherit_primary_identity(meta, primary):
    """Enrich an old derived row without modifying its measured geometry or replacing conflict evidence."""
    from processing.position_identity import FIELDS as PF,geometry
    if geometry(primary) and not meta.get("linked_device_model"):
        meta.update({k:primary[k] for k in PF if k in primary})
    if not needs_identity_projection(meta) or model(primary) == "unknown":
        return
    for k in (MODEL, BACKEND, SERIAL, SOURCE):
        if k in primary: meta[k]=primary[k]
    if (primary.get("actual_angle_source") == "unavailable" and meta.get("actual_angle_source") in (None,"")
            and meta.get("actual_angle_deg") in (None,"") and meta.get("actual_physical_angle_deg") in (None,"")):
        meta["actual_angle_source"]="unavailable"
    for k in FIELDS[4:]:
        if meta.get(k) in (None,"") and primary.get(k) not in (None,""):
            meta[k]=primary[k]


def from_task(meta,mode):
    out = dict(meta)
    known = MODES.get(mode)
    if mode=="esp301":
        from processing.position_identity import geometry
        if not geometry(out):out.update(linked_device_model="unknown",linked_device_source="conflict")
        return out
    if not known:
        return out
    if out.get(SOURCE)=="conflict" or model(out) not in ("unknown",known):
        out.update({MODEL:"unknown",SOURCE:"conflict",SERIAL:"",BACKEND:""})
    else:
        out.update({MODEL:known,SOURCE:"acquisition_task",BACKEND:DRIVERS[known]})
    return out


def facts(records):
    metas = [r if isinstance(r,dict) else r.metadata for r in records]
    models={model(m) for m in metas}
    serials={str(m[SERIAL]).strip() for m in metas if m.get(SERIAL) and model(m) in ("PRM1Z8","ELL14K")}
    return models, sorted(serials)


def guard_curve(records, *, confirmed=None, require_confirmation=False, angular=True):
    from .position_identity import linked_model
    if angular and any(linked_model(r if isinstance(r,dict) else r.metadata)=="ESP301" for r in records):raise ValueError("位移台位置不是机械角度，请使用位移扫描绘图。")
    models, serials = facts(records)
    if len(models & {"PRM1Z8","ELL14K"})>1:
        raise ValueError("PRM1Z8 与 ELL14K 的机械角基准可能不同，不能合在同一条曲线或同组分析中。请分别建立曲线或分析组。")
    if len(serials)>1 and require_confirmation and list(confirmed or [])!=serials:
        raise ValueError("同型号不同序列号可能有机械零点或安装差异，请在扫描分组中确认这些设备后再合并。")
    warnings = []
    if len(serials)>1:
        warnings.append("同型号不同序列号，机械零点或安装可能不同："+ " / ".join(serials))
    if "unknown" in models:
        warnings.append("部分波片架来源未知，请核对机械角基准")
    return warnings


def summary_fields(records):
    metas=[r if isinstance(r,dict) else r.metadata for r in records]
    models,serials=facts(metas)
    summary=grouped_label(models)
    return {MODEL:summary,SERIAL:" / ".join(serials),BACKEND:DRIVERS.get(summary,""),SOURCE:"input_records" if metas else "unknown"}


def grouped_label(values):
    unique=set(v if v in DRIVERS else "unknown" for v in values)
    return next(iter(unique)) if len(unique)==1 else "mixed" if unique else "unknown"
