"""Scientific series locators refer to sheet and actual grouping values, never translated labels."""
import json
import numbers
from collections import defaultdict
from processing.workbook_profile import opened,profile,key,numeric,metadata_sheet
from processing.excel_fields import CONTEXT_FIELDS,describe_context,peak_alias,worksheet_contexts
GROUP_KEYS=("peak_label","range_name","ir_lower","ir_upper","experiment_type_number","channel","data_type","analysis_metric","peak_intensity_basis","processing_stage","measurement_mode")
PREFERENCE=("s_x","equivalent_analyzer_angle_deg","equivalent_analyzer_angle_rad","mechanical_angle_deg","actual_angle_deg","ir wavenumber (cm-1)","ir wavenumber (cm^-1)","sfg wavelength (nm)","peak_ir_wavenumber_cm")
Y=("p_y","analysis_value","fitted_value","peak_intensity","fitted_intensity","final intensity")
PREFIX="xlsx-series:"
def decode(series):
    if isinstance(series,str) and series.startswith(PREFIX):
        try:return json.loads(series[len(PREFIX):])
        except ValueError:return None

def grouped(ref,path,report=None):
    from application.project_plots import _vector_dataset,Field
    selected=ref.get("series")
    # Older plans identify a whole worksheet by name; leave those to the sheet reader.
    if selected and not decode(selected):return None
    report=report or profile(path)
    if report["kind"]=="plot":return None
    requested=decode(selected)
    result=[]
    with opened(path) as book:
        sheet_contexts=report.get("sheet_contexts") or worksheet_contexts(book)
        for sheet in book:
            title=sheet.title
            if metadata_sheet(title) or requested and title!=requested[0] or ref.get("preview_sheet") not in (None,title):continue
            it=sheet.values;headers=tuple(str(c or "").strip() for c in next(it,()))
            if not headers or len(set(headers))!=len(headers):continue
            canonical={n:peak_alias(n) if report["kind"]=="peak" else n.casefold() for n in headers}
            lower={canonical[n]:i for i,n in enumerate(headers)}
            groupcols=[(k,lower[k]) for k in GROUP_KEYS if k in lower]
            groups=defaultdict(list)
            for row in it:
                g=tuple((k,row[i]) for k,i in groupcols)
                if requested and list(map(list,g))!=requested[1]:continue
                groups[g].append(row)
            for group,rows in groups.items():
                context={**sheet_contexts.get(title,{}),**{k:v for k,v in group if k in CONTEXT_FIELDS and v not in (None,"")}};columns={}
                for i,h in enumerate(headers):
                    meaning=describe_context(h,title,context)
                    if meaning.role not in {"坐标","观测","拟合","归一化","分析量","科学数据","结果","图层数值"} or canonical[h] in dict(group):continue
                    data=[float(r[i]) if numeric(r[i]) else float("nan") for r in rows]
                    columns[h]=(Field(meaning.label,meaning.unit if meaning.unit not in {"未记录","依此行分析量"} else "",meaning.dimension or h.casefold(),meaning.english),data)
                if len(columns)<2:continue
                def choose(names,exclude=None):
                    return next((h for n in names for h in columns if canonical[h]==n and h!=exclude),None)
                x=choose(PREFERENCE) or next(iter(columns))
                y=choose(Y,x) or next((h for h in columns if h!=x and ("observed" in h.lower() or "effective chi2" in h.lower())),None) or next(h for h in columns if h!=x)
                locator=PREFIX+json.dumps([title,group],ensure_ascii=False,separators=(",",":"))
                desc=" · ".join(str(v) for k,v in group if v is not None and k not in ("analysis_metric","processing_stage"))
                name=" · ".join(filter(None,[path.stem,title,desc]))
                base={k:v for k,v in ref.items() if k!="preview_sheet"}
                obj=_vector_dataset({**base,"series":locator},name,columns,(x,y))
                if obj:result.append(obj)
    if not result:raise ValueError("此结果表仅有摘要、没有可绘制的成对科学数据。")
    return result
