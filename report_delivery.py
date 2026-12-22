"""Publish only validated reports. Create empty tabs privately before uploading any business data."""
import json
import logging
import subprocess
from urllib.parse import quote

import dingtalk
from daily_report import COLUMNS, LABELS
from settings import DELIVERY


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def call(config, args, payload=None, *, write=False):
    command = dingtalk.command(config) + args + ["-f", "json"]
    if write:
        command.append("--yes")
    proc = subprocess.run(command, input=encode(payload).encode() if payload is not None else None,
                          capture_output=True, timeout=180, check=True)
    data = json.loads(proc.stdout)
    if not data or any(obj.get("success") is False or obj.get("error") or
                       obj.get("status") in ("partial_success", "unknown", "failed")
                       for obj in objects(data)):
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


def tab_name(key):
    return key + "-" + LABELS[key][0]


def creation_args(layout=COLUMNS):
    tabs, styles = [], []
    for key, columns in layout.items():
        name = tab_name(key)
        end = chr(64 + len(columns))
        tabs.append(dict(name=name, columns=columns, data=[["—"] * len(columns)]))
        widths = [240 if key in ("02", "08", "10") else 138] * len(columns)
        widths[0] = 205
        widths[-1] = 300
        styles.append(dict(name=name, cell_styles=[dict(range=f"A1:{end}1", font_weight="bold",
                                                        background_color="#D5EEEF")],
                           row_sizes=[dict(range="1:1", type="pixel", size=34)],
                           col_sizes=[dict(range=f"{c}:{c}", type="pixel", size=size)
                                      for c, size in zip("ABCDEFGHIJKLMNOPQRSTUVWXYZ", widths)]))
    return ["sheet", "create-with-data", "--name", "广告分析日报", "--sheets", encode(tabs),
            "--styles", encode({"styles": styles})]


def safe_cell(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "@", "+", "-")):
        return "'" + value
    return value


def publish(config, report):
    group = config["DINGTALK_CHAT_ID"]
    if not group.strip() or set(report.tables) != set(report.columns):
        raise ValueError("Invalid group or incomplete report")
    state = report.directory / "delivery.json"

    def checkpoint(stage):
        state.write_text(encode(dict(stage=stage, nodeId=node)), encoding="utf-8")

    node = None
    # A previously attempted creation may already exist remotely.
    with state.open("x", encoding="utf-8") as f:
        f.write(encode({"stage": "creating"}))
    created = call(config, creation_args(report.columns), write=True)
    nodes = {obj["nodeId"] for obj in objects(created) if obj.get("nodeId")}
    if len(nodes) != 1:
        raise RuntimeError("Missing or ambiguous workbook ID")
    node = nodes.pop()
    checkpoint("created")
    call(config, ["drive", "permission", "set-share-scope", "--node", node,
                  "--visibility", "PRIVATE"], write=True)
    call(config, ["drive", "rename", "--node", node, "--name", report.title], write=True)
    tabs = list(objects(call(config, ["sheet", "list", "--node", node])))
    specs = []
    for key, columns in report.columns.items():
        matches = {s["sheetId"] for s in tabs if s.get("sheetId") and
                   (s.get("name") or s.get("sheetName") or s.get("title")) == tab_name(key)}
        if len(matches) != 1:
            raise RuntimeError("Missing or ambiguous worksheet")
        rows = [[safe_cell(x) for x in row] for row in report.tables[key]]
        if key == "01":
            rows += [["报告范围", *map(safe_cell, report.meta.values())],
                     ["核心结论", safe_cell(report.summary)] + [None] * 7]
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
    for spec in specs:
        target = ["--node", node, "--sheet-id", spec["sheetId"]]
        call(config, ["sheet", "update", *target, "--frozen-row-count", "1",
                      "--frozen-column-count", "1"], write=True)
        end = chr(64 + len(spec["columns"])) + str(len(spec["data"]) + 1)
        call(config, ["sheet", "range", "set-style", *target, "--range", "A2:" + end,
                      "--word-wrap", "autoWrap", "--v-align", "top"], write=True)
        response = call(config, ["sheet", "table-get", *target, "--range", "A1:" + end])
        if not any(o.get("columns") == spec["columns"] and isinstance(o.get("data"), list)
                   and len(o["data"]) == len(spec["data"]) and not o.get("hasMore")
                   for o in objects(response)):
            raise RuntimeError("Could not verify worksheet dimensions")
    checkpoint("verified")
    members = [{"type": "CONVERSATION", "id": group, "roleId": "READER"}]
    call(config, ["drive", "permission", "add", "--node", node, "--members", encode(members)], write=True)
    checkpoint("shared")
    return "https://alidocs.dingtalk.com/i/nodes/" + quote(node, safe="")


def deliver(config, report, live):
    local = report.archive()
    summary = report.summary
    if report.scope.get("mode") == "separate" and len(summary) > 150:
        summary = summary[:150] + "…"
    text = f"{report.title}\n{summary}\n"
    if not live:
        return text + f"本地完整日报：{local}"
    if DELIVERY["output_format"] == "local":
        return text + f"已仅保存本地日报，编号 {report.directory.name}"
    try:
        return text + "查看十模块日报 " + publish(config, report)
    except Exception as exc:
        logging.error("在线日报发布状态未确认 %s %s", report.directory.name, type(exc).__name__)
        return text + f"在线发布未确认，已保存本地日报，编号 {report.directory.name}。请勿重复创建。"
