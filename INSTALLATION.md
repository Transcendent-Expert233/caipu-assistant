# 安装与启动

## 1. 推荐环境

- Windows 10 / 11（硬件控制功能推荐）
- 64 位 Anaconda 或 Miniconda
- Python 3.10

在项目根目录打开 Anaconda Prompt：

```bash
conda env create -f environment.yml
conda activate caipu-assistant
python main.py
```

也可以在已经激活的 Python 环境中安装依赖：

```bash
python -m pip install -r requirements.txt
python main.py
```

## 2. 仅进行离线分析

如果只使用 SPE 导入、光谱处理、椭圆偏振分析或非线性极化率拟合，不需要连接 LightField 或 Kinesis。SPE 2.x / 3.x 文件可由程序读取；部分旧 SPE 文件可能缺少完整采集元数据，需要在导入页面核对或补充。

## 3. 使用 LightField 在线采谱

需要用户自行安装 Princeton Instruments LightField 及相机/光谱仪驱动。

正确流程：

1. 确认手动启动的 LightField 已完全关闭。
2. 启动采谱小助手。
3. 进入“采谱功能 → 硬件连接设置”，确认 LightField 安装目录。
4. 点击“连接 LightField”，由采谱小助手启动并管理 LightField 实例。
5. 连接成功后刷新实验列表并加载所需实验。
6. 根据实验设置 Grating、NIR 波长及光谱中心位置。

不要在点击“连接 LightField”前手动启动 LightField，否则可能导致自动化连接异常。

## 4. 使用 Kinesis 波片架联动采谱

需要用户自行安装 Thorlabs Kinesis，并连接兼容的控制器和波片架。

首次使用时，在“硬件连接设置”中确认 Kinesis 安装目录，填写本机实际控制器序列号，再点击“连接 Kinesis”。源码包不会预置任何设备唯一编号。

## 5. 本地配置

首次运行时，程序会在项目目录的 `config/` 中创建 `app_config.json` 和 `naming_tags.json`。这两个文件保存本机设置，不应提交到 GitHub。仓库提供的 `config/app_config.example.json` 仅用于说明配置字段。

## 6. 常见问题

### PySide6 无法导入

确认已激活正确环境：

```bash
conda activate caipu-assistant
python -c "import PySide6; print(PySide6.__version__)"
```

### LightField 连接失败

检查 LightField 是否在连接前被手动打开、安装目录是否正确、Automation SDK 是否可用，以及是否存在上次异常退出遗留的 LightField / Python 进程。

### Kinesis 连接失败

检查 Kinesis 安装目录、控制器供电和 USB 连接、序列号是否填写正确，以及设备能否被 Kinesis 官方软件识别。

### SPE 缺少 NIR Laser Line

程序优先读取 SPE XML 中的校准 Laser Line，并使用配套 JSON / manifest 作为补充来源。若所有来源均缺少有效值，请确认采集时实际使用的 NIR 波长，在导入页面勾选“手动覆盖文件中的 NIR Laser Line”。手动覆盖不会修改原始 SPE 或 JSON 文件。

### LightField 无法重新连接

请先确认程序是否执行过“安全退出并释放资源”。若上次直接关闭窗口导致进程残留，可在任务管理器中检查并结束残留的 LightField / Python 相关进程；必要时重新启动计算机。
