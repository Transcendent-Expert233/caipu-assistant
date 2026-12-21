# -*- coding: utf-8 -*-

import sys
import time
import gc
from pathlib import Path
import re
import threading

from utils.safety_checks import acquisition_watchdog_seconds


class LightFieldController:
    REQUIRED_DLLS = [
        "PrincetonInstruments.LightFieldViewV5.dll",
        "PrincetonInstruments.LightField.AutomationV5.dll",
        "PrincetonInstruments.LightFieldAddInSupportServices.dll",
    ]

    def __init__(self):
        self.root_path = None
        self.auto = None
        self.application = None
        self.experiment = None
        self.is_connected = False

        self.CameraSettings = None
        self.ExperimentSettings = None
        self.SpectrometerSettings = None
        self.FrameCombinationMethod = None
        self.ShutterTimingMode = None

        self._grating_raw_lookup = {}

        # 普通采谱状态。Stop 按钮会通过这些状态与采谱线程协同。
        self._state_lock = threading.RLock()
        self._acquisition_running = False
        self._stop_requested = False

    def _find_dll(self, root_path, dll_name):
        root_path = Path(root_path)

        search_dirs = [
            root_path,
            root_path / "AddInViews",
        ]

        for search_dir in search_dirs:
            candidate = search_dir / dll_name
            if candidate.exists():
                return candidate

        return None

    def validate_installation(self, lightfield_root):
        root = Path(lightfield_root)

        if not root.exists():
            return False, f"LightField 路径不存在：{root}"

        missing = []
        found = []

        for dll_name in self.REQUIRED_DLLS:
            dll_path = self._find_dll(root, dll_name)

            if dll_path is None:
                missing.append(dll_name)
            else:
                found.append(f"{dll_name} -> {dll_path}")

        if missing:
            message = (
                "LightField 路径存在，但缺少关键 DLL："
                + ", ".join(missing)
                + "\n已搜索目录：\n"
                + str(root)
                + "\n"
                + str(root / "AddInViews")
            )
            return False, message

        return True, "LightField 路径检查通过。\n" + "\n".join(found)

    def connect(self, lightfield_root):
        if self.is_connected:
            return True, "LightField 已经连接，无需重复连接"

        ok, message = self.validate_installation(lightfield_root)
        if not ok:
            return False, message

        root = Path(lightfield_root)
        addin_views = root / "AddInViews"

        try:
            import clr
        except Exception as exc:
            return (
                False,
                "无法导入 pythonnet 的 clr 模块。请先运行：pip install pythonnet。"
                f"原始错误：{type(exc).__name__}: {exc}"
            )

        try:
            root_str = str(root)
            addin_views_str = str(addin_views)

            if root_str not in sys.path:
                sys.path.append(root_str)

            if addin_views.exists() and addin_views_str not in sys.path:
                sys.path.append(addin_views_str)

            clr.AddReference("PrincetonInstruments.LightFieldViewV5")
            clr.AddReference("PrincetonInstruments.LightField.AutomationV5")
            clr.AddReference("PrincetonInstruments.LightFieldAddInSupportServices")

            from System import String
            from System.Collections.Generic import List

            from PrincetonInstruments.LightField.Automation import Automation
            from PrincetonInstruments.LightField.AddIns import (
                CameraSettings,
                ExperimentSettings,
                SpectrometerSettings,
                FrameCombinationMethod,
                ShutterTimingMode,
            )

            self.CameraSettings = CameraSettings
            self.ExperimentSettings = ExperimentSettings
            self.SpectrometerSettings = SpectrometerSettings
            self.FrameCombinationMethod = FrameCombinationMethod
            self.ShutterTimingMode = ShutterTimingMode

            self.auto = Automation(True, List[String]())
            self.application = self.auto.LightFieldApplication
            self.experiment = self.application.Experiment
            self.root_path = root
            self.is_connected = True

            return True, "LightField 连接成功"

        except Exception as exc:
            self.disconnect()
            return False, f"LightField 连接失败：{type(exc).__name__}: {exc}"

    @property
    def is_acquiring(self):
        with self._state_lock:
            return bool(self._acquisition_running)

    def disconnect(self):
        if self.is_acquiring:
            return False, "LightField 正在采谱，不能直接释放。请先按 STOP 并等待采谱停止。"

        messages = []

        if self.auto is not None:
            try:
                self.auto.Dispose()
                messages.append("LightField Automation 已 Dispose")
            except Exception as exc:
                return False, f"LightField Dispose 失败，请重试安全退出：{type(exc).__name__}: {exc}"

        try:
            import System
            System.GC.Collect()
            System.GC.WaitForPendingFinalizers()
            System.GC.Collect()
            messages.append(".NET GC 已执行")
        except Exception:
            pass

        gc.collect()
        time.sleep(0.5)

        self.auto = None
        self.application = None
        self.experiment = None
        self.is_connected = False
        self.FrameCombinationMethod = None
        self.ShutterTimingMode = None

        with self._state_lock:
            self._acquisition_running = False
            self._stop_requested = False

        if not messages:
            return True, "LightField 当前未连接，无需释放"

        return True, "；".join(messages)

    def get_saved_experiments(self):
        if not self.is_connected or self.experiment is None:
            return False, "LightField 尚未连接，无法读取实验列表", []

        try:
            names = [str(name) for name in self.experiment.GetSavedExperiments()]
            return True, f"读取到 {len(names)} 个已保存实验", names
        except Exception as exc:
            return False, f"读取已保存实验失败：{type(exc).__name__}: {exc}", []

    def load_experiment(self, experiment_name):
        if not self.is_connected or self.experiment is None:
            return False, "LightField 尚未连接，无法加载实验"

        experiment_name = str(experiment_name).strip()

        if experiment_name == "":
            return False, "实验名为空，无法加载"

        self._grating_raw_lookup.clear()
        try:
            self.experiment.Load(experiment_name)
            self.experiment = self.application.Experiment
            return True, f"已加载实验：{experiment_name}"
        except AttributeError:
            return False, "当前 SDK 未找到 experiment.Load(...) 方法"
        except Exception as exc:
            return False, f"加载实验失败：{type(exc).__name__}: {exc}"

    def get_grating_options(self):
        if not self.is_connected or self.experiment is None:
            return (
                False,
                "LightField 尚未连接，无法读取 Grating",
                [],
            )

        try:
            setting = self.SpectrometerSettings.Grating

            if not self.experiment.Exists(setting):
                return (
                    False,
                    "当前实验不支持 "
                    "SpectrometerSettings.Grating",
                    [],
                )

            capability_items = list(
                self.experiment.GetCurrentCapabilities(
                    setting
                )
            )

            self._grating_raw_lookup.clear()

            display_options = []

            for index, item in enumerate(
                capability_items
            ):
                raw_text = str(item)

                display_text = (
                    self._format_grating_capability(
                        raw_text
                    )
                )

                # 为显示文字相同的 grating 附加唯一标识，保证列表项可区分。
                unique_display = display_text

                if unique_display in self._grating_raw_lookup:
                    unique_display = (
                        f"{display_text} "
                        f"(选项 {index + 1})"
                    )

                self._grating_raw_lookup[
                    unique_display
                ] = raw_text

                display_options.append(
                    unique_display
                )

            return (
                True,
                f"读取到 {len(display_options)} 个 "
                "Grating 选项",
                display_options,
            )

        except Exception as exc:
            return (
                False,
                "读取 Grating 选项失败："
                f"{type(exc).__name__}: {exc}",
                [],
            )

    def set_grating_by_text(
        self,
        grating_display_text,
    ):
        if not self.is_connected or self.experiment is None:
            return (
                False,
                "LightField 尚未连接，无法设置 Grating",
            )

        grating_display_text = str(
            grating_display_text
        ).strip()

        if not grating_display_text:
            return False, "Grating 为空，无法设置"

        try:
            setting = self.SpectrometerSettings.Grating

            if not self.experiment.Exists(setting):
                return (
                    False,
                    "当前实验不支持 "
                    "SpectrometerSettings.Grating",
                )

            target_raw_text = (
                self._grating_raw_lookup.get(
                    grating_display_text
                )
            )

            if target_raw_text is None:
                return (
                    False,
                    "当前 Grating 显示项没有对应的 "
                    "LightField 原始参数。请重新刷新列表。",
                )

            capability_items = (
                self.experiment.GetCurrentCapabilities(
                    setting
                )
            )

            for item in capability_items:
                if str(item) == target_raw_text:
                    self.experiment.SetValue(
                        setting,
                        item,
                    )

                    actual_value = (
                        self.experiment.GetValue(
                            setting
                        )
                    )

                    actual_display = (
                        self._format_grating_capability(
                            actual_value
                        )
                    )

                    return (
                        True,
                        f"已设置 Grating："
                        f"{actual_display}",
                    )

            return (
                False,
                "当前可用 Grating 中未找到对应项。"
                "请刷新 Grating 列表后重试。",
            )

        except Exception as exc:
            return (
                False,
                "设置 Grating 失败："
                f"{type(exc).__name__}: {exc}",
            )

    def set_center_wavelength_nm(self, wavelength_nm):
        if not self.is_connected or self.experiment is None:
            return False, "LightField 尚未连接，无法设置中心波长"

        try:
            wavelength_nm = float(wavelength_nm)

            if wavelength_nm <= 0:
                return False, "中心波长必须大于 0"

            from System import Double

            setting = self.SpectrometerSettings.GratingCenterWavelength

            if not self.experiment.Exists(setting):
                return False, "当前实验不支持 SpectrometerSettings.GratingCenterWavelength"

            self.experiment.SetValue(setting, Double(wavelength_nm))
            return True, f"已设置 SFG 中心波长：{wavelength_nm:.3f} nm"

        except Exception as exc:
            return False, f"设置中心波长失败：{type(exc).__name__}: {exc}"

    @staticmethod
    def ir_wavenumber_to_sfg_wavelength_nm(ir_wavenumber_cm, nir_wavelength_nm):
        ir_wavenumber_cm = float(ir_wavenumber_cm)
        nir_wavelength_nm = float(nir_wavelength_nm)

        if ir_wavenumber_cm <= 0:
            raise ValueError("红外波数必须大于 0")

        if nir_wavelength_nm <= 0:
            raise ValueError("近红外波长必须大于 0")

        nir_wavenumber_cm = 1.0e7 / nir_wavelength_nm
        sfg_wavenumber_cm = ir_wavenumber_cm + nir_wavenumber_cm
        sfg_wavelength_nm = 1.0e7 / sfg_wavenumber_cm

        return sfg_wavelength_nm

    def set_center_by_ir_wavenumber(self, ir_wavenumber_cm, nir_wavelength_nm):
        try:
            sfg_wavelength_nm = self.ir_wavenumber_to_sfg_wavelength_nm(
                ir_wavenumber_cm=ir_wavenumber_cm,
                nir_wavelength_nm=nir_wavelength_nm
            )
        except Exception as exc:
            return False, f"中心红外波数换算失败：{type(exc).__name__}: {exc}"

        ok, message = self.set_center_wavelength_nm(sfg_wavelength_nm)

        if ok:
            return True, (
                f"中心红外波数 {float(ir_wavenumber_cm):.3f} cm⁻¹ "
                f"按当前近红外波长 {float(nir_wavelength_nm):.3f} nm "
                f"换算为 SFG 中心波长 {sfg_wavelength_nm:.3f} nm，并已写入 LightField"
            )

        return False, message

    # ================================================================
    # 普通编号采谱
    # ================================================================

    @staticmethod
    def _safe_bool_property(obj, property_name, default=False):
        try:
            return bool(getattr(obj, property_name))
        except Exception:
            return bool(default)

    def _set_first_existing_setting(
        self,
        setting_class,
        possible_names,
        value,
        label,
        required=True,
    ):
        """按候选名称寻找并设置 LightField setting。"""

        for setting_name in possible_names:
            try:
                setting = getattr(setting_class, setting_name)
            except AttributeError:
                continue

            try:
                if not self.experiment.Exists(setting):
                    continue

                self.experiment.SetValue(setting, value)

                try:
                    actual = self.experiment.GetValue(setting)
                    actual_text = str(actual)
                except Exception:
                    actual_text = str(value)

                return True, f"已设置 {label} = {actual_text}"

            except Exception as exc:
                if required:
                    return (
                        False,
                        f"设置 {label} 失败：{type(exc).__name__}: {exc}",
                    )

        if required:
            return False, f"当前实验不支持设置：{label}"

        return True, f"当前实验未提供 {label}，已跳过"

    def _configure_output_file(self, directory, base_name):
        from System import Boolean, String

        output_dir = Path(directory)
        output_dir.mkdir(parents=True, exist_ok=True)

        messages = []

        ok, message = self._set_first_existing_setting(
            self.ExperimentSettings,
            ["FileNameGenerationDirectory"],
            String(str(output_dir)),
            "保存目录",
            required=True,
        )
        messages.append(message)
        if not ok:
            return False, messages

        ok, message = self._set_first_existing_setting(
            self.ExperimentSettings,
            [
                "FileNameGenerationBaseFileName",
                "FileNameGenerationFileName",
            ],
            String(str(base_name)),
            "文件基础名",
            required=True,
        )
        messages.append(message)
        if not ok:
            return False, messages

        # 文件编号、日期和时间由本程序统一生成，LightField 使用提交的基础文件名。
        optional_boolean_settings = [
            ("FileNameGenerationAttachDate", False, "附加日期"),
            ("FileNameGenerationAttachTime", False, "附加时间"),
            ("FileNameGenerationAttachIncrement", False, "附加递增编号"),
        ]

        for setting_name, setting_value, label in optional_boolean_settings:
            ok, message = self._set_first_existing_setting(
                self.ExperimentSettings,
                [setting_name],
                Boolean(setting_value),
                label,
                required=False,
            )
            messages.append(message)

        return True, messages

    def _configure_shutter(self, shutter_mode):
        mode_key = str(shutter_mode).strip().lower().replace(" ", "")

        mode_map = {
            "normal": self.ShutterTimingMode.Normal,
            "alwaysclosed": self.ShutterTimingMode.AlwaysClosed,
            "alwaysclose": self.ShutterTimingMode.AlwaysClosed,
            "alwaysopen": self.ShutterTimingMode.AlwaysOpen,
        }

        if mode_key not in mode_map:
            return False, f"未知 Shutter 模式：{shutter_mode}"

        return self._set_first_existing_setting(
            self.CameraSettings,
            ["ShutterTimingMode"],
            mode_map[mode_key],
            "Shutter 模式",
            required=True,
        )

    def _configure_exposure_seconds(self, exposure_seconds):
        from System import Double

        exposure_seconds = float(exposure_seconds)
        if exposure_seconds <= 0:
            return False, "单次曝光时间必须大于 0"

        exposure_ms = exposure_seconds * 1000.0

        return self._set_first_existing_setting(
            self.CameraSettings,
            ["ShutterTimingExposureTime", "ExposureTime"],
            Double(exposure_ms),
            "单次曝光时间 / ms",
            required=True,
        )

    def _configure_frames_to_store(self, frames_to_store):
        from System import Int64

        frames_to_store = int(frames_to_store)
        if frames_to_store < 1:
            return False, "最终保存帧数必须大于或等于 1"

        return self._set_first_existing_setting(
            self.ExperimentSettings,
            ["AcquisitionFramesToStore"],
            Int64(frames_to_store),
            "最终保存帧数",
            required=True,
        )

    def _configure_frame_combination(
        self,
        exposures_per_frame,
        combination_mode,
    ):
        from System import Int64

        exposures_per_frame = int(exposures_per_frame)
        combination_mode = str(combination_mode).strip().lower()

        if exposures_per_frame < 1:
            return False, ["每帧曝光次数必须大于或等于 1"]

        messages = []

        ok, message = self._set_first_existing_setting(
            self.ExperimentSettings,
            ["OnlineProcessingFrameCombinationFramesCombined"],
            Int64(exposures_per_frame),
            "每帧曝光次数",
            required=True,
        )
        messages.append(message)
        if not ok:
            return False, messages

        if exposures_per_frame == 1:
            messages.append("每个最终 frame 只包含一次曝光，不设置 Sum/Average")
            return True, messages

        if combination_mode == "sum":
            method_value = self.FrameCombinationMethod.Sum
        elif combination_mode == "average":
            method_value = self.FrameCombinationMethod.Average
        else:
            return False, ["组合方式必须是 sum 或 average"]

        ok, message = self._set_first_existing_setting(
            self.ExperimentSettings,
            ["OnlineProcessingFrameCombinationMethod"],
            method_value,
            "多次曝光组合方式",
            required=True,
        )
        messages.append(message)

        return ok, messages

    def configure_numbered_acquisition(self, request, log_callback=None):
        """把普通编号采谱参数写入当前 LightField experiment。"""

        if not self.is_connected or self.experiment is None:
            return False, ["LightField 尚未连接"]

        if self._safe_bool_property(self.experiment, "IsRunning", False):
            return False, ["LightField 当前正在采集，不能重复配置新采谱"]

        def log(message):
            if log_callback is not None:
                log_callback(str(message))

        all_messages = []

        steps = [
            lambda: self._configure_output_file(
                request["output_directory"],
                request["base_name"],
            ),
            lambda: self._configure_shutter(request["shutter_mode"]),
            lambda: self._configure_exposure_seconds(
                request["exposure_seconds"]
            ),
            lambda: self._configure_frames_to_store(
                request["frames_to_store"]
            ),
            lambda: self._configure_frame_combination(
                request["exposures_per_frame"],
                request["combination_mode"],
            ),
        ]

        for step in steps:
            result = step()
            ok = bool(result[0])
            messages = result[1]
            if isinstance(messages, str):
                messages = [messages]

            for message in messages:
                all_messages.append(str(message))
                log(message)

            if not ok:
                return False, all_messages

        return True, all_messages

    def acquire_numbered_spectrum(self, request, log_callback=None):
        """
        配置并执行一次普通编号采谱。

        experiment.Acquire() 本身会立即返回；本函数通过 ExperimentCompleted
        事件等待完成，因此应当放在 QThread 中调用。
        """

        if not self.is_connected or self.experiment is None:
            return {
                "status": "error",
                "message": "LightField 尚未连接，无法采谱",
                "actual_file": "",
            }

        with self._state_lock:
            if self._acquisition_running:
                return {
                    "status": "error",
                    "message": "已有采谱任务正在运行",
                    "actual_file": "",
                }
            self._acquisition_running = True
            self._stop_requested = False

        def log(message):
            if log_callback is not None:
                log_callback(str(message))

        expected_path = (
            Path(request["output_directory"])
            / f"{request['base_name']}.spe"
        )
        acquisition_started_at = time.time()

        stop_event = request.get("project_stop_event")

        def stop_pending():
            return self._stop_requested or (stop_event is not None and stop_event.is_set())

        completed_event = None
        completed_handler = None

        try:
            ok, messages = self.configure_numbered_acquisition(
                request,
                log_callback=log_callback,
            )
            if not ok:
                return {
                    "status": "error",
                    "message": messages[-1] if messages else "采谱参数配置失败",
                    "actual_file": "",
                }

            # 用户可能在参数配置期间按下 STOP。此时尚未发送 Acquire，
            # 取消请求在采集启动前直接结束本次任务。
            with self._state_lock:
                stop_before_acquire = bool(stop_pending())

            if stop_before_acquire:
                return {
                    "status": "aborted",
                    "message": "采谱在发送 Acquire 前已由用户取消",
                    "actual_file": "",
                }

            from System.Threading import AutoResetEvent

            completed_event = AutoResetEvent(False)

            def on_experiment_completed(_sender, _event_args):
                try:
                    completed_event.Set()
                except Exception:
                    pass

            completed_handler = on_experiment_completed
            self.experiment.ExperimentCompleted += completed_handler

            if self._safe_bool_property(self.experiment, "IsRunning", False):
                return {
                    "status": "error",
                    "message": "LightField 已经处于采集状态，拒绝重复发送 Acquire",
                    "actual_file": "",
                }

            log(f"开始采谱：{request['base_name']}.spe")
            self.experiment.Acquire()

            acquire_sent_at = time.time()
            watchdog_timeout = acquisition_watchdog_seconds(request)
            watchdog_deadline = acquire_sent_at + watchdog_timeout
            log(
                "采谱看门狗已启用：若 LightField 连续运行超过 "
                f"{watchdog_timeout / 60.0:.1f} 分钟仍未结束，程序将尝试停止并报告异常。"
            )
            seen_running = False
            completed_by_event = False
            ended_without_event = False
            stop_command_sent = False
            stop_failure_message = ""

            while True:
                if completed_event.WaitOne(250):
                    completed_by_event = True
                    with self._state_lock:
                        stopped = bool(stop_pending())
                    break

                running_now = self._safe_bool_property(
                    self.experiment,
                    "IsRunning",
                    False,
                )
                seen_running = seen_running or running_now

                with self._state_lock:
                    stopped = bool(stop_pending())

                if not stopped and time.time() > watchdog_deadline:
                    timeout_message = (
                        "LightField 采谱超过预期安全等待时间，可能处于卡死/未结束状态。"
                        f"已等待约 {watchdog_timeout / 60.0:.1f} 分钟。"
                    )
                    if running_now:
                        stop_ok, stop_message = self._invoke_experiment_stop()
                        log(stop_message)
                        timeout_message += (
                            "程序已尝试发送 STOP。" if stop_ok
                            else "自动 STOP 失败，请立即检查 LightField 窗口。"
                        )
                    actual_file = self._find_recent_output_file(
                        expected_path, acquisition_started_at, wait_seconds=2.0
                    )
                    return {
                        "status": "error",
                        "message": timeout_message,
                        "actual_file": str(actual_file) if actual_file else "",
                    }

                # STOP 的 .NET 调用由当前采谱线程执行，使 Automation 对象保持单线程访问。
                # QThread 直接访问同一个 LightField Automation 对象。
                if stopped and running_now and not stop_command_sent:
                    stop_ok, stop_message = self._invoke_experiment_stop()
                    log(stop_message)
                    stop_command_sent = True
                    if not stop_ok:
                        stop_failure_message = stop_message

                if stopped and not running_now:
                    break

                # 某些极短采谱可能在下一次轮询前已经结束；如果没有收到事件，
                # 文件存在性作为完成状态的补充判据，为等待循环提供确定的退出条件。
                if not stopped and not running_now:
                    if seen_running or (time.time() - acquire_sent_at) > 5.0:
                        ended_without_event = True
                        break

            if stopped:
                actual_file = self._find_recent_output_file(
                    expected_path,
                    acquisition_started_at,
                    wait_seconds=3.0,
                )

                if stop_failure_message:
                    return {
                        "status": "error",
                        "message": (
                            "用户请求 STOP，但没有成功调用 LightField 的停止接口；"
                            "当前采集已自行结束。" + stop_failure_message
                        ),
                        "actual_file": str(actual_file) if actual_file else "",
                    }

                log("LightField 已停止当前采谱")
                return {
                    "status": "aborted",
                    "message": "当前采谱已由用户 STOP 终止",
                    "actual_file": str(actual_file) if actual_file else "",
                }

            if completed_by_event:
                log("已收到 LightField ExperimentCompleted 事件")
            elif ended_without_event:
                log(
                    "未收到 ExperimentCompleted 事件，但 LightField 已停止运行；"
                    "将通过实际 SPE 文件判断本次采谱结果。"
                )

            actual_file = self._find_recent_output_file(
                expected_path,
                acquisition_started_at,
                wait_seconds=15.0,
            )

            if actual_file is None:
                return {
                    "status": "error",
                    "message": (
                        "LightField 已结束采集，但没有找到预期 SPE 文件："
                        f"{expected_path}"
                    ),
                    "actual_file": "",
                }

            return {
                "status": "success",
                "message": f"采谱完成：{actual_file.name}",
                "actual_file": str(actual_file),
            }

        except Exception as exc:
            return {
                "status": "error",
                "message": f"采谱失败：{type(exc).__name__}: {exc}",
                "actual_file": "",
            }

        finally:
            if completed_handler is not None:
                try:
                    self.experiment.ExperimentCompleted -= completed_handler
                except Exception:
                    pass

            if completed_event is not None:
                try:
                    completed_event.Dispose()
                except Exception:
                    pass

            with self._state_lock:
                self._acquisition_running = False
                self._stop_requested = False

    @staticmethod
    def _find_recent_output_file(
        expected_path,
        acquisition_started_at,
        wait_seconds=10.0,
    ):
        expected_path = Path(expected_path)
        deadline = time.time() + float(wait_seconds)

        while time.time() <= deadline:
            if expected_path.exists():
                return expected_path

            candidates = []
            try:
                candidates = list(
                    expected_path.parent.glob(
                        expected_path.stem + "*.spe"
                    )
                )
            except Exception:
                candidates = []

            recent_candidates = []
            for candidate in candidates:
                try:
                    if candidate.stat().st_mtime >= acquisition_started_at - 1.0:
                        recent_candidates.append(candidate)
                except OSError:
                    pass

            if recent_candidates:
                return max(
                    recent_candidates,
                    key=lambda item: item.stat().st_mtime,
                )

            time.sleep(0.25)

        return None

    def _invoke_experiment_stop(self):
        """在拥有采谱流程的线程中调用 LightField 停止接口。"""

        candidates = ("Stop", "StopAcquisition")
        errors = []

        for method_name in candidates:
            stop_method = getattr(self.experiment, method_name, None)
            if stop_method is None:
                continue

            try:
                stop_method()
                return True, f"已调用 LightField Experiment.{method_name}()"
            except Exception as exc:
                errors.append(
                    f"{method_name}(): {type(exc).__name__}: {exc}"
                )

        if errors:
            return False, "；".join(errors)

        return (
            False,
            "当前 LightField Automation 对象没有公开 Stop() 或 "
            "StopAcquisition() 方法。",
        )

    def stop_acquisition(self):
        """提交 STOP 请求；真正的 .NET Stop 调用由采谱线程执行。"""

        if not self.is_connected or self.experiment is None:
            return False, "LightField 尚未连接"

        if not self.is_acquiring:
            return False, "当前没有由本程序启动的采谱"

        with self._state_lock:
            self._stop_requested = True

        return True, "已提交 STOP 请求，正在等待 LightField 停止当前采谱"

    @staticmethod
    def _format_grating_capability(raw_value):
        """
        将 LightField SDK 返回的内部字符串：

            [Mirror, 1200][0][0]
            [750nm, 1200][1][0]
            [500nm, 150][2][0]

        转换为更接近 LightField 界面的文字。
        """

        raw_text = str(raw_value).strip()

        match = re.match(
            r"^\[\s*([^,\]]+)\s*,\s*"
            r"([0-9]+(?:\.[0-9]+)?)\s*\]",
            raw_text,
            flags=re.IGNORECASE,
        )

        if match is None:
            return raw_text

        first_value = match.group(1).strip()
        density_text = match.group(2).strip()

        try:
            density_number = float(density_text)

            if density_number.is_integer():
                density_display = str(
                    int(density_number)
                )
            else:
                density_display = (
                    f"{density_number:g}"
                )

        except ValueError:
            density_display = density_text

        # Mirror 不需要显示 density 和 blaze
        if first_value.lower() == "mirror":
            return "Mirror"

        blaze_match = re.search(
            r"([0-9]+(?:\.[0-9]+)?)",
            first_value,
        )

        if blaze_match is None:
            blaze_display = first_value
        else:
            blaze_number = float(
                blaze_match.group(1)
            )

            if blaze_number.is_integer():
                blaze_display = str(
                    int(blaze_number)
                )
            else:
                blaze_display = (
                    f"{blaze_number:g}"
                )

        return (
            f"Density: {density_display} g/mm"
            f"    Blaze: {blaze_display} nm"
        )
