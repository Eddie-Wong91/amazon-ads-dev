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
- 从受信任的私有备份恢复 knowledge 目录。以知识库索引.md 指定的模板及配套资料为准，旧模板放在 archive 下。Git 不含业务资料和密钥。
- 私有知识库还需包含《外部市场数据自主验证规则.md》《搜索词语义及属性词根分析规则.md》《广告位诊断及优化决策规则.md》《广告日报数据核验规范.md》。启用卖家精灵后，即使用户未指定接口，Codex 也可在影响建议时自主发起付费查询。用户可要求仅分析内部数据。工具不可用时明确证据缺口，保留已核实的内部分析。
- 只向获准查看同一范围业务数据的可信群开放。建议使用独立 Windows 账户或虚拟机，限制文件读取和数据库授权。工作区沙箱限制写入和 shell 联网，不能保证隔离主机所有可读文件。测试人名单限制发起人，在线报告授权对象仍是整个指定群。

```powershell
.\.venv\Scripts\python.exe -m unittest -q
.\.venv\Scripts\python.exe main.py --local
.\.venv\Scripts\python.exe main.py --check
.\.venv\Scripts\python.exe main.py --live
```

三个模式分别启动。--local 为终端交互，可能调用真实模型、数据库和已启用的 MCP，只在本地生成报告。--check 仅预演订阅。--live 监听指定群并自动引用回复，缺少群 ID 时拒绝启动。单实例全局串行，上一任务完成后才受理下一条。Ctrl+C 退出。

## 消息和会话

- /ai 加自然语言问题，明确要求生成报告时可交付 Word。
- `/report ASIN US 所有店铺汇总 YYYY-MM-DD` 生成图文 Word 日报和本地 Excel 明细，也支持单店或所有店铺分别出报。正式模式默认只共享 Word。
- 要同时发布在线表格，在当条指令末尾空格后加 `--share-sheet` 或 `同时发布在线表格`。例如 `/report ASIN US 所有店铺汇总 YYYY-MM-DD --share-sheet`。只在本地生成则追加 `--local-only` 或 `仅本地保存`。只识别末尾的模式后缀，不从历史消息继承。服务的 --local 或 settings.toml 中 output_format="local" 始终禁止在线发布。
- /new 解除当前群中本人会话的映射。旧版升级后建议执行一次，避免沿用旧版工具协议。后续追问用 exec resume 恢复原生会话。

main.py 按群和消息 ID 去重。session.py 在 data/sessions.db 保存事件、任务状态及群和发送人对应的 thread ID。原生上下文保存在 data/codex/<用户哈希>/sessions。网关不拼接历史问答。每次执行使用新目录，不自动复用上次的文件。本地模式退出后清理临时会话，任务存档仍保留。

## 执行与核查

codex_client.py 根据 agent/config.template.toml 和 agent/developer_instructions.md 生成独立配置。每次将 agent/AGENTS.md、knowledge 顶层 Markdown 和工具客户端复制到 tasks/<用户哈希>/<任务ID>/work。消息信封包含原始问题、命令、任务 ID、UTC 时间、工作目录、解释器和交付方式。

- tools/runtime.py 读取项目 .env，通过当前任务目录内的 JSON 文件处理工具请求。pg_read.py 支持 --sql-file、--explain 和 --output。只读账户、单条 SELECT 语法检查、只读事务与回滚共同限制查询。执行计划为估算。settings.toml 控制时限、次数、行数和字符数。
- 交付协议见 [agent/report_format.md](agent/report_format.md)，每次任务都会复制到 work。工具进程使用项目环境的 python-docx、matplotlib 及 openpyxl。Windows 使用微软雅黑。dingtalk_sheet.py validate 根据 JSON 生成任务目录下的 output/<标题>/report.docx、report.xlsx、report.html 和 report.json，与 work 同级。Word 采用 A4 横向，每表最多 12 列，跨页重复表头。图表只引用本次明细列，按需插入正文。
- publish 在正式模式通过 DWS drive +upload 上传 Word，回读名称、大小及可用的摘要，收紧为私有后授予指定群 READER 并复核。在线表格另需本次消息明确启用，先确认私有范围再写入数据并核对。分别记录 word_delivery.json 和 delivery.json。只回传已确认 shared 的链接，出现部分成功时不要重传。正式模式需要 output_format="dingtalk_word"。
- execution.log 记录工具类别、结果和耗时。投递未知或发布中断时先检查任务目录与在线文件，避免重复发布。SQL、原始结果、报告和会话可能含敏感信息，应限制访问并定期按业务要求清理。

修改知识库后下一条消息会重新复制。修改 .env、settings.toml 或程序后请重启服务。
