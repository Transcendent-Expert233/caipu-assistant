"""Read graph projections from persisted project identities and provenance."""

from utils.local_clock import local_time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
import stat

from application.project_analysis import KINDS
from application.project_processing import STAGES, loads
from infrastructure.project.files import ProjectError, file_info, managed_path


@dataclass(frozen=True)
class HistoryNode:
    key: object
    title: str
    kind: str
    status: str = ""
    detail: str = ""
    scope: str = ""
    record: dict = field(default_factory=dict)


@dataclass(frozen=True)
class HistoryEdge:
    source: object
    target: object
    style: str = "direct"
    label: str = ""


@dataclass
class HistoryGraph:
    nodes: dict = field(default_factory=dict)
    edges: list = field(default_factory=list)
    current: object = None

    def add(self, node):
        self.nodes[node.key] = node
        return node.key

    def link(self, source, target, style="direct", label=""):
        edge = HistoryEdge(source, target, style, label)
        if source != target and edge not in self.edges:
            self.edges.append(edge)


def _asset_is_file(data, relative):
    try:
        return stat.S_ISREG(file_info(managed_path(data.context.root, relative)).st_mode)
    except (FileNotFoundError, NotADirectoryError, ProjectError):
        return False


def _source(data, graph, identifier, scope=""):
    key = (scope, identifier) if scope else identifier
    if key not in graph.nodes:
        row = data.catalog.sql.execute(
            "SELECT id,kind,title,status,created_at,path FROM project_catalog WHERE id=?", (identifier,)
        ).fetchone()
        if row is None:
            return graph.add(HistoryNode(key, "来源信息不完整", "raw", "unknown", str(identifier), scope))
        asset = row["path"]
        state = row["status"]
        if asset and state not in {"missing", "user_removed"} and not _asset_is_file(data, asset):
            state = "missing"
        from application.catalog_recycle import hidden
        note="已移入项目回收站（文件仍保留）" if hidden(data.catalog,identifier) else ""
        from processing.controller_identity import LABELS
        note = "；".join(filter(None,(note, "联动设备："+LABELS.get(data.catalog.controller_models().get(identifier),"来源未知"))))
        graph.add(HistoryNode(key, row["title"], row["kind"], state,
                              "\n".join(filter(None, (local_time(row["created_at"]), asset, identifier,note))), scope,
                              {"object_id": identifier}))
    return key


def _batches(data, ids, scope, graph, role="primary"):
    stable = tuple(sorted(set(ids)))
    key = (scope, role, stable)
    if key not in graph.nodes:
        details, statuses = [], []
        for identifier in stable:
            row = data.spectra.records.spectrum(identifier)
            from processing.controller_identity import LABELS
            desc = LABELS.get(data.catalog.controller_models().get(identifier),"来源未知")
            details.append(row["display_filename"] + " · " + desc)
            state = row["status"]
            if state == "available" and not _asset_is_file(data, row["relative_path"]):
                state = "missing"
            statuses.append(state)
        state = next((state for state in ("missing", "user_removed", "modified", "pending_removal")
                      if state in statuses), "available")
        graph.add(HistoryNode(key, f"原始光谱 · {len(stable)} 条", "raw", state,
                              "\n".join(details), scope, {"spectrum_ids": stable}))
    return key


def processing_graph(data, tasks, current=None, overview=False):
    graph = HistoryGraph()
    processing = data.processing
    task_rows = {row["processing_task_id"]: row for row in processing.tasks()}
    if overview:
        for key, row in task_rows.items():
            sql=processing.sql
            branches=sql.execute("SELECT name FROM processing_branches WHERE processing_task_id=? ORDER BY rowid",(key,)).fetchall()
            runs=sql.execute("SELECT p.stage,p.status FROM processing_steps p JOIN processing_branches b USING(branch_id) WHERE b.processing_task_id=? ORDER BY p.rowid",(key,)).fetchall()
            text=[local_time(row["created_at"]),f"分支 {len(branches)} 个 · 处理步骤 {len(runs)} 个"]
            if runs:text.append(f"最近阶段：{STAGES.get(runs[-1][0],(runs[-1][0],))[0]} · 成功 {sum(r[1]=='succeeded' for r in runs)} / 失败 {sum(r[1]=='failed' for r in runs)}")
            graph.add(HistoryNode(key,row["name"],"task",row["status"],"\n".join(text),key,{"scope_key":key,"created_at":row["created_at"]}))
        return graph

    active = set(tasks) & task_rows.keys()
    if not active:
        return graph
    sql = processing.sql
    for task in task_rows:
        if task not in active:
            continue
        branches = sql.execute(
            """SELECT b.*, s.origin_step_id, s.raw_selection_json
               FROM processing_branches b LEFT JOIN processing_branch_sources s USING(branch_id)
               WHERE b.processing_task_id=? ORDER BY b.created_at,b.rowid""", (task,),
        ).fetchall()
        branch_map = {row["branch_id"]: row for row in branches}
        if not branches:
            graph.add(HistoryNode(task, task_rows[task]["name"], "task", "new", "尚无分支", task, {"created_at": task_rows[task]["created_at"]}))
            continue
        runs = sql.execute(
            """SELECT p.*, r.retry_of, r.step_id IS NULL AS legacy_incomplete,
                      t.name AS task_name, b.name AS branch_name
               FROM processing_steps p LEFT JOIN processing_run_sources r USING(step_id)
               JOIN processing_branches b ON b.branch_id=p.branch_id
               JOIN processing_tasks t ON t.processing_task_id=b.processing_task_id
               WHERE b.processing_task_id=? ORDER BY b.created_at,b.rowid,p.rowid""", (task,),
        ).fetchall()
        branch_names = "\n".join(branch["name"] for branch in branches)
        graph.add(HistoryNode(task, task_rows[task]["name"], "task", task_rows[task]["status"],
                              f"分支（{len(branches)}）\n{branch_names}", task, {"created_at": task_rows[task]["created_at"]}))
        if not runs:
            for branch in branches:
                raw = loads(branch["raw_selection_json"] or "[]")
                if raw:
                    _batches(data, raw, task, graph)
            continue
        by_id = {row["step_id"]: row for row in runs}
        families = defaultdict(list)
        representative = {}
        for run in runs:
            key = run["step_id"]
            parent = run["retry_of"]
            seen = {key}
            while parent in by_id and parent not in seen:
                key = parent
                seen.add(key)
                parent = by_id[key]["retry_of"]
            representative[run["step_id"]] = key
            families[key].append(run)
        first = {}
        for key, family in families.items():
            base, last = family[0], family[-1]
            branch_id = base["branch_id"]
            first.setdefault(branch_id, key)
            items = {item["position"]: item for run in family for item in processing.items(run["step_id"])}
            counts = Counter(item["status"] for item in items.values())
            retry_summary = []
            for number, row in enumerate(family[1:], 1):
                attempt = Counter(item["status"] for item in processing.items(row["step_id"]))
                retry_summary.append(f"重试 {number} · 成功 {attempt['succeeded']} · 失败 {attempt['failed']} · 中断 {attempt['aborted']}")
            pending_branches = [branch["name"] for branch in branches
                                if representative.get(branch["origin_step_id"]) == key
                                and not any(run["branch_id"] == branch["branch_id"] for run in runs)]
            retry_summary.extend(f"分支待执行 · {name}" for name in pending_branches)
            state = last["status"]
            if state != "running" and counts["succeeded"]:
                state = "succeeded" if counts["succeeded"] == len(items) else "partial"
            name = STAGES.get(base["stage"], (base["stage"],))[0]
            readable = next((row["step_id"] for row in reversed(family)
                             if not row["legacy_incomplete"] and row["status"] in {"succeeded", "partial", "skipped"}), None)
            graph.add(HistoryNode(key, f"{name} #{base['run_sequence']}", "step", state,
                                  "\n".join([f"{base['task_name']} › {base['branch_name']}",
                                              local_time(base["started_at"]) if base["started_at"] else "", base["error_summary"] or "",
                                              *(["旧记录缺少执行来源"] if last["legacy_incomplete"] else []),
                                              f"共 {len(items)} 条 · 成功 {counts['succeeded']} · 失败 {counts['failed']} · 中断 {counts['aborted']}",
                                              *retry_summary]), task,
                                  {**dict(last), "original_step": key, "read_step": readable,
                                   "can_retry": any(counts[k] for k in ("failed", "aborted"))}))
        versions = {}
        for version, step in sql.execute(
            """SELECT v.result_version_id,v.step_id FROM result_versions v
               JOIN processing_steps p USING(step_id) JOIN processing_branches b USING(branch_id)
               WHERE b.processing_task_id=?""", (task,),
        ):
            versions[version] = representative.get(step)
        refs = defaultdict(list)
        for row in sql.execute(
            """SELECT i.* FROM processing_step_inputs i JOIN processing_steps p USING(step_id)
               JOIN processing_branches b USING(branch_id) WHERE b.processing_task_id=?
               ORDER BY i.step_id,i.position""", (task,),
        ):
            refs[representative[row["step_id"]]].append(row)
        for key, run in by_id.items():
            if representative[key] != key:
                continue
            branch_id = run["branch_id"]
            branch = branch_map[branch_id]
            first_in_branch = first[branch_id] == key
            label = branch["name"] if first_in_branch else ""
            primary_raw = [row["spectrum_id"] for row in refs[key]
                           if row["role"] == "primary" and row["spectrum_id"]]
            if primary_raw:
                graph.link(_batches(data, primary_raw, task, graph), key, label=label)
            for row in refs[key]:
                role = row["role"]
                identifier = row["spectrum_id"] or row["input_result_id"]
                if not identifier or (role == "primary" and row["spectrum_id"]):
                    continue
                auxiliary = role != "primary"
                source = versions.get(identifier) if not auxiliary else None
                source = source or _source(data, graph, identifier, task)
                graph.link(source, key, "aux" if auxiliary else "direct",
                           {"background": "背景谱", "reference": "参考谱"}.get(role, label if not auxiliary else role))
            if first_in_branch and branch["origin_step_id"]:
                origin = branch["origin_step_id"]
                source = representative.get(origin) or _source(data, graph, branch["origin_result_id"] or origin, task)
                if not any(edge.source == source and edge.target == key for edge in graph.edges):
                    graph.link(source, key, label=label)
            if run["stage"] == "workbook" and run["snapshot_id"]:
                params = data.load_parameter_snapshot(run["snapshot_id"])["parameters"]
                workbook = params.get("workbook_id")
                if workbook:
                    graph.link(_source(data, graph, workbook, task), key, "aux", "导入工作簿")
            if not any(edge.target == key for edge in graph.edges):
                raw = loads(branch["raw_selection_json"] or "[]") if first_in_branch else []
                source = (_batches(data, raw, task, graph) if raw else
                          graph.add(HistoryNode((task, "unknown", key), "来源信息不完整", "raw", "unknown", "", task)))
                graph.link(source, key, "direct" if raw else "aux", label)
        graph.current = representative.get(current, graph.current)
    return graph


def professional_graph(data, kinds, versions, overview=False):
    graph = HistoryGraph()
    history = {row["version_id"]: row for row in data.analysis.history(kinds)}
    visited = set()

    traced = set()

    def trace_source(identifier):
        key = _source(data, graph, identifier)
        if key in traced or graph.nodes[key].kind not in {"processing", "peak"}:
            return key
        traced.add(key)
        row = data.catalog.sql.execute(
            "SELECT input_json FROM processing_items WHERE result_version_id=?", (identifier,)
        ).fetchone()
        sources = loads(row[0]) if row else {}
        for role, ref in sources.items():
            source = ref.get("version") or ref.get("spectrum")
            if source:
                graph.link(trace_source(source), key, "direct" if role == "primary" else "aux",
                           {"reference": "参考谱", "ir_background": "IR 背景谱",
                            "nir_background": "NIR 背景谱"}.get(role, ""))
        if not sources:
            row = data.catalog.sql.execute("SELECT spectrum_id FROM result_versions WHERE result_version_id=?",
                                           (identifier,)).fetchone()
            if row and row[0]:
                graph.link(trace_source(row[0]), key, label="登记的原始光谱")
            else:
                unknown = graph.add(HistoryNode((identifier, "unknown"), "来源信息不完整", "raw", "unknown"))
                graph.link(unknown, key, "aux")
        return key

    def visit(identifier):
        if identifier in visited:
            return
        visited.add(identifier)
        row = history[identifier]
        kind = row["kind"]
        asset = data.catalog.sql.execute(
            """SELECT a.relative_path,a.availability_status FROM professional_results p
               LEFT JOIN data_assets a USING(asset_id) WHERE p.version_id=?""", (identifier,),
        ).fetchone()
        missing = asset[0] and (asset[1] in {"missing", "user_removed"} or
                                not _asset_is_file(data, asset[0]))
        sources = data.analysis.inputs(identifier) if not overview else []
        snap=data.analysis.snapshot(identifier)
        c=data.catalog.sql.execute("SELECT count(*) FROM professional_inputs WHERE version_id=?",(identifier,)).fetchone()[0]
        from application.catalog_recycle import hidden
        summary = [local_time(row["created_at"]), f"来源记录 {c} 条",f"版本 {identifier}"]
        for k,title in (("group_label","实验类型"),("measurement_mode","测量方式"),("analysis_metric","分析量")):
            if snap.get(k):summary.append(title+"："+str(snap[k]))
        # Read scalar summaries from the saved payload only; never open arrays or re-fit.
        payload=loads(data.analysis.result(identifier)["payload_json"])
        saved=payload.get("results") or []
        if saved:
            summary.append(f"峰 / 结果 {len(saved)} 个")
            for item in saved[:3]:
                fields=item.get("fields",{}) if isinstance(item,dict) else {}
                vals=[str(fields.get("peak_label") or "")]
                for key,label in (("axis_ratio_b_over_a","b/a"),("long_axis_angle_deg","长轴角 / °"),("r_squared","R²"),("chirality_index","旋性指数")):
                    value=fields.get(key)
                    if isinstance(value,(int,float)):vals.append(f"{label} {value:.5g}")
                if fields.get("judgement"):vals.append(str(fields["judgement"]))
                if any(vals):summary.append(" · ".join(filter(None,vals)))
        if kind=="chi2" and payload.get("records"):summary.append(f"通道 {len(payload['records'])} 个")
        if kind=="fit":
            saved_fit=payload.get("result") or {}
            fields=saved_fit.get("fields",{}) if isinstance(saved_fit,dict) else {}
            if fields.get("channels"):summary.append("拟合通道："+", ".join(map(str,fields["channels"])))
            if isinstance(fields.get("global_r2"),(int,float)):summary.append(f"全局 R² {fields['global_r2']:.5g}")
        if hidden(data.catalog,identifier):summary.append("已移入项目回收站（文件仍保留）")
        if missing:
            summary.append("结果文件缺失或已移除")
        if sources:
            summary.append(f"记录来源 {len(sources)} 项")
        record = {**row, "scope_key": identifier} if overview else {**row, "sources": sources}
        # A readable experiment name, with the stable version retained in details.
        group=(data.analysis.snapshot(identifier).get('group_label','') if kind=='ellipse' else '')
        title=' · '.join(filter(None,(KINDS[kind],group,local_time(row['created_at']))))
        graph.add(HistoryNode(identifier, title, kind,
                              "missing" if missing else row["status"],
                              "\n".join(summary), record=record))
        if overview:
            return
        if not sources:
            unknown = graph.add(HistoryNode((identifier, "unknown"), "来源信息不完整", "raw", "unknown"))
            graph.link(unknown, identifier, "aux")
        if len(sources)>=8:
            from application.analysis_flow import aggregate
            sources=aggregate(data,graph,identifier,data.analysis.named_history_inputs(identifier,sources))
        for index, ref in enumerate(sources):
            source = ref["processing"] or ref["professional"] or ref["workbook"]
            role, locator = ref["role"], ref["locator"]
            label = {"initial_model": "初始模型", "derived_from": "基于已有结果调整",
                     "ellipse": "关联椭圆分析", "plus_45": "+45°", "minus_45": "−45°",
                     "reference": "参考数据"}.get(role, "")
            if not source:
                source = graph.add(HistoryNode((identifier, "unknown", index), "来源信息不完整", "raw", "unknown"))
            elif source in history:
                visit(source)
            else:
                source = trace_source(source)
            if role == "chi2_channel" and (locator or len(sources) > 1):
                # The same worksheet/χ² version can supply different recorded channels.
                channel = locator.get("channel") or locator.get("sheet")
                ordinal = locator.get("index")
                title = str(channel or (f"通道 {ordinal + 1}" if isinstance(ordinal, int)
                                       else f"通道 {index + 1}（名称未登记）"))
                identity = (source, "chi2_channel", repr(sorted(locator.items())) if locator else (identifier, index))
                graph.add(HistoryNode(identity, f"χ² · {title}", "channel", "",
                                      "\n".join(filter(None, (title, graph.nodes[source].detail)))))
                graph.link(source, identity, "aux" if ref["workbook"] else "direct")
                source = identity
            style = ("reference" if role in {"initial_model", "derived_from", "ellipse"} else
                     "aux" if role == "reference" or ref["workbook"] else "direct")
            graph.link(source, identifier, style, label)

    if not overview and {"chi2", "fit"}.issubset(kinds):
        # Include actual downstream fit versions of a selected calculation.
        related = []
        for version in versions:
            if version in history and history[version]["kind"] == "chi2":
                related.extend(row[0] for row in data.analysis.sql.execute(
                    "SELECT DISTINCT version_id FROM professional_inputs WHERE professional_version_id=?",
                    (version,)) if row[0] in history and history[row[0]]["kind"] == "fit")
        versions = tuple(dict.fromkeys((*versions, *related)))
    for version in (history if overview else versions):
        if version in history:
            visit(version)
    graph.current = next((version for version in versions if version in graph.nodes), None)
    return graph


def load_graph(root,family,scope,current,overview,progress=None,*,workspace=None):
    from application.project_service import ProjectService

    with ProjectService.open_active(root) as data:
        if family == ("processing",):
            tasks = tuple(row["processing_task_id"] for row in data.processing.tasks()) if scope is None else scope
            return processing_graph(data, tasks, current, overview)
        versions = tuple(row["version_id"] for row in data.analysis.history(family)) if scope is None else scope
        result = professional_graph(data, family, versions, overview)
        if workspace:
            from application.analysis_flow import append_workspace
            append_workspace(data,result,workspace)
        if current in result.nodes:
            result.current = current
        return result
