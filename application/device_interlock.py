"""One non-queued owner across LightField, Kinesis and Elliptec operations."""
from contextlib import contextmanager
from threading import Lock, local
from infrastructure.project.files import ProjectError


class Interlock:
    def __init__(self, unsafe=lambda: "", stage_unsafe=lambda:""):
        self.lock = Lock()
        self.local = local()
        self.current = None
        self.unsafe = unsafe
        self.stage_unsafe=stage_unsafe

    @property
    def busy(self):
        with self.lock:
            return self.current is not None

    def reserve(self, purpose):
        with self.lock:
            if self.current is not None:
                raise ProjectError("另一项采集、设备操作或恢复尚未完成。")
            if self.unsafe() and purpose not in {"elliptec.disconnect","elliptec.release_probe_port","elliptec.shutdown"}:
                raise ProjectError("ELL14K 状态未核实，请检查供电及连接，并在硬件页安全断开。")
            if self.stage_unsafe() and purpose not in {"esp301.recover","esp301.stop_selected","elliptec.disconnect","elliptec.release_probe_port","elliptec.shutdown"}:
                raise ProjectError(str(self.stage_unsafe()))
            self.current = object()
            return self.current

    def release(self, token):
        with self.lock:
            if self.current is token:
                self.current = None

    @contextmanager
    def authorize(self, token):
        with self.lock:
            if self.current is not token or token is None:
                raise ProjectError("硬件任务授权已失效。")
        previous = getattr(self.local, "token", None)
        self.local.token = token
        try:
            yield
        finally:
            self.local.token = previous

    @contextmanager
    def operation(self, purpose, *, allow_current=True):
        token = getattr(self.local, "token", None)
        if token is not None and allow_current:
            with self.lock:
                if self.current is not token:
                    raise ProjectError("设备任务已结束。")
            yield
        else:
            token = self.reserve(purpose)
            try:
                with self.authorize(token):
                    yield
            finally:
                self.release(token)


class GuardedDevice:
    """STOP is intentionally out-of-band. All other public I/O is exclusive."""
    def __init__(self, service, gate, name):
        self.service, self.gate, self.name = service, gate, name

    def idle_position_read(self, session):
        if self.name != "esp301": raise AttributeError("idle_position_read")
        if self.gate.busy: return None
        return self.service.request_idle_read(session, lambda: self.gate.busy)

    def __getattr__(self, key):
        value = getattr(self.service, key)
        if not callable(value) or key in {"stop_motion","stop_acquisition"}:
            return value
        def invoke(*args, **kwargs):
            with self.gate.operation(self.name+"."+key, allow_current=key != "shutdown"):
                return value(*args, **kwargs)
        return invoke
