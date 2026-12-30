# -*- coding: utf-8 -*-
"""背景配对规则：只引用当前数据序号，不修改光谱或元数据。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re

from processing.experiment_type import record_experiment_type_number, verified_experiment

SEQUENCE_HINT = "支持 3、1-5、(1,13,3)（首项,末项,公差），以及 1-3,(7,16,3),20。单个背景共享，多个按输入顺序对应，留空不扣除。"


def parse_sequence(text, *, maximum=None, allow_empty=False):
    """保留输入顺序，支持降序、中文标点；末项必须精确到达。"""
    value = str(text or "").strip().translate(str.maketrans("，；（）–—;", ",,()--,"))
    if not value:
        if allow_empty:
            return []
        raise ValueError("实验谱序号不能为空。")
    tokens, start, depth = [], 0, 0
    for i, char in enumerate(value):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if depth not in (0, 1):
            raise ValueError("括号格式不正确。")
        if char in ",\n" and depth == 0:
            tokens.append(value[start:i].strip())
            start = i + 1
    if depth:
        raise ValueError("括号未闭合。")
    tokens.append(value[start:].strip())
    result, seen = [], set()
    for token in tokens:
        if m := re.fullmatch(r"\d+", token):
            a = b = int(m[0]); step = 1
        elif m := re.fullmatch(r"(\d+)\s*-\s*(\d+)", token):
            a, b = map(int, m.groups()); step = 1 if b >= a else -1
        elif m := re.fullmatch(r"\(\s*(\d+)\s*,\s*(\d+)\s*,\s*([+-]?\d+)\s*\)", token):
            a, b, step = map(int, m.groups())
            if not step or (b-a)*step < 0 or (b-a)%step:
                raise ValueError(f"等差数列 {token} 公差无效或无法准确到达末项。")
        else:
            raise ValueError(f"无法识别序号片段“{token}”。")
        if min(a,b) < 1 or (maximum is not None and max(a,b) > maximum):
            raise ValueError(f"序号 {token} 超出当前数据范围。")
        if abs((b-a)//step)+1 > 100000:
            raise ValueError("序列过长。")
        for n in range(a, b+(1 if step>0 else -1), step):
            if n in seen:
                raise ValueError(f"序号 {n} 重复出现。")
            seen.add(n); result.append(n)
    return result


_BG = re.compile(r"(?<![A-Za-z0-9])((?:NIR|IR)[\s_-]*BG)(?![A-Za-z0-9])", re.I)


def _types(value):
    return {re.sub(r"[\s_-]+", "", m.upper()).replace("BG", " BG") for m in _BG.findall(str(value or ""))}


def background_identity(record):
    """返回 (明确类型或空, 冲突说明)。文件名与元数据冲突不静默取一方。"""
    metadata = record.metadata or {}
    raw = str(metadata.get("background_type") or "").strip()
    mt = _types(raw)
    source = Path(record.source_path)
    nt = _types(record.display_name)
    if source.suffix.lower() not in {".xlsx", ".xlsm", ".xls"}:
        nt |= _types(source.stem)
    conflicts = any(getattr(c, "field", "") == "background_type" for c in getattr(record, "conflicts", [])) or "background_type" in (metadata.get("background_pairing_conflicts") or [])
    if conflicts or len(mt | nt) > 1 or (raw and not mt and nt and raw.lower() not in {"none", "nan", "unknown"}):
        return "", "背景类型信息冲突或无法识别"
    if raw and not mt and raw.lower() not in {"none", "nan", "unknown", "sample", "experiment", "实验谱"}:
        return "", "背景类型元数据无法识别"
    if raw.lower() in {"sample", "experiment", "实验谱"} and nt:
        return "", "实验谱标记与背景名称冲突"
    return next(iter(mt | nt), ""), ""


@dataclass(frozen=True)
class PairRule:
    experiment: str
    ir: str = ""
    nir: str = ""
    source: str = "手动规则"


@dataclass(frozen=True)
class Pair:
    experiment: int
    ir: int | None
    nir: int | None
    source: str


def expand_rules(rules, entries, *, maximum):
    """entries: {序号: 已勾选且有效的记录}。返回配对、硬错误、警告、未配实验谱。"""
    identities = {n: background_identity(r) for n,r in entries.items()}
    pairs, errors, warnings, used = [], [], [], set()
    for row, rule in enumerate(rules, 1):
        try:
            exp = parse_sequence(rule.experiment, maximum=maximum)
            ir = parse_sequence(rule.ir, maximum=maximum, allow_empty=True)
            nir = parse_sequence(rule.nir, maximum=maximum, allow_empty=True)
            if not ir and not nir:
                raise ValueError("至少指定一种背景。")
            if any(len(seq) not in (0,1,len(exp)) for seq in (ir,nir)):
                raise ValueError("背景数量必须为 1 或与实验谱数量一致。")
            unavailable = set(exp+ir+nir)-entries.keys()
            if unavailable:
                raise ValueError("序号未勾选或不可用：" + ", ".join(map(str, sorted(unavailable))))
        except ValueError as exc:
            errors.append(f"规则 {row}：{exc}")
            continue
        for i, n in enumerate(exp):
            a = ir[0 if len(ir)==1 else i] if ir else None
            b = nir[0 if len(nir)==1 else i] if nir else None
            if n in used:
                errors.append(f"实验谱 {n} 重复分配。")
            used.add(n)
            if n in (a,b) or (a is not None and a == b):
                errors.append(f"实验谱 {n}：自身作为背景或 IR/NIR 引用同一谱。")
            typ, conflict = identities[n]
            if typ or conflict:
                warnings.append(f"实验谱 {n}：{conflict or '被识别为 '+typ}，请核对。")
            identity_warning = _sidecar_identity_warning(entries[n])
            if identity_warning:
                warnings.append(f"实验谱 {n}：{identity_warning}")
            for bg, expected in ((a,"IR BG"),(b,"NIR BG")):
                if bg is None:
                    continue
                typ, conflict = identities[bg]
                if typ != expected or conflict:
                    warnings.append(f"实验谱 {n}：背景 {bg} 未明确识别为 {expected}（{conflict or typ or '无标记'}）。")
                background_identity_warning = _sidecar_identity_warning(entries[bg])
                if background_identity_warning:
                    warnings.append(f"背景 {bg}：{background_identity_warning}")
                group1, group2 = _group(entries[n]), _group(entries[bg])
                if group1 and group2 and ((group1[0] is not None and group2[0] is not None and group1[0] != group2[0]) or (group1[1] and group2[1] and group1[1] != group2[1])):
                    warnings.append(f"实验谱 {n}：背景 {bg} 的实验类型不同。")
                for difference in _parameter_differences(entries[n], entries[bg]):
                    warnings.append(f"实验谱 {n}：背景 {bg} 的{difference}不同，请核对。")
                if _experiment_conflict(entries[n]) or _experiment_conflict(entries[bg]):
                    warnings.append(f"实验谱 {n}：实验类型或轮次信息冲突，请核对背景 {bg}。")
            pairs.append(Pair(n,a,b,rule.source))
    # A record may intentionally serve two roles in an explicitly configured
    # workflow: it can be the background of one experiment and the experiment
    # spectrum of another pair. This is unusual, so warn and require confirmation,
    # but do not block the user's explicit rule. Self-subtraction and assigning
    # the same spectrum to both IR/NIR backgrounds remain hard errors above.
    for p in pairs:
        for bg in (p.ir, p.nir):
            if bg is not None and bg in used:
                warnings.append(
                    f"背景谱 {bg} 同时也被指定为另一条配对的实验谱；"
                    "已保留手动配对，请确认有意这样使用。"
                )
    backgrounds = {bg for p in pairs for bg in (p.ir, p.nir) if bg is not None}
    missing = [n for n,(typ,conflict) in identities.items() if not typ and n not in used and n not in backgrounds]
    return pairs, list(dict.fromkeys(errors)), list(dict.fromkeys(warnings)), missing


def _experiment_conflict(record):
    fields = {"experiment_type_number", "experiment_type_name", "round_number"}
    metadata = record.metadata or {}
    if fields.intersection(metadata.get("background_pairing_conflicts") or []):
        return True
    if any(getattr(c,"field","") in fields for c in getattr(record,"conflicts",[])):
        return True
    identity=verified_experiment(record)
    if identity and metadata.get("sidecar_identity_mismatch"): return True
    if identity and metadata.get("round_number") not in (None,"") and identity.round_number is not None:
        try:
            if float(metadata["round_number"])!=identity.round_number:return True
        except (ValueError,TypeError,OverflowError):return True
    prefixes = []
    names = (record.display_name, Path(identity.original).stem) if identity else (record.display_name, Path(record.source_path).stem if Path(record.source_path).suffix.lower() == ".spe" else "")
    for value in names:
        match = re.match(r"^\s*(\d{1,3})-(\d{1,3})(?:-|$)", str(value))
        if match:
            prefixes.append(tuple(map(int,match.groups())))
    if len(set(prefixes)) > 1:
        return True
    for number, round_number in prefixes:
        for key, expected in (("experiment_type_number",number),("round_number",round_number)):
            value = (identity.source_number if key=="experiment_type_number" else identity.round_number) if identity else metadata.get(key)
            if value not in (None, ""):
                try:
                    if float(value) != expected:
                        return True
                except (ValueError, TypeError):
                    return True
    return False


def _round_number(record):
    """Return a trusted round number, falling back to the visible filename prefix."""
    metadata = record.metadata or {}
    value = metadata.get("round_number")
    if value not in (None, ""):
        try:
            number = int(float(value))
            if number > 0:
                return number
        except (TypeError, ValueError, OverflowError):
            return None
    candidates = [str(getattr(record, "display_name", "") or "")]
    source = Path(getattr(record, "source_path", "") or "")
    if source.suffix.lower() == ".spe":
        candidates.append(source.stem)
    for candidate in candidates:
        match = re.match(r"^\s*\d{1,3}-(\d{1,3})(?:-|$)", candidate)
        if match:
            return int(match.group(1))
    return None


def _nearest_following_round_candidate(experiment_number, candidates, entries):
    """Resolve repeated identical signatures only when one later round is closest.

    This is deliberately a suggestion, not an assertion. The candidate must
    follow the experiment in the current table order and have a strictly later
    round number. Ties remain unresolved for manual selection.
    """
    experiment = entries.get(experiment_number)
    if experiment is None:
        return None
    experiment_round = _round_number(experiment)
    if experiment_round is None:
        return None
    ranked = []
    for candidate_number in candidates:
        if candidate_number <= experiment_number:
            continue
        background_round = _round_number(entries[candidate_number])
        if background_round is None or background_round <= experiment_round:
            continue
        ranked.append((background_round - experiment_round,
                       candidate_number - experiment_number,
                       candidate_number))
    if not ranked:
        return None
    best_rank = min((round_gap, order_gap) for round_gap, order_gap, _ in ranked)
    best = [number for round_gap, order_gap, number in ranked
            if (round_gap, order_gap) == best_rank]
    return best[0] if len(best) == 1 else None


def _sidecar_identity_warning(record):
    metadata = getattr(record, "metadata", {}) or {}
    if not metadata.get("sidecar_identity_mismatch"):
        return ""
    return str(metadata.get("sidecar_identity_warning") or
               "同名 JSON 的文件身份与当前 SPE 文件名不一致；JSON 背景类型已忽略。")


def _group(record):
    identity=verified_experiment(record)
    if identity:
        # Distinguish independently imported original groups even after target renumbering.
        origin=(identity.source_number,identity.source_name.casefold(),identity.origin_directory)
        return identity.key, origin
    number = record_experiment_type_number(record)
    name = str((record.metadata or {}).get("experiment_type_name") or "").strip().casefold()
    return (number, name) if number is not None or name else None


def _parameter_differences(experiment, background):
    """Known incompatibilities are not guessed away; manual selection still allowed."""
    a, b = experiment.metadata or {}, background.metadata or {}
    differences = []
    for key, label in (("nir_wavelength_nm","NIR 波长"),("target_normalization_seconds","时间归一化目标"),("grating","光栅")):
        x, y = a.get(key), b.get(key)
        if x in (None, "") or y in (None, ""):
            continue
        try:
            xf, yf = float(x), float(y)
            different = abs(xf-yf) > (0.001 if key == "nir_wavelength_nm" else max(1e-9,abs(xf)*1e-6))
        except (ValueError, TypeError):
            different = str(x).strip().casefold() != str(y).strip().casefold()
        if different:
            differences.append(label)
    return differences


def _signature(record):
    name = str(record.display_name).strip()
    name = re.sub(r"^\d{1,3}-\d{1,3}[-_\s]*", "", name)
    return re.sub(r"[-_\s]+", "", _BG.sub("", name)).casefold()


def _same_experiment_parameters(experiment, background):
    """At least two matching informative conditions, with no known contradiction.

    This is a suggestion only: some experiments deliberately share backgrounds
    across different angles, samples or polarization conditions.
    """
    a, b = experiment.metadata or {}, background.metadata or {}
    matched = 0
    for key in ("sample", "polarization", "target_angle_deg", "filter_value", "ir_center_wavenumber_cm"):
        x,y = a.get(key),b.get(key)
        if x in (None, "") or y in (None, ""):
            continue
        try:
            equal = abs(float(x)-float(y)) <= 1e-6
        except (TypeError, ValueError):
            equal = str(x).strip().casefold() == str(y).strip().casefold()
        if not equal:
            return False
        matched += 1
    return matched >= 2


def suggest_rules(entries):
    """保守建议：同组唯一背景/同名唯一候选；组末排列仅作为待确认推测。

    不跨已知实验类型猜测，不使用冲突记录，不静默覆盖人工规则。
    """
    identities = {n: background_identity(r) for n,r in entries.items()}
    groups = {}
    notes = []
    known_names = {}
    for r in entries.values():
        g = _group(r)
        if g and g[0] is not None and g[1] and not _experiment_conflict(r):
            known_names.setdefault(g[0], set()).add(g[1])
    for n,r in entries.items():
        if _experiment_conflict(r) or _sidecar_identity_warning(r):
            notes.append(f"序号 {n}：实验类型或轮次信息冲突，未参与自动建议。")
            continue
        g = _group(r)
        if g and g[0] is not None and not g[1] and len(known_names.get(g[0], ())) == 1:
            g = (g[0], next(iter(known_names[g[0]])))
        groups.setdefault(g, []).append(n)
    suggestions = []
    for group, numbers in groups.items():
        experiments = [n for n in numbers if identities[n] == ("", "")]
        if not experiments:
            continue
        bg_by_kind = {k:[n for n in numbers if identities[n] == (k, "")] for k in ("IR BG","NIR BG")}
        selected = {}
        for kind, candidates in bg_by_kind.items():
            if not candidates:
                continue
            # 组末推测：只在同一明确实验组中，且每个背景之前都有实验谱、最后无悬空实验谱时启用。
            trailing, pending = {}, []
            for n in numbers:
                if n in experiments:
                    pending.append(n)
                elif n in candidates:
                    if not pending:
                        trailing = {}; break
                    trailing.update({p:n for p in pending}); pending = []
            if pending or group is None or any(identities[n][1] for n in numbers):
                trailing = {}
            for n in experiments:
                compatible = [b for b in candidates if not _parameter_differences(entries[n], entries[b])]
                from .position_identity import linked_model, position_match
                if linked_model(entries[n].metadata)=="ESP301":
                    primary=entries[n].metadata
                    pos=[b for b in compatible if position_match(primary,entries[b].metadata) and
                         not any(primary.get(k) and entries[b].metadata.get(k) and str(primary[k]).strip().casefold()!=str(entries[b].metadata[k]).strip().casefold() for k in ("sample","polarization"))]
                    if group is None or len(pos)!=1:
                        notes.append(f"实验谱 {n} 的 {kind} 同位置候选未唯一核实，可人工选择或共用背景。")
                        continue
                    compatible=pos
                else:
                    compatible=[b for b in compatible if linked_model(entries[b].metadata)!="ESP301"]
                if verified_experiment(entries[n]):
                    rounds=[_round_number(entries[b]) for b in compatible]
                    if len(rounds)!=len(set(rounds)):
                        notes.append(f"实验谱 {n} 的 {kind} 原轮次重复，无法确认独立来源，请手动指定。")
                        continue
                exact = [b for b in compatible if _signature(entries[n]) and _signature(entries[n]) == _signature(entries[b])]
                by_parameters = [b for b in compatible if _same_experiment_parameters(entries[n],entries[b])]
                if len(exact)==1 and (not by_parameters or exact[0] in by_parameters):
                    selected[n,kind] = (exact[0],"同名唯一候选（待确认）")
                elif len(exact)==1 and by_parameters and exact[0] not in by_parameters:
                    notes.append(f"实验谱 {n} 的 {kind} 名称与参数匹配结果不一致，请手动指定。")
                elif len(exact)>1 and len([b for b in by_parameters if b in exact])==1:
                    parameter_match = next(b for b in by_parameters if b in exact)
                    selected[n,kind] = (parameter_match,"同名候选与实验参数唯一匹配（待确认）")
                elif len(exact)>1:
                    if verified_experiment(entries[n]) and len({_round_number(entries[b]) for b in exact}) != len(exact):
                        notes.append(f"实验谱 {n} 的 {kind} 候选原轮次重复，请手动指定。")
                        continue
                    round_match = _nearest_following_round_candidate(n, exact, entries)
                    if round_match is not None:
                        selected[n,kind] = (round_match,"同名候选按后续实验轮次消歧（待确认）")
                    else:
                        notes.append(f"实验谱 {n} 的 {kind} 存在多个同名候选，实验轮次和列表顺序仍无法唯一消歧，请手动指定。")
                elif not exact and len(by_parameters)==1:
                    selected[n,kind] = (by_parameters[0],"实验参数唯一匹配（待确认）")
                elif len(compatible)==1:
                    selected[n,kind] = (compatible[0],"同组唯一背景（待确认）" if group else "未分组唯一背景（待确认）")
                elif len(exact)==0 and n in trailing and trailing[n] in compatible:
                    selected[n,kind] = (trailing[n],"按列表组末位置推测（待确认）")
                else:
                    notes.append(f"实验谱 {n} 的 {kind} 无法唯一可靠匹配，请手动指定。")
        for n in experiments:
            a, sa = selected.get((n,"IR BG"),(None,""))
            b, sb = selected.get((n,"NIR BG"),(None,""))
            if a is None and b is None:
                notes.append(f"实验谱 {n} 未找到可靠背景建议。")
                continue
            source = "；".join(dict.fromkeys(s for s in (sa,sb) if s))
            suggestions.append(PairRule(str(n),str(a or ""),str(b or ""),source))
    # 保持当前列表顺序；只合并连续建议中的相同背景组合。
    suggestions.sort(key=lambda rule: int(rule.experiment))
    merged = []
    for rule in suggestions:
        if merged and (merged[-1].ir,merged[-1].nir,merged[-1].source) == (rule.ir,rule.nir,rule.source):
            prior = merged.pop()
            merged.append(PairRule(prior.experiment+","+rule.experiment,rule.ir,rule.nir,rule.source))
        else:
            merged.append(rule)
    suggestions = merged
    notes.extend(f"序号 {n}：{reason}，未参与自动建议。" for n,(_,reason) in identities.items() if reason)
    for number, record in entries.items():
        identity_warning = _sidecar_identity_warning(record)
        if identity_warning:
            notes.append(f"序号 {number}：{identity_warning}")
    return suggestions, list(dict.fromkeys(notes))
