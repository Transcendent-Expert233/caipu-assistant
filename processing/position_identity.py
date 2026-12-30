"""Displacement provenance; never infer a stage or a position from filenames/delay."""
from math import isfinite
import json
FIELDS=('linked_device_model','linked_device_source','position_stage_model','position_stage_serial',
        'position_axis','position_resource','position_mode','position_target_mm','position_actual_mm',
        'position_source','position_before_mm','position_after_mm','position_point','position_count',
        'position_targets_mm','position_tolerance_mm','position_settle_s','position_timeout_s',
        'position_attempt_id','position_quality','acquisition_task_id')
def scalar(v):
    if isinstance(v,bool) or v in (None,''):return None
    try:x=float(v);return x if isfinite(x) else None
    except (TypeError,ValueError,OverflowError):return None
def geometry(meta):
    m=meta or {}
    if (m.get('linked_device_model')!='ESP301' or m.get('linked_device_source') in ('conflict','unknown')
        or m.get('waveplate_controller_model') in ('PRM1Z8','ELL14K','mixed') or m.get('waveplate_controller_source')=='conflict'
        or m.get('position_stage_model')!='MFA-CC' or not str(m.get('position_stage_serial') or '').strip()
        or scalar(m.get('position_axis')) not in (1,2) or m.get('position_mode') not in ('scan','fixed')
        or any(m.get(k) not in (None,'') for k in ('actual_angle_deg','target_angle_deg','waveplate_type'))):
        return None
    return ('MFA-CC',str(m['position_stage_serial']),int(float(m['position_axis'])),str(m.get('position_resource') or ''))
def linked_model(m):
    from .controller_identity import model
    w=model(m);val=m.get('linked_device_model')
    if val=='mixed':return 'mixed'
    if val=='ESP301' or m.get('linked_device_source')=='conflict':return 'ESP301' if geometry(m) else 'unknown'
    if w in ('PRM1Z8','ELL14K'):return w
    if val=='unknown' or m.get('waveplate_controller_source')=='conflict' or any(m.get(k) not in (None,'') for k in
            ('actual_angle_deg','target_angle_deg','waveplate_type','waveplate_controller','target_logical_angle_deg')):return 'unknown'
    return 'none'
def value(m,basis):
    if not geometry(m):return None
    if basis=='actual' and m.get('position_source')!='ESP301 TP?':return None
    if basis=='target' and m.get('position_mode')!='scan':return None
    return scalar(m.get('position_'+basis+'_mm'))
def resolved(side,manifest,trusted,wave):
    if not any(k in side or manifest.get(k) not in (None,'') for k in ('linked_device_model','position_mode','position_actual_mm')):return {}
    fail={'linked_device_model':'unknown','linked_device_source':'conflict'}
    if not trusted or not geometry({**side,**wave}):return fail
    for k in FIELDS:
        sv,mv=side.get(k),manifest.get(k)
        if mv in (None,''):continue
        if k=='position_targets_mm':
            try:
                if isinstance(mv,str):mv=json.loads(mv)
                if sv!=mv:return fail
            except (TypeError,ValueError):return fail
        elif k.endswith(('_mm','_s')) or k in ('position_axis','position_count','position_point'):
            if scalar(sv)!=scalar(mv) or scalar(sv) is None:return fail
        elif str(sv)!=str(mv):return fail
    return {**{k:side[k] for k in FIELDS if k in side},'linked_device_source':'verified_sidecar'}
def linked_summary(metas):
    s={linked_model(m) for m in metas}
    return next(iter(s)) if len(s)==1 else 'mixed' if s else 'unknown'
def excel_fields(m):
    return {k:(json.dumps(m[k],ensure_ascii=False) if isinstance(m[k],(list,dict)) else m[k]) for k in FIELDS if k in m}
def position_match(a,b):
    if geometry(a)!=geometry(b) or not geometry(a):return False
    x,y=value(a,'target'),value(b,'target')
    if x is not None and y is not None:return abs(x-y)<=1e-12
    x=x if x is not None else value(a,'actual');y=y if y is not None else value(b,'actual')
    tol=min(scalar(a.get('position_tolerance_mm')) or .001,scalar(b.get('position_tolerance_mm')) or .001)
    return x is not None and y is not None and abs(x-y)<=tol

# Independent scientific series identity. These keys are not controller
# protocol fields: they describe the primary spectrum, never its regression
# reference or a filename-guessed controller coordinate.
SERIES_FIELDS=('background_type','position_series_role','sample','channel','polarization',
               'experiment_type_number','experiment_type_name')
ROLE_KEY='position_series_role'
UNKNOWN_ROLE='unknown'

def series_role(meta):
    """An explicitly recorded empty background is a non-background spectrum.
    Missing/contradictory evidence is not silently interpreted as a sample.
    """
    bg=meta.get('background_type')
    role=meta.get(ROLE_KEY)
    if 'background_type' in (meta.get('background_pairing_conflicts') or []):
        return UNKNOWN_ROLE
    # Recognize only the scientific roles actually used by the acquisition
    # form, plus explicit reference declarations. Preserve other labels as
    # separate, conservative roles; never infer reference from a sample name.
    if isinstance(bg,str):
        b=' '.join(bg.split())
        base={'IR BG':'IR BG','NIR BG':'NIR BG','':'sample'}.get(b.upper(), 'background:'+b)
    else:base=None
    if role==UNKNOWN_ROLE:return UNKNOWN_ROLE
    if role=='reference':
        return role if base in (None,'sample') else UNKNOWN_ROLE
    if role in ('sample','IR BG','NIR BG') or isinstance(role,str) and role.startswith('background:'):
        return role if base is None or base==role else UNKNOWN_ROLE
    if role not in (None,''):return UNKNOWN_ROLE
    return base if base is not None else UNKNOWN_ROLE

def series_fields(meta):
    result={k:meta[k] for k in SERIES_FIELDS if k in meta and k!=ROLE_KEY}
    result[ROLE_KEY]=series_role(meta)
    return result

def series_label(meta):
    role=series_role(meta)
    label={'sample':'样品/参考谱','reference':'参考谱','IR BG':'IR BG',
           'NIR BG':'NIR BG',UNKNOWN_ROLE:'系列身份待核实'}.get(role,role)
    return label+(' · '+str(meta['sample']) if meta.get('sample') else '')
