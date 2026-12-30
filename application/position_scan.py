"""Immutable project peak records -> Cartesian displacement series (no device access)."""
from collections import defaultdict
from copy import deepcopy
from uuid import uuid4
import json
import numpy as np
from application.angle_scan import METRICS,scan_value_field
from application.angle_scan_plan import scale,basis_of
from processing.scan_basis import encode
from processing.position_identity import value,geometry,scalar,FIELDS,series_fields,series_role,series_label,ROLE_KEY,UNKNOWN_ROLE,SERIES_FIELDS
from infrastructure.project.files import ProjectError

def groups(records,basis,metric,mapping,merge):
    out=defaultdict(list);missing=0
    for n,r in enumerate(records):
        m=r.metadata;v=value(m,basis);val=scalar(getattr(r,metric,None));s=scale(r)
        if v is None or val is None:missing+=1;continue
        ref=m.get('analysis_source',{});task=m.get('acquisition_task_id') or ref.get('workbook') or ref.get('processing')
        pk=mapping.get(r.peak_key,{}).get('id') or r.peak_key
        role=series_role(m)
        # Missing role is not permission to merge unrelated fixed-position
        # observations. An identified legacy scan can keep its own task as
        # one series because a scan fixes the source form for the whole task.
        separate=None if merge else task
        if role==UNKNOWN_ROLE:
            separate=task if m.get('position_mode')=='scan' and m.get('acquisition_task_id') else ('unverified',n)
        k=(geometry(m),pk,str(m.get('experiment_type_number') or ''),str(m.get('experiment_type_name') or ''),str(m.get('channel') or ''),
           str(m.get('polarization') or ''),str(m.get('sample') or ''),
           role,basis_of(r),encode(s) if s is not None else ('unknown',n),separate)
        out[k].append(r)
    return out,missing

def reference(records,settings,metric,name,mapping):
    sources=[deepcopy(r.metadata['analysis_source']) for r in records];first=sources[0]
    scan=dict(kind='position',sources=sources,settings=deepcopy(settings),metric=metric,name=name,
              original_peaks=[list(r.peak_key) for r in records],group_map=[dict(peak=list(k),group=v) for k,v in mapping.items()],
              value_basis=basis_of(records[0]),intensity_basis=encode(scale(records[0])),
              metadata=[{k:r.metadata[k] for k in FIELDS if k in r.metadata}|series_fields(r.metadata) for r in records])
    return dict(kind='peak' if first.get('processing') else 'workbook', id=first.get('processing') or first['workbook'],
                series='position_scan:'+uuid4().hex,scan=scan)
def dataset(data,ref,records=None):
    from application.project_plots import Dataset,Field
    from processing.workbook_controllers import controller_cells
    scan=ref['scan'];cfg=scan['settings'];basis,unit=cfg['basis'],cfg['unit'];zero=scalar(cfg['zero_mm']);metric=scan['metric']
    if basis not in ('actual','target') or unit not in ('mm','μm') or cfg['zero_mode'] not in ('direct','relative') or zero is None or metric not in METRICS:
        raise ProjectError("无效的位移绘图参数")
    if records is None:records=data.analysis.resolve_sources(scan['sources'],'peak')
    mapping={tuple(q['peak']):q['group'] for q in scan['group_map']}
    grouped,missing=groups(records,basis,metric,mapping,cfg['merge'])
    if missing or len(grouped)!=1 or [list(r.peak_key) for r in records]!=scan['original_peaks'] or any(
            json.dumps(x,sort_keys=True)!=json.dumps(r.metadata.get('analysis_source'),sort_keys=True) for x,r in zip(scan['sources'],records,strict=True)):
        raise ProjectError("位置、设备/轴、任务、峰或来源与固定引用不一致，无法合成曲线")
    if scan['intensity_basis']!=encode(scale(records[0])) or scan['value_basis']!=basis_of(records[0]):raise ProjectError("位置系列强度基准已变化")
    for snap,r in zip(scan['metadata'],records,strict=True):
        if ROLE_KEY in snap and any(snap.get(k)!=series_fields(r.metadata).get(k)
                                    for k in SERIES_FIELDS):
            raise ProjectError("保存的科学系列身份与来源不一致")
        if geometry(snap)!=geometry(r.metadata) or any(snap.get(k)!=r.metadata.get(k) for k in ('position_attempt_id','acquisition_task_id','position_point','position_mode')) or any(value(snap,k)!=value(r.metadata,k) for k in ('actual','target')):
            raise ProjectError("保存的原始位置与数据不一致")
    raw=np.array([value(r.metadata,basis) for r in records]);relative=cfg['zero_mode']=='relative'
    x=(raw-(zero if relative else 0))*(1000 if unit=='μm' else 1)
    y=np.array([float(getattr(r,metric)) for r in records]);points=[]
    for i,(m,p) in enumerate(zip(scan['metadata'],scan['sources'],strict=True),1):
        points.append(dict(controller_cells(m),**{'point_index':i,'source_version':p.get('processing') or p.get('workbook'),'locator':deepcopy(p['locator'])},**{k:v for k,v in m.items() if k not in controller_cells(m)}))
    # Printed/standalone plots must identify actual vs target even without a
    # companion workbook. Explicit user axis titles continue to take precedence.
    coordinate='Actual Position' if basis=='actual' else 'Target Position'
    figure=('Relative '+coordinate) if relative else coordinate
    caption=('相对' if relative else '控制器')+('实测位置' if basis=='actual' else '目标位置')
    return Dataset(deepcopy(ref)|{'linked_device_model':'ESP301','waveplate_controller_model':'none'},scan['name'],
        {'position':Field(caption,unit,'relative_position' if relative else 'position',figure),
         'value':scan_value_field(metric,scale(records[0]))},{'position':x,'value':y},('position','value'),
        intensity_scale=scan['intensity_basis'],point_sources=tuple(points))
