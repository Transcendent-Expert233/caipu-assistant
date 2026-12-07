# 程序架构

采谱小助手采用分层模块化结构，将界面交互、设备控制、数据处理和文件管理尽量解耦。

## 1. 程序入口与主界面

- `main.py`：创建 Qt 应用、安装中文 Qt 对话框翻译、加载配置并启动主窗口。
- `app_info.py`：统一保存程序名称、版本号和 Windows 应用标识。
- `gui/main_window.py`：组织“程序说明”“采谱功能”“数据分析”三个顶层页面及其子页面。

## 2. GUI 层

`gui/` 包含主要功能页面、工作线程和通用控件：

- `tab_program_info.py`：程序说明、PDF 说明书入口和安全退出；
- `tab_home_connection.py`：LightField / Kinesis 连接、实验管理和光谱仪设置；
- `tab_numbered_acquisition.py`：普通编号采谱、命名和元数据记录；
- `tab_waveplate_acquisition.py`、`waveplate_thread.py`：电动波片架联动采谱；
- `spectrum_analysis/`：SPE 导入、宇宙射线处理、背景扣除、平滑、参考归一化和区间寻峰；
- `tab_elliptical_polarization.py`：椭圆偏振分析；
- `tab_nonlinear_fit.py`：有效二阶非线性极化率计算与多通道拟合；
- `widgets/`：统一按钮样式、文件对话框、滚动条、表格布局和消息框。

长时间任务通过线程或后台 worker 执行，避免阻塞 Qt 主线程。

## 3. 硬件控制层

`hardware/` 采用 Controller + Service 结构：

```text
GUI -> Service -> Controller -> Vendor SDK / Device
```

Controller 负责厂商 SDK 的具体调用；Service 为 GUI 提供线程隔离和统一调用接口。LightField 和 Kinesis 的设备控制相互独立，离线数据分析不依赖这两套控制器。

## 4. 数据处理层

`processing/` 尽量保持独立于 PySide6、LightField 和 Kinesis，主要包括：

- `spe_reader.py`：SPE 2.x / 3.x 一维光谱读取及 SPE XML 元数据解析；
- `metadata_resolver.py`：合并 SPE、同名 JSON、manifest 和文件名信息，并记录冲突；
- `spectrum_importer.py`：导入光谱、解析 NIR Laser Line 和应用手动覆盖；
- `cosmic_ray.py`：宇宙射线检测与修复；
- `time_normalization.py`、`spectrum_math.py`、`spectrum_smoothing.py`：时间归一化、光谱数学处理和平滑；
- `background_pairing.py`：IR BG / NIR BG 自动建议和手动序号规则展开；
- `polarization_analysis.py`：椭圆偏振参数分析；
- `nonlinear_fit.py`：有效二阶非线性极化率计算和 Lorentzian / Voigt 拟合；
- `excel_io.py`、`plot_export.py`：Excel 与图片输出。

## 5. 通用工具层

`utils/` 提供配置管理、采集命名、JSON 元数据、manifest 写入、输出路径、运行诊断和安全检查。

真实设备序列号、本机路径和用户实验设置由本地配置管理，不应写入公开源码。

## 6. 扩展方式

波片架联动采谱和椭圆偏振分析是课题专用扩展的实例。新的设备或分析功能可以沿用相同思路：

1. 在 `hardware/` 或 `processing/` 中实现核心能力；
2. 为耗时任务建立线程或 Service；
3. 在 `gui/` 中增加独立页面或入口；
4. 复用现有配置、命名、元数据和导出工具。
