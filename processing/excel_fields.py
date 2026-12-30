"""Data dictionary for native exports. Unknown external labels never acquire a unit by guessing."""
from dataclasses import dataclass, replace
import json
import re

@dataclass(frozen=True)
class Meaning:
    label:str; unit:str; role:str; english:str; note:str=""; dimension:str=""

D={}
def add(names,label,unit="不适用",role="元数据",english="",note="",dimension=""):
    for k in names.split("|"):
        D[k.casefold()]=Meaning(label,unit,role,english or k,note,dimension)
def pairs(text,**kw):
    for line in text.split(";"):
        keys,label=line.split("=",1);add(keys,label,**kw)
pairs("linked_device_model=联动设备;linked_device_source=联动来源依据;position_stage_model=位移台型号;position_stage_serial=位移台序列号;position_axis=控制器轴;position_resource=VISA 资源;position_mode=固定位置或联动扫描;position_target_mm=控制器目标位置（mm）;position_actual_mm=控制器实际位置（mm）;position_source=实际位置读取来源;position_before_mm=曝光前位置（mm）;position_after_mm=曝光后位置（mm）;position_point=点序号;position_count=总点数;position_targets_mm=原始目标序列（mm）;position_tolerance_mm=到位容差（mm）;position_settle_s=稳定时间（s）;position_timeout_s=到位超时（s）;position_attempt_id=本次采集点身份;position_quality=位置核验状态")
pairs("waveplate_controller_model=波片架型号（none 无联动、unknown 未核实）;waveplate_controller_backend=波片架通信后端;waveplate_serial_number=实测设备序列号;waveplate_controller_source=设备身份依据;actual_raw_angle_deg=设备原始读数（度）;actual_physical_angle_deg=实测物理角（度）;target_logical_angle_deg=目标逻辑角（度）;target_physical_angle_deg=目标物理角（度）")
pairs("file|display_name=光谱显示名称;source_file=原始来源文件;workbook=来源工作簿;sheet_name=光谱数据工作表;range_name=原始峰区间名称;peak_label=峰区间标签;source_processing_stage=输入处理阶段;app_version=生成时程序版本;experiment_type_number=实验类型编号;round_number=采集轮次;sample=样品名称;polarization=偏振条件;channel=偏振通道;waveplate_type=波片类型;rotation_direction=旋转方向;grating=光栅设置;filter_value=滤光片设置;od_value=光密度设置;measurement_mode=测量方式;background_type=背景类型;position_series_role=位移谱系列身份（sample 样品或参考测量、IR BG/NIR BG 背景、unknown 未核实）;experiment_type_name=实验类型名称;reference_mode=参考基准模式;reference_source=基准来源文件或常量;reference_input_quantity=参考输入量（模或模方）;reference_input_unit=参考输入单位;chi2_unit=有效极化率模方单位;nr_amplitude_unit=非共振振幅单位;oscillator_amplitude_unit=振子振幅单位;spectral_unit=光谱坐标单位;warnings=计算警告;metadata_json=完整元数据快照;message=说明信息;field=存在冲突的字段;chosen_value=最终采用的元数据;spe_value=SPE 记录的值;json_value=配套 JSON 中的值;manifest_value=采集清单中的值;filename_value=文件名解析值;nir_wavelength_source=近红外波长来源;point_indices=标记的采样点索引;peak=振子序号;name=振子名称;line shape=谱线形状;parameter=参数或振子名称;amplitude unit=此行参数振幅的实际单位;model_equation=拟合模型表达式;termination_reason=拟合终止原因;termination_status=优化器终止代码")
pairs("point_count=输入点数;source_count=来源数;plus_45_count=正45度记录数;minus_45_count=负45度记录数;frame_count=采集帧数;used_frame_count_after_review=复核后使用帧数;excluded_frame_count=排除帧数;frame=帧编号;point_index=理论曲线采样序号;exposures_per_frame=每帧曝光次数;multi_start_runs=多初值运行次数;best_start_index=最佳初值序号;final_nfev=最终解函数评估次数;total_nfev=总函数评估次数",unit="1",role="计数/索引")
pairs("force_min_to_data_min=椭圆计算是否采用实测最小量;force_imin_to_data_min=峰高模式是否采用实测最低强度;force_amin_to_data_min=面积模式是否采用实测最低面积;at_boundary=峰位是否位于搜索边界;excluded_from_processing=此帧是否排除;nir_wavelength_conflict=近红外波长是否冲突;fit_success=拟合是否成功;multi_start_used=是否使用多初值",role="布尔状态",note="True 为是；False 为否。")
add("status","分析状态",role="状态",note="按实际拟合记录显示；不代表重新计算。")
add("judgement","旋性判定",role="状态",note="按原记录和观察方向约定显示，不从文件名推断。")
add("analysis_metric","所用分析量",note="区分峰高与半峰面积；空白表示未记录。")
add("data_type","曲线数据类型",note="measured 为实测点；fitted 为拟合曲线。")
add("processing_stage","处理阶段",note="cosmic_cleaned 去宇宙射线；time_normalized 时间归一；background_corrected 扣背景；smoothed 平滑；reference_normalized 参考归一；peak 寻峰；effective_chi2 有效极化率模方。")
add("peak_intensity_basis","峰高强度基准",note="沿用来源记录的原始、时间归一或参考归一基准。")
add("frame_combination","多次曝光合并方式",note="None 不合并，Average 平均，Sum 累加；按采集记录。")
for k,zh,en in [("ir_lower","寻峰区间下界","Search Lower Limit"),("ir_upper","寻峰区间上界","Search Upper Limit"),("peak_ir_wavenumber_cm","实测峰位（IR）","Peak IR Wavenumber"),("ir_wavenumber_cm","红外波数","IR Wavenumber"),("ir_center_wavenumber_cm","红外中心波数","IR Center Wavenumber"),("ir wavenumber (cm-1)","红外波数","IR Wavenumber"),("ir wavenumber (cm^-1)","红外波数","IR Wavenumber")]:add(k,zh,"cm⁻¹","坐标",en,dimension="wavenumber")
for k,zh in [("sfg wavelength (nm)","和频波长"),("peak_sfg_wavelength_nm","实测峰位（SFG）"),("wavelength_nm","和频波长"),("nir_wavelength_nm","近红外输入波长"),("nir_wavelength_json_nm","JSON 中的近红外波长"),("nir_wavelength_manifest_nm","采集清单中的近红外波长"),("nir_wavelength_spe_nm","SPE 中的近红外波长")]:add(k,zh,"nm","坐标" if "nir" not in k else "参数",k.replace("_"," ").title(),dimension="wavelength")
for k,zh in [("mechanical_angle","机械角度"),("equivalent_analyzer_angle","等效检偏角"),("actual_angle","实际到达机械角"),("target_angle","目标机械角"),("fixed_polarizer_angle","固定偏振片角度"),("hwp_fast_axis_relative","半波片快轴相对角")]:
    for u in ("deg","rad"):add(k+"_"+u,zh,u,"坐标",k.replace("_"," ").title(),dimension="angle")
add("s_x","理论椭圆 s/x 分量","1","坐标","s / x","归一化电场横坐标，不是角度。","ellipse_xy")
add("p_y","理论椭圆 p/y 分量","1","坐标","p / y","归一化电场纵坐标；与 s/x 等比例。","ellipse_xy")
add("axis_ratio_b_over_a","椭圆短长轴比 b/a","1","拟合参数","Minor/Major Axis Ratio")
add("long_axis_angle_deg_from_s","椭圆长轴相对 s 方向的角度","deg","拟合参数","Major Axis Angle from s",dimension="angle")
add("chirality_index_c","正负45度比对的旋性指数","1","结果","Chirality Index")
add("R_squared|r2|global r2","决定系数 R²","1","拟合质量","Coefficient of Determination")
add("exposure_seconds","单次曝光时间","s","参数","Exposure Time");add("target_normalization_seconds","时间归一化目标曝光","s","参数","Target Exposure")
add("half_peak_area_ir_cm-1_intensity","红外波数域半峰面积","a.u.·cm⁻¹","观测","Half-peak Area (IR Wavenumber)",dimension="peak_area")
add("half_peak_area_sfg_nm_intensity","和频波长域半峰面积","a.u.·nm","观测","Half-peak Area (SFG Wavelength)",dimension="peak_area_wavelength")
for k,zh in [("peak_intensity","峰高"),("intensity","强度"),("fitted_intensity","拟合强度"),("imax","拟合最大强度"),("imin_fit","拟合最小强度"),("imin_for_ellipse","实际用于椭圆计算的最小强度"),("i_plus_45","正45度平均强度"),("i_minus_45","负45度平均强度")]:add(k,zh,"a.u.","拟合" if "fit" in k or k.startswith("im") else "观测",k.replace("_"," ").title(),dimension="intensity")
for k,zh in [("amax","拟合最大面积"),("amin_fit","拟合最小面积"),("amin_for_ellipse","实际用于椭圆计算的最小面积"),("a_plus_45","正45度平均面积"),("a_minus_45","负45度平均面积")]:add(k,zh,"a.u.·cm⁻¹","拟合" if k.startswith("am") else "观测",k.replace("_"," ").title(),dimension="peak_area")
for k,zh in [("normalized_analysis_value","归一化分析量"),("normalized_fitted_value","归一化拟合分析量"),("normalized_fitted_intensity","归一化拟合强度"),("normalized_intensity","归一化强度")]:add(k,zh,"1","归一化",k.replace("_"," ").title(),"原值除以绘图归一化因子。","normalized")
add("source_path","导入来源路径")
add("source_category","实际来源类别",note="区分项目寻峰版本与外部登记工作簿。")
add("source_version","来源版本或工作簿稳定 ID",role="来源身份",note="追溯标识，不是物理坐标。")
add("actual_angle_source","实际角度来源",note="可能来自采集元数据或已确认的补充值。")
add("qwp_position","QWP 角位置",note="正负45°分组以实际设置及行记录为准。")
add("error","读取错误信息",role="状态");add("path","数据所在路径")
add("原始峰名称","原记录的区间名称",note="不因手动归并而改写。")
add("原始区间下界 / cm⁻¹","执行寻峰时记录的下界","cm⁻¹","来源坐标","Original Lower Bound")
add("原始区间上界 / cm⁻¹","执行寻峰时记录的上界","cm⁻¹","来源坐标","Original Upper Bound")
add("实际检测峰位 / cm⁻¹","源记录实际检测的峰位","cm⁻¹","来源坐标","Detected Peak Position")
add("绘图峰组 id","用户确认的稳定绘图峰组身份",role="来源身份",note="改名不会改组 ID。")
add("绘图峰组名","用户设定的绘图组显示名")
add("自动机械角（°）|使用机械角（°）","自动记录或明确使用的机械角度","deg","来源坐标","Mechanical Angle")
add("源版本/工作簿","源处理结果或工作簿稳定 ID",role="来源身份")
add("峰记录定位","源记录定位器",role="来源身份",note="保存真实工作表、行或结果版本内索引。")
add("绘图量","选择的峰高或半峰面积",note="半峰面积的 IR 与 SFG 积分域不可互换。")
add("角度解释","机械角到绘图角的解释",note="mechanical 直接机械角；polarizer 旋转偏振片；hwp 旋转半波片。")
MEAS={"analysis_value":"记录分析量","fitted_value":"拟合分析量","max_value":"拟合最大分析量","min_fit":"拟合最小分析量","min_for_ellipse":"实际用于椭圆计算的最小分析量","data_min":"实测最小分析量","plot_normalization_factor":"绘图归一化因子","plus_45_mean":"正45度平均分析量","minus_45_mean":"负45度平均分析量"}
def peak_alias(name):
    from processing.polarization_analysis import PEAK_COLUMN_ALIASES
    value=str(name or "").strip().casefold()
    for field,aliases in PEAK_COLUMN_ALIASES.items():
        if value==field or any(value==str(alias).strip().casefold() for alias in aliases):
            return {"half_peak_area_ir":"half_peak_area_ir_cm-1_intensity","half_peak_area_sfg":"half_peak_area_sfg_nm_intensity"}.get(field,field)
    return value

# Recorded values used to disambiguate otherwise identical column names.
CONTEXT_FIELDS=("waveplate_controller_model","waveplate_serial_number","processing_stage","peak_intensity_basis","analysis_metric")
INTENSITY_STAGES={"raw","imported","cosmic_cleaned","cosmic_time_normalized","time_normalized",
                  "background_corrected","smoothed","direct_spe_auto_processed"}

def worksheet_contexts(book):
    """Read keyed declarations, not an arbitrary first Summary row or workbook name."""
    if "Summary" not in book.sheetnames:return {}
    rows=book["Summary"].values
    heads=tuple(str(v or "").strip().casefold() for v in next(rows,()))
    if heads.count("sheet_name")!=1:return {}
    by_sheet={}
    for row in rows:
        record=dict(zip(heads,row))
        name=record.get("sheet_name")
        if not isinstance(name,str) or name=="Summary" or name not in book.sheetnames:continue
        bucket=by_sheet.setdefault(name,{k:set() for k in CONTEXT_FIELDS})
        for k in CONTEXT_FIELDS:
            value=record.get(k)
            if heads.count(k)==1 and isinstance(value,str) and value.strip():
                bucket[k].add(value.strip())
    return {name:{k:next(iter(v)) if len(v)==1 else "" for k,v in bucket.items()}
            for name,bucket in by_sheet.items()}

def local_context(headers, rows, inherited=None):
    """Only describe a sheet/page as a single unit if its records agree."""
    context=dict(inherited or {})
    variants=set()
    head=[str(h or "").strip().casefold() for h in headers]
    present={name:head.index(name) for name in CONTEXT_FIELDS if name in head}
    found={name:set() for name in present}
    if present:
        for r in rows:
            for name,i in present.items():
                if len(found[name])<2:
                    found[name].add(str(r[i]).strip() if i<len(r) and r[i] is not None else "")
    for name,values in found.items():
        if head.count(name)!=1 or len(values)>1:
            context[name]="";variants.add(name)
        elif values and next(iter(values)):context[name]=next(iter(values))
    if variants:context["variants"]=variants
    return context

def describe_context(name,sheet,context):
    f=describe(name,sheet,context.get("analysis_metric",""),context.get("processing_stage",""),
               context.get("peak_intensity_basis",""))
    variants=context.get("variants",())
    if variants and f.dimension in {"intensity","peak_area","peak_area_wavelength","unknown_analysis_quantity",
                                     "reference_ratio","normalized_peak_area","normalized_peak_area_wavelength","unknown_final_intensity"}:
        if str(name).casefold().startswith(("raw frame ","cleaned frame ","normalized frame ")):return f
        cols=", ".join(sorted(variants))
        return replace(f,unit="依各条记录",note=f"同一表包含不同或缺失的数据基准；查阅各行 {cols}。"
                       "峰高参考比值为无量纲；面积仍按实际积分域和强度基准标注。")
    return f

def ratio_basis(basis):
    from processing.scan_basis import validate
    try:parsed=validate(json.loads(basis) if isinstance(basis,str) else basis)
    except (ValueError,TypeError,RecursionError):return False
    return bool(parsed and parsed[0]=="ratio")

def _reference_units(field):
    if field.dimension not in {"intensity","peak_area","peak_area_wavelength"}:return field
    unit,dim={"intensity":("1","reference_ratio"),"peak_area":("cm⁻¹","normalized_peak_area"),
              "peak_area_wavelength":("nm","normalized_peak_area_wavelength")}[field.dimension]
    return replace(field,unit=unit,dimension=dim,note="按所记录参考归一化基准。")

def describe(name,sheet="",metric="",stage="",basis=""):
    original=str(name or "").strip();k=original.casefold()
    ratio=str(stage).strip().lower()=="reference_normalized" or ratio_basis(basis)
    if k in MEAS:
        area="area" in str(metric).lower();u=("a.u.·cm⁻¹" if area else "a.u.") if metric else "依此行分析量"
        field=Meaning(MEAS[k],u,"拟合" if "fit" in k else "分析量",k.replace("_"," ").title(),"峰高与波数域半峰面积分别解释。",("peak_area" if area else "intensity") if metric else "unknown_analysis_quantity")
        return _reference_units(field) if ratio else field
    known=D.get(k) or D.get(peak_alias(k))
    if known:
        if ratio and known.dimension in {"intensity","peak_area","peak_area_wavelength"}:return _reference_units(known)
        if sheet=="CosmicRayLog" and k=="point_count":return Meaning("本帧标记点数","1","计数","Marked Point Count")
        return known
    if k.startswith(("observed chi2","fitted chi2","residual (","effective chi2 squared")):
        en=next((v for a,v in [("observed","Observed"),("fitted","Fitted"),("residual","Residual")] if k.startswith(a)),"Effective")
        return Meaning({"Observed":"实验有效 χ 模方","Fitted":"拟合有效 χ 模方","Residual":"有效 χ 模方残差","Effective":"有效二阶极化率模方"}[en],"10^-42 m^4/V^2","科学数据",en+" |χ⁽²⁾|²","这里是二阶极化率模方，不是模。","chi2")
    if k=="final intensity":
        if ratio:return Meaning("参考归一化强度","1","观测","Reference-normalized Intensity","按对应工作表记录的参考基准。","reference_ratio")
        if str(stage).strip().lower() in {"cosmic_time_normalized","time_normalized","direct_spe_auto_processed"}:
            return Meaning("时间归一后的最终强度","a.u.","观测","Time-normalized Intensity",
                           "换算到记录的目标曝光时间，不等于除以参考谱或固定按秒速率。","intensity")
        if str(stage).strip().lower() in INTENSITY_STAGES:
            return Meaning("当前处理阶段最终强度","a.u.","观测","Final Intensity","以对应光谱处理基准为准。","intensity")
        return Meaning("最终数值（基准未记录）","未记录","观测","Final Intensity","缺少对应工作表明确的处理阶段或参考基准。","unknown_final_intensity")
    if k.startswith(("raw frame ","cleaned frame ","normalized frame ")):
        a=k.split()[0]
        return Meaning({"raw":"原始帧强度","cleaned":"去宇宙射线后帧强度","normalized":"时间归一后帧强度"}[a]+" "+k.split()[-1],
                       "a.u.","观测",original,"这些是该步骤产生的帧，不随最终光谱的参考归一化改变。","intensity")
    if k in ("rmse","global rmse"):return Meaning("均方根误差","10^-42 m^4/V^2","拟合质量",original)
    if k in ("cost","optimality"):return Meaning("优化目标代价" if k=="cost" else "优化一阶最优性指标","依优化目标","拟合质量",original)
    if k.endswith(" mode"):return Meaning(k.split()[0]+" 约束模式","不适用","参数",original,"Free 独立；Linked 联动；Fixed 固定。")
    for prefix,label,unit in [("phase","相位","deg"),("center (","振子中心","cm⁻¹"),("hwhm gamma","洛伦兹半高半宽","cm⁻¹"),("gaussian sigma","高斯标准差","cm⁻¹"),("amplitude","振幅","依此行 Amplitude Unit" if k=="amplitude" else "10^-21 m^2/V·cm^-1")]:
        if k.startswith(prefix):return Meaning(label+("下限" if "lower" in k else "上限" if "upper" in k else ""),unit,"参数",original)
    if original.startswith(("X ·","Y ·","源数据 Y","显示 Y","归一化")):
        unit=re.findall(r"[（(]([^（）()]+)[）)]",original)
        return Meaning(original,unit[-1] if unit else "见图层记录","图层数值",original,"实际选定字段及单位见本页图层来源。")
    if re.search(r"[\u4e00-\u9fff]",original):return Meaning(original,"见原表头/来源","来源记录",original)
    return Meaning(original,"未确认","外部或版本专有字段",original,"保留原字段；此版本未确认其物理含义。")
