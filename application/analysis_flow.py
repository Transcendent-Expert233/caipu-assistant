"""Read-only workspace projection. Collection membership is a view, not provenance storage."""
from collections import Counter
import json
from application.project_catalog import category_label,RELATIONS
from application.project_history import HistoryNode,_asset_is_file

def aggregate(data,graph,target,refs,*,force=False):
    recycled={r[0] for r in data.catalog.sql.execute("SELECT object_id FROM catalog_recycle")}
    labels={k:l for k,l,_ in data.catalog.experiments()}; memberships=data.catalog.memberships()
    sql=data.catalog.sql; cached={}; grouped={};left=[]
    for ref in refs:
        role=ref.get("role","source")
        if not force and role in {"reference","initial_model","derived_from","ellipse","qwp_association"}:
            left.append(ref);continue
        key=next((ref[k] for k in ("processing","workbook","professional","spectrum") if ref.get(k)),None)
        if key not in cached:
            raw=sql.execute("SELECT title,original,kind,stage,status,path,task,branch FROM project_catalog WHERE id=?",(key,)).fetchone()
            row=dict(raw) if raw else {};status=row.get("status","unknown");path=row.get("path")
            if path and status not in {"missing","user_removed"} and not _asset_is_file(data,path): status="missing"
            cached[key]=row,status
        row,status=cached[key]; loc=ref.get("locator") or {}; aff=tuple(sorted(memberships.get(key,())))
        category=category_label(row) if row else "来源信息不完整"
        identity=(aff,category,role,row.get("task",""),row.get("branch",""),ref.get("_group",""))
        rows=grouped.setdefault(identity,{})
        logical=(key,json.dumps(loc,sort_keys=True,ensure_ascii=False))
        rows.setdefault(logical,dict(id=key,name=ref.get("_name") or loc.get("name") or row.get("original") or row.get("title") or "来源信息不完整",
                kind=row.get("kind"),category=category,logically_recycled=key in recycled,status=status,role=role,locator=loc,peak=loc.get("peak"),channel=loc.get("channel") or loc.get("sheet"),spectrum=(key,loc.get("spectrum_group") if "spectrum_group" in loc else None if loc.get("peak") else loc.get("index",loc.get("sheet"))),path=row.get("path","")))
    for idx,((aff,category,role,task,branch,assigned),members) in enumerate(grouped.items()):
        rows=list(members.values()); experiments=" / ".join(labels.get(k,"未知实验") for k in aff) or "未归属"
        spectra=len({r["spectrum"] for r in rows});peaks=sum(bool(r["peak"]) for r in rows)
        status=Counter(r["status"] for r in rows); worst=next((s for s in ("missing","user_removed","pending_removal","modified","unknown") if s in status),"available")
        key=rows[0]["id"] if len(grouped)==1 and len({r["id"] for r in rows})==1 and rows[0]["id"] and rows[0]["id"] not in graph.nodes else ("collection",target,idx); title=f"{assigned or experiments} · {category} · {spectra} 个来源"
        for r in rows:r.update(experiment=experiments,group=assigned)
        desc=f"{spectra} 个光谱/来源单元 · {peaks} 条峰记录 · {len(rows)} 条唯一输入\n"+(task+" "+branch).strip()+"\n"+RELATIONS.get(role,role)
        hidden_count=sum(bool(r.get("logically_recycled")) for r in rows)
        if hidden_count:desc+=f"\n{hidden_count} 条来源已逻辑回收，文件仍保留。"
        graph.add(HistoryNode(key,title,"collection",worst,record={"members":rows,"counts":dict(status),"role":role}))
        style="reference" if role in {"derived_from","initial_model","ellipse","qwp_association"} else "aux" if role=="reference" or rows[0].get("kind")=="workbook" else "direct"
        graph.link(key,target,style,RELATIONS.get(role,role))
    return left

def append_workspace(data,graph,state):
    kind=state["kind"]; previous=None
    for i,(title,status,detail) in enumerate(state["steps"]):
        key=("workspace",kind,i);graph.add(HistoryNode(key,title,"workspace",status,detail,record={"workspace":True}))
        if previous is not None:graph.link(previous,key)
        elif state.get("refs"):aggregate(data,graph,key,state["refs"],force=True)
        previous=key
    for version in state.get("versions",()):
        if version in graph.nodes:
            old=graph.nodes[version]
            if old.status not in {"missing","partial","failed"}:
                from dataclasses import replace
                graph.nodes[version]=replace(old,status="confirmed" if data.load_draft("analysis_confirmation",version) else "calculated")
            graph.link(previous,version)
    if graph.current is None:graph.current=previous
