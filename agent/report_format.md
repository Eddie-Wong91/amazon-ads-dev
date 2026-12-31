# Word 与明细表交付接口

使用信封的 python 生成 UTF-8 JSON。每份报告一个输入文件，含 title、document 和 sheets。交付工具负责生成 Word 和 Excel，不读取工作区中的图片、文档或代码。以下模拟数据仅演示格式。

```json
{
  "title": "广告日报_店铺_US_ASIN_日期",
  "document": {
    "title": "广告运营分析日报",
    "subtitle": "店铺、站点、ASIN、日期、时区、数据截止及覆盖情况",
    "sections": [
      {"heading": "问题诊断与解决方案总览", "blocks": [
        "P01 [[转化率下降]]，需核实样本与归因成熟度。",
        {"table": {"columns": ["问题", "判断", "复查"], "data": [["P01", "[[待验证]]", "对照同期同词表现"]]}}
      ]},
      {"heading": "02 整体异常诊断", "blocks": [
        {"subheading": "转化率变化与异常节点"},
        {"chart": {"kind":"line","sheet":"转化趋势","x":"日期","series":["整体","精准","ASIN定投"],"unit":"CVR (%)","marker":"12/23","caption":"虚线为异常日。缺失值留空。"}},
        {"table": "转化趋势"}
      ]}
    ]
  },
  "sheets": [
    {"name":"转化趋势","columns":["日期","整体","精准","ASIN定投"],"data":[["12/22",5,8,4],["12/23",3,6,null],["12/24",4,7,3]]}
  ]
}
```

- 正文按 sections 顺序排版，每节有 heading 及非空 blocks。每个内容块为纯文本段落，或只有一个键的对象。subheading 为小标题，table 引用工作表名或内嵌只有 columns、data 的表。chart 按示例引用明细中的数值，图注 caption 必填。每段关键短语及内嵌表内异常值用 [[文字]] 标深红加粗，普通表格单元格不放标记，禁止 HTML。
- 图表支持 line 折线及 bar 分组柱状。横轴唯一、按时间或业务顺序排列，1–120 行，series 取 1–6 个唯一列名，空值 null 代表缺测。百分数用数值 5 表示 5%，标明单位。异常标记 marker 可省略，须与横轴值完全相同。每份至多 20 张图。
- 仅正文明确引用的表或图会进入 Word。A4 横向，每表最多 12 列，超出时按共同标识拆为续表。模板要求的核心母表在同一份 Word 内完整展示一次，长表使用续表或附录。其他模块引用表号，后台核查用的明细可仅保留在本地 Excel。不要把工具未共享的内容说成群内可用。
- 示例仅演示数据结构。图表按证据需要选用，不强制绘图。重要外部验证结果融入对应章节，写清来源、窗口及对建议的影响。正文或附录末尾列数据核验与来源。
- 工作簿 1–20 张表，每表最多 26 列、含表头不超过 30000 格。列名非空，不重复。数据行等宽且非空，只有字符串、有限数字或 null。长 ID 写文本，禁止公式、嵌套对象、NaN 或 [object Object]。工作表名最多 31 字，文件标题最多 100 字，使用汉字、字母、数字、空格、下划线或短横线。
- 先用 `python tools/dingtalk_sheet.py validate --input output/report.json` 生成本地文件，核对 word=true、charts 数量和表格。仅在信封 delivery_mode=current_group_reader 且需交付时，对同一输入执行一次 `python tools/dingtalk_sheet.py publish --input output/report.json`。工具依据网关授权决定是否同时发布在线表格。只以 shared 确认成功，等待同一进程，结果不明时停下核查。不要在回复写本地路径或自行拼接链接。
