"""Read-only source projection, shared by catalog, selectors, and overview.
Never change old snapshots. Auxiliary background/reference links are not primary spectra.
"""
from processing.position_identity import linked_model,linked_summary
from collections import defaultdict
import json
from pathlib import Path
from processing.controller_identity import MODEL, SOURCE, from_task, grouped_label, model, MODES, needs_identity_projection


def projections(sql):
    result, edges = {}, defaultdict(set)
    for sid,mode,name,resolved,side,manifest in sql.execute("""
        SELECT s.spectrum_id,t.mode,s.original_filename,m.payload_json,
          CASE WHEN coalesce(json_extract(m.payload_json,'$.waveplate_controller_model'),'unknown')='unknown' THEN j.payload_json END,
          CASE WHEN coalesce(json_extract(m.payload_json,'$.waveplate_controller_model'),'unknown')='unknown' THEN f.payload_json END
        FROM spectra s JOIN acquisition_tasks t USING(acquisition_task_id)
        LEFT JOIN spectrum_metadata m ON m.spectrum_id=s.spectrum_id AND m.source='resolved'
        LEFT JOIN spectrum_metadata j ON j.spectrum_id=s.spectrum_id AND j.source='json'
        LEFT JOIN spectrum_metadata f ON f.spectrum_id=s.spectrum_id AND f.source='manifest'"""):
        meta=json.loads(resolved or "{}")
        if needs_identity_projection(meta) and side:
            from processing.metadata_resolver import resolve_metadata
            meta,_=resolve_metadata({},json.loads(side),json.loads(manifest or "{}"),{},None,current_spe_path=Path(name))
        result[sid]=linked_model(from_task(meta,mode))
    for oid,mode in sql.execute("SELECT acquisition_task_id,mode FROM acquisition_tasks"):
        result[oid]="ESP301" if mode=="esp301" else MODES.get(mode,"unknown")
    for oid,sid,primary in sql.execute("""SELECT v.result_version_id,v.spectrum_id,
             CASE WHEN json_extract(d.record_json,'$.metadata.waveplate_controller_source')='conflict' THEN 'unknown_conflict' ELSE coalesce(json_extract(d.record_json,'$.metadata.linked_device_model'),json_extract(d.record_json,'$.metadata.waveplate_controller_model')) END
             FROM result_versions v LEFT JOIN processing_result_details d USING(result_version_id)"""):
        result[oid]=("unknown" if primary=="unknown_conflict" else primary if primary not in (None,"unknown") else result.get(sid,"unknown"))
    for oid,summary in sql.execute("SELECT workbook_id,summary_json FROM legacy_workbooks"):
        rows=json.loads(summary or "[]")
        values = {r.get("linked_device_model") or (r[MODEL] if r.get(MODEL) == "mixed" else model(r)) for r in rows if isinstance(r,dict)}
        result[oid] = "mixed" if "mixed" in values else next(iter(values)) if len(values)==1 else "mixed" if values else "unknown"
    for oid,parent,loc in sql.execute("""SELECT version_id,coalesce(processing_version_id,professional_version_id,workbook_id),
                          locator_json FROM professional_inputs"""):
        m=json.loads(loc or "{}")
        if m.get("linked_device_model")=="ESP301":
            edges[oid].add(("model",linked_model(m)))
        elif MODEL in m and (not parent or not needs_identity_projection(m)):
            edges[oid].add(("model",linked_model(m)))
        else:
            edges[oid].add(("id",parent))
    # Relations point container→child for task/branch, but input→consumer for plot layers.
    for src,dst,role in sql.execute("""SELECT source_id,target_id,role FROM project_relations
            WHERE role IN ('plot_layer','output','branch','task','experiment','acquisition','branch_raw')"""):
        group, item = (dst, src) if role in {"plot_layer","branch_raw"} else (src,dst)
        if item and (group not in result or role=="acquisition" and result[group]=="unknown"):
            edges[group].add(("id",item))
    for oid in list(edges):
        if result.get(oid)=="unknown":result.pop(oid)
    def walk(oid,seen):
        if oid in result:return result[oid]
        if oid in seen:return "unknown"
        vals={s if typ=="model" else walk(s,seen|{oid}) for typ,s in edges.get(oid,())}
        value=next(iter(vals)) if len(vals)==1 else "mixed" if vals else "unknown"
        result[oid]=value
        return value
    for oid in list(edges):walk(oid,set())
    return result
