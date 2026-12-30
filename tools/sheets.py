"""Publish only validated reports. Create empty tabs privately before uploading any business data."""

import json
import math
import re
import subprocess
from decimal import Decimal, InvalidOperation
from html import escape
from urllib.parse import quote

import dingtalk


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def call(config, args, payload=None, *, write=False, cwd=None):
    command = dingtalk.command(config) + args + ["-f", "json"]
    if write:
        command.append("--yes")
    proc = subprocess.run(
        command,
        cwd=cwd,
        input=encode(payload).encode() if payload is not None else None,
        capture_output=True,
        timeout=180,
        check=True,
    )
    data = json.loads(proc.stdout)
    if not data or any(
        obj.get("ok") is False
        or obj.get("outcome") in ("failed", "unknown", "partial_success")
        or obj.get("success") is False
        or obj.get("error")
        or obj.get("status") in ("partial_success", "unknown", "failed")
        for obj in objects(data)
    ):
        raise RuntimeError("Unconfirmed DWS operation")
    return data


def objects(data):
    if isinstance(data, list):
        for item in data:
            yield from objects(item)
    elif isinstance(data, dict):
        yield data
        for value in data.values():
            yield from objects(value)


def validate(book):
    if (
        not isinstance(book, dict)
        or not isinstance(book.get("title"), str)
        or not re.fullmatch(r"[\w .（）()｜-]{1,100}", book["title"])
    ):
        raise ValueError("title 须为 1–100 个汉字、字母、数字、空格或常用连接符")
    sheets = book.get("sheets")
    if not isinstance(sheets, list) or not 1 <= len(sheets) <= 20:
        raise ValueError("sheets 需要 1–20 张表")
    names = set()
    for pos, tab in enumerate(sheets, 1):
        name, cols, rows = (tab.get(k) for k in ("name", "columns", "data"))
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[\w .（）()｜-]{1,31}", name)
            or not name.strip()
            or name.casefold() in names
        ):
            raise ValueError(f"第 {pos} 张表名称无效或重复")
        names.add(name.casefold())
        if (
            not isinstance(cols, list)
            or not 1 <= len(cols) <= 26
            or not all(
                isinstance(c, str)
                and c.strip()
                and len(c) <= 80
                and "[object Object]" not in c
                and safe_cell(c) == c
                for c in cols
            )
            or len(set(cols)) != len(cols)
        ):
            raise ValueError(f"第 {pos} 张表的表头无效")
        if not isinstance(rows, list) or not rows or (len(rows) + 1) * len(cols) > 30000:
            raise ValueError(f"第 {pos} 张表为空或超过 30000 格")
        for i, row in enumerate(rows, 2):
            if not isinstance(row, list) or len(row) != len(cols):
                raise ValueError(f"第 {pos} 张表第 {i} 行应为 {len(cols)} 列")
            if any(
                type(v) not in (str, int, float, type(None))
                or (isinstance(v, float) and not math.isfinite(v))
                or "[object Object]" in str(v)
                for v in row
            ):
                raise ValueError(f"第 {pos} 张表第 {i} 行存在无效值")
    return sheets


def archive(book, directory):
    sheets = validate(book)
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "report.json").write_text(encode(book), encoding="utf8")
    html = [
        '<!doctype html><meta charset="utf-8"><style>body{font:15px system-ui;color:#16344a}'
        "section{overflow:auto;max-height:72vh}table{border-spacing:0}td,th{min-width:8em;"
        "padding:10px;border:1px solid #dae4ec;white-space:pre-wrap;background:white}"
        "tr:nth-child(even) td{background:#eef6f8}td:first-child,th:first-child{position:sticky;left:0}"
        "th{position:sticky;top:0;background:#164458;color:white;z-index:1}th:first-child{z-index:2}"
        "</style><h1>" + escape(book["title"]) + "</h1>"
    ]
    for sheet in sheets:
        html.append("<h2>" + escape(sheet["name"]) + "</h2><section><table>")
        for i, row in enumerate([sheet["columns"], *sheet["data"]]):
            tag = "th" if i == 0 else "td"
            html.append(
                "<tr>"
                + "".join(f"<{tag}>{escape(str(x)) if x is not None else '—'}</{tag}>" for x in row)
                + "</tr>"
            )
        html.append("</table></section>")
    (directory / "report.html").write_text("".join(html), encoding="utf8")


def creation_args(sheets):
    tabs, styles = [], []
    for sheet in sheets:
        name, columns = sheet["name"], sheet["columns"]
        end = chr(64 + len(columns))
        tabs.append(dict(name=name, columns=columns, data=[["—"] * len(columns)]))
        widths = [
            min(340, max(138, 16 * max(len(str(v)) for v in col) + 24))
            for col in zip(columns, *sheet["data"][:50])
        ]
        widths[0] = 205
        widths[-1] = 300
        styles.append(
            dict(
                name=name,
                cell_styles=[dict(range=f"A1:{end}1", font_weight="bold", background_color="#D5EEEF")],
                row_sizes=[dict(range="1:1", type="pixel", size=34)],
                col_sizes=[
                    dict(range=f"{c}:{c}", type="pixel", size=size)
                    for c, size in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", widths)
                ],
            )
        )
    return [
        "sheet",
        "create-with-data",
        "--name",
        "广告分析日报",
        "--sheets",
        encode(tabs),
        "--styles",
        encode({"styles": styles}),
    ]


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "@", "+", "-")):
        return "'" + value
    if isinstance(value, float):
        return format(Decimal(str(value)), "f")
    if isinstance(value, int) and abs(value) >= 10**15:
        return str(value)
    return value


def same(expected, actual):
    if expected in (None, ""):
        return actual in (None, "", {})
    if actual == "[object Object]" or isinstance(actual, (dict, list, bool)):
        return False
    if isinstance(expected, (float, int)):
        try:
            return Decimal(str(expected)) == Decimal(str(actual))
        except InvalidOperation:
            return False
    return actual in (expected, safe_cell(expected))


def matches_table(table, sheet):
    data = table.get("data")
    return (
        table.get("columns") == sheet["columns"]
        and not table.get("hasMore")
        and isinstance(data, list)
        and len(data) == len(sheet["data"])
        and all(
            isinstance(row, list)
            and len(row) == len(original)
            and all(same(v, w) for v, w in zip(original, row))
            for original, row in zip(sheet["data"], data)
        )
    )


def private(config, node):
    settings = call(config, ["drive", "permission", "get-setting", "--node", node])
    if not any((o.get("shareScope") or {}).get("visibility") == "PRIVATE" for o in objects(settings)):
        raise RuntimeError("Private scope unverified")


def publish(config, book, directory):
    sheets = validate(book)
    group = config["DINGTALK_CHAT_ID"]
    if not group.strip():
        raise ValueError("Invalid group or incomplete report")
    state = directory / "delivery.json"

    def checkpoint(stage):
        tmp = state.with_suffix(".tmp")
        tmp.write_text(encode(dict(stage=stage, nodeId=node)), encoding="utf-8")
        tmp.replace(state)

    node = None
    # A previously attempted creation may already exist remotely.
    with state.open("x", encoding="utf-8") as f:
        f.write(encode({"stage": "creating"}))
    created = call(config, creation_args(sheets), write=True)
    nodes = {obj["nodeId"] for obj in objects(created) if obj.get("nodeId")}
    if len(nodes) != 1:
        raise RuntimeError("Missing or ambiguous workbook ID")
    node = nodes.pop()
    checkpoint("created")
    call(
        config,
        ["drive", "permission", "set-share-scope", "--node", node, "--visibility", "PRIVATE"],
        write=True,
    )
    private(config, node)
    call(config, ["drive", "rename", "--node", node, "--name", book["title"]], write=True)
    tabs = list(objects(call(config, ["sheet", "list", "--node", node])))
    specs = []
    for sheet in sheets:
        columns = sheet["columns"]
        matches = {
            s["sheetId"]
            for s in tabs
            if s.get("sheetId") and (s.get("name") or s.get("sheetName") or s.get("title")) == sheet["name"]
        }
        if len(matches) != 1:
            raise RuntimeError("Missing or ambiguous worksheet")
        rows = [[safe_cell(x) for x in row] for row in sheet["data"]]
        specs.append(dict(sheetId=matches.pop(), columns=columns, data=rows))
    checkpoint("writing")
    # stdin avoids the Windows command length limit and exposing report data in argv.
    batch = []
    size = 0
    for spec in specs:
        cells = len(spec["columns"]) * (1 + len(spec["data"]))
        if size + cells > 30000:
            call(config, ["sheet", "table-put", "--node", node, "--sheets", "-"], batch, write=True)
            batch, size = [], 0
        batch.append(spec)
        size += cells
    call(config, ["sheet", "table-put", "--node", node, "--sheets", "-"], batch, write=True)
    for spec, original in zip(specs, sheets):
        target = ["--node", node, "--sheet-id", spec["sheetId"]]
        call(
            config,
            ["sheet", "update", *target, "--frozen-row-count", "1", "--frozen-column-count", "1"],
            write=True,
        )
        end = chr(64 + len(spec["columns"])) + str(len(spec["data"]) + 1)
        call(
            config,
            [
                "sheet",
                "range",
                "set-style",
                *target,
                "--range",
                "A2:" + end,
                "--word-wrap",
                "autoWrap",
                "--v-align",
                "top",
            ],
            write=True,
        )
        response = call(config, ["sheet", "table-get", *target, "--range", "A1:" + end])
        if not any(matches_table(o, original) for o in objects(response)):
            raise RuntimeError("Worksheet values unverified")
    checkpoint("verified")
    share_reader(config, node)
    checkpoint("shared")
    return "https://alidocs.dingtalk.com/i/nodes/" + quote(node, safe="")


def share_reader(config, node):
    group = config["DINGTALK_CHAT_ID"]
    members = [{"type": "CONVERSATION", "id": group, "roleId": "READER"}]
    call(config, ["drive", "permission", "add", "--node", node, "--members", encode(members)], write=True)
    private(config, node)
    permissions = call(config, ["drive", "permission", "list", "--node", node])
    if not any(
        o.get("id") == group and o.get("type") == "CONVERSATION" and o.get("role") == "READER"
        for o in objects(permissions)
    ):
        raise RuntimeError("Group permissions unverified")
