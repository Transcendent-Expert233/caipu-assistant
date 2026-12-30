"""Synchronous, bounded Elliptec transport. Only one service owns a port.
Use the reference scripts' ho0 and relative mr; never infer position from a target
or from thorlabs-elliptec 1.3.0's cached get_position().
"""
from dataclasses import dataclass
import math
import re
import threading
import time


class ElliptecError(RuntimeError):
    pass


def finite(value):
    value = float(value)
    if not math.isfinite(value):
        raise ElliptecError("角度不是有限数值。")
    return value


def shortest_delta(current, target):
    delta = (finite(target) % 360 - finite(current) % 360 + 180) % 360 - 180
    return 180.0 if abs(delta + 180) < 1e-9 else delta


@dataclass(frozen=True)
class Identity:
    port: str
    address: int
    model: str
    serial: str
    pulses: int


class ElliptecController:
    tolerance = 0.05

    def __init__(self, opener=None, ports=None):
        self.opener, self.enumerator = opener, ports
        self.io = self.identity = None
        self.last_raw = None

    def ports(self, suitable=False):
        if self.enumerator is None:
            try:
                from serial.tools.list_ports import comports
            except ImportError as exc:
                raise ElliptecError("未安装 pyserial，请安装硬件依赖后重试。") from exc
            rows = comports()
        else:
            rows = self.enumerator()
        # Descriptor hints rank candidates only. open() always verifies the protocol identity.
        ranked = {}
        for item in rows:
            port = str(getattr(item, "device", "") or "").upper()
            if not re.fullmatch(r"COM[1-9]\d*", port):
                continue
            desc = " ".join(str(getattr(item,k,"") or "") for k in
                            ("description","manufacturer","product","interface","hwid")).lower()
            rank = (0 if "elliptec" in desc or "ell14" in desc else
                    1 if getattr(item,"vid",None)==0x0403 or "vid:pid=0403:" in desc or
                    "vid_0403" in desc or "ftdi" in desc else 2)
            if not suitable or rank < 2:
                ranked[port] = min(rank, ranked.get(port,2))
        return sorted(ranked, key=lambda port:(ranked[port], int(port[3:])))

    def open(self, port, address, expected=""):
        if self.io is not None:
            raise ElliptecError("端口已打开，不能抢占已有连接。")
        port = str(port).strip().upper()
        if not re.fullmatch(r"COM[1-9]\d*", port) or not 0 <= int(address) <= 15:
            raise ElliptecError("请选择有效 COM 口及地址 0–15。")
        if self.opener is None:
            try:
                import serial
            except ImportError as exc:
                raise ElliptecError("缺少 pyserial，离线功能仍可使用。") from exc
            opener = serial.Serial
        else:
            opener = self.opener
        self.address = int(address)
        try:
            self.io = opener(port=port, baudrate=9600, timeout=.12, write_timeout=1)
            ident = self.read_identity(port)
            if expected and expected != ident.serial:
                raise ElliptecError("实际序列号与已选设备不符。")
            self.identity = ident
            return ident
        except Exception:
            self.close()
            raise

    def read_identity(self, port):
        """Read the identity through the current handle without opening or moving."""
        info = self.exchange("in", 2)
        if not re.fullmatch(r"IN[0-9A-Fa-f]{2}[A-Za-z0-9]{8}[0-9]{4}[0-9A-Fa-f]{16}", info):
            raise ElliptecError("仪器身份应答格式错误。")
        if int(info[2:4], 16) != 14:
            raise ElliptecError("实际响应型号不是 ELL14。")
        ident = Identity(port, self.address, "ELL14" + ("" if int(info[18:20],16)&128 else "/M"),
                         info[4:12], int(info[24:32],16))
        if int(info[20:24],16) != 360 or not ident.pulses :
            raise ElliptecError("行程、分辨率或实际序列号与已选设备不符。")
        return ident

    def close(self):
        # Keep the original handle and identity until the driver confirms close.
        if self.io is not None:
            self.io.close()
            if getattr(self.io, "is_open", False):
                raise ElliptecError("串口未关闭，请人工核查。")
        self.io = self.identity = self.last_raw = None

    def exchange(self, command, timeout, *, stop=None):
        if self.io is None:
            raise ElliptecError("ELL14K 未连接。")
        if stop is not None and stop.is_set():
            raise InterruptedError("已请求停止，未发出下一条运动命令。")
        wire = f"{self.address:X}{command}\r\n".encode("ascii")
        if self.io.write(wire) != len(wire):
            raise ElliptecError("串口写入不完整。")
        until = time.monotonic() + min(120, max(.01, float(timeout)))
        buf = bytearray()
        while time.monotonic() < until and len(buf) < 64:
            buf.extend(self.io.read(1))
            if buf.endswith(b"\r\n"):
                reply = buf[:-2].decode("ascii", "strict")
                if reply[:1] != f"{self.address:X}":
                    raise ElliptecError("串口响应地址不匹配。")
                return reply[1:]
        raise ElliptecError("等待完整仪器应答超时；运动是否结束尚不明确。")

    def position(self):
        reply = self.exchange("gp", 2)
        if not re.fullmatch(r"PO[0-9A-Fa-f]{8}", reply):
            raise ElliptecError(f"位置读取失败：{reply!r}")
        counts = int.from_bytes(bytes.fromhex(reply[2:]), "big", signed=True)
        self.last_raw = finite(counts * 360.0 / self.identity.pulses)
        return self.last_raw

    def idle(self):
        if self.exchange("gs", 2) != "GS00":
            raise ElliptecError("设备未报告空闲；不要发出运动命令，请人工检查。")

    def motion(self, cmd, target, timeout, stop=None):
        reply = self.exchange(cmd, timeout, stop=stop)
        if not (re.fullmatch(r"PO[0-9a-fA-F]{8}", reply) or reply == "GS00"):
            raise ElliptecError(f"运动未确认成功：{reply!r}")
        self.idle()
        self.verify_position(target)

    def verify_position(self, target):
        raw = self.position()
        if abs(shortest_delta(raw,target)) > self.tolerance:
            raise ElliptecError(f"实测 {raw:g}°，偏离目标 {target:g}° 超过容差 ±0.05°。")
        return raw

    def home(self, timeout, stop=None):
        self.idle()
        self.motion("ho0", 0, timeout, stop)

    def move(self, target, timeout, stop=None):
        self.idle()
        delta = shortest_delta(self.position(), target)
        if abs(delta) > 1e-6:
            counts = int(self.identity.pulses * delta / 360)
            self.motion(f"mr{counts & 0xffffffff:08X}", target, timeout, stop)
        else:
            self.verify_position(target)
