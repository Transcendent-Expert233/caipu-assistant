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
        self._DeviceConfiguration = None
        self._KCubeDCServo = None
        self._last_connection_error = ""

        self._state_lock = threading.RLock()
        self._motion_running = False
        self._motion_state = "IDLE"
        self._stop_requested = False
        # 连续逻辑角仅用于联动采谱中的跨圈路径跟踪。
        # 设备本身保持 Kinesis 当前的 RotationalRange / Quickest 设置，
        # 因而实际 Position 仍可能在 0°/360° 边界回绕。
        self._logical_position_deg = None
        self._rotation_mode = ""
        self._rotation_direction = ""

    @property
    def is_moving(self):
        with self._state_lock:
            return bool(self._motion_running)

    @property
    def stop_requested(self):
        with self._state_lock:
            return bool(self._stop_requested)

    @property
    def motion_state(self):
        with self._state_lock:
            return str(self._motion_state)

    def _set_motion_state(self, state):
        with self._state_lock:
            self._motion_state = str(state)

    def _clear_runtime_state(self):
        self.device = None
        self.is_connected = False
        with self._state_lock:
            self._motion_running = False
            self._motion_state = "IDLE"
            self._stop_requested = False
            self._logical_position_deg = None
            self._rotation_mode = ""
            self._rotation_direction = ""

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

            # Kinesis 官方 KDC101 Python 示例先从 DeviceManagerCLI 导入全部类型，
            # 其中 DeviceConfiguration 就来自该命名空间。显式导入可避免 import *
            # 对类型来源造成歧义。
            from Thorlabs.MotionControl.DeviceManagerCLI import (
                DeviceManagerCLI,
                DeviceConfiguration,
            )
            from Thorlabs.MotionControl.KCube.DCServoCLI import KCubeDCServo

            device_configuration_source = "DeviceManagerCLI"

            self._DeviceManagerCLI = DeviceManagerCLI
            self._DeviceConfiguration = DeviceConfiguration
            self._KCubeDCServo = KCubeDCServo
            return (
                True,
                "Kinesis API 已加载；DeviceConfiguration 来源："
                f"{device_configuration_source}",
            )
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
            return False, "请先填写电动波片架控制器的序列号。"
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

            configuration_message = ""
            try:
                # 保留 v1.0.3 已在实机验证可连接的 KDC101 + PRM1Z8 初始化方式。
                # v1.0.5 只读取并记录 RotationMode/RotationDirection，不主动
                # 把设备切换到 RotationalUnlimited 或其他旋转模式。
                use_file_settings = (
                    self._DeviceConfiguration
                    .DeviceSettingsUseOptionType
                    .UseFileSettings
                )
                motor_config = device.LoadMotorConfiguration(
                    self.serial_number,
                    use_file_settings,
                )
                motor_config.DeviceSettingsName = "PRMTZ8"
                motor_config.UpdateCurrentConfiguration()
                device.SetSettings(device.MotorDeviceSettings, True, False)

                rotation_mode, rotation_direction = self._read_rotation_summary(device)
                parts = ["波片架配置：PRMTZ8"]
                if rotation_mode:
                    parts.append(f"RotationMode={rotation_mode}")
                if rotation_direction:
                    parts.append(f"RotationDirection={rotation_direction}")
                parts.append("v1.0.5 不主动切换 RotationMode")
                configuration_message = "；".join(parts)
            except Exception as exc:
                # 配置加载失败时不伪装成其他型号；保留控制器已有配置，
                # 后续真实位置读取和运动命令仍会继续验证设备是否可用。
                rotation_mode, rotation_direction = self._read_rotation_summary(device)
                extra = []
                if rotation_mode:
                    extra.append(f"RotationMode={rotation_mode}")
                if rotation_direction:
                    extra.append(f"RotationDirection={rotation_direction}")
                suffix = "" if not extra else "；" + "；".join(extra)
                configuration_message = (
                    "PRMTZ8 配置加载未完成，当前保留控制器已有配置："
                    f"{type(exc).__name__}: {exc}{suffix}"
                )

            self.device = device
            self.root_path = root
            self.is_connected = True
            with self._state_lock:
                self._motion_running = False
                self._motion_state = "IDLE"
                self._stop_requested = False
                self._logical_position_deg = None

            # 连接建立后立即执行通信验证，确保当前设备句柄可用于运动控制。
            ok, health_message = self.check_connection()
            if not ok:
                return False, health_message

            if configuration_message:
                health_message = f"{health_message}；{configuration_message}"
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

    @staticmethod
    def _normalize_physical_angle(angle_deg):
        """把连续逻辑角映射到 Kinesis RotationalRange 的 0~360° 物理角。"""

        value = float(angle_deg) % 360.0
        # 避免浮点误差导致 360° 边界显示为极小非零数。
        if abs(value) < 1e-10 or abs(value - 360.0) < 1e-10:
            return 0.0
        return value

    @classmethod
    def _signed_circular_angle_delta(cls, actual_deg, target_deg):
        """返回从 target 到 actual 的最小有符号圆周角差，范围 [-180, 180)。"""

        actual = cls._normalize_physical_angle(actual_deg)
        target = cls._normalize_physical_angle(target_deg)
        return ((actual - target + 180.0) % 360.0) - 180.0

    @classmethod
    def _circular_angle_error(cls, actual_deg, target_deg):
        return abs(cls._signed_circular_angle_delta(actual_deg, target_deg))

    @staticmethod
    def _build_continuous_waypoints(start_logical_deg, target_logical_deg, max_step_deg=120.0):
        """为连续逻辑角生成小于 180° 的中间点，确保 Quickest 保持期望方向。"""

        start = float(start_logical_deg)
        target = float(target_logical_deg)
        delta = target - start
        max_step = min(179.0, max(1.0, abs(float(max_step_deg))))
        if abs(delta) <= 1e-12:
            return [target]

        import math

        count = max(1, int(math.ceil(abs(delta) / max_step)))
        return [start + delta * index / count for index in range(1, count + 1)]

    def _read_rotation_summary(self, device):
        mode = ""
        direction = ""
        try:
            rotation = device.MotorDeviceSettings.Rotation
            if hasattr(rotation, "RotationMode"):
                mode = str(rotation.RotationMode)
            if hasattr(rotation, "RotationDirection"):
                direction = str(rotation.RotationDirection)
        except Exception:
            pass
        self._rotation_mode = mode
        self._rotation_direction = direction
        return mode, direction

    def _read_motion_status(self, device, member_name):
        try:
            status = device.Status
        except Exception:
            return None
        try:
            return self._read_bool_member(status, member_name)
        except Exception:
            return None

    def _motion_snapshot(self, device, include_position=True):
        """读取一次运动状态快照；状态成员缺失时返回 None 而不是猜测。"""

        snapshot = {
            "is_moving": self._read_motion_status(device, "IsMoving"),
            "is_homing": self._read_motion_status(device, "IsHoming"),
            "is_homed": self._read_motion_status(device, "IsHomed"),
            "position": None,
        }
        if include_position:
            try:
                snapshot["position"] = self._read_device_position(device)
            except Exception:
                pass
        return snapshot

    @staticmethod
    def _snapshot_reports_active(snapshot):
        return bool(
            snapshot.get("is_moving") is True
            or snapshot.get("is_homing") is True
        )

    def _begin_motion(self, starting_state):
        with self._state_lock:
            if self._motion_running:
                return False
            self._motion_running = True
            self._motion_state = str(starting_state)
            self._stop_requested = False
            return True

    def _finish_motion(self, state="IDLE"):
        with self._state_lock:
            self._motion_running = False
            self._motion_state = str(state)

    def _send_stop_command(self, device):
        """向控制器发送停止命令，并返回实际采用的 Kinesis 方法。

        优先调用不带等待时间或 timeout=0 的形式，避免 STOP 本身再次因为
        阻塞等待而拖到运动命令的长超时。
        """

        attempts = [
            ("StopImmediate()", lambda: device.StopImmediate()),
            ("Stop()", lambda: device.Stop()),
        ]

        try:
            from System import Int32

            attempts.extend(
                [
                    ("StopImmediate(Int32(0))", lambda: device.StopImmediate(Int32(0))),
                    ("Stop(Int32(0))", lambda: device.Stop(Int32(0))),
                    # 仅作为旧版 Kinesis 重载兼容的最后兜底。
                    ("StopImmediate(Int32(5000))", lambda: device.StopImmediate(Int32(5000))),
                    ("Stop(Int32(5000))", lambda: device.Stop(Int32(5000))),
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

    def _wait_until_device_idle(
        self,
        device,
        timeout_seconds=8.0,
        poll_seconds=0.10,
        minimum_observation_seconds=0.50,
        stable_position_seconds=0.40,
        stable_position_tolerance_deg=0.01,
    ):
        """确认机械已经真实停止，而不是仅仅确认 STOP 命令已经发出。"""

        started_at = time.monotonic()
        deadline = started_at + max(0.5, float(timeout_seconds))
        last_position = None
        last_position_change_at = started_at
        idle_samples = 0
        final_position = None

        while True:
            now = time.monotonic()
            snapshot = self._motion_snapshot(device, include_position=True)
            final_position = snapshot.get("position")

            if final_position is not None:
                if (
                    last_position is None
                    or self._circular_angle_error(
                        float(final_position),
                        float(last_position),
                    ) > float(stable_position_tolerance_deg)
                ):
                    last_position_change_at = now
                last_position = float(final_position)

            active = self._snapshot_reports_active(snapshot)
            status_known = bool(
                snapshot.get("is_moving") is not None
                or snapshot.get("is_homing") is not None
            )
            position_stable = bool(
                last_position is not None
                and now - last_position_change_at >= float(stable_position_seconds)
            )
            observed_long_enough = bool(
                now - started_at >= float(minimum_observation_seconds)
            )

            if (
                not active
                and observed_long_enough
                and (status_known or position_stable)
                and (position_stable or final_position is None)
            ):
                idle_samples += 1
                if idle_samples >= 3:
                    return True, final_position
            else:
                idle_samples = 0

            if now >= deadline:
                return False, final_position

            time.sleep(min(float(poll_seconds), max(0.0, deadline - now)))

    def _ensure_stopped_before_return(self, device, stop_timeout_seconds=8.0):
        """异常/超时退出前尽量停止并确认设备已静止。"""

        self._set_motion_state("STOPPING")
        stop_ok, stop_detail = self._send_stop_command(device)
        idle_ok, final_position = self._wait_until_device_idle(
            device,
            timeout_seconds=stop_timeout_seconds,
        )
        return stop_ok, stop_detail, idle_ok, final_position

    def _wait_for_target_position(
        self,
        device,
        target_deg,
        timeout_seconds,
        tolerance_deg=0.02,
        poll_seconds=0.05,
        startup_grace_seconds=2.0,
        idle_confirm_seconds=0.80,
    ):
        """等待异步绝对移动完成，并以“状态转换 + 最终位置”作为判据。"""

        target_deg = float(target_deg)
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        started_at = time.monotonic()
        start_position = None
        last_position = None
        saw_activity = False
        idle_wrong_target_since = None
        reached_idle_samples = 0

        try:
            start_position = self._read_device_position(device)
        except Exception:
            pass

        while True:
            if self.stop_requested:
                self._set_motion_state("STOPPING")
                idle_ok, last_position = self._wait_until_device_idle(
                    device,
                    timeout_seconds=min(8.0, max(0.5, float(timeout_seconds))),
                )
                return (
                    False,
                    "stopped" if idle_ok else "stop_timeout",
                    last_position,
                )

            now = time.monotonic()
            snapshot = self._motion_snapshot(device, include_position=True)
            last_position = snapshot.get("position")
            moving = snapshot.get("is_moving")
            homing = snapshot.get("is_homing")

            position_changed = bool(
                start_position is not None
                and last_position is not None
                and self._circular_angle_error(
                    float(last_position),
                    float(start_position),
                ) > 0.01
            )
            if moving is True or homing is True or position_changed:
                saw_activity = True
                self._set_motion_state("MOVING")

            at_target = bool(
                last_position is not None
                and self._circular_angle_error(
                    float(last_position),
                    target_deg,
                ) <= float(tolerance_deg)
            )
            reports_idle = bool(moving is not True and homing is not True)

            if at_target and reports_idle:
                reached_idle_samples += 1
                if reached_idle_samples >= 2:
                    return True, "reached", last_position
            else:
                reached_idle_samples = 0

            if now >= deadline:
                _, _, idle_ok, last_position = self._ensure_stopped_before_return(device)
                return False, "timeout" if idle_ok else "timeout_stop_failed", last_position

            if reports_idle and not at_target:
                if now - started_at < float(startup_grace_seconds):
                    idle_wrong_target_since = None
                else:
                    if idle_wrong_target_since is None:
                        idle_wrong_target_since = now
                    elif now - idle_wrong_target_since >= float(idle_confirm_seconds):
                        _, _, idle_ok, last_position = self._ensure_stopped_before_return(device)
                        if not idle_ok:
                            return False, "idle_confirmation_failed", last_position
                        if saw_activity:
                            return False, "ended_before_target", last_position
                        return False, "move_not_started", last_position
            else:
                idle_wrong_target_since = None

            time.sleep(min(float(poll_seconds), max(0.0, deadline - now)))

    def _wait_for_home_completion(
        self,
        device,
        timeout_seconds,
        poll_seconds=0.05,
        startup_grace_seconds=2.0,
        idle_confirm_seconds=0.80,
    ):
        """等待异步 Homing 完成，并避免命令刚发出时的 polling 瞬态误判。"""

        deadline = time.monotonic() + max(0.1, float(timeout_seconds))
        started_at = time.monotonic()
        start_position = None
        last_position = None
        saw_activity = False
        idle_not_homed_since = None
        homed_idle_samples = 0

        try:
            start_position = self._read_device_position(device)
        except Exception:
            pass

        while True:
            if self.stop_requested:
                self._set_motion_state("STOPPING")
                idle_ok, last_position = self._wait_until_device_idle(
                    device,
                    timeout_seconds=min(8.0, max(0.5, float(timeout_seconds))),
                )
                return False, "stopped" if idle_ok else "stop_timeout"

            now = time.monotonic()
            snapshot = self._motion_snapshot(device, include_position=True)
            last_position = snapshot.get("position")
            is_homing = snapshot.get("is_homing")
            is_moving = snapshot.get("is_moving")
            is_homed = snapshot.get("is_homed")

            position_changed = bool(
                start_position is not None
                and last_position is not None
                and self._circular_angle_error(
                    float(last_position),
                    float(start_position),
                ) > 0.01
            )
            if is_homing is True or is_moving is True or position_changed:
                saw_activity = True
                self._set_motion_state("HOMING")

            reports_idle = bool(is_homing is not True and is_moving is not True)
            # 如果调用 Home 时设备原本已经 Homed，IsHomed 可能在新运动真正
            # 开始前短暂保持 True。因此未观察到运动时，至少等待启动宽限期。
            if is_homed is True and reports_idle:
                if saw_activity or now - started_at >= float(startup_grace_seconds):
                    homed_idle_samples += 1
                    if homed_idle_samples >= 2:
                        return True, "homed"
                else:
                    homed_idle_samples = 0
            else:
                homed_idle_samples = 0

            if now >= deadline:
                _, _, idle_ok, _ = self._ensure_stopped_before_return(device)
                return False, "timeout" if idle_ok else "timeout_stop_failed"

            if reports_idle and is_homed is False:
                if now - started_at < float(startup_grace_seconds):
                    idle_not_homed_since = None
                else:
                    if idle_not_homed_since is None:
                        idle_not_homed_since = now
                    elif now - idle_not_homed_since >= float(idle_confirm_seconds):
                        _, _, idle_ok, _ = self._ensure_stopped_before_return(device)
                        if not idle_ok:
                            return False, "idle_confirmation_failed"
                        if saw_activity:
                            return False, "ended_without_home"
                        return False, "home_not_started"
            else:
                idle_not_homed_since = None

            time.sleep(min(float(poll_seconds), max(0.0, deadline - now)))

    def _physical_motion_guard(self, device):
        """发送新运动命令前检查控制器是否仍报告正在运动。"""

        snapshot = self._motion_snapshot(device, include_position=False)
        if snapshot.get("is_homing") is True:
            return False, "控制器仍报告波片架正在 Homing，请等待其停止后再执行新动作"
        if snapshot.get("is_moving") is True:
            return False, "控制器仍报告波片架正在运动，请等待其停止后再执行新动作"
        return True, "Kinesis 当前未报告活动运动"

    @staticmethod
    def _is_device_moving_exception(exc):
        text = f"{type(exc).__name__}: {exc}".lower()
        return "devicemovingexception" in text or "already moving" in text

    def _recover_from_unexpected_active_motion(self, device):
        """命令被 Kinesis 以“already moving”拒绝时，停止遗留运动并确认静止。"""

        stop_ok, stop_detail, idle_ok, final_position = self._ensure_stopped_before_return(
            device,
            stop_timeout_seconds=8.0,
        )
        return stop_ok, stop_detail, idle_ok, final_position

    def _execute_async_physical_move(
        self,
        device,
        physical_target_deg,
        timeout_seconds,
        tolerance_deg=0.02,
    ):
        """执行一次 RotationalRange 物理角移动，并用圆周角误差判断到位。"""

        from System import Int32

        physical_target_deg = self._normalize_physical_angle(physical_target_deg)
        try:
            current_position = self._read_device_position(device)
            if self._circular_angle_error(
                current_position,
                physical_target_deg,
            ) <= float(tolerance_deg):
                return True, "reached", current_position
        except Exception:
            pass

        device.MoveTo(self._to_decimal(physical_target_deg), Int32(0))
        return self._wait_for_target_position(
            device,
            physical_target_deg,
            timeout_seconds,
            tolerance_deg=tolerance_deg,
        )

    def home(self, timeout_seconds=120.0):
        with self._state_lock:
            # Homing 会重新建立连续逻辑角的 0° 参考。运动完成前先清空旧参考。
            self._logical_position_deg = None

        try:
            device = self._require_device()
        except Exception as exc:
            return False, f"Homing 前连接检查失败：{exc}"

        guard_ok, guard_message = self._physical_motion_guard(device)
        if not guard_ok:
            return False, guard_message

        from System import Int32

        if not self._begin_motion("HOMING_STARTING"):
            return False, "波片架正在运动，不能重复执行 Homing"

        final_state = "IDLE"
        try:
            # timeout=0 只负责启动 Homing；完成、超时和 STOP 均由状态机处理。
            device.Home(Int32(0))
            ok, reason = self._wait_for_home_completion(device, timeout_seconds)

            if reason == "stopped":
                return False, "Homing 已由用户停止，波片架已确认停止"
            if reason == "stop_timeout":
                final_state = "ERROR"
                return False, "Homing 已收到停止请求，但未能在等待时间内确认波片架停止"
            if reason == "timeout":
                return False, f"Homing 超过 {float(timeout_seconds):.1f} s，已停止波片架"
            if reason == "timeout_stop_failed":
                final_state = "ERROR"
                return False, (
                    f"Homing 超过 {float(timeout_seconds):.1f} s，"
                    "已发送停止命令，但未能确认波片架已经停止"
                )
            if reason == "home_not_started":
                return False, "Homing 命令发出后未观察到有效运动，已停止并确认波片架静止"
            if reason == "ended_without_home":
                return False, "Homing 运动已结束，但控制器仍未报告 IsHomed=True"
            if reason == "idle_confirmation_failed":
                final_state = "ERROR"
                return False, "Homing 状态异常，已尝试停止，但无法确认波片架已经静止"
            if not ok:
                return False, "Homing 未完成"

            position = self._read_device_position(device)
            with self._state_lock:
                self._logical_position_deg = 0.0
            return True, f"Homing 完成，连续逻辑角参考已设为 0°，当前位置：{position:.3f}°"
        except Exception as exc:
            if self.stop_requested:
                idle_ok, _ = self._wait_until_device_idle(device, timeout_seconds=8.0)
                if not idle_ok:
                    final_state = "ERROR"
                return False, (
                    "Homing 已由用户停止"
                    + ("，波片架已确认停止" if idle_ok else "，但未能确认波片架停止")
                )
            if self._is_device_moving_exception(exc):
                _, stop_detail, idle_ok, _ = self._recover_from_unexpected_active_motion(
                    device
                )
                if not idle_ok:
                    final_state = "ERROR"
                    return False, (
                        "Homing 未启动：Kinesis 报告设备已有运动。"
                        f"已尝试停止（{stop_detail}），但未能确认波片架静止。"
                    )
                return False, (
                    "Homing 未启动：Kinesis 报告设备已有运动。"
                    "程序已停止该遗留运动并确认波片架静止，请重新执行 Homing。"
                )
            message = f"Homing 失败：{type(exc).__name__}: {exc}"
            self.check_connection()
            return False, message
        finally:
            self._finish_motion(final_state)

    def move_to(
        self,
        angle_deg,
        timeout_seconds=120.0,
        preserve_logical_path=False,
    ):
        """移动波片架。

        preserve_logical_path=False：手动移动，按 Kinesis 当前 Quickest 策略移动到
        等效物理角。

        preserve_logical_path=True：联动采谱使用。Homing 后把输入角度视为连续
        逻辑机械角；若跨越 360° 或单次逻辑跨度较大，会拆成 <180° 的中间点，
        使 RotationalRange + Quickest 仍能按连续逻辑方向跨圈。
        """

        try:
            device = self._require_device()
        except Exception as exc:
            return False, f"移动前连接检查失败：{exc}"

        angle_deg = float(angle_deg)
        physical_target_deg = self._normalize_physical_angle(angle_deg)

        guard_ok, guard_message = self._physical_motion_guard(device)
        if not guard_ok:
            return False, guard_message

        # 联动连续角依赖 Homing 建立 0° 参考。若参考丢失（例如 STOP、外部移动），
        # 则以当前物理角重新建立基准，但会在返回信息中明确提示。
        reference_reset = False
        if preserve_logical_path:
            try:
                current_position = self._read_device_position(device)
            except Exception as exc:
                return False, f"读取移动前位置失败：{type(exc).__name__}: {exc}"

            with self._state_lock:
                logical_start = self._logical_position_deg

            if logical_start is None:
                logical_start = self._normalize_physical_angle(current_position)
                reference_reset = True
            else:
                expected_physical = self._normalize_physical_angle(logical_start)
                if self._circular_angle_error(
                    current_position,
                    expected_physical,
                ) > 0.20:
                    # 说明设备可能被外部程序移动过，旧逻辑圈数已经不可靠。
                    logical_start = self._normalize_physical_angle(current_position)
                    reference_reset = True

            waypoints = self._build_continuous_waypoints(
                logical_start,
                angle_deg,
                max_step_deg=120.0,
            )
        else:
            waypoints = [angle_deg]
            with self._state_lock:
                # 手动 Quickest 移动不承诺连续圈数，因此不延续联动逻辑角。
                self._logical_position_deg = None

        if not self._begin_motion("MOVING_STARTING"):
            return False, "波片架正在运动，不能重复发送移动命令"

        final_state = "IDLE"
        actual = None
        completed_waypoints = 0
        deadline = time.monotonic() + max(0.1, float(timeout_seconds))

        try:
            for logical_waypoint in waypoints:
                if self.stop_requested:
                    with self._state_lock:
                        self._logical_position_deg = None
                    idle_ok, actual = self._wait_until_device_idle(
                        device,
                        timeout_seconds=min(8.0, max(0.5, float(timeout_seconds))),
                    )
                    if not idle_ok:
                        final_state = "ERROR"
                    return False, (
                        f"移动到 {angle_deg:.3f}° 的过程已由用户停止"
                        + ("，波片架已确认停止" if idle_ok else "，但未能确认波片架停止")
                    )

                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    with self._state_lock:
                        self._logical_position_deg = None
                    _, _, idle_ok, actual = self._ensure_stopped_before_return(device)
                    if not idle_ok:
                        final_state = "ERROR"
                        return False, (
                            f"移动到 {angle_deg:.3f}° 超过 {float(timeout_seconds):.1f} s，"
                            "已发送停止命令，但未能确认波片架已经停止"
                        )
                    return False, (
                        f"移动到 {angle_deg:.3f}° 超过 {float(timeout_seconds):.1f} s，"
                        "已停止波片架"
                    )

                physical_waypoint = self._normalize_physical_angle(logical_waypoint)
                self._set_motion_state("MOVING_STARTING")
                ok, reason, actual = self._execute_async_physical_move(
                    device,
                    physical_waypoint,
                    remaining,
                )

                if not ok:
                    with self._state_lock:
                        self._logical_position_deg = None

                    if reason == "stopped":
                        return False, (
                            f"移动到 {angle_deg:.3f}° 的过程已由用户停止，"
                            "波片架已确认停止"
                        )
                    if reason == "stop_timeout":
                        final_state = "ERROR"
                        return False, (
                            f"移动到 {angle_deg:.3f}° 已收到停止请求，"
                            "但未能在等待时间内确认波片架停止"
                        )
                    if reason == "timeout":
                        position_text = "" if actual is None else f"，停止位置约 {actual:.3f}°"
                        return False, (
                            f"移动到 {angle_deg:.3f}° 超过 {float(timeout_seconds):.1f} s，"
                            f"已停止波片架{position_text}"
                        )
                    if reason == "timeout_stop_failed":
                        final_state = "ERROR"
                        return False, (
                            f"移动到 {angle_deg:.3f}° 超过 {float(timeout_seconds):.1f} s，"
                            "已发送停止命令，但未能确认波片架已经停止"
                        )
                    if reason == "move_not_started":
                        position_text = "未知" if actual is None else f"{actual:.3f}°"
                        return False, (
                            f"移动命令发出后未观察到有效运动；当前位置：{position_text}。"
                            "已停止并确认波片架静止"
                        )
                    if reason == "ended_before_target":
                        position_text = "未知" if actual is None else f"{actual:.3f}°"
                        return False, (
                            f"波片架在到达逻辑角 {angle_deg:.3f}° 的等效物理位置前停止，"
                            f"当前位置：{position_text}"
                        )
                    if reason == "idle_confirmation_failed":
                        final_state = "ERROR"
                        return False, "移动状态异常，已尝试停止，但无法确认波片架已经静止"
                    return False, f"移动到 {angle_deg:.3f}° 未完成"

                completed_waypoints += 1
                if preserve_logical_path:
                    with self._state_lock:
                        self._logical_position_deg = float(logical_waypoint)

            if actual is None:
                actual = self._read_device_position(device)

            if preserve_logical_path:
                equivalent = self._normalize_physical_angle(angle_deg)
                prefix = (
                    "连续角参考曾丢失，本次已从当前物理角重新建立；"
                    if reference_reset
                    else ""
                )
                if abs(float(angle_deg) - equivalent) > 1e-9:
                    segment_text = (
                        f"，跨圈路径分 {completed_waypoints} 段执行"
                        if completed_waypoints > 1
                        else ""
                    )
                    return True, (
                        f"{prefix}波片架已到达连续逻辑角 {angle_deg:.3f}°"
                        f"（等效物理角 {equivalent:.3f}°），"
                        f"实际位置 {float(actual):.3f}°{segment_text}"
                    )
                return True, (
                    f"{prefix}波片架已到达目标角度 {angle_deg:.3f}°，"
                    f"实际位置 {float(actual):.3f}°"
                )

            return True, (
                f"波片架已到达等效物理角 {physical_target_deg:.3f}°，"
                f"实际位置 {float(actual):.3f}°"
            )

        except Exception as exc:
            with self._state_lock:
                self._logical_position_deg = None

            if self.stop_requested:
                idle_ok, actual = self._wait_until_device_idle(device, timeout_seconds=8.0)
                if not idle_ok:
                    final_state = "ERROR"
                position_text = "" if actual is None else f"，停止位置约 {actual:.3f}°"
                return False, (
                    f"移动到 {angle_deg:.3f}° 的过程已由用户停止"
                    + ("，波片架已确认停止" if idle_ok else "，但未能确认波片架停止")
                    + position_text
                )
            if self._is_device_moving_exception(exc):
                _, stop_detail, idle_ok, actual = self._recover_from_unexpected_active_motion(
                    device
                )
                position_text = (
                    "" if actual is None else f"，停止位置约 {actual:.3f}°"
                )
                if not idle_ok:
                    final_state = "ERROR"
                    return False, (
                        f"移动到 {angle_deg:.3f}° 未启动：Kinesis 报告设备已有运动。"
                        f"已尝试停止（{stop_detail}），但未能确认波片架静止{position_text}。"
                    )
                return False, (
                    f"移动到 {angle_deg:.3f}° 未启动：Kinesis 报告设备已有运动。"
                    f"程序已停止该遗留运动并确认波片架静止{position_text}，请重新执行。"
                )
            message = f"波片架移动失败：{type(exc).__name__}: {exc}"
            self.check_connection()
            return False, message
        finally:
            self._finish_motion(final_state)

    def get_position(self):
        device = self._require_device()
        try:
            return self._read_device_position(device)
        except Exception as exc:
            message = f"读取波片架位置失败：{type(exc).__name__}: {exc}"
            self._invalidate_connection(message)
            raise RuntimeError(message) from exc

    def stop_motion(self, timeout_seconds=8.0):
        """高优先级停止当前运动，并等待控制器/机械真正进入静止状态。"""

        with self._state_lock:
            was_running = bool(self._motion_running)
            self._stop_requested = True
            # 中途 STOP 后无法可靠恢复已完成的整圈计数，后续联动应重新 Homing。
            self._logical_position_deg = None
            if was_running:
                self._motion_state = "STOP_REQUESTED"

        if self.device is None or not self.is_connected:
            return True, "Kinesis 当前未连接，无需停止运动"

        device = self.device
        snapshot = self._motion_snapshot(device, include_position=False)
        physically_active = self._snapshot_reports_active(snapshot)

        if not was_running and not physically_active:
            return True, "Kinesis 当前没有正在执行的运动"

        self._set_motion_state("STOPPING")
        ok, detail = self._send_stop_command(device)
        if not ok:
            # 即使 STOP API 返回异常，也继续观察；设备可能已经因其他原因停下。
            idle_ok, final_position = self._wait_until_device_idle(
                device,
                timeout_seconds=timeout_seconds,
            )
            if idle_ok:
                if not was_running:
                    self._set_motion_state("IDLE")
                position_text = (
                    "" if final_position is None else f"，当前位置约 {final_position:.3f}°"
                )
                return True, f"停止命令返回异常，但已确认波片架静止{position_text}"
            if not was_running:
                self._set_motion_state("ERROR")
            return False, f"无法停止 Kinesis 运动：{detail}"

        idle_ok, final_position = self._wait_until_device_idle(
            device,
            timeout_seconds=timeout_seconds,
        )
        if idle_ok:
            if not was_running:
                self._set_motion_state("IDLE")
            position_text = (
                "" if final_position is None else f"，当前位置约 {final_position:.3f}°"
            )
            return True, f"已向 Kinesis 发送停止命令并确认波片架静止：{detail}{position_text}"

        if not was_running:
            self._set_motion_state("ERROR")
        return False, (
            f"已向 Kinesis 发送停止命令：{detail}，"
            f"但 {float(timeout_seconds):.1f} s 内未能确认波片架已经停止"
        )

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
                    f"Kinesis Disconnect 失败，请重试安全退出：{type(exc).__name__}: {exc}"
                )
                return False, "；".join(messages)

        self._clear_runtime_state()
        return True, "；".join(messages)
