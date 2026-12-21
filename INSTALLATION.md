# 安装与首次配置 · v1.1.44

## 环境

Windows 10/11，64 位 Python（建议 Python 3.12 x64 搭配本包依赖范围）。界面使用 PySide6；NumPy、SciPy、Pandas、Matplotlib 用于数据处理和出图，OpenPyXL、xlrd 用于工作簿；项目数据使用 Python 自带 SQLite。具体版本范围以 requirements.txt 为准。

## 从源码启动

将整个包解压到自己有写权限的独立目录，避免覆盖另一版本；建议源码目录使用较短路径。在含 main.py 的文件夹中打开 PowerShell：

~~~powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe main.py
~~~

若已安装其他兼容的 64 位 Python，可替换创建环境的解释器。离线分析无需 LightField 或 Kinesis。需要仪器控制时，在上述环境执行：

~~~powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-hardware.txt
~~~

另行从供应商安装并配置与硬件匹配的 Princeton Instruments LightField 6.10、Thorlabs Kinesis 软件及驱动。源码包不提供厂商 DLL；安装 Python 依赖不等于安装仪器驱动。

## 首次使用

- 新建项目选择保存位置；「公开版模板」为唯一内置模板。项目设置保存于项目内。导入、复制或打开已有项目时，程序保留其原设置；仅缺少的项目设置采用通用默认值。
- 本机配置保存于 **%LOCALAPPDATA%\CaipuAssistant-Public\machine.json**。不会从其他版本自动导入序列号、最近项目或路径。可手动打开自己的项目。
- **config/app_config.example.json** 是源码附带的通用示例；首次启动会在程序的 **config/** 下生成可编辑配置和命名标签文件。项目模式下的设备设置、采集与分析参数请在项目界面操作。不要把运行后生成的配置连同源码分享。
- 若需要控制硬件，请在「硬件与设备」选择厂商安装路径并填写实际控制器序列号。没有序列号时不会连接 Kinesis。800.0 nm 是占位值；在加载所选 Experiment 后，核实真实 NIR、光栅与中心位置，再确认采谱设置。
- 波片角度、功率、测量位置和延迟应按实际测量填写；默认不代表实测值。数据与程序单独存放，项目定期备份。没有设备时仍可导入数据、处理、拟合与绘图。

## 常见启动问题

若提示缺少模块，请确认安装依赖和启动程序使用的是同一个解释器。若首次配置不能写入，请把完整程序解压到有写权限的位置再启动，不要从 ZIP 预览窗口直接运行。仪器未能连接时，先核对厂商软件能否正常识别设备，再检查程序内安装路径、序列号和当前设备状态。
