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
4. 运行 `.\.venv\Scripts\python.exe main.py --live` 即开始监听指定群并自动回复。未设置单个有效群 ID 时，`--check` 和 `--live` 均会在调用 DWS 前退出。首次用另一个账号测试普通消息、/ai、连续追问和 /new。服务只响应指定群的命令，使用普通文本引用原消息。更改配置后重启。
5. 单实例串行运行，Ctrl+C 停止。DWS 中断后检查登录与订阅权限再重启。按群和消息 ID 去重，投递状态不明时不重发，先核对原群。可在 data/sessions.db 的 events 表检查状态。异常中断可能留下 processing 记录。会话按群和发送人隔离，群消息上限为 2000 字输入，普通回复默认超过 1200 字会截断，日报正文单独存储。

## 十模块日报

在终端或指定群内发送 `/report B000000001 2026-10-13 US`，也可用 `/ai 帮我生成美国站 B000000001 昨天的完整广告日报`。示例 ASIN 请替换。默认处理一个账户、站点和 ASIN，省略日期时按报告时区取昨日。无法确认归属、时区或数据时会提示补充。对话中的普通追问沿用同一会话。涉及明确发布时优先使用 /report，普通提问不会自动建表。

多店模式从本机 knowledge/产品档案.md 读取 Markdown 表前七列（数字 profile_id、两位站点代码、ASIN、店铺、产品、IANA 时区、币种）。同一站点和 ASIN 下每个账户一行，店名唯一。更新档案后先发送 /new。

- `/report B000000001 US 所有店铺分别分析` 串行生成各店的十模块报告。按店返回摘要和链接，缺报或失败单列。复用同一会话，只有第一家开启配置的卖家精灵工具。SQL 限额按每家独立计算。
- `/report B000000001 US 所有店铺汇总 2026-10-13` 生成十模块和第 11 张店铺横向对比表。支持 `/ai 请生成美国站 B000000001 所有店铺昨日的汇总日报`。只说所有店铺时默认汇总，明确要求分别出报时按店执行。
- 汇总要求相同时区和币种。额外执行一次只读分店查询，取 rpt.ads_api_advertised_product_day 最近七个已结束的报告日。各周期独立排除缺日、partial 或币种不符的店铺，保留明确零值，展示覆盖数。今日实时不计，报告日全缺时不发布。汇总 CTR、CPC、CVR、CPA 按合计分子和分母计算，CVR、CPA 使用推广商品购买量。

- 在本机 knowledge/ 顶层保留一份十模块日报模板及产品档案、目标配置、活动映射、工具说明。升级模板后先发 /new。私有档案不随公开仓库分发。
- [settings.toml](settings.toml) 区分 chat 和 report。默认日报使用 high 推理强度，最多 30 条 SQL，每条 60 秒，返回上限 500 行、约 60000 字符，每轮模型调用超时 600 秒。各限额独立，任务总耗时可能更长。串行服务会等到日报处理结束才处理下一条消息。修改配置后重启。
- [report_instructions.md](report_instructions.md) 定义分批输出协议。01 整体概览为九列，10 优化执行清单为十列。校验涵盖模块、表头、行宽、关键指标和指定日期等结构，不能代替实际业务对账。
- 每批通过校验后保存 reports/<编号>/report.json。十个模块齐全后生成带固定首行和首列的 report.html。浏览器打开即可横向浏览。部分存档不代表已完成。--local 始终仅本地交付，仍可能调用配置的模型及数据源。
- 仅 --live 且 report.delivery.output_format 为 dingtalk_sheet 时，DWS 在当前账号的我的文档创建十张空白样式表，设置仅协作者访问后写入业务数据、冻结首行首列并回读表头和行数。通过后添加配置的群为只读协作者并引用回复摘要与链接。**该群全体成员都能查看报告**，请先核对群的访问范围和当前账号的创建、写入、分享权限。使用 local 可保留本地报告并仅发群摘要。
- 发布中断时检查本地 delivery.json 的阶段和节点编号。若创建状态未知，先核查我的文档。不要重新发相同请求以免重复建表。表格未核验时不会发送链接。报告正文不受群聊截断限制，摘要默认最多 800 字。

## 会话续接

首次提问用 `codex exec --json` 建立持久会话，读取 thread.started 事件中的 thread_id。后续使用 `codex exec resume <thread_id>`。每轮 CLI 进程结束后，历史记录由 Codex 保存和管理，网关不拼接历史、不限制问答轮数。模型上下文窗口和自动压缩策略仍然适用。恢复失败时不切换到最近会话。

正式模式下，data/sessions.db 的 threads 表仅保存群、发送人与 thread_id 的映射。data/codex/ 按群和发送人隔离 CODEX_HOME，可能留存明文对话及查询结果，请限制访问。服务重启需保留两处数据。Codex 完成后会话即推进，即使钉钉回执未知也不会回滚。

`/new` 解除当前映射，下一问建立独立会话，旧会话文件仍保留。升级时旧版 sessions 表原样保留，旧版临时会话无法直接 resume，首次提问将建立新会话。

## 修改助手指令

编辑 [developer_instructions.md](developer_instructions.md) 维护数据源选择、查询协议和回复规则。网关在每条新问题开始时读取文件，写入会话配置的 `developer_instructions`。已有会话恢复时可能沿用旧指令。修改后请在相应的群聊中发送 `/new`，再提问以确保使用新版，无需重启服务。文件会随代码公开，勿填写凭据或内部业务资料。

保留 `<!-- postgres:start -->` 和 `<!-- postgres:end -->` 标记。未配置数据库名时，网关会略过这段内容。查询次数、行数和字符数占位符由程序按实际限制替换。工具授权及 SQL 校验仍由程序执行。

## 可选业务数据

- 将获准供模型使用的 Markdown 放在 knowledge/。新会话首次加载该目录顶层全部 Markdown。网关后续只传当前问题。Codex 管理上下文，自行决定是否查询数据。更新知识文件后用 /new 重新加载。模型服务可收到工具结果，勿放入密码、个人信息或未授权资料。
- `/ai 查一下 B000000000 在美国站 2026-01-01 的广告花费和点击量` 可触发临时 SQL 查询。仅配置 JIEQI_RO_PG* 只读连接，留空数据库名禁用。Codex 自行查询元数据、选择表和字段、关联及汇总，不需要预先配置表或启动 PostgreSQL MCP。
- 模型提交单条临时 SQL 脚本，网关用 PostgreSQL 语法解析器校验 SELECT，再用 psycopg 在只读事务中执行并回滚。结果通过 resume 返回原会话。普通问答默认最多 8 次查询，每条语句超时 15 秒，最多返回 200 行、约 32000 字符。不会生成独立脚本文件，SQL 和查询结果可保留在 Codex 会话中。
- **查询范围由数据库角色决定**，所有获准使用该群助手的成员都可能查询该角色可见的跨表、跨账户数据，群成员均可看到回复。使用仅有必要读取权限的角色，并核对函数执行授权及敏感数据范围。只读事务不提供数据保密或外部函数副作用隔离。
- `/ai 帮我查一下美国站 B000000000 的竞品价格和评分` 可调用 ss_mcp。配置 SELLER_ENABLED=1 后，读取本机 Codex 配置中 ss_mcp 的 HTTPS URL 和 env_http_headers 对应的环境变量。仅开放 codex_client.py 列出的查询工具。一次提问可能触发多次付费查询，回复附带 CLI 返回的扣次信息。调用中断后请核对服务端账单。
- 每次启动或 resume 都重建隔离配置。仅自动调用上述卖家精灵查询工具，并按需执行临时只读 SQL。关闭 shell、插件、多代理及联网搜索。修改 .env 后重启网关。更换授权范围时请隔离旧的会话目录和映射，避免从历史上下文读取此前的数据。

本机 .env、data/、knowledge/、reports/、logs/ 不纳入版本控制。对这些文件设置合适的本机访问权限。
