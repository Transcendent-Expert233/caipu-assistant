"""Paged project metadata, recorded lineage and reusable searches."""

import json
from datetime import date, datetime, timedelta, timezone
from uuid import uuid4

from application.catalog_order import acquired_time, compare_names, normalize_order
from application.project_processing import STAGES, loads, dumps
from infrastructure.project.files import ProjectError
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_repository import log

CATALOG_KINDS = {
    "spectrum": "原始 SPE 数据", "processing": "光谱处理记录", "peak": "区间寻峰结果",
    "ellipse": "椭圆偏振分析结果", "qwp": "QWP 旋性判定结果", "chi2": "有效 χ² 计算结果",
    "fit": "非线性峰拟合结果", "workbook": "项目 Excel", "plot": "绘图方案",
    "step": "处理批次", "task": "处理任务", "branch": "处理分支",
    "experiment": "实验类型", "acquisition": "采集任务",
}
PLOT_KINDS = ("spectrum", "processing", "peak", "ellipse", "qwp", "chi2", "fit", "workbook")

RANGES = {
    "peak_position": ("峰位（cm⁻¹）", ("peak_ir_wavenumber_cm",)),
    "peak_height": ("峰高", ("peak_intensity",)),
    "half_area": ("半峰面积（IR）", ("half_peak_area_ir_cm-1_intensity", "half_peak_area_ir")),
    "power": ("光功率（mW）", ("ir_power_mw", "nir_power_mw", "laser_power_mw", "power_mw")),
    "angle": ("角度（°）", ("actual_angle_deg", "target_angle_deg", "long_axis_angle_deg")),
    "axis_ratio": ("椭圆轴比", ("axis_ratio_b_over_a",)),
    "center": ("拟合峰位（cm⁻¹）", ("center",)),
    "r2": ("R²", ("r_squared", "global_r2", "r2")),
}
EXCHANGE_KINDS = {"spectra", "peak", "chi2", "chi2_reference", "plot"}
_ACQUIRED = """CASE WHEN kind='spectrum' THEN coalesce(
    json_extract(metadata, '$.acquired_at'),
    (SELECT caipu_acquired(json_extract(j.payload_json, '$.timestamp'))
     FROM spectrum_metadata j JOIN spectrum_import_details d USING(spectrum_id)
     WHERE j.spectrum_id=c.id AND j.source='json' AND d.sidecar_state='available'))
    END"""
_BUSINESS_TIME = f"""CASE
    WHEN c.kind='spectrum' THEN {_ACQUIRED}
    WHEN c.kind='workbook' OR (c.kind='processing' AND c.stage='workbook')
        THEN caipu_acquired(json_extract(c.metadata, '$.generated_at'))
    ELSE caipu_acquired(c.created_at) END"""
SORT = {"recent": f"{_BUSINESS_TIME} IS NULL, {_BUSINESS_TIME} DESC, title COLLATE CAIPU_NATURAL, id",
        "earliest": f"{_BUSINESS_TIME} IS NULL, {_BUSINESS_TIME}, title COLLATE CAIPU_NATURAL, id",
        "title": "title COLLATE CAIPU_NATURAL, id", "title_desc": "title COLLATE CAIPU_NATURAL DESC, id"}
RELATIONS = {
    "experiment": "所属实验", "acquisition": "采集记录", "task": "所属任务", "branch": "所属分支",
    "output": "批次输出", "raw": "原始 SPE", "primary": "主输入", "background": "背景谱",
    "ir_background": "IR 背景谱", "nir_background": "NIR 背景谱", "reference": "参考数据",
    "auxiliary": "辅助光谱", "origin": "分支起点结果", "origin_step": "分支起点批次",
    "branch_raw": "分支选谱", "retry": "重试来源", "peak": "峰值输入",
    "plus_45": "+45° 输入", "minus_45": "-45° 输入", "spectrum": "光谱输入",
    "chi2_channel": "χ² 通道", "ellipse": "关联椭圆版本", "qwp_association": "已关联的 QWP 旋性", "initial_model": "拟合初值",
    "derived_from": "派生前版本", "plot_layer": "绘图图层",
}

SEARCH_FIELDS = {
    "filename": "文件名", "sample": "样品", "experiment": "实验类型", "polarization": "偏振",
    "kind": "数据类别", "stage": "处理阶段", "date": "记录日期", "tag": "自定义标签", "notes": "备注",
    "task": "处理任务", "branch": "处理分支",
}
_TEXT_SOURCES = {
    "filename": ("SELECT c.title AS value WHERE c.original<>'' UNION ALL SELECT c.original"),
    "sample": "SELECT json_extract(c.metadata, '$.sample') AS value",
    "polarization": "SELECT json_extract(c.metadata, '$.polarization') AS value",
    "tag": "SELECT t.name AS value FROM entity_tags et JOIN tags t USING(tag_id) WHERE et.entity_id=c.id",
    "notes": "SELECT n.body AS value FROM notes n WHERE n.entity_id=c.id",
    **{key: f"SELECT c.{key} AS value" for key in ("experiment", "kind", "stage", "task", "branch")},
}
KEYWORD_SCOPES = tuple(field for field in _TEXT_SOURCES if field not in {"kind", "stage"})


def _field_predicate(field, operator):
    source = _TEXT_SOURCES[field]
    condition = {
        "contains": "instr(lower(trim(value)),lower(?))>0",
        "equals": "lower(trim(value))=lower(?)",
        "missing": "nullif(trim(value),'') IS NOT NULL",
    }[operator]
    test = f"EXISTS (SELECT 1 FROM ({source}) WHERE {condition})"
    return "NOT " + test if operator == "missing" else test


def _date_boundary(day):
    return datetime.combine(day, datetime.min.time()).astimezone(timezone.utc).isoformat(timespec="microseconds")


GLOBAL_KEYWORD_PREDICATE = """(instr(lower(c.title||' '||c.original||' '||c.experiment||' '||c.task||' '||
                         c.branch||' '||c.stage||' '||c.id||' '||c.metadata||' '||c.summary||
                         ' '||coalesce((SELECT group_concat(t.name,' ') FROM entity_tags et JOIN tags t USING(tag_id)
                                       WHERE et.entity_id=c.id),'')||
                         ' '||coalesce((SELECT group_concat(n.body,' ') FROM notes n WHERE n.entity_id=c.id),'')||
                         ' '||coalesce((SELECT group_concat(source.title||' '||source.experiment||' '||source.task,' ')
                                        FROM professional_inputs i JOIN project_catalog source
                                        ON source.id=coalesce(i.processing_version_id,i.workbook_id)
                                        WHERE i.version_id=c.id AND i.professional_version_id IS NULL),'')),lower(?))>0)"""

_SUMMARY = "id,kind,title,original,experiment,task,branch,stage,status,created_at,path," + _ACQUIRED + " AS acquired_at," + _BUSINESS_TIME + " AS business_time"
_TABLES = {"plot": ("plot_specs", "plot_id", "spec_json"),
           "template": ("plot_templates", "template_id", "spec_json"),
           "filter": ("browser_filters", "filter_id", "filters_json")}


def stage_label(stage):
    stage = "time_normalized" if stage == "cosmic_time_normalized" else stage
    return STAGES.get(stage, (CATALOG_KINDS.get(stage, stage),))[0]

def category_label(row):
    """Present the recorded data category without inferring a processing stage."""
    kind = row.get("kind")
    stage = row.get("stage")
    if row.get("plot_average") or kind == "raw_average":
        return "未处理帧平均谱"
    if kind == "workbook":
        if stage in {"historical_fit","historical_polarization"}:
            from processing.workbook_profile import KINDS
            return row.get("workbook_profile",{}).get("label") or KINDS[stage]
        if stage == "peak":
            return "区间寻峰结果（Excel）"
        if stage == "chi2":
            return "有效 χ² 计算结果（Excel）"
        if stage == "spectra":
            known = row.get("locator_stage") or row.get("history_stage")
            if known in ("cosmic_cleaned", "time_normalized", "cosmic_time_normalized", "background_corrected", "smoothed", "reference_normalized"):
                return category_label({"kind": "processing", "stage": known})
            return "导入光谱（处理阶段未知）"
        if stage == "plot":
            return "绘图 Excel"
        if stage == "chi2_reference":
            return "参考样品 χ² Excel"
    if kind == "processing":
        if stage == "workbook":
            return "导入光谱 Excel"
        if stage == "cosmic_time_normalized":
            stage = "time_normalized"
        if stage in ("cosmic_cleaned", "time_normalized", "background_corrected",
                     "smoothed", "reference_normalized", "peak"):
            return stage_label(stage) + "结果"
        return "导入光谱（处理阶段未知）" if stage == "imported" else "光谱处理阶段未知"
    return CATALOG_KINDS.get(kind, str(kind or "未知类别"))


from application.project_activity import structural, starting_capture

class NamedProjectSettings:
    """Persistent plans and filters with independent identities for Save As."""

    def __init__(self, repository, kind):
        self.database = repository
        self.kind = kind
        self.table, self.key, self.column = _TABLES[kind]

    def list(self):
        where=f" WHERE {self.key} NOT IN (SELECT object_id FROM catalog_recycle)" if self.kind=="plot" else ""
        return [dict(row) for row in self.database.connection.execute(
            f"SELECT {self.key} AS id,name,updated_at FROM {self.table}{where} ORDER BY name COLLATE NOCASE,{self.key}")]

    def load(self, identifier):
        row = self.database.connection.execute(
            f"SELECT name,{self.column} FROM {self.table} WHERE {self.key}=?", (identifier,),
        ).fetchone()
        if row is None:
            raise ProjectError("项目内找不到该方案。")
        return row["name"], loads(row[self.column])

    def save(self, name, payload, identifier=None):
        name = str(name).strip()
        if not name:
            raise ProjectError("请输入方案名称。")
        value = dumps(payload)
        now = utc_now()
        with self.database.transaction() as sql:
            existing = sql.execute(
                f"SELECT {self.key} FROM {self.table} WHERE name=? COLLATE NOCASE", (name,)).fetchone()
            if existing is not None and existing[0] != identifier:
                raise ProjectError("项目内已有同名方案，请使用其他名称。")
            if identifier:
                row = sql.execute(
                    f"UPDATE {self.table} SET name=?,{self.column}=?,updated_at=? WHERE {self.key}=?",
                    (name, value, now, identifier),
                )
                if not row.rowcount:
                    raise ProjectError("方案已被删除，请另存为。")
            else:
                identifier = str(uuid4())
                sql.execute(f"INSERT INTO {self.table} VALUES (?,?,?,?,?)", (identifier, name, value, now, now))
            log(sql, "save_" + self.kind, f"保存方案 · {name} · {identifier}", category="project")
        return identifier

    def delete(self, identifier):
        with self.database.transaction() as sql:
            row = sql.execute(f"SELECT name FROM {self.table} WHERE {self.key}=?", (identifier,)).fetchone()
            if row is not None:
                sql.execute(f"DELETE FROM {self.table} WHERE {self.key}=?", (identifier,))
                log(sql, "delete_" + self.kind, f"删除方案 · {row['name']} · {identifier}", category="project")


class ProjectCatalog:
    def __init__(self, data, repository):
        self.data = data
        self.database = repository
        self.filters = NamedProjectSettings(repository, "filter")
        self._membership_cache = None
        self.sql.create_collation('CAIPU_NATURAL', compare_names)
        self.sql.create_function('caipu_acquired', 1, acquired_time, deterministic=True)
        self.sql.create_function('caipu_path_key', 1, str.casefold, deterministic=True)

    @property
    def sql(self):
        return self.database.connection

    def controller_models(self):
        from .controller_catalog import projections
        signature = (self.sql.total_changes, self.sql.execute("PRAGMA data_version").fetchone()[0])
        cache = getattr(self, "_controller_cache", None)
        if cache is None or cache[0] != signature:
            self._controller_cache = (signature, projections(self.sql))
        return self._controller_cache[1]

    def memberships(self):
        from application.catalog_affiliations import experiment_affiliations

        signature = (self.sql.total_changes, self.sql.execute("PRAGMA data_version").fetchone()[0])
        if self._membership_cache is None or self._membership_cache[0] != signature:
            self._membership_cache = (signature, experiment_affiliations(self.sql))
        return self._membership_cache[1]

    def experiments(self):
        return [(row[0], f"{row[1]:02d} · {row[2]}" if row[1] is not None else row[2], row[2])
                for row in self.sql.execute(
                    "SELECT experiment_type_id,number,name FROM experiment_types ORDER BY number,name,experiment_type_id")]

    def _decorate(self, rows, memberships):
        labels = {key: (i, label) for i, (key, label, _) in enumerate(self.experiments())}
        from processing.controller_identity import LABELS
        controllers=self.controller_models() if rows else {}
        for row in rows:
            row["controller_model"]=controllers.get(row["id"],"unknown")
            row["controller_text"]=LABELS.get(row["controller_model"],"来源未知")
            ids = memberships.get(row["id"], ())
            row["experiment_ids"] = sorted(ids)
            row["experiment"] = "、".join(label for _, label in sorted(labels[key] for key in ids if key in labels)) or "未归属"
        return rows

    def assign_workbook(self, identifier, experiment):
        return self.assign_workbook_affiliations(identifier, [experiment] if experiment else [])

    @structural
    def assign_workbook_affiliations(self, identifier, experiments):
        keys = tuple(sorted(set(experiments)))
        with self.database.transaction() as sql:
            if not sql.execute("""SELECT 1 FROM legacy_workbooks WHERE workbook_id=?
                    AND import_kind IN ('spectra', 'peak', 'chi2', 'historical_fit', 'historical_polarization', 'plot', 'chi2_reference')""",
                               (identifier,)).fetchone():
                raise ProjectError("此类型工作簿不支持关联实验类型。")
            current = {row[0] for row in sql.execute(
                "SELECT experiment_type_id FROM workbook_experiments WHERE workbook_id=? UNION "
                "SELECT experiment_type_id FROM workbook_additional_experiments WHERE workbook_id=?",
                (identifier, identifier))}
            if current == set(keys):
                return
            sql.execute("DELETE FROM workbook_experiments WHERE workbook_id=?", (identifier,))
            sql.execute("DELETE FROM workbook_additional_experiments WHERE workbook_id=?", (identifier,))
            if keys:
                sql.execute("INSERT INTO workbook_experiments VALUES (?,?)", (identifier, keys[0]))
                sql.executemany("INSERT INTO workbook_additional_experiments VALUES (?,?)",
                                [(identifier, experiment) for experiment in keys[1:]])
            log(sql, "assign_workbook", "更新工作簿的实验类型归属", entity_id=keys[0] if keys else None,
                details={"object_id": identifier, "object_kind": "workbook"})

    def browse_rows(self):
        """Read lightweight catalog columns for continuous project browsing."""
        rows = [dict(row) for row in self.sql.execute(
            f"SELECT {_SUMMARY} FROM project_catalog c WHERE NOT EXISTS(SELECT 1 FROM catalog_recycle h WHERE h.object_id=c.id) ORDER BY {SORT['title']}"
        )]
        from infrastructure.project.spectrum_files import pending_publications
        held=pending_publications(self.data.context.root)
        rows=[r for r in rows if r["kind"]!="spectrum" or r["path"].casefold() not in held] if held else rows
        return self._decorate(rows, self.memberships())

    def query(self, filters=None, *, page=0, size=50):
        # Count, SQL page and decorations must see the same WAL snapshot. Reuse
        # an existing transaction without committing a caller's outstanding work.
        if self.sql.in_transaction:
            return self._query_snapshot(filters, page, size)
        with self.database.transaction(write=False):
            return self._query_snapshot(filters, page, size)

    def _query_snapshot(self, filters, page, size):
        # BEGIN DEFERRED does not pin a snapshot. Read a real table *before*
        # sampling the in-process set: no later capture can enter this page.
        self.sql.execute("SELECT singleton FROM project_info LIMIT 1").fetchone()
        filters = filters or {}
        from infrastructure.project.spectrum_files import pending_publications
        held=pending_publications(self.data.context.root)
        terms, args = ["NOT EXISTS(SELECT 1 FROM catalog_recycle h WHERE h.object_id=c.id)"], []
        if held:
            terms.append("(c.kind!='spectrum' OR caipu_path_key(coalesce(c.path,'')) NOT IN (SELECT value FROM json_each(?)))")
            args.append(json.dumps(list(held)))
        memberships = self.memberships()
        if filters.get("experiment_id"):
            terms.append("c.id IN (SELECT value FROM json_each(?))")
            args.append(json.dumps([key for key, members in memberships.items() if filters["experiment_id"] in members]))
        kinds = filters.get("kinds", [])
        if kinds:
            terms.append("c.kind IN (" + ",".join("?" for _ in kinds) + ")")
            args.extend(kinds)
        for key in ("experiment", "task", "branch"):
            if filters.get(key):
                terms.append(f"""c.id IN (
                    WITH RECURSIVE related(id) AS (
                        SELECT id FROM project_catalog WHERE {key}=?
                        UNION
                        SELECT r.target_id FROM project_relations r JOIN related ON related.id=r.source_id
                        WHERE r.target_id IS NOT NULL
                    )
                    SELECT id FROM related)""")
                args.append(filters[key])
        stages = filters.get("stages")
        if stages:
            terms.append("c.stage IN (" + ",".join("?" for _ in stages) + ")")
            args.extend(stages)
        for key in ("status", "stage"):
            if filters.get(key):
                terms.append(f"c.{key}=?")
                args.append(filters[key])
        for key, sign in (("since", ">="), ("until", "<")):
            if filters.get(key):
                terms.append(f"{_BUSINESS_TIME} {sign} ?")
                args.append(datetime.fromisoformat(filters[key]).astimezone(timezone.utc)
                            .isoformat(timespec="milliseconds"))
        if filters.get("tag"):
            terms.append("""EXISTS (SELECT 1 FROM entity_tags et JOIN tags t USING(tag_id)
                                    WHERE et.entity_id=c.id AND t.name=?)""")
            args.append(filters["tag"])
        if filters.get("notes"):
            terms.append("EXISTS (SELECT 1 FROM notes n WHERE n.entity_id=c.id AND instr(lower(n.body),lower(?))>0)")
            args.append(filters["notes"])
        tokens = str(filters.get("text", "")).split()
        scope = filters.get("text_scope", "")
        if scope and scope not in KEYWORD_SCOPES:
            raise ProjectError("关键词搜索范围无法识别。")
        experiment_labels = self.experiments()
        for token in tokens:
            predicate = _field_predicate(scope, "contains") if scope else GLOBAL_KEYWORD_PREDICATE
            terms.append(predicate)
            args.append(token)
            if scope in {"", "experiment"}:
                matched_ids = {key for key, label, _ in experiment_labels if token.casefold() in label.casefold()}
                terms[-1] = "(" + terms[-1] + " OR c.id IN (SELECT value FROM json_each(?)))"
                args.append(json.dumps([key for key, members in memberships.items() if matched_ids.intersection(members)]))
        matched_conditions = []
        for field, operator, value in filters.get("fields", []):
            if field not in SEARCH_FIELDS:
                raise ProjectError("筛选字段无法识别。")
            if field == "date":
                if operator not in {"on", "since", "until"}:
                    raise ProjectError("日期筛选方式无法识别。")
                try:
                    day = date.fromisoformat(value)
                    if operator in {"on", "since"}:
                        terms.append(f"{_BUSINESS_TIME} >= ?")
                        args.append(_date_boundary(day))
                    if operator in {"on", "until"}:
                        terms.append(f"{_BUSINESS_TIME} < ?")
                        upper = day + timedelta(days=1) if operator == "on" else day
                        args.append(_date_boundary(upper))
                except (OverflowError, ValueError) as exc:
                    raise ProjectError("日期超出可搜索范围。") from exc
            else:
                if operator not in {"contains", "equals", "missing"}:
                    raise ProjectError("字段匹配方式无法识别。")
                terms.append(_field_predicate(field, operator))
                if operator != "missing":
                    if not str(value).strip():
                        raise ProjectError("请输入字段筛选值。")
                    args.append(str(value).strip())
            matched_conditions.append(SEARCH_FIELDS[field])
        peak_conditions, peak_args = [], []
        other_conditions, other_args = [], []
        for field, lower, upper in filters.get("ranges", []):
            if field not in RANGES:
                raise ProjectError("数值筛选字段无法识别。")
            if lower is not None and upper is not None and lower > upper:
                raise ProjectError(f"{RANGES[field][0]}下限应小于或等于上限。")
            keys = RANGES[field][1]
            limits = []
            bound = []
            for value, sign in ((lower, ">="), (upper, "<=")):
                if value is not None:
                    limits.append(f"j.atom {sign} ?")
                    bound.append(value)
            predicate = ("j.key IN (" + ",".join("?" for _ in keys) + ") AND j.type IN ('integer','real')"
                         + (" AND " + " AND ".join(limits) if limits else ""))
            general = (f"(EXISTS (SELECT 1 FROM json_tree(c.metadata) j WHERE {predicate}) "
                       f"OR EXISTS (SELECT 1 FROM json_tree(c.summary) j WHERE {predicate}))")
            parameters = [*keys, *bound, *keys, *bound]
            if field in {"peak_position", "peak_height", "half_area"}:
                peak_conditions.append(f"EXISTS (SELECT 1 FROM json_tree(peak.value) j WHERE {predicate})")
                peak_args.extend([*keys, *bound])
                other_conditions.append(general)
                other_args.extend(parameters)
            else:
                terms.append(general)
                args.extend(parameters)
        if peak_conditions:
            # All peak filters target the same measured peak in a result.
            terms.append("((c.kind='peak' AND EXISTS (SELECT 1 FROM json_each(c.summary) peak WHERE "
                         + " AND ".join(peak_conditions) + ")) OR (c.kind<>'peak' AND "
                         + " AND ".join(other_conditions) + "))")
            args.extend([*peak_args, *other_args])
        clause = " FROM project_catalog c" + (" WHERE " + " AND ".join(terms) if terms else "")
        sort = SORT[normalize_order(filters.get("sort"))]
        size = max(1, min(int(size), 250))
        count = self.sql.execute("SELECT count(*)" + clause, args).fetchone()[0]
        projections, hints, projection_args = [], [], []
        if tokens:
            for field in (scope,) if scope else KEYWORD_SCOPES:
                predicate = " OR ".join(_field_predicate(field, "contains") for _ in tokens)
                projections.append(f"CASE WHEN {predicate} THEN 1 ELSE 0 END AS hit_{field}")
                projection_args.extend(tokens)
                hints.append(field)
        columns = ", ".join([_SUMMARY, *projections])
        rows = self.sql.execute(f"SELECT {columns}" + clause + f" ORDER BY {sort} LIMIT ? OFFSET ?",
                                (*projection_args, *args, size, max(0, int(page)) * size))
        results = []
        for row in rows:
            record = dict(row)
            hits = [SEARCH_FIELDS[field] for field in hints if record.pop("hit_" + field)]
            if tokens and not hits:
                hits = ["参数、摘要或来源"]
            if hits or matched_conditions:
                record["search_matches"] = list(dict.fromkeys([*hits, *matched_conditions]))
            results.append(record)
        return self._decorate(results, memberships), count

    def options(self):
        return {
            "experiments": [row[0] for row in self.sql.execute("SELECT DISTINCT name FROM experiment_types ORDER BY name")],
            "tags": [row[0] for row in self.sql.execute("SELECT name FROM tags ORDER BY name")],
        }

    def plot_input_facts(self, identifiers, *, nir=False):
        """One index query for a whole selection. Never open spectra or result assets."""
        keys = list(dict.fromkeys(identifiers))
        if not keys:
            return {}
        # json_each avoids the SQLite variable limit when the user selects across many pages.
        column = 'metadata' if nir else 'created_at'
        rows = self.sql.execute(f"SELECT id, {column} FROM project_catalog "
                                "WHERE id IN (SELECT value FROM json_each(?))",
                                (json.dumps(keys),))
        if nir:
            from application.project_processing import loads
            return {key: loads(value).get("nir_wavelength_nm") for key, value in rows}
        return dict(rows)

    def object(self, identifier):
        row = self.sql.execute(f"SELECT *, {_ACQUIRED} AS acquired_at, {_BUSINESS_TIME} AS business_time FROM project_catalog c WHERE id=?", (identifier,)).fetchone()
        if row is None:
            raise ProjectError("项目中找不到该数据对象。")
        from application.catalog_recycle import hidden
        result=dict(row);result["logically_recycled"]=hidden(self,identifier)
        return self._decorate([result], self.memberships())[0]

    def annotations(self, identifier):
        tags = [row[0] for row in self.sql.execute(
            "SELECT t.name FROM entity_tags e JOIN tags t USING(tag_id) WHERE e.entity_id=? ORDER BY name", (identifier,))]
        notes = [dict(row) for row in self.sql.execute(
            "SELECT body,created_at FROM notes WHERE entity_id=? ORDER BY created_at,note_id", (identifier,))]
        return tags, notes

    def annotate(self, identifier, tags, note=""):
        with self.database.transaction() as sql:
            if not sql.execute("SELECT 1 FROM entities WHERE entity_id=?", (identifier,)).fetchone():
                raise ProjectError("该类型目前不提供标签和备注编辑。")
            now = utc_now()
            sql.execute("DELETE FROM entity_tags WHERE entity_id=?", (identifier,))
            for tag in dict.fromkeys(name.strip() for name in tags if name.strip()):
                sql.execute("INSERT INTO tags VALUES (?,?,?) ON CONFLICT(name) DO NOTHING", (str(uuid4()), tag, now))
                sql.execute("INSERT INTO entity_tags SELECT ?,tag_id FROM tags WHERE name=?", (identifier, tag))
            if note.strip():
                sql.execute("INSERT INTO notes VALUES (?,?,?,?,?)", (str(uuid4()), identifier, note.strip(), now, now))
            log(sql, "annotate", "更新标签或备注", entity_id=identifier, category="project")

    def details(self, identifier):
        row = self.object(identifier)
        details = {key: value for key, value in row.items() if key not in {"metadata", "summary"}}
        kind = row["kind"]
        if kind == "spectrum":
            source = self.data.spectra.rows_with_details(identifier)
            details["record"] = source["record"]
            details["asset"] = {key: source["record"].get(key) for key in
                                ("relative_path", "file_size", "sha256", "sidecar_state", "status")}
            meta = {key: value for key, value in source.items() if key != "record"}
            snapshot = source["record"].get("snapshot_id")
            if snapshot:
                meta["parameter_snapshot"] = self.data.load_parameter_snapshot(snapshot)
        elif kind in {"processing", "peak"}:
            result = self.sql.execute("""SELECT v.snapshot_id,v.step_id,p.branch_id,p.app_version,p.algorithm_version,
                p.run_sequence FROM result_versions v JOIN processing_steps p USING(step_id)
                WHERE v.result_version_id=?""", (identifier,)).fetchone()
            details.update(dict(result))
            meta = loads(row["metadata"])
            meta["result_summary"] = loads(row["summary"])
            meta["输入来源"], _ = self.relations(identifier, "up", size=250)
            meta["parameter_snapshot"] = self.data.load_parameter_snapshot(result["snapshot_id"])
        elif kind in {"ellipse", "qwp", "chi2", "fit"}:
            record = self.data.analysis.result(identifier)
            details.update({key: record[key] for key in ("app_version", "algorithm_version", "snapshot_id")})
            meta = {"settings": loads(row["metadata"]), "summary": loads(row["summary"]),
                    "inputs": self.data.analysis.inputs(identifier)}
        else:
            meta = {"settings": loads(row["metadata"]), "summary": loads(row["summary"])}
            if kind == "plot":
                meta["plot"] = self.data.plots.plans.load(identifier)[1]
            if kind == "workbook":
                book = self.data.analysis._workbook_row(identifier)
                details.update({key: book[key] for key in ("source_path", "sha256", "file_size") if key in book})
        tags, notes = self.annotations(identifier)
        meta.update({"标签": tags, "备注": notes})
        return details, meta

    def relations(self, identifier, direction, *, offset=0, size=60):
        if direction == "up":
            own, other = "target_id", "source_id"
        elif direction == "down":
            own, other = "source_id", "target_id"
        else:
            raise ValueError("无法识别的追溯方向")
        size = max(1, min(int(size), 250))
        rows = self.sql.execute(
            f"""SELECT DISTINCT {other} AS id,role FROM project_relations
                WHERE {own}=? AND {other} IS NOT NULL AND {other}<>?
                ORDER BY role,id LIMIT ? OFFSET ?""", (identifier, identifier, size+1, offset),
        ).fetchall()
        listed = rows[:size]
        ids = list(dict.fromkeys(row["id"] for row in listed))
        objects = {}
        if ids:
            marks = ",".join("?" for _ in ids)
            objects = {row["id"]: dict(row) for row in self.sql.execute(
                f"SELECT {_SUMMARY} FROM project_catalog c WHERE id IN ({marks})", ids)}
        return [{**objects[row["id"]], "role": row["role"]} for row in listed if row["id"] in objects], len(rows) > size

    def recent_object_logs(self, identifier, limit=60):
        return [dict(row) for row in self.sql.execute(
            """SELECT created_at,level,summary FROM operation_logs WHERE entity_id=?
               OR (category IN ('analysis','project') AND instr(summary,?)>0)
               ORDER BY log_id DESC LIMIT ?""", (identifier, identifier, limit),
        )]
