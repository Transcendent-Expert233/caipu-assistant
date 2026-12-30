"""Single-owner VISA service for a Newport ESP301 with an MFA-CC in controller mm.

No connection, enumeration, homing or configuration writes occur on import.
A selected-axis ST is a controlled stop, not a mechanical emergency stop.
"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from math import isfinite
from threading import Event
import re
import time
from uuid import uuid4
from .esp301_transport import Visa, hx, bit


def finite(value):
    n = float(value)
    if not isfinite(n):
        raise ValueError("位置或反馈必须为有限数")
    return n


def positions(start, end, step):
    a,b,d = (Decimal(str(finite(v))) for v in (start,end,step))
    if d <= 0: raise ValueError("步长幅度须为正数")
    n = int(abs(b-a)//d)+1
    if n>10000:
        import ctypes,os
        if os.name=="nt":
            class Mem(ctypes.Structure):
                _fields_=[("size",ctypes.c_uint32),("load",ctypes.c_uint32)]+[(k,ctypes.c_uint64) for k in "physical available page free_page virtual free_virtual extended".split()]
            m=Mem();m.size=ctypes.sizeof(m)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)) and n*128>m.available//4:
                raise ValueError("当前可用内存不足以安全预览并保存完整扫描序列，请调整步长或分段采集")
    # Avoid an allocation larger than Python's index space; GUI previews count first.
    return tuple(float(a+i*(d if b>=a else -d)) for i in range(n))


def position_tag(value):
    # Keep all commanded decimals, and at least three decimal places.
    s=format(Decimal(str(finite(value))), 'f')
    head,_,tail=s.partition('.')
    return 'pos '+head+'.'+tail.rstrip('0').ljust(3,'0')+'mm'


class Esp301Service:
    def __init__(self, transport=Visa):
        self.transport=transport
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='ESP301-VISA')
        self.io=None; self.info={}; self.session=''; self.last=None
        self.axis=None; self.resource=''; self.fault=''; self.uncertain=''
        self.owned=False; self.link_lost=False; self.changed=False; self.is_connected=False
        self._poll_desync=False; self._poll_future=None; self.last_read_at=0.

    @property
    def holds_port(self): return self.io is not None

    def _call(self,fn,*args): return self.pool.submit(fn,*args).result()
    def list_resources(self):
        def list_idle():
            if self.holds_port:raise RuntimeError("已持有 ESP301 会话，请先断开再刷新资源")
            return self.transport.resources()
        return self._call(list_idle)
    def connect(self,resource,axis): return self._call(self._connect,resource,axis)
    def _connect(self,resource,axis):
        if self.io is not None: raise RuntimeError("须先断开现有 ESP301 会话")
        if axis not in (1,2): raise ValueError("请选择实际运动轴")
        self.axis=axis; self.resource=resource; self.fault=self.uncertain=''; self.link_lost=self.changed=False
        self._poll_desync=False
        try:
            self.io=self.transport(resource,axis,lambda *a,**k:None)
            self.io.open()
            self.resource=self.io.resource
            self.info=self._static()
            result=self._feedback(publish=False)
            if self._static()!=self.info:
                raise ValueError("初次读取时 ESP301 身份或控制器配置已改变")
            self._publish_feedback(result)
            self.session=uuid4().hex;self.is_connected=True
            return dict(self.info,**self.last)
        except Exception as exc:
            try:self._close()
            except Exception as close: raise RuntimeError(f"连接失败：{exc}；释放未确认：{close}") from exc
            raise RuntimeError(f"ESP301 连接失败：{exc}。请核对 64 位 PyVISA、NI-VISA/NI-488.2、GPIB 资源和所选轴。") from exc

    def _x(self,cmd,query=True):
        try:return self.io.xfer(cmd,query)
        except Exception as exc:
            self.link_lost=True;self.fault=f"通信未核实：{exc}；请在现场确认后重新连接"
            raise RuntimeError(self.fault) from exc
    def _q(self,k): return self._x(str(self.axis)+k)
    def _static(self):
        raw=self._q('ID?').strip()
        m=re.fullmatch(r'(MFA[\s_-]*CC)\s*,\s*([^,;\r\n]+)',raw,re.I)
        if not m or self._q('SN?').strip()!='2': raise ValueError("未识别为带序列号、使用 mm 的 MFA-CC")
        lo,hi,res=(finite(self._q(k)) for k in ('SL?','SR?','SU?'))
        zh,zs,za=(hx(self._q(k)) for k in ('ZH?','ZS?','ZA?'))
        if not lo<hi or res<=0:raise ValueError("控制器限位或反馈分辨率无效")
        return dict(model='MFA-CC',serial=m[2].strip(),axis=self.axis,resource=self.resource,lo=lo,hi=hi,
                    resolution=res,zh=zh,zs=zs,za=za)
    def _feedback(self, query=None, *, publish=True):
        x=query or self._x
        def q(k):return x(str(self.axis)+k)
        md=q('MD?');tp=finite(q('TP?'));vel=finite(q('TV'));mo=q('MO?')
        ph0,ph1=x('PH').split(',');ph=hx(ph0);hx(ph1)
        if md not in ('0','1') or mo not in ('0','1'): raise ValueError("无法解释运动/电机状态")
        a=self.axis-1;zh,zs,za=(self.info[k] for k in ('zh','zs','za'))
        faults=[]
        if not ((zh&1 and zh&6) and (za&1 and za&6) and zs in (3,4,5,7)):faults.append("保护配置未核实")
        if any(bit(ph,k)==bit(zh,5) for k in (a,8+a)):faults.append("硬限位有效")
        if bit(ph,16+a)==bit(za,5):faults.append("放大器故障")
        if mo!='1':faults.append("电机未启用")
        result=dict(tp=tp,md=md=='1',velocity=vel,motor=mo=='1',faults=faults)
        if publish:self._publish_feedback(result)
        return result

    def _publish_feedback(self, result):
        self.last_read_at=time.monotonic()
        self.last=result.copy()

    @property
    def command_limits(self):
        """Cached controller settings; every motion preflight rechecks the same identity and SL/SR."""
        if not self.is_connected or not self.info: raise RuntimeError("未取得 ESP301 控制器限位")
        return self.info['lo'], self.info['hi']

    def _idle_identity(self, raw):
        m=re.fullmatch(r'(MFA[\s_-]*CC)\s*,\s*([^,;\r\n]+)',raw.strip(),re.I)
        return bool(m and m[2].strip()==self.info.get('serial'))

    def _synchronize_after_poll(self):
        # Only idle telemetry may fail transiently. A fresh, typed identity
        # exchange delimits the stream before *any* formal preflight. Do not
        # clear the controller or replay a write. Discard at most one delayed
        # query response; never discard a reply identifying a different stage.
        if not self._poll_desync: return
        def exchange(key,valid,stale):
            val=self.io.xfer(str(self.axis)+key,True)
            if not valid(val) and stale(val) and hasattr(self.io,'read_response'):
                val=self.io.read_response()
            if not valid(val):
                if key=='ID?' and re.search(r'[A-Za-z].*,',val) or key=='SN?' and val.strip().isdigit():
                    self.changed=True;self.fault="ESP301 设备身份或单位已改变，请重新连接"
                raise ValueError("未重新核实 ESP301 查询响应及原轴身份")
        exchange('ID?',self._idle_identity,lambda v: bool(re.fullmatch(r'[+\-0-9.a-fA-FHh ,]+',v)))
        exchange('SN?',lambda v:v.strip()=='2',self._idle_identity)
        # A successful second marker guarantees we are not a reply behind.
        self._poll_desync=False

    def request_idle_read(self, session, busy):
        """Nonblocking UI submission; no Qt object or VISA handle crosses threads.

        All transactions run inside the one existing VISA worker. Foreground
        owners take priority over a poll which has not started yet. A polled
        read never reserves the foreground interlock and cannot reject a click.
        """
        if self._poll_future is not None and not self._poll_future.done():return None
        def sample():
            if session!=self.session or busy() or not self.is_connected or self.owned or self.uncertain or self.fault:return
            try:
                self._synchronize_after_poll()
                axis=self.axis;io=self.io
                def identity():
                    # Both identity and engineering units qualify a sample,
                    # even if the hardware still has the same serial number.
                    raw=io.xfer(str(axis)+'ID?',True)
                    if not self._idle_identity(raw) or io.xfer(str(axis)+'SN?',True).strip()!='2':
                        self.changed=True;self.fault="ESP301 设备身份或 mm 单位未核实，请重新连接"
                        raise ValueError(self.fault)
                identity()
                result=self._feedback(lambda cmd:io.xfer(cmd,True),publish=False)
                # Do not expose a single unverified position between callbacks:
                # replacement or a unit change during TP? invalidates this group.
                identity()
                if session!=self.session or io is not self.io or axis!=self.axis:
                    return
                self._publish_feedback(result)
                return result
            except Exception:
                self.last=None
                self._poll_desync=True
                raise
        self._poll_future=self.pool.submit(sample)
        return self._poll_future

    def _require(self):
        if not self.is_connected or self.io is None:raise RuntimeError("ESP301 未连接")
        if self.fault or self.uncertain:raise RuntimeError(self.uncertain or self.fault)
    def read(self):
        def check():
            self._require()
            try:return self._feedback()
            except Exception:self.last=None;raise
        return self._call(check)
    def _bound_identity(self):
        """Require fresh, complete identity before commanding or accepting a stop.
        
        A changed or undecodable identity is sticky for this session; a
        subsequent plausible reply is not proof that the original axis returned.
        A transport fault likewise makes later replies unsafe to associate.
        """
        if self.changed or self.link_lost:
            raise RuntimeError("原 ESP301 轴/设备身份或通信已无法核实")
        try:
            if not self.is_connected or self.io is None or not self.session or not self.info:
                raise RuntimeError("原会话不存在")
            self._synchronize_after_poll()
            current=self._static()
        except Exception as exc:
            self.changed=True
            self.fault=f"原 ESP301 设备身份或静态配置未核实：{exc}"
            raise RuntimeError(self.fault) from exc
        if current!=self.info:
            self.changed=True;self.fault="轴、设备身份或保护配置变化，请断开并重新确认"
            raise RuntimeError(self.fault)

    def _ident(self):
        self._require()
        self._bound_identity()
    def _error(self):
        e=self._x('TE?')
        if e!='0':raise RuntimeError("ESP301 错误队列："+e)
    def _safe(self,s,bounds):
        lo,hi=map(finite,bounds)
        if not self.info['lo']<=lo<hi<=self.info['hi']:raise ValueError("指令范围须在实读 SL/SR 内")
        if s['faults']:raise RuntimeError('；'.join(s['faults']))
        # This band affects only feedback, never command limits or stored TP.
        over=max(lo-s['tp'],s['tp']-hi,0)
        if over>0.001 or (over>0 and not s['md'] and
                          (s['tp']<lo and s['velocity']<0 or s['tp']>hi and s['velocity']>0)):
            raise RuntimeError(f"TP={s['tp']} mm 超出控制器限位的允许反馈范围")
    def _settling_sample(self,bounds,tol):
        s=self._feedback();self._safe(s,bounds)
        # MD is authoritative for motion completion. A single TV excursion
        # alone is not a veto; corroborate contradictory feedback once.
        if s["md"] and abs(s["velocity"])>.002:
            time.sleep(.06)
            other=self._feedback();self._safe(other,bounds)
            conflicting=(not other["md"] or abs(other["velocity"])>.002 and
                         (abs(other["tp"]-s["tp"])>tol or max(abs(other["velocity"]),abs(s["velocity"]))>.02))
            other["motion_evidence"]=conflicting
            return other
        s["motion_evidence"]=not s["md"]
        return s

    def validate(self,bounds,targets,session):
        def check():
            self._ident()
            if session!=self.session:raise RuntimeError("会话已切换，请重新核对位移台")
            self._error();s=self._settling_sample(bounds,.001)
            if s['motion_evidence']:raise RuntimeError("外部运动尚未停止")
            for i,t in enumerate(targets):
                if not bounds[0]<=finite(t)<=bounds[1]:raise ValueError("扫描目标不在实读 SL/SR 范围内")
                if i and t!=targets[i-1] and abs(t-targets[i-1])+1e-13 < self.info['resolution']:raise ValueError("不同扫描目标间距小于设备读回分辨率")
            return s
        return self._call(check)

    def move(self,target,bounds,tol,settle,timeout,cancel,*,relative=False,previous=None):
        def go():
            self._ident();s=self._settling_sample(bounds,tol);self._error()
            if s['motion_evidence']:raise RuntimeError("设备正在外部运动")
            if previous is not None and abs(s['tp']-previous)>tol:raise RuntimeError("发令前位置已明显离开上一目标，请核查")
            goal=float(Decimal(str(s['tp']))+Decimal(str(target))) if relative else finite(target)
            if not bounds[0]<=goal<=bounds[1]:raise ValueError("目标超出实读 SL/SR 范围，不发令")
            if finite(tol)<=0 or finite(settle)<0 or finite(timeout)<=0:raise ValueError("无效定位参数")
            if cancel.is_set():raise InterruptedError("STOP")
            self.owned=True
            try:
                self._x(str(self.axis)+'PA'+format(Decimal(str(goal)),'f'),False)
                end=time.monotonic()+timeout;stamp=None
                while time.monotonic()<end:
                    if cancel.is_set():raise InterruptedError("STOP")
                    s=self._settling_sample(bounds,tol)
                    if not s['motion_evidence'] and abs(s['tp']-goal)<=tol:
                        if stamp is None:stamp=time.monotonic()
                        if time.monotonic()-stamp>=settle:
                            # A stationary TP from a replaced axis cannot
                            # certify completion of the original movement.
                            self._error();self._bound_identity()
                            self.owned=False;return s
                    else:stamp=None
                    cancel.wait(.05)
                raise TimeoutError("位移台未在限定时间内稳定到位")
            except BaseException as exc:
                try:self._stop()
                except Exception as err:raise RuntimeError(f"{exc}；{err}") from exc
                raise
        return self._call(go)

    def final_sample(self,bounds,session,tol=.001):
        def check():
            # This is the closing safety check of an owned acquisition point,
            # not an idle, user-requested diagnostic. A fault/query failure
            # here is also a loss of stop evidence. Retain the same session
            # until a selected-axis stop has been corroborated.
            try:
                if self.session!=session:
                    self.changed=True
                    self.fault="采集点所属会话已经变化"
                    raise RuntimeError(self.fault)
                self._ident()
                self._error();sample=self._settling_sample(bounds,tol)
                self._bound_identity()
                return sample
            except Exception as exc:
                try:self._stop()
                except Exception as stop:raise RuntimeError(f"{exc}；{stop}") from exc
                raise
        return self._call(check)
    def sample(self,bounds,tol=.001):
        def one():
            self._require();return self._settling_sample(bounds,tol)
        return self._call(one)
    def stop_selected(self):return self._call(self._stop)
    def _stop(self):
        self.owned=True
        try:
            if self.uncertain:raise RuntimeError("原会话已进入人工停车核查，不重复发送 ST")
            # Establish the same controller-coordinate identity on the
            # selected axis before ST. Never use a lost/changed session to
            # command or to certify parking, even when replies look plausible.
            self._bound_identity()
            self._x(str(self.axis)+'ST',False)
            deadline=time.monotonic()+3;quiet=[]
            while time.monotonic()<deadline:
                # Stop evidence is independent of motor/limit/fault clearance.
                md=self._q('MD?');tp=finite(self._q('TP?'));v=finite(self._q('TV'))
                if md=='1' and abs(v)<=.002:
                    quiet=(quiet+[tp])[-3:]
                    if len(quiet)==3 and max(quiet)-min(quiet)<=.001:
                        # Guard the release boundary as well: the three
                        # readings must belong to the still-verified identity.
                        self._bound_identity()
                        self.owned=False;self.uncertain='';return tp
                else:quiet=[]
                time.sleep(.05)
            raise TimeoutError("未收到连续静止反馈")
        except Exception as exc:
            self.uncertain=f"ESP301 停止未确认：{exc}，请现场核查";raise RuntimeError(self.uncertain) from exc
    def disconnect(self):return self._call(self._disconnect)
    def _disconnect(self):
        if self.owned or self.uncertain: return False,self.uncertain or "仍有本任务运动未确认停止"
        self._close();return True,"已断开 ESP301"
    def recover(self,checked=False):
        # UI requires a separate, explicit onsite stop check after transport loss.
        def act():
            if not checked or not self.uncertain:raise RuntimeError("须现场人工核实已停车")
            self.owned=False;self.uncertain='';self._close();return True,"已记录现场人工停车核查并断开；再次使用请重新连接"
        return self._call(act)
    def _close(self):
        self.is_connected=False
        if self.io:self.io.close()
        self.io=None;self.fault='';self.info={};self.session='';self.last=None
    def shutdown(self,wait=True):
        if self.holds_port:
            ok,msg=self.disconnect()
            if not ok:raise RuntimeError(msg)
        self.pool.shutdown(wait=wait)
