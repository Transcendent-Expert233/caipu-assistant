"""ESP301 NI-VISA/GPIB transport; imported only on explicit device operations."""
import re, struct, threading
QUERIES={"ID?","SN?","MO?","MD?","TP?","TV","SL?","SR?","SU?","ZH?","ZS?","ZA?"}
def hx(x):
    if not re.fullmatch(r'[0-9a-fA-F]{1,8}[Hh]?',x.strip()): raise ValueError("非法十六进制状态: "+x)
    return int(x.strip().rstrip('Hh'),16)

def bit(x,k): return bool(x & (1<<k))

def address(s):
    m=re.fullmatch(r'GPIB(\d*)::(\d+)::INSTR',str(s).strip(),re.I)
    if not m or int(m[2])>30:raise ValueError("请输入 GPIB板号::主地址(0–30)::INSTR")
    return f"GPIB{int(m[1] or 0)}::{int(m[2])}::INSTR"

class Visa:
    real=True
    def __init__(self,resource,axis,event):
        self.resource=address(resource); self.axis=axis; self.event=event
        self.rm=self.handle=None; self.lib=None; self.owner=threading.get_ident()
    def check(self):
        if threading.get_ident()!=self.owner: raise RuntimeError("禁止跨线程占用 VISA")
    @staticmethod
    def manager():
        if struct.calcsize("P")!=8: raise RuntimeError("要求 64 位系统 VISA")
        import pyvisa
        return pyvisa.ResourceManager("@ivi")
    @classmethod
    def resources(cls):
        rm=cls.manager()
        try: return list(rm.list_resources('GPIB?*::INSTR'))
        finally: rm.close()
    def open(self):
        self.check()
        import pyvisa
        self.rm=self.manager(); self.lib=self.rm.visalib
        self.event("VISA",library=str(self.lib.library_path),version=pyvisa.__version__,backend="@ivi")
        self.handle,st=self.rm.open_bare_resource(self.resource,open_timeout=3000); self.success(st)
        a=pyvisa.constants.ResourceAttribute
        for k,v in [(a.timeout_value,700),(a.send_end_enabled,True),(a.termchar,10),(a.termchar_enabled,True)]:
            self.success(self.lib.set_attribute(self.handle,k,v))
    @staticmethod
    def success(st):
        if int(st)!=0: raise IOError("VISA status="+str(st))
    def xfer(self,cmd,query):
        self.check()
        allowed=(cmd in ("PH","TE?") or cmd in {str(self.axis)+k for k in QUERIES}) if query else (cmd==str(self.axis)+"ST" or re.fullmatch(str(self.axis)+r"PA[+-]?(?:\d+(?:\.\d*)?|\.\d+)",cmd))
        if not allowed:raise ValueError("不允许的 ESP301 传输命令")
        from pyvisa.constants import StatusCode as S
        payload=(cmd+'\r').encode('ascii')
        
        if not query and "PA" in cmd and getattr(self,"cancel",None) and self.cancel.is_set():raise InterruptedError("STOP，PA 尚未提交")
        n,st=self.lib.write(self.handle,payload)
        self.success(st)
        if n!=len(payload): raise IOError("VISA 部分写入；可能已经执行，禁止重发")
        if not query: return ""
        return self.read_response()

    def read_response(self):
        self.check()
        from pyvisa.constants import StatusCode as S
        raw,st=self.lib.read(self.handle,4096)
        
        if st not in (S.success,S.success_termination_character_read) or len(raw)>=4096: raise IOError("VISA 响应截断或状态异常")
        r=raw.rstrip(b'\r\n')
        if not r or b'\r' in r or b'\n' in r: raise IOError("空响应或多行响应")
        return r.decode('ascii').strip()
    def close(self):
        self.check()
        # Preserve handles on failed close; safe exit may explicitly retry.
        if self.handle is not None:
            st=self.lib.close(self.handle)
            if st is not None:self.success(st)
            self.handle=None
        if self.rm is not None:
            self.rm.close();self.rm=None
