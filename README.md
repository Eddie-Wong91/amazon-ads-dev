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

输入 `/ai 广告转化率如何计算？`，再输入 `/ai 上一条问了哪个指标？`。用 `/new` 清空当前上下文，Ctrl+C 退出。终端模式使用内存映射和临时 Codex 目录，未连接钉钉，显式数据命令仍使用本机配置。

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

- 将获准供模型使用的 Markdown 放在 knowledge/。新会话首次加载该目录顶层全部 Markdown。后续轮次只提交当前问题及本次查询摘要，Codex 负责向模型提供上下文。更新知识文件后用 /new 重新加载。不要放入密码、未授权资料或跨群私有数据。Codex 使用隔离的工作目录和独立配置，关闭 shell、插件、多代理及联网搜索，不加载桌面 MCP。网关自行执行下列两类受限查询。
- `/ai 广告 B000000000 2026-01-01 分析点击和花费` 使用 ADS_ACCOUNT_ID 和 JIEQI_RO_PG* 读取单日数据。仅配置只读数据库账号。部署时将审核过的单条参数化 SELECT 放在 data/daily.sql，依次传入账户、ASIN、日期三个 %s 参数。每次最多返回 20 组，超时 10 秒。先核对报表版本、归因和字段口径，再将结果用于经营决策。
- `/ai 竞品 US B000000000 分析价格和评分` 需 SELLER_ENABLED=1，读取本机 Codex 配置中 ss_mcp 的 HTTPS URL 和 env_http_headers 对应的环境变量。每条有效命令请求一次 asin_detail，可能扣费，返回服务提供的扣次信息。开启前请限制群成员和使用范围。
- 普通提问不会自动查库或调用卖家精灵。当前演示不执行广告变更、定时任务或完整日报文件交付。

本机 .env、data/、knowledge/、reports/、logs/ 不纳入版本控制。对这些文件设置合适的本机访问权限。
