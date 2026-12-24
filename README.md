# 钉钉亚马逊广告助手

每条有效提问只启动一次 Codex CLI。Python 网关处理消息、去重、受理通知、会话映射和结果投递。Codex 在同一次运行中读取知识、编写 SQL 和临时脚本、按需调用卖家精灵、计算指标、校验并提交报告。工具进程负责执行受限操作，不负责决定查询或分析顺序。

## Windows 启动

使用 Python 3.11 或以上版本、已配置 API 密钥的 Codex CLI、已登录并具备群消息和文档权限的 DWS CLI。在项目根目录执行。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
```

- 在 .env 设置单个 DINGTALK_CHAT_ID 和 PostgreSQL 只读账户。DINGTALK_ALLOWED_USERS 为逗号分隔的 sender_open_dingtalk_id，留空允许指定群的全部成员。DINGTALK_PROFILE 可指定 DWS 登录配置。
- 从 CODEX_HOME 或用户目录 .codex 读取 config.toml 和 auth.json，也支持环境变量 OPENAI_API_KEY。SELLER_ENABLED=1 时须有 HTTPS mcp_servers.ss_mcp 及 env_http_headers 引用的环境变量。按实调用可能扣次。
- 可用 AGENT_PYTHON 指向沙箱内能运行的独立 python.exe，默认优先使用 Codex 自带 Python。任务脚本只需标准库。网关及工具进程继续使用项目虚拟环境。
- 从受信任的私有备份恢复 knowledge 目录。入口为 知识库索引.md，配套文件包括 产品档案.md、广告目标配置.md、广告活动目标映射.md、广告数据库表结构及关联关系.md、广告指标计算口径.md、广告数据查询优化指南.md、卖家精灵工具使用说明.md、亚马逊AI广告分析日报模板_V1.3.md 和 钉钉报告交付规范.md。旧模板放在 archive 下。Git 不含业务资料和密钥。
- 只向获准查看同一范围业务数据的可信群开放。建议使用独立 Windows 账户或虚拟机，限制文件读取和数据库授权。工作区沙箱限制写入和 shell 联网，不能保证隔离主机所有可读文件。测试人名单限制发起人，在线报告授权对象仍是整个指定群。

```powershell
.\.venv\Scripts\python.exe -m unittest -q
.\.venv\Scripts\python.exe main.py --local
.\.venv\Scripts\python.exe main.py --check
.\.venv\Scripts\python.exe main.py --live
```

三个模式分别启动。--local 为终端交互，可能调用真实模型、数据库和已启用的 MCP，只在本地生成报告。--check 仅预演订阅。--live 监听指定群并自动引用回复，缺少群 ID 时拒绝启动。单实例全局串行，上一任务完成后才受理下一条。Ctrl+C 退出。

## 消息和会话

- /ai 加自然语言问题，明确要求生成文档时可交付表格。
- /report ASIN US 所有店铺汇总 YYYY-MM-DD 生成跨店日报，也支持单店或所有店铺分别出报。
- /new 解除当前群中本人会话的映射。旧版升级后建议执行一次，避免沿用旧版工具协议。后续追问用 exec resume 恢复原生会话。

main.py 按群和消息 ID 去重。session.py 在 data/sessions.db 保存事件、任务状态及群和发送人对应的 thread ID。原生上下文保存在 data/codex/<用户哈希>/sessions。网关不拼接历史问答。每次执行使用新目录，不自动复用上次的文件。本地模式退出后清理临时会话，任务存档仍保留。

## 执行与核查

codex_client.py 根据 agent/config.template.toml 和 agent/developer_instructions.md 生成独立配置。每次将 agent/AGENTS.md、knowledge 顶层 Markdown 和工具客户端复制到 tasks/<用户哈希>/<任务ID>/work。消息信封包含原始问题、命令、任务 ID、UTC 时间、工作目录、解释器和交付方式。

- tools/runtime.py 读取项目 .env，通过当前任务目录内的 JSON 文件处理工具请求。pg_read.py 支持 --sql-file、--explain 和 --output。只读账户、单条 SELECT 语法检查、只读事务与回滚共同限制查询。执行计划为估算。settings.toml 控制时限、次数、行数和字符数。
- dingtalk_sheet.py validate 生成 output/<标题>/report.json 和 report.html，位于任务目录中，与 work 同级。publish 在正式模式创建电子表格，确认私有范围后写入行数据，回读核对后授予指定群 READER 并复核。只有 delivery.json 记录 shared 才回传链接。HTML 仅供本机查看。
- execution.log 记录工具类别、结果和耗时。投递未知或发布中断时先检查任务目录与在线文件，避免重复发布。SQL、原始结果、报告和会话可能含敏感信息，应限制访问并定期按业务要求清理。

修改知识库后下一条消息会重新复制。修改 .env、settings.toml 或程序后请重启服务。
