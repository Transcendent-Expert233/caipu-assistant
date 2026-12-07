# 采谱小助手 v1.0.44

**采谱小助手**是一款基于 Python / PySide6 的实验室光谱采集与分析桌面程序，面向 Princeton Instruments LightField 工作流，并提供可选的 Thorlabs Kinesis 电动波片架控制能力。

程序将光谱采集、文件命名、采集元数据记录、SPE 数据处理和结果导出整合在统一界面中。普通采谱与离线分析可独立使用；波片架联动采谱和椭圆偏振分析作为可选扩展模块。

> 当前版本主要面向 Windows。LightField / Kinesis 相关功能需要用户自行安装对应厂商软件、驱动和硬件。

## 功能概览

### 采集与记录
- LightField 连接、实验加载、Grating 与光谱中心位置设置
- 普通编号采谱、自动/手动轮数编号、结构化命名与自由命名
- 命名字段包括偏振、样品、背景类型、功率、OD、Filter、Delay 等
- 同名 JSON 元数据与 `acquisition_manifest.csv` 采集清单
- 可选的 Kinesis PRM1Z8 电动波片架联动采谱，支持角度序列与跨 360° 扫描

### 通用光谱处理
- SPE 2.x / 3.x 一维光谱读取
- NIR Laser Line 元数据读取、来源冲突检查与手动覆盖
- 宇宙射线自动处理及逐 Frame 人工核验
- 时间归一化与有效 Frame 平均
- IR BG / NIR BG 背景配对与扣除
- 移动平均、Savitzky–Golay、FFT 低通平滑及 OD 缩放
- 参考样品归一化与区间寻峰
- Excel 和图像导出

### 可选分析扩展
- 椭圆偏振光分析：根据区间寻峰结果拟合偏振椭圆，并支持 QWP ±45° 旋性分析
- 非线性极化率计算与峰拟合：计算有效二阶非线性极化率模方，支持多通道 Lorentzian / Voigt 振子拟合

## v1.0.44 更新摘要

相较上一正式发布版本 v1.0.4，本次更新主要集中在以下方面：

- **采集元数据与命名**：增加 OD、Filter 命名字段；完善 SPE、JSON、manifest 和文件名元数据读取、来源冲突检查及 NIR Laser Line 手动覆盖；记录波片架实际角度读回来源。
- **光谱处理流程**：完善背景自动建议与手动序号规则，支持 IR BG、NIR BG 分别配对；优化文件身份核对、长文件名显示、表格列宽与滚动行为。
- **人工核验与分析**：优化宇宙射线核验选中边框；改进椭圆分析角度来源处理；完善多通道拟合的振子级参数约束与初值建议。
- **界面与交互**：整合程序说明、采谱功能和数据分析页面；统一按钮、表格、滚动条及 Qt 对话框中文显示；改进原生文件/文件夹选择体验。

## 快速开始

推荐使用 **64 位 Anaconda / Miniconda + Python 3.10**：

```bash
conda env create -f environment.yml
conda activate caipu-assistant
python main.py
```

也可以在已激活的 Python 环境中使用：

```bash
python -m pip install -r requirements.txt
python main.py
```

详细步骤见 [INSTALLATION.md](INSTALLATION.md)。

## LightField 使用要点

在线采谱前请按以下顺序操作：

1. 确认手动启动的 LightField 已完全关闭。
2. 启动采谱小助手。
3. 在“采谱功能 → 硬件连接设置”中点击“连接 LightField”，由程序启动并建立控制。
4. 连接成功后刷新实验列表、加载实验，再设置 Grating 和光谱中心位置。
5. 如需使用波片架联动采谱，再配置并连接 Kinesis。

不要在连接前手动打开 LightField。仅进行离线分析时，无需连接 LightField 或 Kinesis。

## 本地配置与隐私

程序运行时会在 `config/` 中创建本机配置文件，可能保存设备序列号、软件安装路径、数据保存目录和用户设置。真实运行配置 `config/app_config.json` 与命名标签配置 `config/naming_tags.json` 不应提交到版本库；仓库仅提供 `config/app_config.example.json` 作为参考。

提交问题报告或截图前，请移除设备序列号、用户名、本机绝对路径、真实实验数据及其他不适合公开的信息。

## 项目结构

```text
caipu-assistant/
├─ main.py / app_info.py
├─ gui/                  # PySide6 页面、工作线程和通用控件
├─ hardware/             # LightField / Kinesis Controller 与 Service
├─ processing/           # SPE、元数据、光谱处理、偏振与非线性拟合
├─ utils/                # 配置、命名、元数据、输出路径和诊断
├─ workflows/            # 工作流扩展入口
├─ resources/            # 图标、图片和本地 PDF 说明书
├─ docs/                 # 架构说明
├─ config/               # 示例配置；真实运行配置不纳入版本控制
├─ requirements.txt
└─ environment.yml
```

## 第三方依赖

本项目通过用户本机已安装的软件与以下产品进行交互：
- Princeton Instruments LightField
- Thorlabs Kinesis

本仓库不包含上述厂商的 DLL、安装包、许可文件或受限文档。用户需要自行获得并安装相应软件和驱动。

## 问题反馈

欢迎通过 GitHub Issues 提交问题。请提供操作系统、Python 版本、相关厂商软件版本、复现步骤和完整错误信息。提交前请先移除设备序列号、用户名、本机路径和未公开实验信息。参见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

## License

当前仓库尚未指定开源许可证。公开可见并不等同于授予复制、修改或再发布代码的权限；如未来添加 `LICENSE` 文件，以该文件为准。
