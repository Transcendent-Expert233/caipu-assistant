"""Stable grouping and naming for a single plotting-only angle table."""

from collections import Counter
from dataclasses import dataclass, field
from math import isfinite
from pathlib import PureWindowsPath
import re

from processing.scan_basis import seconds_label

BASIS_LABELS = {"reference_normalized": "参考归一化", "signal": "光谱强度",
                "time_normalized": "时间归一化", "background_corrected":"背景扣除光谱", "smoothed":"平滑后光谱", "unknown": "处理阶段/单位未知"}
_ANGLE = re.compile(r"(?:[_\s]|(?<!-)-)(?:angle[_\s]?)?[-+]?\d+(?:\.\d+)?\s*(?:deg(?:rees?)?|°)$", re.I)
_SERIAL = re.compile(r"^(.*?)[_ ](\d+)$")


def basis_of(record):
    stage = str(record.metadata.get("processing_stage") or "").strip().lower()
    if stage == "reference_normalized":
        return stage
    if stage in {"background_corrected", "smoothed"}:
        return stage
    if stage in {"cosmic_time_normalized", "time_normalized", "direct_spe_auto_processed"}:
        return "time_normalized"
    if stage in {"raw", "imported", "cosmic_cleaned"}:
        return "signal"
    return "unknown"


def scale(record):
    from processing.scan_basis import infer
    return infer(record.metadata)


def scale_key(record, row):
    from processing.scan_basis import encode
    value = scale(record)
    if value is not None:
        return encode(value)
    # Unknown scales from distinct rows cannot certify a common response.
    return "unknown:" + str(row)


def basis_label(stage, scale):
    if not scale:
        return "强度基准未知（不可合并）"
    if scale[0] == "time":
        return f"{BASIS_LABELS[stage]} · 归一化至 {seconds_label(scale[1])} s"
    if scale[0] == "ratio":
        parts = f" · 样品 {seconds_label(scale[1][1])} s" if scale[1][0] == "time" else ""
        return f"参考归一化{parts} · 参考 {scale[2].split(':')[-1][:10]}"
    return BASIS_LABELS[stage]


def source_group(record, memberships):
    meta = record.metadata
    src = meta["analysis_source"]
    ids = tuple(sorted(str(s) for s in memberships.get(src.get("processing") or src.get("workbook"), ())))
    return (ids, str(meta.get("experiment_type_number") or ""), str(meta.get("round_number")
            if meta.get("round_number") is not None else ""), str(record.waveplate_type or ""))


def common_name(records, fallback):
    """Strip only a full angle suffix or a well-supported scan counter, never an arbitrary prefix."""
    def parse(values):
        stems = []
        for value in values:
            name = PureWindowsPath(str(value or "")).name
            if name.lower().endswith((".spe",".xlsx",".xls",".xlsm")):
                name = name.rsplit(".",1)[0]
            stems.append(name.strip())
        if not stems or not all(stems):
            return ""
        if len(set(stems)) == 1:
            return _ANGLE.sub("",stems[0]) or stems[0]
        clean = [_ANGLE.sub("",s) for s in stems]
        if len(set(clean)) == 1 and clean[0] and clean != stems:
            return clean[0]
        suffix = [_SERIAL.fullmatch(s) for s in stems]
        if len(stems) >= 2 and all(suffix) and len({m[1] for m in suffix}) == 1 and suffix[0][1]:
            seq = [int(m[2]) for m in suffix]
            padded = len({len(m[2]) for m in suffix}) == 1 and any(m[2].startswith("0") and len(m[2])>1 for m in suffix)
            explicit = all(str(r.metadata.get("acquisition_index","")) == str(n) for r,n in zip(records,seq,strict=True))
            if (padded or explicit) and (all(b-a==1 for a,b in zip(seq,seq[1:])) or all(b-a==-1 for a,b in zip(seq,seq[1:]))):
                return suffix[0][1]
        return ""
    return parse([r.display_name for r in records]) or parse([r.source_file for r in records]) or fallback or "Angle Scan"


@dataclass
class PlannedCurve:
    key: tuple
    rows: list = field(default_factory=list)
    angles: list = field(default_factory=list)
    name: str = ""
    warnings: list = field(default_factory=list)


def plan_curves(records, angles, *, mode, identities, group_names, metric, labels, overrides=None, peak_groups=None):
    """Plan on already loaded lightweight peak metadata, never resolving files or sorting points."""
    if mode not in {"merge", "affiliation", "custom"}:
        raise ValueError("无法识别曲线生成方式。")
    from processing.controller_identity import model,guard_curve
    models_here={model(r.metadata) for r in records}
    split=len(models_here & {"PRM1Z8","ELL14K"})>1
    plans, skipped = {}, []
    for i, (r, angle, identity, group) in enumerate(zip(records, angles, identities, group_names, strict=True)):
        try:
            angle = float(angle)
            if not isfinite(angle) or not isfinite(float(getattr(r, metric))):
                raise ValueError
        except (ValueError, TypeError):
            skipped.append(i)
            continue
        grouping = () if mode == "merge" else identity if mode == "affiliation" else group
        g=(peak_groups or {}).get(r.peak_key)
        key = (("user:"+g["id"],None,None) if g else r.peak_key, basis_of(r), grouping, (scale_key(r, i), model(r.metadata)) if split else scale_key(r, i))
        plan = plans.setdefault(key, PlannedCurve(key))
        plan.rows.append(i)
        plan.angles.append(angle)
    for p in plans.values():
        members = [records[i] for i in p.rows]
        identities_here = {identities[i] for i in p.rows}
        exps = {e for g in identities_here for e in g[0]}
        fallback = labels.get(next(iter(exps)), "") if len(exps) == 1 else ""
        g=(peak_groups or {}).get(members[0].peak_key)
        p.name = g["name"] if g else common_name(members, fallback)
        if split:
            p.name += " · "+model(members[0].metadata)
            p.warnings.append("不同波片架机械角基准可能不同，已按来源分开")
        p.warnings.extend(guard_curve(members))
        windows=list(dict.fromkeys(r.peak_key for r in members))
        if len(windows)>1:
            bounds=[sorted((k[1],k[2])) for k in windows if k[1] is not None and k[2] is not None]
            p.warnings.append("已手动归并不同原始峰区间")
            if metric.startswith("half_peak_area"):p.warnings.append("不同积分窗口可能影响面积；不重新积分")
            positions=[float(r.peak_ir_wavenumber_cm) for r in members if getattr(r,"peak_ir_wavenumber_cm",None) is not None and isfinite(r.peak_ir_wavenumber_cm)]
            if positions:p.warnings.append(f"实测峰位 {min(positions):g}–{max(positions):g} cm⁻¹，请核对差异")
            if len(bounds)!=len(windows):p.warnings.append("部分原始区间边界未知")
            elif max(v[0] for v in bounds)>min(v[1] for v in bounds):p.warnings.append("区间无共同重叠，请核实峰位")
            else:p.warnings.append("区间有重叠；不是同峰判据")
        for key,description in (("sample","样品标识不同"),("polarization","偏振组合不同")):
            if len({str(r.metadata[key]) for r in members if r.metadata.get(key) not in (None,"")})>1:
                p.warnings.append(description)
        if len(identities_here) > 1:
            p.warnings.append("实验、轮次或器件不同")
        if any((not g[0] and not g[1]) or not g[2] or not g[3] for g in identities_here):
            p.warnings.append("部分归属、轮次或器件未知")
        if not scale(members[0]):
            p.warnings.append("强度基准未核实；保留单点且不推定单位")
        if len(set(p.angles)) != len(p.angles):
            p.warnings.append("含重复机械角")
        # Report independently versioned measurements of the same original, not every distinct spectrum.
        origins = {}
        for r in members:
            src = r.metadata["analysis_source"]
            origins.setdefault(r.source_file or r.display_name, set()).add(src.get("processing") or src.get("workbook"))
        if any(len(versions)>1 for versions in origins.values()):
            p.warnings.append("同一来源有不同版本")
        steps = [b-a for a,b in zip(p.angles,p.angles[1:])]
        if any(s<0 for s in steps) or max(p.angles)-min(p.angles)>360 or any(abs(s)>180 for s in steps):
            p.warnings.append("反向、跨圈或不连续读数按表序保留")
    counts = Counter(p.name for p in plans.values())
    for n,p in enumerate(plans.values(), 1):
        if counts[p.name]>1:
            peak, basis, grouping, *_ = p.key
            group=(peak_groups or {}).get(records[p.rows[0]].peak_key)
            descr = group["name"] if group else str(peak[0] or "Peak")
            if peak[1] is not None and peak[2] is not None:
                descr += f" [{peak[1]:g}–{peak[2]:g} cm⁻¹]"
            b = scale(records[p.rows[0]])
            if b and b[0] == "time":
                descr += f" · {seconds_label(b[1])} s"
            elif b and b[0] == "ratio":
                descr += " · Ref " + b[2].split(":")[-1][:10]
            p.name += f" · {descr} · {n}"
        if overrides and p.key in overrides:
            p.name = overrides[p.key]
    return list(plans.values()), skipped
