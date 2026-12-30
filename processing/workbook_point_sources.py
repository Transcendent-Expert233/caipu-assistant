"""Bind recorded workbook controller identity to actual plot points."""
import math
import json
import numbers
from collections import defaultdict
from dataclasses import dataclass
import re

from processing.controller_identity import MODEL, SERIAL, BACKEND, SOURCE, guard_curve, grouped_label
from processing.workbook_controllers import COLUMNS, controller_cells, header_map, row_controller
from processing.workbook_profile import opened, key, numeric

POINT_COLUMNS = ("点序号", "源版本/工作簿", "峰记录定位", *COLUMNS)
POINT_COORDINATES = ("图层 X 数值", "图层源 Y 数值")
ANGLE_LINK_COLUMNS = ("源版本/工作簿", "峰记录定位")
LAYER = re.compile(r"图层_(\d{3,})\Z")


def _invalid(title):
    return ValueError(f"「{title}」的设备来源与绘图点编号、坐标或来源定位不一致；"
                      "请从原项目重新导出，或按已核验的点来源分别建立曲线。")


def _locator(raw, title):
    try:
        result = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError) as exc:
        raise _invalid(title) from exc
    if not isinstance(result, dict) or not result:
        raise _invalid(title)
    return result


def _rows(sheet):
    values = iter(sheet.values)
    head = tuple(next(values, ()))
    return head, (v for v in values if any(x not in (None, "") for x in v))


@dataclass(frozen=True)
class Trace:
    points: tuple
    numeric_count: int
    headers: tuple
    rows: tuple
    # The newest workbooks record the external coordinates as well as the
    # legacy point ordinal/source locator. Both are evidence, not physics.
    with_coordinates: bool


def read_points(book, title):
    """Read authored companions against the actual data rows. No guessed serials."""
    match = LAYER.fullmatch(title)
    if not match:
        return None
    suffix = match[1]
    device_tab, angle_tab = f"设备来源_{suffix}", f"角度来源_{suffix}"
    if device_tab not in book.sheetnames:
        return None
    data = iter(book[title].values)
    header = tuple(next(data, ()))
    if len(header) < 2 or not isinstance(header[0], str) or not header[0].startswith("X · "):
        raise _invalid(title)
    device_header, devices = _rows(book[device_tab])
    device_header = tuple(device_header)
    while device_header and device_header[-1] in (None, ""):
        device_header = device_header[:-1]
    if device_header not in (POINT_COLUMNS, POINT_COLUMNS + POINT_COORDINATES):
        raise _invalid(title)
    coords = device_header[-2:] == POINT_COORDINATES
    if angle_tab in book.sheetnames:
        angle_head, angle_rows = _rows(book[angle_tab])
        if angle_head[:2] != ANGLE_LINK_COLUMNS:
            raise _invalid(title)
    else:
        # A re-export from a workbook has X/Y validation, but no original
        # mechanical-angle conversion preview to write as a companion.
        if not coords:
            raise _invalid(title)
        angle_rows = None

    positions = header_map(header)
    has_model = MODEL in map(key, header)
    if has_model and MODEL not in positions:
        raise _invalid(title)
    parts = [data, devices]
    if angle_rows is not None:
        parts.append(angle_rows)
    output = []
    numeric_rows = []
    def coord(v):
        if numeric(v):
            return float(v)
        if v in (None, ""):
            return None
        raise _invalid(title)
    try:
        for i, pack in enumerate(zip(*parts, strict=True), 1):
            row, device = pack[:2]
            if (len(row) < 2 or len(device) < len(POINT_COLUMNS)
                    or isinstance(device[0], bool) or not isinstance(device[0], numbers.Real)
                    or device[0] != i or not isinstance(device[1], str) or not device[1].strip()):
                raise _invalid(title)
            loc = _locator(device[2], title)
            if angle_rows is not None:
                trace = pack[2]
                if len(trace) < 2 or trace[0] != device[1] or _locator(trace[1], title) != loc:
                    raise _invalid(title)
                # R3 exports predate recorded X/Y. For the two existing
                # unambiguous mechanical axes their X can still be checked.
                if not coords and len(trace) >= 7 and numeric(trace[3]):
                    if header[0] == "X · 机械角 (deg)" and coord(row[0]) != float(trace[3]):
                        raise _invalid(title)
                    if (header[0] == "X · 机械角度（方向换算） (deg)" and trace[5] == "mechanical"
                            and trace[6] in {"顺时针","逆时针"}
                            and coord(row[0]) != float(trace[3]) * (-1 if trace[6]=="顺时针" else 1)):
                        raise _invalid(title)
            if coords and (len(device) < len(device_header)
                           or coord(row[0]) != coord(device[-2]) or coord(row[1]) != coord(device[-1])):
                raise _invalid(title)
            rec = dict(zip(COLUMNS, device[3:len(POINT_COLUMNS)]))
            if rec.get(MODEL) == "mixed":
                # Mixed may describe a worksheet, never one physical point.
                raise _invalid(title)
            point = controller_cells(rec, origin="workbook_point")
            if has_model:
                parallel = row_controller(row, positions)
                if parallel[MODEL] != point[MODEL] or parallel[SERIAL] not in ("", point[SERIAL]):
                    raise _invalid(title)
            numeric_rows.append(row)
            output.append({"point_index": i, "source_version": device[1],
                           "locator": loc, **point})
    except ValueError as exc:
        if "zip()" in str(exc):
            raise _invalid(title) from exc
        raise
    pos_tab="位移来源_"+suffix
    if pos_tab in book.sheetnames:
        from .position_identity import FIELDS as PF, geometry,scalar,value,SERIES_FIELDS,series_fields
        if angle_tab in book.sheetnames:raise _invalid(title)
        ph,pr=_rows(book[pos_tab])
        head=("源版本/工作簿","峰记录定位","绘图位置","绘图单位","位置基准","零点模式","绘图零点（mm）",*PF)
        if tuple(ph) not in (head,head+SERIES_FIELDS):raise _invalid(title)
        extra=SERIES_FIELDS if tuple(ph)==head+SERIES_FIELDS else ()
        configs=set()
        for pt,rec,xy in zip(output,pr,numeric_rows,strict=True):
            m=dict(zip((*PF,*extra),rec[7:]))
            if extra:m.update(series_fields(m))
            cfg=(rec[3],rec[4],rec[5],scalar(rec[6]))
            if any(isinstance(m.get(k),str) for k in ("position_targets_mm",)):
                try:m["position_targets_mm"]=json.loads(m["position_targets_mm"])
                except ValueError:raise _invalid(title)
            configs.add(cfg);v=value(m,cfg[1])
            if (not geometry(m) or v is None or cfg[0] not in ("mm","μm") or cfg[1] not in ("actual","target") or cfg[2] not in ("direct","relative") or cfg[3] is None
                or pt["source_version"]!=rec[0] or pt["locator"]!=_locator(rec[1],title) or not numeric(rec[2]) or not numeric(xy[0])):raise _invalid(title)
            x=(v-(cfg[3] if cfg[2]=="relative" else 0))*(1000 if cfg[0]=="μm" else 1)
            if not math.isclose(x,float(rec[2]),rel_tol=1e-12,abs_tol=1e-10) or not math.isclose(x,float(xy[0]),rel_tol=1e-12,abs_tol=1e-10):raise _invalid(title)
            pt.update(m,position_plot_unit=cfg[0],position_plot_basis=cfg[1],position_zero_mode=cfg[2],position_zero_mm=cfg[3])
        if len(configs)!=1 or len({geometry(pt) for pt in output})!=1:raise _invalid(title)
    if not output:
        raise _invalid(title)
    return Trace(tuple(output), len(output), header, tuple(numeric_rows), coords)


def plot_point_traces(path, report, title=None):
    names = set(report["sheets"])
    # Most workbooks have no device companions. Avoid opening those again.
    candidates = [n for n in report["sheets"] if (title is None or title == n) and
                  LAYER.fullmatch(n) and f"设备来源_{LAYER.fullmatch(n)[1]}" in names]
    if not candidates:
        return {}
    with opened(path) as book:
        return {candidate: read_points(book, candidate) for candidate in candidates}


def groups(trace, *, legacy=False):
    """Re-use a legacy curve only if its new evidence can still support it."""
    if legacy:
        if not any(p.get("linked_device_model")=="ESP301" for p in trace.points):guard_curve(trace.points, require_confirmation=True)
        return [tuple(range(trace.numeric_count))]
    split = defaultdict(list)
    for i, point in enumerate(trace.points):
        from .position_identity import ROLE_KEY,series_role,SERIES_FIELDS
        role=(series_role(point),*(point.get(k) for k in SERIES_FIELDS if k not in (ROLE_KEY,'background_type'))) if ROLE_KEY in point else None
        split[(point[MODEL], point[SERIAL],point.get("position_stage_serial"),point.get("position_axis"),role)].append(i)
    return [tuple(r) for r in split.values()]


def aggregate(points):
    models = {p[MODEL] for p in points}
    serials = sorted({p[SERIAL] for p in points if p[SERIAL]})
    exact = {(p[MODEL], p[SERIAL]) for p in points}
    from .position_identity import linked_summary
    return {"linked_device_model":linked_summary(points),**controller_cells({MODEL: grouped_label(models),
                               SERIAL: next(iter(exact))[1] if len(exact)==1 else ""},
                              origin="workbook_point",aggregate=True),
            "waveplate_serial_numbers": serials}
