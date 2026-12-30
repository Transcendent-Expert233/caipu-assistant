"""Build plotting-only curves from stable, immutable peak references."""

from copy import deepcopy
from uuid import uuid4

import numpy as np

from infrastructure.project.files import ProjectError
from processing.scan_basis import seconds_label
from processing.polarization_analysis import (
    analyzer_angle_from_polarizer_scan, analyzer_angle_from_hwp_scan,
)

METRICS = {
    "peak_intensity": "峰强度",
    "half_peak_area_ir": "半峰面积（IR 波数域）",
    "half_peak_area_sfg": "半峰面积（SFG 波长域）",
}


def convert_angles(mechanical, settings):
    values = np.asarray(mechanical, dtype=float)
    if not values.size or not np.isfinite(values).all():
        raise ProjectError("请补充所有机械角度，角度必须为有限数值。")
    ccw = settings["ccw"]
    mode = settings["mode"]
    if mode == "mechanical":
        return values * (1 if ccw else -1)
    if mode == "polarizer":
        return analyzer_angle_from_polarizer_scan(values, settings.get("reference_angle", values[0]), settings["axis"], ccw)
    if mode == "hwp":
        return analyzer_angle_from_hwp_scan(values, settings.get("reference_angle", values[0]), settings["axis"], settings["relative"], ccw)
    raise ProjectError("无法识别角度解释方式。")


def scan_reference(records, angles, settings, metric, name):
    if not records or len(records) != len(angles):
        raise ProjectError("没有完整的角度扫描记录。")
    from processing.controller_identity import guard_curve,fields
    guard_curve(records,confirmed=settings.get("confirmed_controller_serials"),require_confirmation=True)
    sources = [deepcopy(record.metadata["analysis_source"]) for record in records]
    from application.angle_scan_plan import scale
    from processing.scan_basis import encode
    first = sources[0]
    scan = {"intensity_basis": encode(scale(records[0])), "sources": sources, "mechanical": list(map(float, angles)),
            "automatic": [float(record.mechanical_angle_deg) if record.mechanical_angle_deg is not None
                          and np.isfinite(record.mechanical_angle_deg) else None for record in records],
            "settings": deepcopy(settings), "metric": metric, "name": name,
            "peak": list(records[0].peak_key),
            "metadata": [{key: record.metadata.get(key) for key in
                          ("experiment_type_number", "round_number", "actual_angle_deg", "target_angle_deg", "actual_angle_source")}
                         | fields(record.metadata) | {"waveplate_type": record.waveplate_type, "source_file": record.source_file,
                            "name": record.display_name} for record in records]}
    return {"kind": "peak" if first.get("processing") else "workbook",
            "id": first.get("processing") or first["workbook"],
            "series": "angle_scan:" + uuid4().hex, "scan": scan}


def scan_value_field(metric, actual):
    """Use the stored upstream stage; an unidentified source must not silently acquire units."""
    from application.project_plots import INTENSITY, AREA, AREA_WAVELENGTH
    fields = {"peak_intensity": INTENSITY, "half_peak_area_ir": AREA, "half_peak_area_sfg": AREA_WAVELENGTH}
    original = fields[metric]
    gui = METRICS[metric]
    english = {"peak_intensity":"Peak Intensity", "half_peak_area_ir":"Half-peak Area (IR Wavenumber)",
               "half_peak_area_sfg":"Half-peak Area (SFG Wavelength)"}[metric]
    unit, dim = original.unit, original.dimension
    if actual and actual[0] == "ratio":
        unit = {"peak_intensity":"1","half_peak_area_ir":"cm⁻¹","half_peak_area_sfg":"nm"}[metric]
        dim = {"peak_intensity":"reference_ratio","half_peak_area_ir":"normalized_peak_area",
               "half_peak_area_sfg":"normalized_peak_area_wavelength"}[metric]
        gui, english = "参考归一化" + gui, "Reference-normalized " + english
        if actual[1][0] == "time":
            gui += f"（样品 {seconds_label(actual[1][1])} s）"
            english += f" (Sample at {seconds_label(actual[1][1])} s)"
    elif actual is None:
        unit, dim = "", "unspecified_" + metric
        gui, english = gui + "（强度基准未知）", english + " (Unknown Scale)"
    elif actual[0] == "time":
        gui, english = f"归一化至 {seconds_label(actual[1])} s 的{gui}", f"{english} at {seconds_label(actual[1])} s"
        dim = "time_normalized_" + original.dimension
    return _plot_field(gui, unit, dim, english)


def _plot_field(label, unit, dim, english):
    from application.project_plots import Field
    # Field.plot_label is optional for compatibility with earlier data adapters.
    kwargs = {"plot_label": english} if "plot_label" in Field.__dataclass_fields__ else {}
    return Field(label, unit, dim, **kwargs)

def scan_dataset(data, reference, records=None):
    from application.project_plots import Dataset, Field, MECHANICAL
    scan = reference["scan"]
    if scan.get("kind")=="position":
        from .position_scan import dataset
        return dataset(data,reference,records)
    if records is None:
        records = data.analysis.resolve_sources(scan["sources"], "peak")
    from processing.controller_identity import fields, guard_curve, summary_fields
    guard_curve(records,confirmed=scan["settings"].get("confirmed_controller_serials"),require_confirmation=True)
    expected=scan.get("original_peaks")
    if expected is None:expected=[scan["peak"]]*len(records)
    if (expected!=[list(r.peak_key) for r in records] or len(scan["sources"])!=len(records) or
        (len({tuple(k) for k in expected})>1 and not (scan.get("plot_peak_group") or {}).get("id"))):
        raise ProjectError("角度扫描所引用的峰区间已无法匹配。")
    if "original_peaks" in scan:
        import json
        for pinned,r in zip(scan["sources"],records,strict=True):
            current=r.metadata.get("analysis_source") or {};before=pinned.get("locator",{});after=current.get("locator",{})
            if (any(pinned.get(k)!=current.get(k) for k in ("workbook","processing","professional")) or
                any(json.dumps(before[k],sort_keys=True)!=json.dumps(after.get(k),sort_keys=True) for k in ("sheet","index","row","peak","spectrum_group") if k in before)):
                raise ProjectError("角度扫描引用的原始来源定位不一致。")
    if "original_peaks" in scan and scan.get("plot_peak_group"):
        mapping={tuple(entry["peak"]):entry["group"] for entry in scan.get("group_map",[])}
        if any(mapping.get(tuple(k),{}).get("id")!=scan["plot_peak_group"]["id"] for k in expected):
            raise ProjectError("绘图峰组与保存的原始峰映射不一致。")
    metric = scan["metric"]
    if metric not in METRICS:
        raise ProjectError("无法识别角度扫描绘图量。")
    values = np.array([getattr(record, metric) if getattr(record, metric) is not None else np.nan for record in records], dtype=float)
    if not np.isfinite(values).all():
        raise ProjectError("所选峰记录缺少有效的绘图量，请重新选择。")
    mechanical = np.asarray(scan["mechanical"], dtype=float)
    converted = convert_angles(mechanical, scan["settings"])
    if len(converted) != len(values):
        raise ProjectError("机械角度表与源峰记录数量不同。")
    angle = Field("机械角度（方向换算）" if scan["settings"]["mode"] == "mechanical" else "等效检偏角", "deg", "angle")
    from application.angle_scan_plan import basis_of, scale
    from processing.scan_basis import encode
    scales = {scale(record) for record in records}
    stages = {basis_of(record) for record in records}
    if (len(scales) != 1 or len(stages) != 1 or (None in scales and len(records) > 1)):
        raise ProjectError("固定峰记录的强度基准不同或无法核实，不能合成一条曲线。请通过角度扫描入口重新选择原记录，按基准分别生成。")
    actual = next(iter(scales))
    if ("intensity_basis" in scan and scan["intensity_basis"] != encode(actual) or
            "value_basis" in scan and scan["value_basis"] not in stages):
        raise ProjectError("峰记录的强度基准与固定扫描引用不一致。")
    field = scan_value_field(metric, actual)
    angle = _plot_field(angle.label, angle.unit, angle.dimension,
                        "Mechanical Angle" if scan["settings"]["mode"] == "mechanical" else "Equivalent Analyzer Angle")
    source = deepcopy(reference)
    source.update(summary_fields(records))
    from processing.workbook_point_sources import aggregate
    from processing.workbook_controllers import controller_cells
    points=tuple({"point_index":index,
                  "source_version":r.get("processing") or r.get("workbook"),
                  "locator":deepcopy(r["locator"]), **controller_cells(item.metadata)}
                 for index,(r,item) in enumerate(zip(scan["sources"],records,strict=True),1))
    source.update(aggregate(points))
    # Origin here is the verified project's actual records, not a workbook guess.
    source["waveplate_controller_source"]="input_records"
    metadata = source["scan"].get("metadata") or [{} for _ in records]
    if len(metadata) != len(records):
        metadata = [{} for _ in records]
    source["scan"]["metadata"] = [{**m, **fields(r.metadata)} for m, r in zip(metadata, records)]
    return Dataset(source, scan["name"], {"angle": angle, "mechanical": MECHANICAL, "value": field},
                   {"angle": converted, "mechanical": mechanical, "value": values}, ("angle", "value"),
                   intensity_scale=encode(actual), point_sources=points)
