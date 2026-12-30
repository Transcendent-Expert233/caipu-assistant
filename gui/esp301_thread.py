"""Serial point coordinator. Only ProjectCaptureRun publishes files."""
from contextlib import contextmanager, nullcontext
from threading import Thread,Event
from pathlib import Path
from PySide6.QtCore import Signal
from gui.acquisition_thread import NumberedAcquisitionThread
from application.project_capture import ProjectCaptureRun
from hardware.esp301_service import position_tag
from utils.acquisition_naming import build_numbered_base_name, validate_output_path

def point_name(experiment, number, suffix, position, include=True):
    tag=position_tag(position) if include and position is not None else ''
    name=build_numbered_base_name(experiment,number,'-'.join(x for x in (suffix,tag) if x))
    if tag and not name.endswith(tag):raise ValueError('文件名过长，不能完整保留位置标识')
    return name


class Esp301AcquisitionThread(NumberedAcquisitionThread):
    progress=Signal(int,int,str)
    confirmed_filename=Signal(str)
    def __init__(self,stage,*args,**kw):self.stage=stage;super().__init__(*args,**kw)

    def _run_project(self):
        r=self.request;plan=self.project_plan;s=self.stage;cfg=r['position_config']
        tol=cfg['tol'];session=cfg['session']
        targets=cfg['targets'];points=targets or [None];prev=None
        out={'status':'error','message':'未启动 ESP301 任务'}
        try:
            with ProjectCaptureRun(plan,log=self._log,report_record=self.project_record.emit) as run:
                try:
                    bounds=s.command_limits
                    initial=s.validate(bounds,targets,session)
                    if cfg.get("preview_tp") is not None and abs(initial["tp"]-cfg["preview_tp"])>tol:
                        raise RuntimeError("采谱预检后位置已明显变化，请核对最新位置后重新采谱")

                    # Recheck all selected output identities in the owning worker,
                    # before the first automated move; acquire/publish keep their
                    # original final per-point collision and atomic-commit fences.
                    if targets:
                        occupied=run.data.spectra.occupied_acquisition_names(plan.folder)
                        for i,pos in enumerate(targets):
                            name=point_name(r['metadata']['experiment_type_number'],r['metadata']['round_number']+i,cfg['suffix'],pos,cfg.get('include_position',True))
                            name=cfg.get('resolved_names',{}).get(name,name)
                            if name.casefold() in occupied:raise ValueError(f"计划文件名已被占用：{name}")
                            if issues:=validate_output_path(plan.folder,name):raise ValueError('；'.join(issues))
                    run.begin_output(self.lightfield_controller)
                    for i,target in enumerate(points,1):
                        if self.project_stop.is_set():raise InterruptedError("用户 STOP，后续点未执行")
                        self.progress.emit(i,len(points),'定位' if target is not None else '读取当前位置')
                        if target is not None:
                            s.move(target,bounds,tol,cfg['settle'],cfg['timeout'],self.project_stop,previous=prev)
                        pre=s.final_sample(bounds,session,tol)
                        anchor=target if target is not None else pre['tp']
                        def good(v):return not v['motion_evidence'] and abs(v['tp']-anchor)<=tol
                        if not good(pre):
                            s.stop_selected()
                            raise RuntimeError("曝光前位置未核实")
                        roundno=r['metadata']['round_number']+i-1
                        name=point_name(r['metadata']['experiment_type_number'],roundno,cfg['suffix'],anchor,cfg.get('include_position',True))
                        # Only apply a collision suffix pre-approved for this exact name.
                        name=cfg.get('resolved_names',{}).get(name,name)
                        if not cfg.get('resolved_names') and i==1 and cfg.get('preview_name')==name and r['base_name'].startswith(name+'-repeat'):
                            name=r['base_name']
                        if issues:=validate_output_path(plan.folder,name):raise ValueError('；'.join(issues))
                        self.confirmed_filename.emit(name+'.spe')
                        meta=dict(r['metadata'],round_number=roundno,base_name=name,linked_device_model='ESP301',
                                  linked_device_source='acquisition_task',position_stage_model=s.info['model'],
                                  position_stage_serial=s.info['serial'],position_axis=s.axis,position_resource=s.resource,
                                  position_mode='scan' if targets else 'fixed',position_target_mm=target,
                                  position_actual_mm=pre['tp'],position_before_mm=pre['tp'],position_source='ESP301 TP?',
                                  position_point=i,position_count=len(points),position_targets_mm=list(targets),
                                  position_tolerance_mm=tol,position_settle_s=cfg['settle'],position_timeout_s=cfg['timeout'])
                        @contextmanager
                        def monitor(metadata,attempt):
                            # Fence every monitor to exactly one synchronous acquisition/attempt.
                            armed=s.final_sample(bounds,session,tol)
                            if not good(armed):
                                s.stop_selected()
                                raise RuntimeError("发出 LightField 请求前未确认当前位置，本点不曝光")
                            metadata.update(position_before_mm=armed["tp"])
                            done=Event();errors=[]
                            def watch():
                                try:
                                    with plan.gate.authorize(plan.token) if plan.gate else nullcontext():
                                        bad=0
                                        while not done.wait(.12):
                                            v=s.sample(bounds,tol)
                                            if v['motion_evidence']:raise RuntimeError("曝光期间位移台发生运动")
                                            bad=0 if good(v) else bad+1
                                            if bad>=2:raise RuntimeError("曝光期间持续偏离当前位置")
                                except Exception as e:
                                    errors.append(str(e));self.project_stop.set()
                                    try:
                                        if self.lightfield_controller.is_acquiring:self.lightfield_controller.stop_acquisition()
                                    except Exception as lf:errors.append("LightField 停止异常："+str(lf))
                            t=Thread(target=watch,name='ESP301-exposure-'+attempt[:8]);t.start()
                            try:yield
                            finally:
                                done.set();t.join()
                                if errors:
                                    try:s.stop_selected()
                                    except Exception as stop:errors.append(str(stop))
                                    raise RuntimeError('；'.join(errors))
                                end=s.final_sample(bounds,session,tol)
                                if not good(end):
                                    s.stop_selected()
                                    raise RuntimeError("曝光结束未确认到位，本点不登记")
                                metadata.update(position_after_mm=end['tp'],position_attempt_id=attempt,position_quality='verified')
                        self.progress.emit(i,len(points),'联动采谱' if targets else '固定位置采谱')
                        out=run.acquire(self.lightfield_controller,dict(r,base_name=name,metadata=meta),stop_event=self.project_stop,exposure_guard=monitor)
                        if out['status']!='success':break
                        prev=target
                        self.progress.emit(i,len(points),'已登记')
                    if out['status']=='success':out['message']=f"完成 {len(points)} 点；位移台停留在最后位置。"
                except Exception as exc:
                    out={'status':'aborted' if isinstance(exc,InterruptedError) else 'error','message':str(exc)}
                run.finish(out)
        except Exception as exc:out={'status':'error','message':str(exc)}
        self.result_ready.emit(out)
