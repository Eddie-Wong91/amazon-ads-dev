import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import codex_client
import dingtalk
import main
from session import Sessions
from datetime import date
import tomllib
import postgres_mcp as pg


class Gateway(unittest.TestCase):
    def setUp(self):
        self.config = dict(DINGTALK_CHAT_ID="group", DINGTALK_REPLY="1")
        self.db = Sessions(":memory:")
        self.addCleanup(self.db.close)
        self.send = Mock(return_value=True)
        self.ask = patch("main.ask", return_value=("answer", "tid", [])).start()
        self.addCleanup(patch.stopall)

    def receive(self, text="/ai question", msg="1", **extra):
        event = dict(type=main.GROUP, conversation_id="group", message_id=msg,
                     sender_open_dingtalk_id="u", content=text)
        main.handle({**event, **extra}, self.config, self.db, self.send)

    def test_route(self):
        self.receive("normal")
        self.receive("/air")
        self.receive("/new please")
        self.receive(type="other")
        self.receive(conversation_id="elsewhere")
        self.receive(sender_open_dingtalk_id="")
        self.receive(forward_messages=[{}])
        self.receive(msg="")
        self.config["DINGTALK_ALLOWED_USERS"] = "a,b"
        self.receive()
        self.send.assert_not_called()
        self.receive(sender_open_dingtalk_id="b")
        self.ask.assert_called_once()

    def test_resume_and_reset(self):
        self.receive()
        self.assertIsNone(self.ask.call_args.args[1])
        for i in range(2, 10):
            self.receive(msg=str(i))
            self.assertEqual(self.ask.call_args.args[1], "tid")
        home = self.ask.call_args.args[2]
        self.receive(msg="10", sender_open_dingtalk_id="v")
        self.assertIsNone(self.ask.call_args.args[1])
        self.assertNotEqual(home, self.ask.call_args.args[2])
        self.receive("/new", "11")
        self.assertIsNone(self.db.thread("group", "u"))
        self.assertEqual(self.db.thread("group", "v"), "tid")
        self.receive(msg="12")
        self.assertIsNone(self.ask.call_args.args[1])

    def test_resume_failure_preserves_id(self):
        self.receive()
        self.ask.side_effect = RuntimeError("unavailable")
        with self.assertLogs(level="ERROR"):
            self.receive(msg="2")
        self.assertEqual(self.db.thread("group", "u"), "tid")
        self.assertEqual(self.ask.call_count, 2)

    def test_unknown_no_repeat(self):
        self.send.side_effect = TimeoutError()
        with self.assertLogs(level="ERROR"):
            self.receive()
        self.receive()
        self.send.assert_called_once()
        self.assertEqual(self.db.thread("group", "u"), "tid")
        self.assertEqual(self.db.db.execute("SELECT status FROM events").fetchone()[0], "unknown")

    def test_persistence(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.db"
            db = Sessions(path)
            self.assertTrue(db.claim("a", "1"))
            db.bind("a", "u", "tid")
            db.close()
            db = Sessions(path)
            self.assertEqual(db.thread("a", "u"), "tid")
            self.assertIsNone(db.thread("b", "u"))
            self.assertFalse(db.claim("a", "1"))
            self.assertTrue(db.claim("b", "1"))
            db.db.close()

    def test_no_leak(self):
        self.ask.side_effect = RuntimeError("secret")
        with self.assertLogs(level="ERROR") as log:
            self.receive()
        self.assertNotIn("secret", str(log.output))
        self.assertNotIn("secret", self.send.call_args.args[-1])
        self.assertFalse(self.db.thread("group", "u"))

    def test_mention(self):
        self.ask.return_value = ("<@123> @所有人", "tid", [])
        self.receive()
        self.assertNotIn("@", self.send.call_args.args[-1])

    def test_native_billing(self):
        item = {"result": {"structuredContent": {"billing": {"chargedUnits": 1, "remainingUnits": 7}}}}
        self.ask.return_value = ("answer", "tid", [codex_client.billing_note(item)])
        self.receive("/ai 查一下美国站竞品")
        self.assertIn("扣 1 次，剩余 7 次", self.send.call_args.args[-1])
        self.assertEqual(self.ask.call_args.args[0], "查一下美国站竞品")

    @patch.object(pg, "REPORTS", {"demo.daily"})
    @patch.object(pg, "CONFIG", {"ADS_ACCOUNT_ID": "allowed"})
    @patch.object(pg, "connect")
    def test_report_guards(self, connect):
        day = date(2026, 1, 1)
        for table, end, metrics, filters in [
            ("private.table", day, ["clicks"], {}),
            ("demo.daily", date(2026, 2, 1), ["clicks"], {}),
            ("demo.daily", day, ["invalid"], {}),
            ("demo.daily", day, ["clicks"], {"advertiser_account_id": "other"}),
        ]:
            self.assertIn("error", pg.query_report(table, day, end, metrics, [], filters))
        connect.assert_not_called()

    @patch.object(pg, "REPORTS", {"demo.daily"})
    @patch.object(pg, "CONFIG", {"ADS_ACCOUNT_ID": "specific"})
    @patch.object(pg, "columns", return_value=pg.DIMENSIONS | pg.METRICS)
    @patch.object(pg, "connect")
    def test_report_query(self, connect, columns):
        conn = connect.return_value.__enter__.return_value
        conn.execute.return_value.fetchall.return_value = [{}] * 101
        day = date(2026, 1, 1)
        search = "kids' shoes"
        result = pg.query_report("demo.daily", day, day, ["clicks"], [], {"search_term": search})
        statement, params = conn.execute.call_args.args
        self.assertNotIn(search, statement.as_string())
        self.assertEqual(params, (day, day, search, "specific"))
        self.assertTrue(result["truncated"])
        self.assertEqual(len(result["rows"]), 100)

    def test_fallback_billing(self):
        item = {"result": {"content": [{"text": '{"billing":{"chargedUnits":2}}'}]}}
        self.assertEqual(codex_client.billing_note(item), "卖家精灵本次扣 2 次")

    def test_native_config(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"TEST_KEY": "private-value"}):
            path = Path(tmp)
            (path / "config.toml").write_text(
                '[mcp_servers.unrelated]\ncommand="other"\n[mcp_servers.ss_mcp]\n'
                'url="https://example.org/mcp"\nenv_http_headers={key="TEST_KEY"}')
            env = {}
            raw = codex_client.model_config(path, {"SELLER_ENABLED":"1", "PG_REPORTS":"demo.daily"}, env)
            self.assertEqual(set(tomllib.loads(raw)["mcp_servers"]), {"postgres","ss_mcp"})
            self.assertNotIn("private-value", raw)
            self.assertEqual(env["SELLER_HEADER_0"], "private-value")
            self.assertNotIn("mcp_servers", tomllib.loads(codex_client.model_config(path, {}, {})))

    @patch("dingtalk.executable", return_value="dws")
    @patch("dingtalk.subprocess.run")
    def test_reply(self, run, exe):
        run.return_value.stdout = b'{"data":{"deliveryStatus":"unknown"}}'
        self.assertFalse(dingtalk.reply(self.config, "id", "a & b"))
        self.assertEqual(run.call_args.kwargs["input"], b"a & b")
        self.assertNotIn("a & b", run.call_args.args[0])
        run.return_value.stdout = b'{"data":{"deliveryStatus":"delivered"}}'
        self.assertTrue(dingtalk.reply(self.config, "id", "hello"))
        with self.assertRaises(PermissionError):
            dingtalk.reply({"DINGTALK_CHAT_ID": "group"}, "id", "hello")

    @patch("codex_client.executable", return_value="codex")
    @patch("codex_client.subprocess.run")
    def test_isolation(self, run, exe):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
                "OPENAI_API_KEY": "dummy", "CODEX_HOME": tmp, "PGPASSWORD": "secret"}):
            run.return_value.returncode = 0
            run.return_value.stdout = json.dumps({"type": "item.completed",
                "item": {"type": "agent_message", "text": "ok"}}).encode() + b'\n{"type":"turn.completed"}'
            tid = "01234567-1234-1234-1234-123456789abc"
            start = json.dumps(dict(type="thread.started", thread_id=tid)).encode()
            run.return_value.stdout = start + b"\n" + run.return_value.stdout
            base = Path(tmp) / "isolated"
            self.assertEqual(codex_client.ask("question", None, base), ("ok", tid, []))
            self.assertNotIn("--ephemeral", run.call_args.args[0])
            codex_client.ask("follow-up", tid, base)
            self.assertEqual(json.loads(run.call_args.kwargs["input"]),
                             {"question": "follow-up"})
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("resume")+1], tid)
            with self.assertRaises(RuntimeError):
                codex_client.ask("question", "11234567-1234-1234-1234-123456789abc", base)
            env = run.call_args.kwargs["env"]
            self.assertNotIn("PGPASSWORD", env)
            self.assertNotEqual(tmp, env["CODEX_HOME"])
            self.assertNotIn("question", run.call_args.args[0])
            self.assertIn("read-only", run.call_args.args[0])

    @patch("dingtalk.executable", return_value="dws")
    @patch("dingtalk.subprocess.Popen")
    def test_listener(self, popen, exe):
        proc = popen.return_value.__enter__.return_value
        proc.stdout = [b"bad json", b"[]", b'{"message_id":"abc"}']
        stream = dingtalk.listen(self.config)
        self.assertEqual(next(stream), {"message_id": "abc"})
        stream.close()
        args = popen.call_args.args[0]
        self.assertEqual(args[args.index("--chat-id") + 1], "group")
        self.assertIn("ndjson", args)

    @patch("codex_client.executable", return_value="codex")
    @patch("codex_client.subprocess.run")
    def test_interrupted_turn(self, run, exe):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
                "OPENAI_API_KEY": "dummy", "CODEX_HOME": tmp}):
            run.return_value.returncode = 0
            run.return_value.stdout = b'{"type":"item.completed","item":{"type":"agent_message","text":"pending"}}'
            with self.assertRaises(RuntimeError):
                codex_client.ask("question", None, Path(tmp) / "isolated")
