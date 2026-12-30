"""Run one isolated Codex turn. Never forward the gateway's environment."""

import json
import logging
import os
import re
import shutil
import subprocess
import sys
import time
import tomllib
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote
from uuid import UUID, uuid4

from settings import CHAT, DELIVERY
from task_errors import TaskError, model_error

SELLER_TOOLS = """
ads_insights_lookup asin_content_list asin_coreKeyword_trend asin_detail asin_list
asin_prediction_sales asin_related_list asin_review_list asin_review_list_extended
asin_sales_trend bsr_prediction_sales category_ai_feature_list category_demand_report
category_demand_trend category_report_detail category_search category_stats_list
category_top_list category_trend keepa_trend keyword_aba_list keyword_aba_trend
keyword_asin_list keyword_batch_info keyword_conversion_analysis keyword_google_trend
keyword_related_list keyword_trend quota_remaining
""".split()

ROOT = Path(__file__).resolve().parent
TASKS = ROOT / "tasks"


def executable(name):
    # Avoid cmd.exe batch expansion of any values supplied by third parties.
    if path := shutil.which(name + (".exe" if os.name == "nt" else "")):
        return path
    npm = Path(os.environ.get("APPDATA", "")) / "npm/node_modules"
    if name == "codex":
        matches = list(npm.glob("@openai/codex/node_modules/@openai/codex-win32-*/vendor/*/bin/codex.exe"))
        if len(matches) == 1:
            return str(matches[0])
    elif (npm / "dingtalk-workspace-cli/vendor/dws.exe").is_file():
        return str(npm / "dingtalk-workspace-cli/vendor/dws.exe")
    raise FileNotFoundError(name)


def model_config(home, config, env, limits=CHAT):
    path = home / "config.toml"
    settings = tomllib.loads(path.read_text(encoding="utf-8-sig")) if path.exists() else {}
    rules = (ROOT / "agent/developer_instructions.md").read_text(encoding="utf-8-sig")
    template = (ROOT / "agent/config.template.toml").read_text(encoding="utf-8-sig")
    lines = ["model_reasoning_effort = " + json.dumps(limits["reasoning_effort"])]
    lines.append("developer_instructions = " + json.dumps(rules, ensure_ascii=False))
    for name in ("model", "model_provider"):
        if name in settings:
            lines.append(f"{name} = {json.dumps(settings[name])}")
    provider = settings.get("model_provider", "openai")
    if provider != "openai":
        info = settings["model_providers"][provider]
        lines.append(f"[model_providers.{json.dumps(provider)}]")
        for name in ("name", "base_url", "wire_api", "requires_openai_auth"):
            if name in info:
                lines.append(f"{name} = {json.dumps(info[name])}")
    lines.append(template)
    if config.get("SELLER_ENABLED") == "1":
        seller = settings["mcp_servers"]["ss_mcp"]
        if not seller["url"].startswith("https://"):
            raise ValueError("HTTPS required")
        lines += [
            "[mcp_servers.ss_mcp]",
            'default_tools_approval_mode = "approve"',
            "enabled_tools = " + json.dumps(SELLER_TOOLS),
            "url = " + json.dumps(seller["url"]),
            "startup_timeout_sec = 25",
            "[mcp_servers.ss_mcp.env_http_headers]",
        ]
        for index, (header, source) in enumerate(seller["env_http_headers"].items()):
            target = f"SELLER_HEADER_{index}"
            env[target] = os.environ[source]
            lines.append(f'{json.dumps(header)} = "{target}"')
    return "\n".join(lines)


def billing_note(item):
    result = item.get("result") or {}
    payload = result.get("structured_content") or result.get("structuredContent") or {}
    if not isinstance(payload, dict):
        payload = {}
    if not payload:
        for block in result.get("content") or []:
            try:
                value = json.loads(block.get("text", ""))
            except ValueError:
                continue
            if isinstance(value, dict) and "billing" in value:
                payload = value
                break
    billing = payload.get("billing") or {}
    if item.get("tool") == "quota_remaining" and "remainingUnits" in payload:
        billing = {"chargedUnits": 0, **billing, "remainingUnits": payload["remainingUnits"]}
    note = f"卖家精灵本次扣 {billing.get('chargedUnits', '未知')} 次"
    if "remainingUnits" in billing:
        note += f"，剩余 {billing['remainingUnits']} 次"
    return note


# CLI 0.154 emits this warning as a severity-less error before turn.started.
METADATA_FALLBACK = re.compile(
    r"Model metadata for `[^`\r\n]+` not found\. Defaulting to fallback metadata; "
    r"this can degrade performance and cause issues\."
)


def run_turn(prompt, thread_id, work, env, bills, limits=CHAT):
    args = [executable("codex"), "exec", "--sandbox", "workspace-write"]
    if thread_id:
        args.extend(["resume", thread_id])
    args.extend(["--skip-git-repo-check", "--json", "-"])
    result = subprocess.run(
        args,
        input=prompt.encode(),
        capture_output=True,
        cwd=work,
        env=env,
        timeout=limits["codex_timeout_seconds"],
    )
    answer = ""
    started = None
    completed = False
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            raise model_error(line.decode(errors="replace")) from None
        if event["type"] == "thread.started":
            started = str(UUID(event["thread_id"]))
            if thread_id and started != thread_id:
                raise TaskError("resume", "Codex 会话恢复失败，请发送 /new 后重试。")
        if event["type"] == "turn.completed":
            completed = True
        if event["type"] in ("turn.failed", "error"):
            raise model_error(event)
        if event["type"] == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message":
                answer = item["text"].strip()
            elif item["type"] == "tool_call" and item["tool"] == "exec":
                # CLI tool-discovery wrapper. Actual MCP calls have separate events.
                continue
            elif item["type"] == "mcp_tool_call":
                if item["server"] == "ss_mcp":
                    bills.append(billing_note(item))
                else:
                    raise RuntimeError("Unexpected server")
            elif item["type"] == "error":
                if item.get("severity") == "warning":
                    continue
                if item.get("severity") is None and METADATA_FALLBACK.fullmatch(item.get("message") or ""):
                    logging.debug("Codex CLI 未识别模型元数据，已采用默认值。")
                    continue
                raise model_error(item)
            elif item["type"] not in (
                "reasoning",
                "command_execution",
                "file_change",
                "todo_list",
                "plan_update",
            ):
                raise RuntimeError("Unexpected tool use")
    if result.returncode or not started or not completed or not answer:
        raise model_error(result.stderr.decode(errors="replace") if isinstance(result.stderr, bytes) else "")
    return answer, started


@contextmanager
def tool_process(work, record, group, online, share_sheet=False):
    """Run the local tools separately; no SQL, workbooks or credentials enter the CLI protocol."""
    mode = ("both" if share_sheet else "word") if online else "local"
    args = [sys.executable, "-m", "tools.runtime", str(work), str(record), mode]
    with subprocess.Popen(args, cwd=ROOT, stdin=subprocess.PIPE) as child:
        try:
            child.stdin.write((group + "\n").encode())
            child.stdin.flush()
            deadline = time.monotonic() + 12
            while not (record / "ready").exists():
                if child.poll() is not None or time.monotonic() > deadline:
                    raise TaskError("tools", "本地工具未启动，请检查项目环境和群配置。")
                time.sleep(0.1)
            yield
        finally:
            if child.stdin:
                child.stdin.close()
            (record / "stop").touch()
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()


def prepare(work):
    for name in ("knowledge", "tools", "sql", "data", "analysis", "output"):
        (work / name).mkdir()
    shutil.copyfile(ROOT / "agent/AGENTS.md", work / "AGENTS.md")
    shutil.copyfile(ROOT / "agent/report_format.md", work / "report_format.md")
    for path in (ROOT / "knowledge").glob("*.md"):
        shutil.copyfile(path, work / "knowledge" / path.name)
    for name in ("pg_read.py", "channel.py", "dingtalk_sheet.py"):
        shutil.copyfile(ROOT / "tools" / name, work / "tools" / name)


def final_result(answer, record, online, require_document=False, share_sheet=False):
    try:
        data = json.loads(answer.strip(" \t\r\n\ufeff\u200b\u200c\u200d"))
    except ValueError:
        data = None
    links = []
    incomplete = False
    for folder in sorted((record / "output").glob("*")):
        if not any(folder.iterdir()):
            continue
        if not online:
            for filename in ("report.docx", "report.xlsx", "report.html"):
                if (folder / filename).exists():
                    links.append(str(folder / filename))
            if require_document and not (folder / "report.docx").exists():
                incomplete = True
            continue
        states = [("word_delivery.json", "Word ")]
        if share_sheet:
            states.append(("delivery.json", "明细表 "))
        for filename, label in states:
            state = folder / filename
            if not state.exists():
                incomplete = True
                continue
            delivery = json.loads(state.read_text(encoding="utf8"))
            if delivery["stage"] == "shared":
                links.append(
                    label + folder.name + " https://alidocs.dingtalk.com/i/nodes/"
                    + quote(delivery["nodeId"], safe="")
                )
            else:
                incomplete = True
    if (
        not isinstance(data, dict)
        or not isinstance(data.get("reply"), str)
        or not data["reply"].strip()
        or (data.get("status") not in ("completed", "partial", "failed"))
    ):
        if links or incomplete:
            return dict(
                status="partial" if links else "failed",
                artifacts=links,
                reply="模型摘要缺失，请核对已生成的报告和任务记录，勿重复发布。",
            )
        raise TaskError("output", "模型未返回有效结果，请先核查任务存档，勿重复发布。")
    reply = re.sub(r"https?://alidocs\.dingtalk\.com/\S+", "", data["reply"])
    if require_document and not links and data["status"] == "completed":
        incomplete = True
    if incomplete:
        notice = "报告交付未确认，请核对任务存档，勿重复发布。"
        if online and share_sheet and links and all(item.startswith("Word ") for item in links):
            notice = "Word 已共享，在线表格交付未确认，请核对任务存档，勿重复发布。"
        reply = notice + (
            reply if data["status"] != "completed" else ""
        )
        data["status"] = "partial" if links else "failed"
    return dict(status=data["status"], reply=reply, artifacts=links)


def ask(question, thread_id, base, config=None, *, command="ai", request_id=None, live=False, bills=None):
    config = config or {}
    bills = [] if bills is None else bills
    if thread_id and str(UUID(thread_id)) != thread_id:
        raise ValueError("Invalid thread ID")
    request_id = request_id or uuid4().hex
    if not re.fullmatch("[0-9a-f]{32}", request_id):
        raise ValueError("Invalid task")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    key = (
        os.getenv("OPENAI_API_KEY")
        or json.loads((home / "auth.json").read_text(encoding="utf-8-sig"))["OPENAI_API_KEY"]
    )
    if not key:
        raise ValueError("API key required")
    base = base.resolve()
    base.mkdir(parents=True, exist_ok=True)
    record = TASKS / base.name / request_id
    work = record / "work"
    work.mkdir(parents=True)
    prepare(work)
    env = {
        k: os.environ[k]
        for k in (
            "PATH",
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "COMSPEC",
            "PATHEXT",
            "LOCALAPPDATA",
            "USERPROFILE",
            "APPDATA",
            "HOME",
        )
        if k in os.environ
    }
    env.update(CODEX_HOME=str(base), CODEX_API_KEY=key)
    (base / "config.toml").write_text(model_config(home, config, env), encoding="utf8")
    embedded = Path.home() / ".cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe"
    python = config.get("AGENT_PYTHON") or str(embedded if embedded.is_file() else sys.executable)
    online = live and DELIVERY["output_format"] == "dingtalk_word" and not re.search(
        r"(?:^|\s)(?:--local-only|仅本地保存)$", question.strip()
    )
    share_sheet = online and bool(re.search(r"(?:^|\s)(?:--share-sheet|同时发布在线表格)$", question.strip()))
    envelope = dict(
        command=command,
        message=question,
        request_id=request_id,
        python=python,
        now_utc=datetime.now(timezone.utc).isoformat(),
        workspace=str(work),
        delivery_mode="current_group_reader" if online else "local",
        online_sheet=share_sheet,
    )
    try:
        with tool_process(work, record, config.get("DINGTALK_CHAT_ID") or "", online, share_sheet):
            answer, started = run_turn(json.dumps(envelope, ensure_ascii=False), thread_id, work, env, bills)
    except (TaskError, subprocess.TimeoutExpired) as exc:
        if not any((record / "output").glob("*/report.json")):
            raise
        logging.warning("任务 %s 摘要异常 %s", request_id, type(exc).__name__)
        answer, started = "", thread_id
    result = final_result(answer, record, online, command == "report", share_sheet)
    if live and not online and result["artifacts"]:
        result["artifacts"] = [f"仅本机归档，任务编号 {request_id}"]
    return result, started, bills
