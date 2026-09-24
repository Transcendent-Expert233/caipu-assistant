# -*- coding: utf-8 -*-

"""Thorlabs Kinesis KCube DC Servo 波片架控制器。"""

from __future__ import annotations

import sys
import threading
import time
from pathlib import Path


class KinesisController:
    REQUIRED_DLLS = [
        "Thorlabs.MotionControl.DeviceManagerCLI.dll",
        "Thorlabs.MotionControl.GenericMotorCLI.dll",
        "Thorlabs.MotionControl.KCube.DCServoCLI.dll",
    ]

    def __init__(self, serial_number=""):
        self.root_path = None
        self.serial_number = str(serial_number or "").strip()
        self.device = None
        self.is_connected = False

        self._DeviceManagerCLI = None
        self._KCubeDCServo = None
        self._last_connection_error = ""

        self._state_lock = threading.RLock()
        self._motion_running = False
        self._stop_requested = False

    @property
    def is_moving(self):
        with self._state_lock:
            return bool(self._motion_running)

    @property
    def stop_requested(self):
        with self._state_lock:
            return bool(self._stop_requested)

    def _clear_runtime_state(self):
        self.device = None
        self.is_connected = False
        with self._state_lock:
            self._motion_running = False
            self._stop_requested = False

    def _invalidate_connection(self, reason=""):
        """把已失效的 .NET 设备对象清除，允许后续重新连接。"""

        old_device = self.device
        self._last_connection_error = str(reason or "")

        if old_device is not None:
            try:
                old_device.StopPolling()
            except Exception:
                pass
            try:
                old_device.Disconnect(True)
            except Exception:
                try:
                    old_device.Disconnect()
                except Exception:
                    pass

        self._clear_runtime_state()

    def set_serial_number(self, serial_number):
        serial_number = str(serial_number or "").strip()
        if not serial_number:
            return False, "Kinesis 序列号不能为空"

        if self.is_connected:
            ok, _ = self.check_connection()
            if ok:
                if serial_number == self.serial_number:
                    return True, f"Kinesis 序列号保持不变：{serial_number}"
                return False, "Kinesis 已连接，不能在连接状态下修改序列号"

        self.serial_number = serial_number
        return True, f"Kinesis 序列号已设置为：{serial_number}"

    def validate_installation(self, kinesis_root):
        root = Path(kinesis_root)

        if not root.exists():
            return False, f"Kinesis 路径不存在：{root}"

        missing = [
            dll_name
            for dll_name in self.REQUIRED_DLLS
            if not (root / dll_name).exists()
        ]

        if missing:
            return False, "Kinesis 路径存在，但缺少关键 DLL：" + ", ".join(missing)

        return True, "Kinesis 路径检查通过"

    def _load_api(self, root):
        try:
            import clr
        except Exception as exc:
            return (
                False,
                "无法导入 pythonnet 的 clr 模块。请先运行：pip install pythonnet。"
                f"原始错误：{type(exc).__name__}: {exc}",
            )

        root_str = str(root)
        if root_str not in sys.path:
            sys.path.append(root_str)

        try:
            clr.AddReference("Thorlabs.MotionControl.DeviceManagerCLI")
            clr.AddReference("Thorlabs.MotionControl.GenericMotorCLI")
            clr.AddReference("Thorlabs.MotionControl.KCube.DCServoCLI")

            from Thorlabs.MotionControl.DeviceManagerCLI import DeviceManagerCLI
            from Thorlabs.MotionControl.KCube.DCServoCLI import KCubeDCServo

            self._DeviceManagerCLI = DeviceManagerCLI
            self._KCubeDCServo = KCubeDCServo
            return True, "Kinesis API 已加载"
        except Exception as exc:
            return False, f"加载 Kinesis .NET API 失败：{type(exc).__name__}: {exc}"

    @staticmethod
    def _device_list_to_strings(device_list):
        if device_list is None:
            return []
        try:
            return [str(value).strip() for value in device_list]
        except Exception:
            try:
                count = int(device_list.Count)
                return [str(device_list[index]).strip() for index in range(count)]
            except Exception:
                return []

    def _get_device_serials(self):
        if self._DeviceManagerCLI is None:
            raise RuntimeError("Kinesis DeviceManagerCLI 尚未加载")

        self._DeviceManagerCLI.BuildDeviceList()
        errors = []
        candidates = [()]

        device_prefix = getattr(self._KCubeDCServo, "DevicePrefix", None)
        if device_prefix is not None:
            candidates.append((device_prefix,))

        serial_prefix = self.serial_number[:2]
        if serial_prefix:
            candidates.append((serial_prefix,))

        for args in candidates:
            try:
                device_list = self._DeviceManagerCLI.GetDeviceList(*args)
                serials = self._device_list_to_strings(device_list)
                if serials or not args:
                    return serials
            except Exception as exc:
                errors.append(f"GetDeviceList{args}: {type(exc).__name__}: {exc}")

        detail = "；".join(errors[-2:]) if errors else "没有可用的 GetDeviceList 重载"
        raise RuntimeError(detail)

    def _serial_is_present(self):
        if self._DeviceManagerCLI is None:
            return False, "Kinesis DeviceManagerCLI 尚未加载"

        try:
            serials = self._get_device_serials()
            if self.serial_number not in serials:
                return (
                    False,
                    f"设备列表中未发现序列号 {self.serial_number}。"
                    "请检查控制器电源和 USB 连接。",
                )
            return True, "设备序列号仍在 Kinesis 设备列表中"
        except Exception as exc:
            return False, f"刷新 Kinesis 设备列表失败：{type(exc).__name__}: {exc}"

    @staticmethod
    def _read_bool_member(obj, member_name):
        if obj is None or not hasattr(obj, member_name):
            return None
        value = getattr(obj, member_name)
        if callable(value):
            value = value()
        return bool(value)

    def check_connection(self):
        """通过设备枚举、连接标志和实时位置读取验证控制器通信状态。"""

        if self.device is None or not self.is_connected:
            self._clear_runtime_state()
            return False, "Kinesis 当前未连接"

        ok, message = self._serial_is_present()
        if not ok:
            self._invalidate_connection(message)
            return False, message

        device = self.device
        try:
            connected_flag = self._read_bool_member(device, "IsConnected")
            if connected_flag is False:
                raise RuntimeError("Kinesis .NET 设备对象报告 IsConnected=False")

            # Position 读取执行一次真实设备访问，用于确认当前句柄仍然有效。
            position = float(str(device.Position))

            # 按当前 Kinesis API 实际提供的成员读取 Enable 状态。
            enabled = self._read_bool_member(device, "IsEnabled")
            if enabled is None:
                try:
                    enabled = self._read_bool_member(device.Status, "IsEnabled")
                except Exception:
                    enabled = None

            if enabled is False:
                try:
                    device.EnableDevice()
                    time.sleep(0.25)
                    enabled = self._read_bool_member(device, "IsEnabled")
                    if enabled is None:
                        enabled = self._read_bool_member(device.Status, "IsEnabled")
                except Exception as exc:
                    raise RuntimeError(f"设备未启用且重新启用失败：{exc}") from exc
                if enabled is False:
                    raise RuntimeError("设备已连接但未启用，无法执行运动")

            self.is_connected = True
            self._last_connection_error = ""
            return (
                True,
                f"Kinesis 连接有效，序列号：{self.serial_number}，"
                f"当前位置：{position:.3f}°",
            )
        except Exception as exc:
            message = (
                "Kinesis 连接已失效或控制器不可通信："
                f"{type(exc).__name__}: {exc}"
            )
            self._invalidate_connection(message)
            return False, message

    def connect(self, kinesis_root):
        if not self.serial_number:
            return False, "请先填写 Kinesis 控制器序列号"

        ok, message = self.validate_installation(kinesis_root)
        if not ok:
            return False, message

        root = Path(kinesis_root)

        ok, message = self._load_api(root)
        if not ok:
            return False, message

        if self.is_connected:
            ok, health_message = self.check_connection()
            if ok:
                return True, health_message
            # 连接状态检查完成后建立新的设备连接。

        try:
            device_list = self._get_device_serials()
            if self.serial_number not in device_list:
                self._clear_runtime_state()
                return (
                    False,
                    f"未发现 Kinesis 设备 {self.serial_number}。"
                    "请确认控制器已开机并连接 USB。",
                )

            device = self._KCubeDCServo.CreateKCubeDCServo(self.serial_number)
            device.Connect(self.serial_number)

            try:
                if not device.IsSettingsInitialized():
                    device.WaitForSettingsInitialized(10000)
            except Exception:
                pass

            device.StartPolling(250)
            time.sleep(0.5)
            device.EnableDevice()
            time.sleep(0.5)

            try:
                motor_config = device.LoadMotorConfiguration(self.serial_number)
                motor_config.DeviceSettingsName = "K10CR1"
                motor_config.UpdateCurrentConfiguration()
            except Exception:
                # 某些配置已由 Kinesis 软件保存，加载失败时设备仍可能正常工作。
                pass

            self.device = device
            self.root_path = root
            self.is_connected = True
            with self._state_lock:
                self._motion_running = False
                self._stop_requested = False

            # 连接建立后立即执行通信验证，确保当前设备句柄可用于运动控制。
            ok, health_message = self.check_connection()
            if not ok:
                return False, health_message

            return True, health_message

        except Exception as exc:
            self._invalidate_connection(
                f"Kinesis 连接失败：{type(exc).__name__}: {exc}"
            )
            return False, f"Kinesis 连接失败：{type(exc).__name__}: {exc}"

    def _require_device(self):
        ok, message = self.check_connection()
        if not ok or self.device is None:
            raise RuntimeError(message)
        return self.device

    @staticmethod
    def _to_decimal(angle_deg):
        from System import String, Decimal
        from System.Globalization import CultureInfo

        return Decimal.Parse(
            String(format(float(angle_deg), ".12g")),
            CultureInfo.InvariantCulture,
        )

    @staticmethod
    def _read_device_position(device):
        return float(str(device.Position))

    def _read_motion_status(self, device, member_name):
        try:
            status = device.Status
        except Exception:
            return None
        try:
            return self._read_bool_member(status, member_name)
        except Exception:
            return None

    def _send_stop_command(self, device):
        """向控制器发送停止命令，并返回实际采用的 Kinesis 方法。"""

        attempts = [
            ("StopImmediate()", lambda: device.StopImmediate()),
            ("Stop()", lambda: device.Stop()),
        ]

        try:
            from System import Int32

            attempts.extend(
                [
                    ("StopImmediate(Int32)", lambda: device.StopImmediate(Int32(5000))),
                    ("Stop(Int32)", lambda: device.Stop(Int32(5000))),
                ]
            )
        except Exception:
            pass

        errors = []
        for label, action in attempts:
            try:
                action()
                return True, label
            except AttributeError:
                continue
            except Exception as exc:
                errors.append(f"{label}: {type(exc).__name__}: {exc}")

        detail = "；".join(errors[-2:]) if errors else "未找到可用的停止方法"
        return False, detail

    def _wait_for_target_position(
        self,
        device,
        target_deg,
        timeout_seconds,
        tolerance_deg=0.02,
        poll_seconds=0.05,
    ):
        """等待非阻塞绝对移动完成，同时持续响应用户停止请求。"""

        target_deg = float(target_deg)
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        started_at = time.monotonic()
        last_position = None

        while True:
            if self.stop_requested:
                return False, "stopped", last_position

            try:
                last_position = self._read_device_position(device)
            except Exception as exc:
                return False, f"position_error:{type(exc).__name__}: {exc}", last_position

            if abs(last_position - target_deg) <= float(tolerance_deg):
                moving = self._read_motion_status(device, "IsMoving")
                if moving is not True:
                    return True, "reached", last_position

            now = time.monotonic()
            if now >= deadline:
                self._send_stop_command(device)
                return False, "timeout", last_position

            moving = self._read_motion_status(device, "IsMoving")
            if (
                moving is False
                and now - started_at >= 0.75
                and abs(last_position - target_deg) > float(tolerance_deg)
            ):
                return False, "ended_before_target", last_position

            time.sleep(min(float(poll_seconds), max(0.0, deadline - now)))

    def _wait_for_home_completion(
        self,
        device,
        timeout_seconds,
        poll_seconds=0.05,
    ):
        """等待非阻塞 Homing 完成，同时持续响应用户停止请求。"""

        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        started_at = time.monotonic()
        saw_homing = False

        while True:
            if self.stop_requested:
                return False, "stopped"

            is_homing = self._read_motion_status(device, "IsHoming")
            is_homed = self._read_motion_status(device, "IsHomed")
            if is_homing is True:
                saw_homing = True

            if is_homed is True and is_homing is not True:
                if saw_homing or time.monotonic() - started_at >= 0.5:
                    return True, "homed"

            now = time.monotonic()
            if now >= deadline:
                self._send_stop_command(device)
                return False, "timeout"

            if is_homing is False and is_homed is False and now - started_at >= 0.75:
                return False, "ended_without_home"

            time.sleep(min(float(poll_seconds), max(0.0, deadline - now)))

    def home(self, timeout_seconds=120.0):
        try:
            device = self._require_device()
        except Exception as exc:
            return False, f"Homing 前连接检查失败：{exc}"

        from System import Int32

        with self._state_lock:
            if self._motion_running:
                return False, "波片架正在运动，不能重复执行 Homing"
            self._motion_running = True
            self._stop_requested = False

        try:
            # timeout=0 只负责启动 Homing；完成、超时和用户停止由本控制器统一等待。
            device.Home(Int32(0))
            ok, reason = self._wait_for_home_completion(device, timeout_seconds)

            if reason == "stopped":
                return False, "Homing 已由用户停止"
            if reason == "timeout":
                return False, f"Homing 超过 {float(timeout_seconds):.1f} s，已停止波片架"
            if not ok:
                return False, "Homing 已结束，但控制器没有报告 Homing 完成"

            position = self._read_device_position(device)
            return True, f"Homing 完成，当前位置：{position:.3f}°"
        except Exception as exc:
            if self.stop_requested:
                return False, "Homing 已由用户停止"
            message = f"Homing 失败：{type(exc).__name__}: {exc}"
            self.check_connection()
            return False, message
        finally:
            with self._state_lock:
                self._motion_running = False

    def move_to(self, angle_deg, timeout_seconds=120.0):
        try:
            device = self._require_device()
        except Exception as exc:
            return False, f"移动前连接检查失败：{exc}"

        from System import Int32

        angle_deg = float(angle_deg)
        with self._state_lock:
            if self._motion_running:
                return False, "波片架正在运动，不能重复发送移动命令"
            self._motion_running = True
            self._stop_requested = False

        try:
            # timeout=0 只负责启动移动；位置到达、超时和用户停止由本控制器统一等待。
            device.MoveTo(self._to_decimal(angle_deg), Int32(0))
            ok, reason, actual = self._wait_for_target_position(
                device,
                angle_deg,
                timeout_seconds,
            )

            if reason == "stopped":
                return False, f"移动到 {angle_deg:.3f}° 的过程已由用户停止"
            if reason == "timeout":
                position_text = "" if actual is None else f"，停止位置约 {actual:.3f}°"
                return False, (
                    f"移动到 {angle_deg:.3f}° 超过 {float(timeout_seconds):.1f} s，"
                    f"已停止波片架{position_text}"
                )
            if reason == "ended_before_target":
                position_text = "未知" if actual is None else f"{actual:.3f}°"
                return False, (
                    f"波片架在到达 {angle_deg:.3f}° 前停止，当前位置：{position_text}"
                )
            if reason.startswith("position_error:"):
                return False, f"移动过程中读取波片架位置失败：{reason.split(':', 1)[1]}"
            if not ok:
                return False, f"移动到 {angle_deg:.3f}° 未完成"

            return True, (
                f"波片架已到达目标角度 {angle_deg:.3f}°，"
                f"实际位置 {float(actual):.3f}°"
            )
        except Exception as exc:
            if self.stop_requested:
                return False, f"移动到 {angle_deg:.3f}° 的过程已由用户停止"
            message = f"波片架移动失败：{type(exc).__name__}: {exc}"
            self.check_connection()
            return False, message
        finally:
            with self._state_lock:
                self._motion_running = False

    def get_position(self):
        device = self._require_device()
        try:
            return self._read_device_position(device)
        except Exception as exc:
            message = f"读取波片架位置失败：{type(exc).__name__}: {exc}"
            self._invalidate_connection(message)
            raise RuntimeError(message) from exc

    def stop_motion(self):
        """立即停止当前 Kinesis 运动，并通知正在等待的运动任务结束。"""

        with self._state_lock:
            self._stop_requested = True

        if self.device is None or not self.is_connected:
            return True, "Kinesis 当前未连接，无需停止运动"

        ok, detail = self._send_stop_command(self.device)
        if ok:
            return True, f"已向 Kinesis 发送停止命令：{detail}"

        if not self.is_moving:
            return True, "Kinesis 当前没有正在执行的运动"

        return False, f"无法停止 Kinesis 运动：{detail}"

    def disconnect(self, force=False):
        if self.device is None:
            self._clear_runtime_state()
            return True, "Kinesis 当前未连接，无需释放"

        if self.is_moving and not force:
            return False, "Kinesis 正在运动，不能直接释放。请先停止波片架。"

        messages = []
        device = self.device

        try:
            device.StopPolling()
            messages.append("Kinesis StopPolling 已执行")
        except Exception as exc:
            messages.append(
                f"Kinesis StopPolling 失败，已忽略：{type(exc).__name__}: {exc}"
            )

        try:
            device.Disconnect(True)
            messages.append("Kinesis 已断开连接")
        except Exception:
            try:
                device.Disconnect()
                messages.append("Kinesis 已断开连接")
            except Exception as exc:
                messages.append(
                    f"Kinesis Disconnect 失败，已忽略：{type(exc).__name__}: {exc}"
                )

        self._clear_runtime_state()
        return True, "；".join(messages)
