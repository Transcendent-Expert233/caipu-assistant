"""Batch field editing for existing plot layers. Dataset arrays are never modified."""
from collections import Counter
from dataclasses import dataclass
import numpy as np
from infrastructure.project.files import ProjectError

_AXIS_DEFAULTS = dict(limits=None, major=None, minor=None, reverse=False, scale="linear", unit="")


def _signature(field):
    return field.label, field.dimension, field.unit


@dataclass(frozen=True)
class FieldChoice:
    caption: str
    keys: tuple


def common_fields(datasets, rows, *, polar_angle=False):
    """Return one *unambiguous* key per source, never equating fields just by units."""
    if not rows or any(datasets[row] is None for row in rows):
        return {}
    first = datasets[rows[0]]
    fields = {}
    lookup = {}
    for row in rows:
        ds = datasets[row]
        if id(ds) not in lookup:
            by_signature = {}
            for k, f in ds.fields.items():
                by_signature.setdefault(_signature(f), []).append(k)
            lookup[id(ds)] = by_signature
    for key, field in first.fields.items():
        if polar_angle and (field.dimension != "angle" or field.unit not in {"deg", "rad"}):
            continue
        keys = [key]
        for row in rows[1:]:
            ds = datasets[row]
            same = ds.fields.get(key)
            if same is not None and _signature(same) == _signature(field):
                keys.append(key)
                continue
            # Known equivalent labels may have different keys (e.g. registered
            # workbook column vs a pinned result). Ambiguity must be explicit.
            signature = _signature(field)
            choices = lookup[id(ds)].get(signature, ())
            if len(choices) != 1 or len(lookup[id(first)][signature]) != 1:
                break
            keys.append(choices[0])
        if len(keys) == len(rows):
            caption = f"{field.label} ({field.unit})" if field.unit else field.label
            fields[key] = FieldChoice(caption, tuple(keys))
    # If multiple columns have identical labels, show their actual keys.
    repeated = {label for label, count in Counter(o.caption for o in fields.values()).items() if count > 1}
    return {k: FieldChoice(v.caption + (f" [{k}]" if v.caption in repeated else ""), v.keys)
            for k, v in fields.items()}


def _field(layer, data, key):
    try:
        return data.fields[layer[key]]
    except (KeyError, AttributeError) as exc:
        raise ProjectError(f"图层「{layer.get('label', '')}」的坐标字段无法读取，请核对来源。") from exc


def _validate_values(layer, data, settings):
    label = layer.get("label", "")
    try:
        if not data:
            raise KeyError("missing")
        x, y = (np.asarray(data.values[layer[k]], dtype=float) for k in ("x_key", "y_key"))
    except (KeyError, TypeError, ValueError) as exc:
        raise ProjectError(f"图层「{label}」的所选字段没有可读取的数值。") from exc
    if x.ndim != 1 or y.ndim != 1 or x.shape != y.shape or not x.size:
        raise ProjectError(f"图层「{label}」的 X、Y 字段不是等长的一维数据。")
    valid = np.isfinite(x) & np.isfinite(y)
    if settings["axes"]["x"].get("scale") == "log":
        valid &= x > 0
    if settings["axes"][layer["side"]].get("scale") == "log":
        valid &= y > 0
    if not valid.any():
        raise ProjectError(f"图层「{label}」的字段没有位于有效轴范围内的有限数据对。")


def _annotation_affected(item, axes):
    kind = item.get("kind")
    if not item.get("visible", True) or (kind == "text" and item.get("coordinate_mode") == "axes_fraction"):
        return False
    x = kind not in {"horizontal", "circle"}
    y = kind not in {"vertical", "radial"}
    return (x and "x" in axes) or (y and item.get("side", "left") in axes)


def field_change_effects(before, candidate, datasets):
    """Apply conservative candidate-only safeguards; return text to confirm first."""
    changed = {}
    unit_changes = set()
    reset_offsets = []
    checked = set()
    settings = candidate["settings"]
    for idx, (old, new, data) in enumerate(zip(before["layers"], candidate["layers"], datasets, strict=True)):
        for key in ("x_key", "y_key"):
            if old[key] == new[key]:
                continue
            checked.add(idx)
            axis = "x" if key == "x_key" else new["side"]
            a, b = _field(old, data, key), _field(new, data, key)
            changed.setdefault(axis, set()).add((a.label, b.label))
            if (a.dimension, a.unit) != (b.dimension, b.unit):
                unit_changes.add(axis)
                if key == "y_key" and new.get("y_offset"):
                    reset_offsets.append(idx)
    if any(a.get("side") != b.get("side") for a, b in zip(before["layers"], candidate["layers"])):
        def basis(layers, side):
            return {(_field(l, d, "y_key").dimension, _field(l, d, "y_key").unit)
                    for l, d in zip(layers, datasets) if d and l.get("visible") and l.get("side") == side}
        for side in ("left", "right"):
            old_basis, new_basis = basis(before["layers"], side), basis(candidate["layers"], side)
            if old_basis and old_basis != new_basis:
                changed.setdefault(side, set())
                if new_basis:
                    unit_changes.add(side)
    if not changed:
        return []
    # For changed axes, check *all* resolved sources including hidden layers so
    # revealing them later cannot introduce a silently mixed field. Respect an
    # explicit historic mixed-axis use on unrelated axes.
    for axis in changed:
        observed = set()
        for layer, data in zip(candidate["layers"], datasets, strict=True):
            if data is None or (axis != "x" and layer["side"] != axis):
                continue
            f = _field(layer, data, "x_key" if axis == "x" else "y_key")
            sig = (f.dimension, "rad" if axis == "x" and settings["kind"] == "polar" and f.dimension == "angle" and f.unit == "deg" else f.unit)
            observed.add(sig)
        if len(observed) > 1:
            raise ProjectError("其他图层（含隐藏图层）在同一轴上仍使用不同物理量或单位。"
                               "请使用全图横坐标切换、同时选择相关图层，或设置适当的左右轴。")
    messages = []
    labels = {"x": "角轴" if settings["kind"] == "polar" else "X 轴",
              "left": "径向轴" if settings["kind"] == "polar" else "左 Y 轴", "right": "右 Y 轴"}
    for axis in changed:
        opts = settings["axes"][axis]
        if axis in unit_changes and any(opts.get(k, v) != v for k, v in _AXIS_DEFAULTS.items()):
            opts.update(_AXIS_DEFAULTS)
            messages.append(f"{labels[axis]}的范围、刻度、方向、比例和单位覆盖将恢复自动。")
        elif (axis not in unit_changes and opts.get("limits") is not None
              and settings["kind"] == "cartesian"):
            # Same unit need not imply the new quantity occupies the same
            # interval (e.g. measured vs fit residual). Keep valid manual
            # settings, but never silently produce an entirely empty view.
            lo, hi = opts["limits"]
            any_finite = any_in_view = False
            for layer, ds in zip(candidate["layers"], datasets):
                if ds is None or not layer["visible"] or (axis != "x" and layer["side"] != axis):
                    continue
                field_key = layer["x_key" if axis == "x" else "y_key"]
                values = np.asarray(ds.values[field_key], dtype=float)
                offset = 0 if axis == "x" else layer.get("y_offset", 0)
                finite = np.isfinite(values)
                any_finite |= bool(finite.any())
                any_in_view |= bool(np.any(finite & (values >= lo-offset) & (values <= hi-offset)))
                if any_in_view:
                    break
            if any_finite and not any_in_view:
                opts.update(limits=None, major=None, minor=None)
                messages.append(f"{labels[axis]}的新数据全部落在原手动范围之外，将恢复自动范围及刻度。")
        if opts.get("label"):
            messages.append(f"保留{labels[axis]}的自定义名称「{opts['label']}」，请核对是否仍适用。")
    if reset_offsets:
        for idx in reset_offsets:
            candidate["layers"][idx]["y_offset"] = 0.0
        messages.append(f"{len(reset_offsets)} 个图层的旧 Y 偏移将归零（单位或物理量已改变）。")
    hidden = [item for item in candidate.get("annotations", []) if _annotation_affected(item, changed)]
    if hidden:
        for item in hidden:
            item["visible"] = False
        messages.append(f"{len(hidden)} 个受影响的数据坐标标注将暂时隐藏，数值不换算；可在管理窗口重新定位后显示。")
    for i in checked:
        _validate_values(candidate["layers"][i], datasets[i], settings)
    return messages
