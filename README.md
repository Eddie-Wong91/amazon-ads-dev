# Amazon Ads Dev

通过钉钉 DWS 接收指定群的文本消息，调用本机 Codex CLI，再用当前钉钉个人账号引用回复。终端模式可单独运行。不会接入桌面上已打开的聊天。

## 本地启动

适用于 Python 3.11+。在项目根目录运行 PowerShell。需要本机已安装并配置好 Codex CLI，群聊还需要 DWS CLI。Windows 支持 PATH 上的原生程序或 npm 默认全局安装目录。使用 API Key 登录，需要 OPENAI_API_KEY 环境变量或 Codex 登录配置中的同名键。模型调用会产生费用。

```powershell
# 已有 .venv 和 .env 时保留原文件
if (!(Test-Path .venv)) { python -m venv .venv }
if (!(Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m unittest -v
.\.venv\Scripts\python.exe main.py --local
```

输入 `/ai 广告转化率如何计算？`，再输入 `/ai 上一条问了哪个指标？`。用 `/new` 清空当前上下文，Ctrl+C 退出。终端模式使用内存映射和临时 Codex 目录，未连接钉钉，启用数据源后仍可能产生 MCP 费用。

## 群聊联调

1. 使用已授权且仅包含测试成员的内部群。将群的 openConversationId 填入 .env 的 DINGTALK_CHAT_ID。多个登录身份时用 DINGTALK_PROFILE 固定一个 profile。
2. DINGTALK_ALLOWED_USERS 留空允许该群全员提问，也可用英文逗号分隔多个 openDingTalkId。**群内所有人均可看到回复**。DWS 默认过滤本人消息，联调请用群内另一个账号发起。
3. 运行 `.\.venv\Scripts\python.exe main.py --check` 预演订阅。该操作不会建立长连接或发送消息。
4. 确认当前账号获准自动回复该群后设 DINGTALK_REPLY=1，运行 `.\.venv\Scripts\python.exe main.py --live`。首次用另一个账号测试普通消息、/ai、连续追问和 /new。服务只响应指定群的命令，使用普通文本引用原消息。更改配置后重启。
5. 单实例串行运行，Ctrl+C 停止。DWS 中断后检查登录与订阅权限再重启。按群和消息 ID 去重，投递状态不明时不重发，先核对原群。可在 data/sessions.db 的 events 表检查状态。异常中断可能留下 processing 记录。会话按群和发送人隔离，群消息上限为 2000 字输入，回答超过 1200 字会截断。

## 会话续接

首次提问用 `codex exec --json` 建立持久会话，读取 thread.started 事件中的 thread_id。后续使用 `codex exec resume <thread_id>`。每轮 CLI 进程结束后，历史记录由 Codex 保存和管理，网关不拼接历史、不限制问答轮数。模型上下文窗口和自动压缩策略仍然适用。恢复失败时不切换到最近会话。

正式模式下，data/sessions.db 的 threads 表仅保存群、发送人与 thread_id 的映射。data/codex/ 按群和发送人隔离 CODEX_HOME，可能留存明文对话及查询结果，请限制访问。服务重启需保留两处数据。Codex 完成后会话即推进，即使钉钉回执未知也不会回滚。

`/new` 解除当前映射，下一问建立独立会话，旧会话文件仍保留。升级时旧版 sessions 表原样保留，旧版临时会话无法直接 resume，首次提问将建立新会话。

## 可选业务数据

- 将获准供模型使用的 Markdown 放在 knowledge/。新会话首次加载该目录顶层全部 Markdown。网关后续只传当前问题。Codex 管理上下文，自行决定是否查询数据。更新知识文件后用 /new 重新加载。模型服务可收到工具结果，勿放入密码、个人信息或未授权资料。
- `/ai 查一下 B000000000 在美国站 2026-01-01 的广告花费和点击量` 可调用 postgres。配置 JIEQI_RO_PG* 为只读连接，PG_REPORTS 为逗号分隔的 schema.table 列表。表需要符合 postgres_mcp.py 中的广告日报字段约定。留空禁用。设置 ADS_ACCOUNT_ID 可限定单账户，留空允许查询这些报表中该数据库角色可读的全部账户。群的访问范围需与数据权限一致。
- postgres 使用项目 Python 以 stdio 运行。list_reports 提供维度和指标，query_report 按维度筛选后汇总生产环境已完成的真实报表。查询最多 31 日、100 组、10 秒。指标有效行数和缺失、截断标记用于核对结果。不同报表 ID 可能覆盖同一时期，不可盲目相加。无任意 SQL 入口。
- `/ai 帮我查一下美国站 B000000000 的竞品价格和评分` 可调用 ss_mcp。配置 SELLER_ENABLED=1 后，读取本机 Codex 配置中 ss_mcp 的 HTTPS URL 和 env_http_headers 对应的环境变量。仅开放 codex_client.py 列出的查询工具。一次提问可能触发多次付费查询，回复附带 CLI 返回的扣次信息。调用中断后请核对服务端账单。
- 每次启动或 resume 都重建隔离配置。仅对上述白名单内的工具允许自动调用。关闭 shell、插件、多代理及联网搜索。修改 .env 后重启网关。更换授权范围时请隔离旧的会话目录和映射，避免从历史上下文读取此前的数据。

本机 .env、data/、knowledge/、reports/、logs/ 不纳入版本控制。对这些文件设置合适的本机访问权限。
