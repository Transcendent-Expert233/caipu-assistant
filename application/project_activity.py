"""Separate raw-project structural operations from offline scientific result writes."""
from collections import Counter
from contextlib import contextmanager
from functools import wraps
from threading import RLock
from infrastructure.project.files import ProjectError
from infrastructure.project.spectrum_files import pending_publications

_lock=RLock()
_structural=Counter()

def _running(data):
    return data._repository.connection.execute(
        "SELECT 1 FROM acquisition_tasks WHERE status='running' AND mode IN ('numbered','waveplate','waveplate_ell14') LIMIT 1").fetchone() is not None

@contextmanager
def structure(data):
    key=data.context.root
    with _lock:
        if pending_publications(key): raise ProjectError("采集文件尚未确认收尾，请等待或重新打开项目恢复。")
        if _running(data): raise ProjectError("采集尚未结束，不能修改项目结构或原始数据。")
        _structural[key]+=1
    try: yield
    finally:
        with _lock:
            _structural[key]-=1
            if not _structural[key]: del _structural[key]

def structural(func):
    @wraps(func)
    def wrapped(self,*args,**kwargs):
        with structure(self.data): return func(self,*args,**kwargs)
    return wrapped

def starting_capture(func):
    @wraps(func)
    def wrapped(self,*args,**kwargs):
        # Serialize only this short registration against structural admission.
        with _lock:
            if _structural.get(self.root) or _running(self.data) or pending_publications(self.root):
                raise ProjectError("项目结构正在变更或已有采集任务，不能同时开始另一项采集。")
            return func(self,*args,**kwargs)
    return wrapped
