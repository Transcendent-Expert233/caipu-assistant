# 安装与启动

## 1. 推荐环境

- Windows 10 / 11（硬件控制推荐）
- 64 位 Anaconda 或 Miniconda
- Python 3.10

创建环境：

```bash
conda env create -f environment.yml
conda activate caipu-assistant
```

启动：

```bash
python main.py
```

## 2. 仅进行离线数据分析

如果只使用 SPE 导入、光谱处理、椭圆偏振分析或非线性极化率拟合，不需要连接 LightField 或 Kinesis 硬件。

## 3. 使用 LightField 在线采谱

需要用户自行安装 Princeton Instruments LightField 及相机/光谱仪驱动。

推荐流程：

1. 确保 LightField 当前处于关闭状态；
2. 启动采谱小助手；
3. 在首页确认 LightField 安装目录；
4. 点击“连接 LightField”；
5. 由程序启动 LightField 后，再刷新并加载实验。

不要在连接前手动启动 LightField。

## 4. 使用 Kinesis 波片架联动采谱

需要用户自行安装 Thorlabs Kinesis，并连接兼容控制器。

首次使用时，在首页填写：

- Kinesis 安装目录；
- 实际控制器序列号。

序列号只保存在本机运行配置中，不应提交到 Git 仓库。

## 5. Python 依赖

主要依赖：

- PySide6
- numpy
- pandas
- scipy
- matplotlib
- openpyxl
- pythonnet

`clr` 由 `pythonnet` 提供，不需要另行安装名为 `clr` 的包。

## 6. 常见启动问题

### PySide6 无法导入

确认已经激活正确环境：

```bash
conda activate caipu-assistant
python -c "import PySide6; print(PySide6.__version__)"
```

### LightField 连接失败

检查：

- LightField 是否在连接前被手动打开；
- 安装目录是否正确；
- 相关 .NET Automation DLL 是否存在；
- 是否有残留 LightField / Python 进程占用资源。

### Kinesis 连接失败

检查：

- Kinesis 安装目录；
- 控制器 USB 连接与供电；
- 序列号是否填写正确；
- 设备是否能在 Kinesis 官方软件中被识别。
