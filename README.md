# 采谱小助手 v1.0.4

**采谱小助手**是一款基于 Python / PySide6 的实验室光谱采集与分析桌面程序，面向 Princeton Instruments LightField 工作流，并提供可选的 Thorlabs Kinesis 电动波片架控制能力。

程序的核心目标是把常见的**采谱、文件命名、元数据记录、SPE 数据处理和结果导出**整合到一个界面中，同时保留清晰的模块化结构，便于在不同课题中继续扩展。

> 当前版本主要面向 Windows。离线数据分析功能可独立使用；LightField / Kinesis 相关功能需要相应厂商软件、驱动和硬件环境。

## 功能概览

### 通用功能

- LightField 连接、实验加载、Grating 与光谱中心位置设置
- 普通编号采谱、自动编号、结构化/自由命名
- 同名 JSON 元数据与 `acquisition_manifest.csv` 采集清单
- SPE 2.x / 3.x 数据读取
- 宇宙射线处理、时间归一化、帧平均
- 背景扣除、光谱平滑、参考样品归一化、区间寻峰
- 有效二阶非线性极化率模方计算
- 多通道 Lorentzian / Voigt 峰拟合
- Excel 与图像导出

### 可选的课题扩展模块

- **电动波片架联动采谱**：通过 Thorlabs Kinesis 控制波片旋转架，并与 LightField 联动完成角度序列采谱
- **椭圆偏振光分析**：读取区间寻峰结果，拟合偏振椭圆参数，并提供可选的 QWP ±45° 旋性分析

这两个模块也是程序可扩展性的示例：新的设备控制或分析流程可以继续以独立模块的方式接入现有框架。

## 快速开始

推荐使用 **64 位 Anaconda / Miniconda + Python 3.10**。

```bash
conda env create -f environment.yml
conda activate caipu-assistant
python main.py
```

也可以使用 `requirements.txt` 安装依赖：

```bash
python -m pip install -r requirements.txt
python main.py
```

更详细的安装与设备准备见 [INSTALLATION.md](INSTALLATION.md)。

## LightField 使用要点

如需使用采谱功能：

1. 启动采谱小助手前，请先关闭手动打开的 LightField。
2. 在程序首页点击 **“连接 LightField”**，由采谱小助手启动并建立控制。
3. 连接成功后，再刷新/加载实验并设置 Grating 与光谱中心位置。
4. 若采谱过程中需要提前终止任务，请使用采谱小助手中的 **STOP**。
5. 当本次软件使用结束、确定不再继续采谱时，使用 **“安全退出并释放资源”**，再关闭程序。

离线分析不需要连接 LightField 或 Kinesis。

## Kinesis 波片架（可选）

如需使用电动波片架联动采谱：

- 安装 Thorlabs Kinesis；
- 在程序中选择 Kinesis 安装目录；
- 填写本机控制器的实际序列号；
- 连接成功后再进入联动采谱页面。

设备序列号、本机路径和运行参数保存在本地配置中，不应提交到仓库。

## 项目结构

```text
caipu-assistant/
├─ main.py / app_info.py
├─ gui/                  # PySide6 界面、线程与标签页
├─ hardware/             # LightField / Kinesis 控制器与 Service 封装
├─ processing/           # SPE、光谱处理、偏振分析、χ² 计算与拟合
├─ utils/                # 配置、命名、元数据、输出路径、运行诊断
├─ workflows/            # 工作流扩展入口
├─ resources/            # 图标、图片与本地说明书
├─ docs/                 # 架构与开发文档
├─ config/               # 示例配置；真实运行配置不纳入版本控制
├─ requirements.txt
└─ environment.yml
```

架构说明见 [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)。

## 本地配置与隐私

程序运行时可能记录：

- LightField / Kinesis 安装路径
- 控制器序列号
- 数据保存路径
- 最近使用的实验参数和命名字段

这些内容属于本机运行配置，`config/app_config.json`、`config/naming_tags.json`、日志、实验数据和构建产物均已加入 `.gitignore`。

请不要把密码、token、license key、内部网络地址、真实实验数据或包含敏感信息的截图提交到公开仓库。

## 第三方依赖

本项目通过用户本机已安装的软件与以下产品进行交互：

- Princeton Instruments LightField
- Thorlabs Kinesis

本仓库**不包含**上述厂商的 DLL、安装包、许可文件或受限文档。用户需要自行获得并安装相应软件与驱动。

## Bug 与功能建议

欢迎通过 GitHub Issues 提交问题。为了便于复现，Bug 报告建议包含：

- 操作系统与 Python 版本
- LightField / Kinesis 版本（如相关）
- 出现问题前的操作步骤
- 完整错误信息或日志片段
- 可公开的最小示例数据（如适用）

提交前请移除设备序列号、用户名、本机绝对路径和未公开实验信息。

参见 [CONTRIBUTING.md](CONTRIBUTING.md) 与 [SECURITY.md](SECURITY.md)。

## 当前适配范围

- Python 3.10 为推荐环境
- LightField 自动化接口以项目实际开发环境为主要适配目标
- SPE 3.x 为主要数据格式；SPE 2.x 提供兼容读取，但旧文件的元数据和波长标定完整性可能不同
- 硬件控制功能主要面向 Windows

## License

当前仓库尚未指定开源许可证。公开可见并不等同于授予复制、修改或再发布代码的权限。未来如添加 `LICENSE` 文件，以该文件为准。
