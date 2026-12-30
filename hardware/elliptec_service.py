"""Fail-closed stage state. All I/O is called from device/scan worker threads."""
import threading
from hardware.elliptec_controller import ElliptecController, ElliptecError


class ElliptecService:
    is_elliptec = True

    def __init__(self, controller=None):
        self.controller = controller or ElliptecController()
        self._io_lock = threading.Lock()
        self.is_moving = False
        self.fault = ""
        self.last_identity = None
        self.generation = 0
        self._release_handle = None

    @property
    def is_connected(self):
        return self.last_identity is not None and self.controller.identity == self.last_identity

    @property
    def holds_port(self):
        return self.controller.io is not None

    @property
    def serial_number(self):
        return self.controller.identity.serial if self.is_connected else ""

    @property
    def actual_raw_angle(self):
        return self.controller.last_raw

    def verify_connection(self):
        return (self.is_connected and not self.fault, self.fault or ("ELL14K 已连接" if self.is_connected else "ELL14K 未连接"))

    def _run(self, func, *a, **kw):
        if not self._io_lock.acquire(False):
            raise ElliptecError("串口正在使用，不排队或抢占。")
        try:
            return func(*a, **kw)
        finally:
            self._io_lock.release()

    def list_ports(self):
        return self._run(self.controller.ports)

    def discover(self, address):
        def scan():
            if self.holds_port or self.fault:
                raise ElliptecError("已有连接或待恢复故障，不探测端口。")
            found, notices = [], []
            for port in self.controller.ports(suitable=True):
                try:
                    found.append(self.controller.open(port, address))
                except Exception as exc:
                    notices.append(f"{port}: {exc}")
                finally:
                    try:
                        self.controller.close()
                    except Exception as exc:
                        self.fault = f"{port} 探测串口未释放：{exc}。未建立正式连接。"
                        self.generation += 1
                        raise ElliptecError(self.fault) from exc
            return found, notices
        return self._run(scan)

    def connect(self, port, address, expected=""):
        def enter():
            if self.fault:
                raise ElliptecError("请检查供电及连接，在硬件页断开并确认原设备安全释放后再连接。")
            if self.holds_port:
                raise ElliptecError("端口已打开，不能抢占已有连接。")
            self.last_identity = None
            try:
                ident = self.controller.open(port,address,expected)
            except Exception as exc:
                if self.holds_port:
                    self.fault = f"验证未完成，串口未释放：{exc}。未建立正式连接。"
                    self.generation += 1
                raise
            self.last_identity = ident
            self.generation += 1
            return ident
        return self._run(enter)

    def disconnect(self):
        def leave():
            ident = self.last_identity
            handle = self.controller.io
            try:
                if ident is not None:
                    # After a failed close a driver can already have closed the
                    # handle. Only trust this after an authenticated release on
                    # that *same* object. Otherwise re-read the physical device.
                    closed_after_check = (handle is not None and handle is self._release_handle
                                          and getattr(handle, "is_open", None) is False)
                    if not closed_after_check:
                        self._release_handle = None
                        if handle is None or self.controller.identity != ident:
                            raise ElliptecError("原连接句柄或轴身份无法确认")
                        if self.controller.read_identity(ident.port) != ident:
                            raise ElliptecError("设备身份发生变化，不接受替换设备的停止状态")
                        self.controller.idle()
                        self.controller.position()
                        self.controller.idle()
                        if self.controller.read_identity(ident.port) != ident:
                            raise ElliptecError("确认静止期间设备身份发生变化")
                    self._release_handle = handle
                # An unselected discovery handle has never commanded motion.
                self.controller.close()
            except Exception as exc:
                self.fault = str(exc)
                self.generation += 1
                return False, f"无法确认原设备静止或释放端口：{exc}。请检查供电及连接后重试断开。"
            self.last_identity = self._release_handle = None
            self.fault = ""
            self.generation += 1
            return True,"ELL14K 串口已关闭"
        try:
            return self._run(leave)
        except ElliptecError as exc:
            return False,str(exc)

    def _operate(self, fn, *args):
        def act():
            if not self.is_connected or self.fault:
                raise ElliptecError(self.fault or "未连接 ELL14K")
            self.is_moving = True
            try:
                return fn(*args)
            except InterruptedError:
                raise
            except Exception as exc:
                self.fault = str(exc)
                self.generation += 1
                raise
            finally:
                self.is_moving = False
        return self._run(act)

    def home(self, timeout_seconds=120, *, stop=None):
        try:
            self._operate(self.controller.home, timeout_seconds, stop)
            return True,"ELL14K 归位完成，实测位置已核验。"
        except Exception as exc:
            return False,str(exc)

    def move_to(self, angle_deg, timeout_seconds=120, *, stop=None):
        try:
            self._operate(self.controller.move, angle_deg, timeout_seconds, stop)
            return True,"ELL14K 已按最短路径到位，实测位置已核验。"
        except Exception as exc:
            return False,str(exc)

    def get_position(self):
        return self._operate(self.controller.position) % 360

    def read_at(self,target):
        return self._operate(self.controller.verify_position,target)

    def release_probe_port(self):
        """No selection/no motion: only close an abandoned discovery handle."""
        def close_probe():
            if self.last_identity is not None or not self.fault or not self.holds_port:
                raise ElliptecError("没有待释放的未选设备探测串口。")
            try:
                self.controller.close()
            except Exception as exc:
                self.fault=f"未选设备的串口仍未释放：{exc}"
                raise ElliptecError(self.fault) from exc
            self.fault=""
            self.generation+=1
        return self._run(close_probe)

    def stop_motion(self, timeout_seconds=None):
        return True,"已请求停止，等待在途有界运动返回；软件 STOP 不是物理急停。"

    def shutdown(self, wait=True):
        if self.holds_port:
            ok,msg = self.disconnect()
            if not ok:
                raise ElliptecError(msg)
