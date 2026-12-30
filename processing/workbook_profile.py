"""Read-only content profiles. Worksheet names are hints; data-bearing columns provide evidence."""
from dataclasses import dataclass
from itertools import islice
from math import isfinite
from pathlib import Path
from contextlib import contextmanager
from openpyxl import load_workbook
from processing.excel_io import workbook_content_errors, WorkbookFormatError
from utils.windows_paths import disk

KINDS={"plot":"普通 Excel","spectra":"光谱处理结果","peak":"区间寻峰结果","chi2":"有效 χ² 结果","historical_fit":"非线性峰拟合结果（历史导入）","historical_polarization":"偏振分析结果（历史导入）","chi2_reference":"参考样品 χ² 工作簿"}
SHEETS={"AppInfo":"程序信息","FitResults":"椭圆拟合结果","HandednessResults":"QWP 旋性判定","SelectedData":"参与拟合的数据","QWPSelectedData":"参与旋性判定的数据","PolarPlotData":"极坐标角分布","FitCurveData":"拟合曲线","EllipsePlotData":"理论椭圆","OverlayPlotData":"多峰观测与拟合","Summary":"通道或光谱摘要","CosmicRayLog":"宇宙射线处理日志","MetadataConflicts":"元数据冲突","OscillatorParameters":"振子参数","PolarizationParameters":"各通道参数"}
def key(v):return str(v or '').strip().casefold().replace(' ','_')
# Metadata/configuration tabs may be inspected but are not automatic data series.
NON_CURVES={key(n) for n in (
    "说明","AppInfo","FitResults","Summary","Metadata","MetadataConflicts","CosmicRayLog",
    "HandednessResults","OscillatorParameters","PolarizationParameters","Config","Configuration",
    "Settings","Parameters","Parameter Settings","App Settings","Readme","Info","元数据","配置","参数",
    "程序信息","设置","参数设置","配置说明","辅助线与标注",
)}
def metadata_sheet(name):
    return key(name) in NON_CURVES or str(name).startswith(("角度来源_", "设备来源_", "位移来源_"))

def numeric(v):
    if isinstance(v,bool):return False
    try:return isfinite(float(v))
    except (TypeError,ValueError):return False

class BinarySheet:
    def __init__(self, sheet):
        self.sheet = sheet
        self.title = sheet.name

    @property
    def values(self):
        for i in range(self.sheet.nrows):
            yield tuple(None if cell.ctype in (0, 3, 5, 6) else bool(cell.value) if cell.ctype == 4 else cell.value
                        for cell in self.sheet.row(i))


class BinaryWorkbook:
    def __init__(self, book):
        self.book = book
        self.sheetnames = book.sheet_names()

    def __getitem__(self, name):
        return BinarySheet(self.book.sheet_by_name(name))

    def __iter__(self):
        return (self[name] for name in self.sheetnames)


@contextmanager
def opened(path):
    # Use a stream rather than a logical Windows path. Never execute workbook code.
    with disk(path).open('rb') as stream, workbook_content_errors():
        if Path(path).suffix.casefold() == ".xls":
            try:
                import xlrd
            except ImportError as exc:
                raise ImportError("读取旧版 .xls 需要可用的 xlrd 依赖。") from exc
            try:
                binary = xlrd.open_workbook(file_contents=stream.read(), on_demand=True)
            except xlrd.XLRDError as exc:
                raise WorkbookFormatError(f"旧版 Excel 工作簿无法读取：{exc}") from exc
            try:
                yield BinaryWorkbook(binary)
            finally:
                binary.release_resources()
            return
        book=load_workbook(stream,read_only=True,data_only=True,keep_links=False)
        try:yield book
        finally:book.close()

def inspect_book(book):
    if not book.sheetnames:raise WorkbookFormatError('工作簿无效或损坏：没有可读取的工作表。')
    from processing.polarization_analysis import PEAK_COLUMN_ALIASES
    from processing.excel_fields import INTENSITY_STAGES,worksheet_contexts
    rows={};headers={};primary={};version="";free_plot=False
    # Bound profiling work by sheets × 32 rows, never materialize a whole sheet here.
    for sheet in book:
        name=sheet.title;it=sheet.values
        head=tuple(next(it,()));h=[key(x) for x in head]
        if name=="说明":
            if head and head[0]=="图层数据":free_plot=True
            continue
        headers[name]=head
        rows[name]=[dict(zip(h,v)) for v in islice(it,32) if any(x not in (None,"") for x in v)]
    def alias(h,col):return next((key(a) for a in (col,*PEAK_COLUMN_ALIASES.get(col,())) if key(a) in h),"")
    valid_free=False
    for name,records in rows.items():
        for r in records:
            h=set(r);finite=lambda *fields:any(numeric(r.get(x)) for x in fields)
            if not version and r.get("app_version"):version=str(r["app_version"])
            if alias(h,"range_name") and r.get(alias(h,"range_name")) and finite(alias(h,"peak_intensity")) and (alias(h,"file") or {"ir_lower","ir_upper"}<=h):primary.setdefault("peak",name)
            if r.get("peak_label") and finite("axis_ratio_b_over_a","long_axis_angle_deg_from_s") and finite("imax","amax","max_value","min_fit"):primary.setdefault("ellipse",name)
            if r.get("peak_label") and r.get("judgement") and finite("chirality_index_c","plus_45_mean","minus_45_mean") and {"plus_45_count","minus_45_count"}<=h:primary.setdefault("qwp",name)
            if any("observed" in f and numeric(r.get(f)) for f in h) and any("fitted" in f and numeric(r.get(f)) for f in h) and any("wavenumber" in f or "wavelength" in f for f in h):primary.setdefault("fit",name)
            if free_plot and name.startswith("图层_") and any(f.startswith("x_·") and numeric(r.get(f)) for f in h) and sum(numeric(v) for v in r.values())>=2:valid_free=True
            if key(name)=="summary" and r.get("sheet_name") in rows and r.get("processing_stage"):
                target=r["sheet_name"];stage=str(r["processing_stage"]);values=rows[target]
                if not any(any(("wavenumber" in k or "wavelength" in k) and numeric(v) for k,v in item.items()) and sum(numeric(v) for v in item.values())>=2 for item in values):continue
                if stage=="effective_chi2" and r.get("channel") and any("chi2" in k and numeric(v) for item in values for k,v in item.items()):primary.setdefault("chi2",target)
                elif stage in INTENSITY_STAGES | {"reference_normalized"}:primary.setdefault("spectra",target)
    if primary.get('ellipse') or primary.get('qwp'):
        kind='historical_polarization'
        # SelectedData may itself carry peak-like columns. Result sheets take precedence.
        facets=[k for k in ('ellipse','qwp') if k in primary]
    elif 'fit' in primary:
        kind='historical_fit';facets=['fit']
    else:
        kind=next((k for k in ('chi2','spectra','peak') if k in primary),'plot');facets=[kind]
    first=next((primary[k] for k in facets if k in primary), next((n for n in headers if not metadata_sheet(n)),book.sheetnames[0]))
    label=('、'.join({'ellipse':'椭圆偏振分析','qwp':'QWP 旋性判定'}[k] for k in facets)+'结果（历史导入）') if kind=='historical_polarization' else KINDS[kind]
    if valid_free and kind=="plot":facets=["freeplot"];label="自由绘图数据";first=next(n for n in headers if n.startswith("图层_"))
    return dict(kind=kind,facets=facets,primary=first,version=version,label=label,
                evidence=[f'{primary[k]}：已核对数据行及关键字段' for k in facets if k in primary],
                sheets=list(book.sheetnames),sheet_contexts=worksheet_contexts(book) if kind in {"spectra","chi2"} else {})
def profile(path):
    if Path(path).suffix.casefold()=='.xls':
        # Legacy binary .xls only when pandas has the optional xlrd backend.
        import pandas as pd
        with disk(path).open('rb') as s, pd.ExcelFile(s) as book:
            return dict(kind='plot',facets=['plot'],primary=book.sheet_names[0],version='',label=KINDS['plot'],evidence=[],sheets=book.sheet_names)
    with opened(path) as book:return inspect_book(book)
def page(path,sheet,offset=0,limit=100):
    from itertools import chain
    if offset<0 or not 1<=limit<=1000:raise ValueError("预览页范围无效。")
    def take(it):
        head=tuple(next(it,()))
        if head and any(numeric(x) for x in head) and all(x in (None,"") or numeric(x) for x in head):
            it=chain((head,),it);head=tuple(f"列 {i+1}" for i in range(len(head)))
        rows=list(islice(it,offset,offset+limit+1))
        return head,rows[:limit],len(rows)>limit
    if Path(path).suffix.lower()==".xls":
        import pandas as pd
        with disk(path).open("rb") as f,pd.ExcelFile(f) as b:
            frame=b.parse(sheet,header=None,nrows=offset+limit+2).fillna("")
        return take(iter(frame.itertuples(index=False,name=None)))
    with opened(path) as b:return take(b[sheet].values)
