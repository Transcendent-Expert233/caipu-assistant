# 安装与首次配置 · v1.2.11
Windows 10/11 x64，使用独立的 64 位 Python 环境。本次离线桌面实测 Python 3.10.20；其他组合请核对依赖是否支持。完整解压到有写权限的空目录，勿在 ZIP 预览中运行。
```powershell
py -3.10 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt
.\.venv\Scripts\python main.py
```
离线处理与绘图无需设备驱动。首次打开后在程序目录创建可编辑配置；项目数据库与当前 Windows 用户的设备设置分别保存。config/app_config.example.json 是通用示例，不要求取得任何其他配置。新建项目自带 NIR=800.0 nm 占位值，使用前请按实验实际手动核对；设备端口、序列号和运动轴请按铭牌与设备设置填写。
### 需要连接硬件时
先在同一 Python 环境安装 requirements-hardware.txt。LightField 6.10、64 位 .NET Framework 兼容环境、Thorlabs Kinesis 需按相应硬件和厂商许可自行安装；ELL14K 使用相应串口驱动与 PySerial；ESP301 的 GPIB 连接使用 PyVISA、匹配位数的 NI-VISA 和 NI-488.2。程序不会安装厂商 DLL 和驱动。未准备好设备时不要尝试运动或采集。STOP 只结束当前任务，不能用作机械急停。
### 传输后无法加载组件
核对来源、压缩包散列和完整解压；Windows 的 Zone.Identifier 是否随解压传播取决于工具与策略。只在来源可信、哈希一致且本机策略允许时，处理原 ZIP 属性中的解除锁定选项，然后解压到新的空目录。请勿关闭系统防护。