import json
import os
import subprocess
import sys
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4

import codex_client as cli
from task_errors import TaskError
from tools import readonly_sql, sheets
from tools.runtime import Runtime


def workbook():
    return {
        "title": "日报_demo",
        "sheets": [
            {
                "name": "01-概览",
                "columns": ["项目", "昨日", "今日"],
                "data": [["花费", 532.35, None], ["=1", 0, "5.12%"]],
            }
        ],
    }


class Case(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.config = dict(DINGTALK_CHAT_ID="group")


class Client(Case):
    def test_one_process_and_resume(self):
        with (
            patch.dict(
                os.environ,
                {"OPENAI_API_KEY": "demo", "CODEX_HOME": str(self.root), "PGPASSWORD": "do-not-send"},
            ),
            patch("codex_client.tool_process"),
            patch("codex_client.executable", return_value="codex"),
            patch("codex_client.subprocess.run") as run,
            patch.object(cli, "TASKS", self.root / "tasks"),
        ):
            tid = str(uuid4())
            events = [
                {"type": "thread.started", "thread_id": tid},
                {"type": "item.completed", "item": {"type": "command_execution"}},
                {"type": "item.completed", "item": {"type": "file_change"}},
                {
                    "type": "item.completed",
                    "item": {
                        "type": "agent_message",
                        "text": json.dumps({"reply": "42", "status": "completed"}),
                    },
                },
                {"type": "turn.completed"},
            ]
            run.return_value.stdout = "\n".join(map(json.dumps, events)).encode()
            run.return_value.returncode = 0
            base = self.root / "user"
            result, saved, _ = cli.ask("one", None, base)
            self.assertEqual(saved, tid)
            self.assertEqual(result["reply"], "42")
            self.assertEqual(run.call_count, 1)
            self.assertNotIn("resume", run.call_args.args[0])
            work = run.call_args.kwargs["cwd"]
            self.assertTrue((work / "AGENTS.md").exists())
            self.assertFalse((work / ".env").exists())
            self.assertFalse((work / "knowledge/archive").exists())
            cli.ask("two", tid, base)
            self.assertEqual(run.call_count, 2)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("resume") + 1], tid)
            self.assertNotEqual(work, run.call_args.kwargs["cwd"])
            self.assertNotIn("PGPASSWORD", run.call_args.kwargs["env"])
            self.assertNotIn("two", args)
            envelope = json.loads(run.call_args.kwargs["input"])
            self.assertEqual(envelope["message"], "two")
            self.assertNotIn("comparison", envelope)
            config = tomllib.loads((base / "config.toml").read_text(encoding="utf8"))
            self.assertTrue(config["features"]["shell_tool"])
            self.assertFalse(config["sandbox_workspace_write"]["network_access"])
            self.assertNotIn("postgres_sql", config["developer_instructions"])

    def test_cli_failure(self):
        with (
            patch("codex_client.executable", return_value="codex"),
            patch("codex_client.subprocess.run") as run,
        ):
            run.return_value.stdout = b'{"type":"turn.completed"}'
            with self.assertRaises(TaskError):
                cli.run_turn("q", None, self.root, {}, [])

    def test_reject_unconfirmed_link(self):
        data = json.dumps({"status": "completed", "reply": "https://alidocs.dingtalk.com/fake"})
        result = cli.final_result(data, self.root, True, True)
        self.assertEqual(result["status"], "failed")
        self.assertFalse(result["artifacts"])
        self.assertNotIn("fake", result["reply"])

    def test_no_protocol_loop(self):
        with self.assertRaises(TaskError):
            cli.final_result('{"postgres_sql":"select 1"}', self.root, True)

    def test_partial_delivery(self):
        for title, stage in (("one", "shared"), ("two", "verified")):
            folder = self.root / "output" / title
            folder.mkdir(parents=True)
            (folder / "word_delivery.json").write_text(json.dumps(dict(stage=stage, nodeId=title)))
        for answer in ("bad", json.dumps(dict(status="completed", reply="ok"))):
            result = cli.final_result(answer, self.root, True, True)
            self.assertEqual(result["status"], "partial")
            self.assertEqual(result["artifacts"], ["Word one https://alidocs.dingtalk.com/i/nodes/one"])

    def test_no_local_path_in_group(self):
        with (
            patch.dict(os.environ, {"OPENAI_API_KEY": "demo", "CODEX_HOME": str(self.root)}),
            patch("codex_client.tool_process"),
            patch.object(cli, "TASKS", self.root / "tasks"),
            patch.dict(cli.DELIVERY, output_format="local"),
            patch("codex_client.run_turn") as run,
        ):

            def complete(prompt, thread, work, env, bills):
                sheets.archive(workbook(), work.parent / "output" / "demo")
                return json.dumps(dict(status="completed", reply="ok")), str(uuid4())

            run.side_effect = complete
            result, _, _ = cli.ask("q", None, self.root / "user", live=True)
            self.assertNotIn(str(self.root), str(result))
            self.assertIn("仅本机归档", result["artifacts"][0])

    def test_actual_local_process(self):
        work = self.root / "work"
        work.mkdir()
        cli.prepare(work)
        (work / "book.json").write_text(json.dumps(workbook()))
        with cli.tool_process(work, self.root, "", False):
            proc = subprocess.run(
                [sys.executable, "tools/dingtalk_sheet.py", "publish", "--input", "book.json"],
                cwd=work,
                timeout=15,
                capture_output=True,
            )
            self.assertEqual(json.loads(proc.stdout)["status"], "local")
        self.assertTrue((self.root / "output/日报_demo/report.html").exists())


class Tools(Case):
    def test_plan(self):
        for sql in ("DELETE FROM t", "EXPLAIN ANALYZE SELECT 1", "select 1;select 2"):
            self.assertIn("error", readonly_sql.query({}, sql, plan=True))
        rows = list(
            readonly_sql.plan_rows(
                {
                    "Node Type": "Aggregate",
                    "Plans": [{"Node Type": "Seq Scan", "Relation Name": "t", "Filter": "secret"}],
                }
            )
        )
        self.assertEqual(len(rows), 2)
        self.assertNotIn("secret", str(rows))

    def test_scoped_only(self):
        runtime = Runtime(self.config, self.root, False)
        with patch("tools.sheets.publish") as publish:
            result = runtime.handle({"tool": "sheet", "action": "publish", "live": True, "book": workbook()})
            self.assertEqual(result["status"], "local")
            publish.assert_not_called()
        self.assertIn("error", runtime.handle({"tool": "exec"}))

    def test_query_budget(self):
        runtime = Runtime({"JIEQI_RO_PGDATABASE": "demo"}, self.root, False)
        runtime.remaining = 1
        with patch("tools.readonly_sql.query", return_value={"rows": []}) as query:
            request = {"tool": "pg", "sql": "SELECT 42", "plan": True}
            self.assertEqual(runtime.handle(request)["queries_left"], 0)
            self.assertIn("error", runtime.handle(request))
            query.assert_called_once()

    def test_local_html(self):
        book = workbook()
        book["sheets"][0]["data"][0][0] = "<script>"
        sheets.archive(book, self.root)
        html = (self.root / "report.html").read_text(encoding="utf8")
        self.assertNotIn("<script>", html)
        self.assertIn("532.35", html)

    def test_structure(self):
        for value in ([1], ["a", "b", {}], ["a", float("nan"), 1], ["a", 0, "[object Object]"]):
            book = workbook()
            book["sheets"][0]["data"] = [value]
            with self.assertRaises(ValueError):
                sheets.validate(book)

    def test_sheet_readback(self):
        self.assertEqual(sheets.safe_cell(532.35), "532.35")
        self.assertEqual(sheets.safe_cell("=1"), "'=1")
        self.assertTrue(sheets.same(532.35, "532.350"))
        self.assertTrue(sheets.same(None, {}))
        for wrong in ("[object Object]", {}, 532, False):
            self.assertFalse(sheets.same(532.35, wrong))

    @patch("tools.sheets.call")
    def test_publish(self, call):
        book = workbook()

        def fake(cfg, args, payload=None, **kw):
            if args[1] == "create-with-data":
                return {"nodeId": "node"}
            if "get-setting" in args:
                return {"shareScope": {"visibility": "PRIVATE"}}
            if args[:2] == ["sheet", "list"]:
                return {"sheets": [{"name": "01-概览", "sheetId": "a"}]}
            if "table-put" in args:
                self.assertEqual(payload[0]["data"][0][1], "532.35")
            if "table-get" in args:
                return {
                    "columns": ["项目", "昨日", "今日"],
                    "data": [["花费", "532.35", {}], ["'=1", "0", "5.12%"]],
                }
            if "add" in args:
                self.assertEqual(
                    json.loads(args[-1]), [dict(type="CONVERSATION", id="group", roleId="READER")]
                )
            if "permission" in args and "list" in args:
                return {"id": "group", "type": "CONVERSATION", "role": "READER"}
            return {}

        call.side_effect = fake
        self.assertTrue(sheets.publish(self.config, book, self.root).endswith("/node"))
        with self.assertRaises(FileExistsError):
            sheets.publish(self.config, book, self.root)
        for phase in ("get-setting", "table-get", "list"):

            def broken(cfg, args, payload=None, **kw):
                if phase in args and (phase != "list" or "permission" in args):
                    return {
                        "columns": ["项目", "昨日", "今日"],
                        "data": [["花费", "[object Object]", {}], ["'=1", "0", "5.12%"]],
                    }
                return fake(cfg, args, payload, **kw)

            folder = self.root / phase
            folder.mkdir()
            call.reset_mock()
            call.side_effect = broken
            with self.assertRaises(RuntimeError):
                sheets.publish(self.config, book, folder)
            if phase != "list":
                self.assertFalse(any("add" in c.args[1] for c in call.call_args_list))
