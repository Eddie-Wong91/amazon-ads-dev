"""Validate complete or incremental report turns and archive the same ten tables locally."""
from datetime import date, datetime, timezone
from html import escape
import json
import math
import re
from uuid import uuid4

from settings import ROOT, DELIVERY

SCHEMA = {
    "01": ("整体广告概览", "指标 今日实时 昨日 前日 近3天累计或综合 近3天日均 近7天累计或综合 近7天日均 运营目标"),
    "02": ("整体异常诊断", "现象 影响范围 量化贡献 证据与反证 原因或假设 干预判断"),
    "03": ("广告组合分析", "广告组合 目标 花费 订单 CVR CPA 变化与建议"),
    "04": ("广告位分析", "广告位 活动 花费 点击 CPC 订单 CVR CPA 加价与建议"),
    "05": ("广告活动分析", "活动及ID 目标 花费 点击 订单 CVR CPA 诊断与行动"),
    "06": ("搜索词分析及否定管理", "搜索词 来源 相关性 点击 花费 订单 CVR CPA 否定评估"),
    "07": ("属性词根分析", "属性词根 覆盖搜索词 点击 花费 订单 CVR CPA 重叠及判断"),
    "08": ("增长机会分析", "对象 机会 内部依据 外部依据 风险 待验证动作"),
    "09": ("广告花费浪费分析", "对象 统计窗口 类别 花费 去重口径 确认程度 建议"),
    "10": ("优化执行清单", "优先级 广告目标 对象 数据依据 优化动作 当前值→建议值 幅度依据 预期影响 风险 复盘条件"),
}
OVERVIEW = ["展示量", "点击量", "CTR", "广告花费", "全部归因购买量", "推广商品购买量",
            "CPC", "CVR", "CPA", "销售额及归因辅助指标"]
FIELDS = ("account", "marketplace", "asin", "report_date", "timezone", "currency", "data_cutoff", "attribution")
COLUMNS = {key: fields.split() for key, (_, fields) in SCHEMA.items()}


def is_daily(question):
    return bool(re.search(r"(?:生成|制作|输出|出一份|给我一份|做一份|提供).{0,60}日报", question, re.S)
                and not re.search(r"(?:不要|无需|不用|不必).{0,6}(?:生成|制作|输出|日报)|如何|怎么|日报模板示例|测试一下格式", question))


LABELS = {**SCHEMA, "11": ("店铺横向对比", "")}
COMPARE = ["店铺", "账户ID", "周期", "覆盖情况", *OVERVIEW[:-1], "销售额"]


def prompt(question, scope=None):
    return json.dumps({
        "task": "daily_report", "scope": scope, "request": question,
        "now_utc": datetime.now(timezone.utc).isoformat(),
        "instructions": (ROOT / "report_instructions.md").read_text(encoding="utf-8"),
        "metadata_fields": FIELDS, "summary_limit": DELIVERY["summary_max_chars"],
        "overview_metrics": OVERVIEW,
        "modules": {k: [SCHEMA[k][0], v] for k, v in COLUMNS.items()},
    }, ensure_ascii=False)


def validate_metadata(meta, question):
    if not isinstance(meta, dict) or not all(isinstance(meta.get(k), str) and meta[k].strip() for k in FIELDS):
        raise ValueError("metadata 字段不完整")
    asin = meta["asin"]
    if not re.fullmatch(r"[A-Z0-9]{10}", asin) or not re.fullmatch("[A-Z]{2}", meta["marketplace"]):
        raise ValueError("核对 ASIN 或站点")
    requested = re.findall(r"(?<![a-zA-Z0-9])[a-zA-Z0-9]{10}(?![a-zA-Z0-9])", question)
    if requested and asin not in [x.upper() for x in requested]:
        raise ValueError("ASIN 与请求不符")
    try:
        day = date.fromisoformat(meta["report_date"]).isoformat()
    except ValueError:
        raise ValueError("report_date 须为 YYYY-MM-DD") from None
    explicit = re.findall(r"\d{4}-\d\d-\d\d", question)
    if day != meta["report_date"] or (len(explicit) == 1 and day != explicit[0]):
        raise ValueError("日期与请求不符")
    return {k: meta[k] for k in FIELDS}


def validate_rows(key, rows):
    if key not in SCHEMA or not isinstance(rows, list) or not rows:
        raise ValueError("模块 ID 错误或缺少行")
    if (len(rows) + (3 if key == "01" else 1)) * len(COLUMNS[key]) > 30000:
        raise ValueError("请按影响汇总明细并注明范围，单表含表头不得超过30000格")
    for row in rows:
        if not isinstance(row, list) or len(row) != len(COLUMNS[key]):
            raise ValueError(f"{key} 每行需要 {len(COLUMNS[key])} 列")
        if any(type(v) not in (str, float, int, type(None)) or
               (isinstance(v, float) and not math.isfinite(v)) for v in row):
            raise ValueError(f"{key} 仅允许文本、数字和 null")
        if not str(row[0] or "").strip():
            raise ValueError(f"{key} 缺少行名称")
    if key == "01" and not set(OVERVIEW).issubset({r[0] for r in rows}):
        raise ValueError("01 缺少 overview_metrics 中的指标")


class Report:
    def __init__(self, question, scope=None):
        self.scope = scope or {}
        self.columns = COLUMNS.copy()
        if self.scope.get("mode") == "combined":
            self.columns["11"] = COMPARE
        self.question = question
        self.meta = {}
        self.tables = {}
        self.summary = ""
        self.query_warnings = {}
        self.directory = ROOT / "reports" / uuid4().hex

    def accept(self, item):
        if not isinstance(item, dict) or item.get("type") != "daily_report":
            raise ValueError("请按 daily_report 协议返回 JSON")
        meta = validate_metadata(item.get("metadata", self.meta), self.question)
        if self.scope and any(meta[k] != v for k, v in self.scope["expected"].items()):
            raise ValueError("metadata 必须与 scope.expected 完全一致")
        if self.meta and meta != self.meta:
            raise ValueError("续写时不要更改已确认的 metadata")
        parts = item.get("modules")
        if not isinstance(parts, list) or not parts:
            raise ValueError("modules 须为非空数组")
        batch = {}
        for part in parts:
            if not isinstance(part, dict) or not isinstance(part.get("id"), str):
                raise ValueError("模块需要字符串 id")
            key = part["id"]
            if key in self.tables or key in batch:
                raise ValueError("只提交尚未保存的模块")
            validate_rows(key, part.get("rows"))
            if key != "01" and (len(part["rows"]) + 2) * len(COLUMNS[key]) > 30000:
                raise ValueError("请留出一行记录可能的数据缺失说明。")
            rows = part["rows"]
            if "11" in self.columns:
                if key == "01":
                    self.apply_totals(rows)
                elif any(not isinstance(row[0], str) or row[0].split("｜")[0] not in [*self.scope["shops"].values(), "跨店"]
                         or "｜" not in row[0] for row in rows):
                    raise ValueError("汇总报告 02–10 每行首列须以 店铺名｜ 或 跨店｜ 开头")
            batch[key] = rows
        summary = item.get("summary", self.summary)
        if not isinstance(summary, str) or not summary.strip() or len(summary) > DELIVERY["summary_max_chars"]:
            raise ValueError("请提供不超过 summary_limit 的非空摘要")
        self.meta, self.summary = meta, summary.strip()
        if "11" in self.columns:
            coverage = self.scope["comparison"]["rows"][len(self.scope["shops"])][3]
            prefix = f"报告日{coverage}，各周期范围见表11。"
            if not self.summary.startswith(prefix):
                self.summary = (prefix + self.summary)[:DELIVERY["summary_max_chars"]]
        self.tables.update(batch)
        if "11" in self.columns:
            self.tables["11"] = self.scope["comparison"]["rows"]
        if self.query_warnings and set(self.tables) == set(self.columns):
            affected = "、".join(sorted(self.query_warnings))
            for key, reason in self.query_warnings.items():
                prefix = "跨店｜" if "11" in self.columns else ""
                warning = f"{prefix}辅助数据未核实（{reason}），请人工核查，不视为零。"
                self.tables[key].append([warning] + [None] * (len(self.columns[key]) - 1))
            notice = f"模块 {affected} 存在未核实的辅助数据，覆盖限制见对应模块。"
            self.summary = (notice + self.summary)[:DELIVERY["summary_max_chars"]]
        self.directory.mkdir(parents=True, exist_ok=True)
        record = {"metadata": self.meta, "summary": self.summary, "columns": self.columns,
                  "modules": self.tables, "generated_at": datetime.now(timezone.utc).isoformat()}
        path = self.directory / "report.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
        return [key for key in SCHEMA if key not in self.tables]

    def apply_totals(self, rows):
        totals = self.scope["comparison"]["totals"]
        for i, label in enumerate(OVERVIEW):
            matches = [r for r in rows if r[0] == label]
            if len(matches) != 1:
                raise ValueError("每个概览指标只能出现一次")
            row = matches[0]
            row[1] = None  # The comparable source only covers closed days.
            row[2:8] = [totals[0][i], totals[1][i], totals[2][i], None, totals[3][i], None]
            if i not in (2, 6, 7, 8):
                for pos, days in [(5, 3), (7, 7)]:
                    if row[pos-1] is not None:
                        row[pos] = round(row[pos-1] / days, 2)

    @property
    def title(self):
        label = self.scope["label"] + "_" if self.scope else ""
        return "广告日报_" + label + "_".join(self.meta[k] for k in ("marketplace", "asin", "report_date"))

    def archive(self):
        if set(self.tables) != set(self.columns):
            raise ValueError("十模块未齐")
        def cells(row, tag):
            return "<tr>" + "".join(f"<{tag}>{escape(str(x)) if x is not None else '—'}</{tag}>"
                                    for x in row) + "</tr>"
        html = ['<!doctype html><html lang="zh"><meta charset="utf-8">',
                '<meta name="viewport" content="width=device-width,initial-scale=1">',
                f"<title>{escape(self.title)}</title>",
                """<style>
                body{font:15px/1.6 system-ui;color:#172f48;margin:3vw;background:#f5f8fa}
                section{overflow:auto;max-height:70vh;background:white;border:1px solid #cfdae0}
                table{border-spacing:0;width:100%;font-variant-numeric:tabular-nums}
                th,td{min-width:12em;padding:12px;border-bottom:1px solid #dce6ec;background:white;
                vertical-align:top;white-space:pre-wrap;overflow-wrap:anywhere}
                tr:nth-child(even) td{background:#eef5f6}th{position:sticky;top:0;background:#15445a;
                color:white;z-index:2;text-align:left}td:first-child,th:first-child{position:sticky;left:0;
                font-weight:600;min-width:7em;max-width:11em;box-shadow:2px 0 4px #08293515}
                th:first-child{z-index:3}p{white-space:pre-wrap;max-width:74em;background:white;
                border-left:4px solid #0b8177;padding:1em 1.4em}h2,a{color:#076a68}
                a{display:inline-block;margin:0 1em .45em 0}h1{font-size:clamp(21px,3vw,32px)}
                #m01+section :is(th,td):not(:first-child){min-width:7em;text-align:right}
                h2{margin:1.6em 0 .5em;font-size:20px}h2 a{font-size:14px;float:right}
                </style>""",
                f'<h1 id="top">广告分析日报 · {escape(self.meta["marketplace"])} · '
                f'{escape(self.meta["asin"])} · {escape(self.meta["report_date"])}</h1>',
                "　".join(escape(f"{label} {self.meta[key]}") for label,key in
                         (("账户","account"),("时区","timezone"),("币种","currency"),("截止","data_cutoff"))),
                "<br>" + escape(self.meta["attribution"]), f"<p>{escape(self.summary)}</p>",
                "<nav>" + "".join(f'<a href="#m{k}">{k} {v[0]}</a>' for k,v in LABELS.items() if k in self.columns) + "</nav>"]
        for key in self.columns:
            label = LABELS[key][0]
            html += [f'<h2 id="m{key}">{key} {label}<a href="#top">回到摘要 ↑</a></h2><section><table><thead>', cells(self.columns[key], "th"),
                     "</thead><tbody>", *(cells(row, "td") for row in self.tables[key]),
                     "</tbody></table></section>"]
        path = self.directory / "report.html"
        path.write_text("".join(html) + "</html>", encoding="utf-8")
        return path
