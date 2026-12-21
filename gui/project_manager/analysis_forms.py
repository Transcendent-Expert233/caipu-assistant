"""Lossless editable form snapshots. Only IDs/locators, scalars and text; never scientific arrays."""
from copy import deepcopy
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox
from processing.nonlinear_fit import ReferenceChi2Spec

def _rows(table):
    return [{"label":table.item(i,1).text(),"checked":table.item(i,0).checkState()==Qt.CheckState.Checked} for i in range(table.rowCount())]

def capture(p,source):
    out={}
    if p.spectrum_records:
        raw={w["source_row"]:{**{k:w[k].currentData() for k in ("mode","quantity","coord")},"value":w["value"].text()} for w in p.reference_widgets}
        out["raw_chi2"]={"sources":[source(r,"spectrum") for r in p.spectrum_records],"rows":_rows(p.spectrum_table),
                         "cache":list(p._reference_spec_cache.items()),"references":list(raw.items()),"nir":p.default_nir,"plot":p._project_chi2_plot_settings()}
    if p.fit_records:
        t=p.oscillator_table
        cells=[[("combo",c.currentData()) if isinstance(c:=t.cellWidget(i,j),QComboBox) else ("text",t.item(i,j).text()) if t.item(i,j) else None for j in range(t.columnCount())] for i in range(t.rowCount())]
        out["raw_fit"]={"sources":[source(r,"chi2_channel") for r in p.fit_records],"rows":_rows(p.fit_data_table),"cells":cells,
                        "initials":deepcopy(p.channel_initials),"spectral":list(getattr(p,"_project_spectral_initials",{}).items()),"initial_version":p.project_analysis.initial_version,
                        "controls":[p.fit_lower_spin.value(),p.fit_upper_spin.value(),p.equal_weight_check.isChecked(),p.multi_start_check.isChecked(),p.max_nfev_spin.value()],"plot":p._project_fit_plot_settings()}
    return out

def _set_rows(table,rows):
    for i,d in enumerate(rows):
        table.item(i,1).setText(d["label"]);table.item(i,0).setCheckState(Qt.CheckState.Checked if d["checked"] else Qt.CheckState.Unchecked)

def restore_chi(p,service,d):
    rec=service.resolve_sources(d["sources"],"spectra");cache=dict(d.get("cache",[]))
    p._restore_chi2_configuration(rec,{"labels":[r["label"] for r in d["rows"]],"reference_specs":[cache.get(i,ReferenceChi2Spec(mode="constant",constant_value=1)) for i in range(len(rec))],"default_nir":d["nir"],"plot":d["plot"]})
    p._updating_ui=True
    try:
        _set_rows(p.spectrum_table,d["rows"]);p._rebuild_reference_table()
        raw=dict(d["references"])
        for w in p.reference_widgets:
            r=raw.get(w["source_row"])
            if r:
                for k in ("mode","quantity","coord"):w[k].setCurrentIndex(max(0,w[k].findData(r[k])))
                w["value"].setText(r["value"])
    finally:p._updating_ui=False
    p._update_action_states()

def restore_fit(p,service,d):
    rec=service.resolve_sources(d["sources"],"chi2")
    p.fit_records=list(rec);p.fit_paths=[];p._project_spectral_initials={};p.channel_initials=[]
    p.oscillator_table.setRowCount(0);p._populate_fit_data_table();p._initialize_fit_model()
    while p.oscillator_table.rowCount()<len(d["cells"]):p._add_peak()
    p.oscillator_table.setRowCount(len(d["cells"]));p._updating_ui=True
    try:
        _set_rows(p.fit_data_table,d["rows"])
        for i,row in enumerate(d["cells"]):
            for j,obj in enumerate(row):
                if not obj:continue
                k,v=obj
                if k=="text":p.oscillator_table.item(i,j).setText(v)
                else:
                    combo=p.oscillator_table.cellWidget(i,j);combo.setCurrentIndex(combo.findData(v))
            p._update_sigma_cells_for_row(i)
        lo,hi,weight,multi,limit=d["controls"];p.fit_lower_spin.setValue(lo);p.fit_upper_spin.setValue(hi)
        p.equal_weight_check.setChecked(weight);p.multi_start_check.setChecked(multi);p.max_nfev_spin.setValue(limit)
        p.channel_initials=deepcopy(d["initials"]);p._project_spectral_initials=dict(d["spectral"]);p.project_analysis.initial_version=d.get("initial_version")
        plot=d.get("plot",{});p.fit_axis_combo.setCurrentIndex(max(0,p.fit_axis_combo.findData(plot.get("axis"))))
        p.fit_high_left_check.setChecked(plot.get("high_left",False));p._preview_colors=plot.get("colors",{})
        if plot.get("image_size"):
            x,y=plot["image_size"];p.fit_image_size.use_default_check.setChecked(False);p.fit_image_size.width_spin.setValue(x);p.fit_image_size.height_spin.setValue(y)
    finally:p._updating_ui=False
    p._refresh_fit_channel_combos();p._refresh_nonres_parameter_table();p._invalidate_fit("已恢复拟合草稿");p._update_action_states()
