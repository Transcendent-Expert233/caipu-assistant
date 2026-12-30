"""Scientific series locators refer to sheet and actual grouping values, never translated labels."""
import json
from collections import defaultdict
from dataclasses import replace
from processing.workbook_profile import opened, profile, key, numeric, metadata_sheet
from processing.excel_fields import CONTEXT_FIELDS, describe_context, peak_alias, worksheet_contexts
from processing.controller_identity import guard_curve, MODEL, SERIAL
from processing.workbook_controllers import COLUMNS, controller_cells, header_map, row_controller, sheet_controllers, value_row

GROUP_KEYS=(MODEL,SERIAL,"linked_device_model","position_stage_serial","position_axis","acquisition_task_id","peak_label","range_name","ir_lower","ir_upper","experiment_type_number","channel","data_type","analysis_metric","peak_intensity_basis","processing_stage","measurement_mode")
PREFERENCE=("s_x","equivalent_analyzer_angle_deg","equivalent_analyzer_angle_rad","mechanical_angle_deg","actual_angle_deg","ir wavenumber (cm-1)","ir wavenumber (cm^-1)","sfg wavelength (nm)","peak_ir_wavenumber_cm")
Y=("p_y","analysis_value","fitted_value","peak_intensity","fitted_intensity","final intensity")
PREFIX="xlsx-series:"  # stable on-disk locator, also used with other spreadsheet containers

def decode(series):
    if isinstance(series,str) and series.startswith(PREFIX):
        try:return json.loads(series[len(PREFIX):])
        except ValueError:return None


def grouped(ref,path,report=None, *, exclude=()):
    """Return semantic datasets and sheets handled; fall back only on other sheets."""
    from application.project_plots import _vector_dataset, Field, ProjectPlots
    selected = ref.get("series")
    report = report or profile(path)
    requested = decode(selected)
    legacy = selected if selected and not requested else None
    desired = ref.get("preview_sheet") or legacy
    generic = report["kind"] == "plot"
    result, handled, legacy_sources = [], set(), {}
    with opened(path) as book:
        declarations = sheet_controllers(book, report)
        sheet_contexts=report.get("sheet_contexts") or worksheet_contexts(book)
        for sheet in book:
            title=sheet.title
            if title in exclude or requested and title != requested[0] or desired and title != desired:
                continue
            it=iter(sheet.values);headers=tuple(str(c or "").strip() for c in next(it,()))
            positions = header_map(headers)
            has_model = MODEL in map(key, headers)
            if legacy:
                # Preserve legacy keys and arrays, but refuse a bare locator
                # where it would silently combine different hardware bases.
                if has_model:
                    records = [row_controller(r, positions) for r in it if value_row(r, positions.values())]
                    guard_curve(records, require_confirmation=True,angular=False)
                    kinds = {r[MODEL] for r in records}
                    # A legacy single curve is not an explicit grouping of
                    # unknown and known rows. Leave metadata unknown.
                    legacy_sources[title] = (records[0] if len(kinds) == 1 and records else controller_cells({}))
                elif title in declarations:
                    legacy_sources[title] = declarations[title]
                continue
            if metadata_sheet(title) or generic and not has_model:
                continue
            handled.add(title)
            if not headers or len(set(headers))!=len(headers) or has_model and MODEL not in positions:
                continue
            canonical={n:peak_alias(n) if report["kind"]=="peak" else n.casefold() for n in headers}
            canonical.update({headers[i]:name for name, i in positions.items()})
            lower={canonical[n]:i for i,n in enumerate(headers)}
            groupcols=[(k,lower[k]) for k in GROUP_KEYS if k in lower]
            groups=defaultdict(list)
            origins={}
            point_rows=defaultdict(list)
            for row_number,row in enumerate(it,2):
                if not any(v not in (None,"") for v in row):
                    continue
                g=tuple((k,row[i] if i < len(row) else None) for k,i in groupcols)
                if has_model:
                    identity = row_controller(row, positions)
                    # Split exact declared model/serial cells even if one row
                    # also has contradictory backend information.
                    if any(k in positions for k in ("waveplate_controller_backend", "waveplate_controller_source")):
                        g=tuple((k, identity[k] if k in {MODEL,SERIAL} else v) for k,v in g)
                    origins[g] = identity
                if requested and list(map(list,g))!=requested[1]:continue
                groups[g].append(row)
                if has_model:
                    point_rows[g].append({"point_index":row_number-1,
                                          "source_version":ref.get("id") or path.name,
                                          "locator":{"sheet":title,"row":row_number}, **identity})
            for group,rows in groups.items():
                context={**sheet_contexts.get(title,{}),**{k:v for k,v in group if k in CONTEXT_FIELDS and v not in (None,"")}};columns={}
                for i,h in enumerate(headers):
                    meaning=describe_context(h,title,context)
                    if canonical[h] in dict(group) or canonical[h] in COLUMNS:
                        continue
                    data=[float(r[i]) if i < len(r) and numeric(r[i]) else float("nan") for r in rows]
                    if meaning.role in {"坐标","观测","拟合","归一化","分析量","科学数据","结果","图层数值"}:
                        field=Field(meaning.label,meaning.unit if meaning.unit not in {"未记录","依此行分析量"} else "",meaning.dimension or h.casefold(),meaning.english)
                    elif generic and h and meaning.role in {"来源记录","外部或版本专有字段"}:
                        field=ProjectPlots._excel_field(h,h.casefold())
                    else:continue
                    columns[h]=(field,data)
                if len(columns)<2:continue
                def choose(names,exclude=None):
                    return next((h for n in names for h in columns if canonical[h]==n and h!=exclude),None)
                x=choose(PREFERENCE) or next(iter(columns))
                y=choose(Y,x) or next((h for h in columns if h!=x and ("observed" in h.lower() or "effective chi2" in h.lower())),None) or next(h for h in columns if h!=x)
                locator=PREFIX+json.dumps([title,group],ensure_ascii=False,separators=(",",":"))
                desc=" · ".join(str(v) for k,v in group if v is not None and k not in ("analysis_metric","processing_stage"))
                name=" · ".join(filter(None,[path.stem,title,desc]))
                base={k:v for k,v in ref.items() if k!="preview_sheet"}
                origin=origins.get(group) if has_model else declarations.get(title)
                obj=_vector_dataset({**base,**(origin or controller_cells({})),"series":locator},name,columns,(x,y))
                if obj:result.append(replace(obj,point_sources=tuple(point_rows[group])) if has_model else obj)
    if requested and not result:raise ValueError("此结果表仅有摘要、没有可绘制的成对科学数据。")
    return result, handled, declarations | legacy_sources
