# Security and Sensitive Information

本项目不需要在源码中保存用户密码或访问令牌。

请勿在源码、Issue、Pull Request 或附件中提交以下信息：
- API key、token、密码、license key；
- 设备唯一序列号；
- 内部网络地址或共享路径；
- 用户名、邮箱或其他个人信息；
- 未公开实验数据、样品信息或内部项目名称。

本地运行配置 `config/app_config.json`、命名标签配置 `config/naming_tags.json`、日志和实验数据不应提交到版本库。仓库提供的示例配置不包含真实设备编号或实验参数。

如果发现个人信息或敏感凭据已经进入 Git 历史，请不要只删除当前文件；应先评估影响，再按 GitHub 关于清理仓库历史的流程处理。若涉及可用凭据，应先撤销或轮换。
