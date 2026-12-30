"""Annotate only newly written exchange copies; never pass an imported workbook."""
from openpyxl import load_workbook
from openpyxl.styles import Alignment,Font
from openpyxl.utils import get_column_letter
from processing.excel_fields import describe_context,local_context,worksheet_contexts
from processing.workbook_profile import SHEETS
from utils.windows_paths import disk

def explain(path,feature,stage=""):
    path=disk(path)
    # Repeated project publication need not deserialize a large freshly annotated file.
    check=load_workbook(path,read_only=True)
    try:
        if "说明" in check and any(r and r[0]=="实际字段清单（v1.1.41）" for r in check["说明"].values):return
    finally:check.close()
    book=load_workbook(path)
    try:
        guide=book["说明"] if "说明" in book.sheetnames else book.create_sheet("说明",0)
        if book.index(guide):book.move_sheet(guide,-book.index(guide))
        if any(r[0]=="实际字段清单（v1.1.41）" for r in guide.values if r):return
        guide.append(["实际字段清单（v1.1.41）",feature])
        guide.append(["工作表","用途","数据状态"])
        sheets=[s for s in book if s!=guide]
        for s in sheets:
            from re import fullmatch
            desc=SHEETS.get(s.title)
            if not desc:
                if s.title.startswith("Fit_"):desc="该通道的观测、拟合曲线及残差"
                elif fullmatch(r"S\d+",s.title):desc="一条光谱的红外/和频坐标、已导出的帧和当前阶段光谱"
                elif s.title.startswith("图层_"):desc="当前图层实际选用的横纵坐标；偏移/归一化另列源值"
                elif s.title.startswith("角度来源_"):desc="角度扫描逐个点的来源、原区间、机械角及绘图峰组"
                elif s.title.startswith("设备来源_"):desc="按点序号关联角度来源表，给出原始设备型号和序列号"
                elif s.title=="辅助线与标注":desc="绘图设置，不属于实测数据"
                elif stage=="chi2":desc="本通道光谱坐标和样品有效二阶非线性极化率模方"
                elif stage=="peak":desc="每条谱每个区间的实际峰位、峰高及可选半峰面积"
                elif "QWP" in feature:desc="按峰区间汇总的正负45度记录和旋性判定"
                elif "错误" in feature:desc="逐项记录无法导入的文件和实际原因"
                else:desc="该导出文件的数据明细"
            guide.append([s.title,desc,"有记录" if s.max_row>1 else "没有数据行"])
        guide.append(["工作表","原始字段","中文名称","单位","含义 / 角色与取值","英文绘图标签"])
        header=guide.max_row
        contexts=worksheet_contexts(book)
        for s in sheets:
            values=s.values;names=next(values,())
            context=local_context(names,values,contexts.get(s.title,{"processing_stage":stage}))
            for name in names:
                if name is None:continue
                f=describe_context(name,s.title,context)
                guide.append([s.title,str(name),f.label,f.unit,f.role+("；"+f.note if f.note else ""),f.english])
                # Input labels/configuration string data are never executable formula cells in the guide.
                for c in guide[guide.max_row]:
                    if c.data_type=="f":c.data_type="s"
        guide.freeze_panes=f"C{header+1}" if header<=12 else "C3"
        for i,w in enumerate((29,38,40,28,65,38),1):guide.column_dimensions[get_column_letter(i)].width=w
        for row in guide:
            for cell in row:
                cell.alignment=Alignment(vertical="top",wrap_text=True)
                if cell.row==header:cell.font=Font(bold=True,color="174C68")
        book.active=0
        book.save(path)
    finally:book.close()
