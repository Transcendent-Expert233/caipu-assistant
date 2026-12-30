"""Catalog-only recycle state. Does not touch assets, immutable result versions or relations."""
from infrastructure.project.files import ProjectError,managed_path,sha256_file
from infrastructure.project.repository import utc_now
from infrastructure.project.spectrum_repository import log
TYPES={"workbook","processing","peak","ellipse","qwp","chi2","fit","plot"}
def hidden(c,key):
    return c.sql.execute("SELECT 1 FROM catalog_recycle WHERE object_id=?",(key,)).fetchone() is not None
def dependencies(c,key):
    return c.sql.execute("SELECT COUNT(DISTINCT target_id) FROM project_relations WHERE source_id=? AND target_id IS NOT NULL AND target_id<>?",(key,key)).fetchone()[0]
def require_usable(c,row):
    if row["kind"] not in TYPES:raise ProjectError("任务、分支和实验目录不能作为独立文件回收。")
    if row["status"] in ("missing","modified","user_removed","pending_removal","running"):raise ProjectError("数据不可用或正在处理，请先核查。")
    kind=row["kind"];key=row["id"]
    if kind=="workbook":c.data.spectra.workbook_path(key);return
    if kind=="plot":return
    refs=c.sql.execute(("SELECT a.relative_path,a.sha256 FROM result_assets r JOIN data_assets a USING(asset_id) WHERE result_version_id=?" if kind in {"processing","peak"} else "SELECT a.relative_path,a.sha256 FROM professional_results p JOIN data_assets a USING(asset_id) WHERE version_id=?"),(key,))
    for path,digest in refs:
        if sha256_file(managed_path(c.data.context.root,path))!=digest:raise ProjectError("实际资产内容已变化，未变更回收状态。")
def move(c,key,restore=False):
    from application.project_activity import structure
    with structure(c.data): return _move(c,key,restore)

def _move(c,key,restore=False):
    with c.database.transaction() as sql:
        row=c.object(key);require_usable(c,row)
        if restore:
            if sql.execute("DELETE FROM catalog_recycle WHERE object_id=? AND kind=?",(key,row["kind"])).rowcount!=1:raise ProjectError("未找到相应逻辑回收记录。")
        else:
            if hidden(c,key):raise ProjectError("对象已在项目回收站。")
            sql.execute("INSERT INTO catalog_recycle(object_id,kind,removed_at) VALUES(?,?,?)",(key,row["kind"],utc_now()))
        log(sql,"catalog_restore" if restore else "catalog_recycle","恢复目录可见性" if restore else "逻辑回收；文件与历史保留",category="project",details={"object_id":key,"kind":row["kind"]})
def rows(c):
    from application.project_catalog import category_label
    out=[]
    for key,kind,date in c.sql.execute("SELECT object_id,kind,removed_at FROM catalog_recycle ORDER BY removed_at DESC,object_id"):
        r=c.object(key)
        out.append(dict(logical=True,spectrum_id=key,display_filename=r["title"],category=category_label(r),
                        experiment_name=r["experiment"],relative_path=r["path"] or "项目数据库",removed_at=date,
                        source_type="逻辑隐藏；文件仍保留",experiment_number="",retained_path=""))
    return out
