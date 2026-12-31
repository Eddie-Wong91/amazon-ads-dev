import json
import tomllib
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import codex_client
import dingtalk
import main
import task_errors
from session import Sessions
from tools import readonly_sql as pg


class Gateway(unittest.TestCase):
    def setUp(self):
        self.config = dict(DINGTALK_CHAT_ID="group")
        self.db = Sessions(":memory:")
        self.addCleanup(self.db.close)
        self.send = Mock(return_value=True)
        self.ask = patch(
            "main.ask", return_value=({"reply": "answer", "status": "completed"}, "tid", [])
        ).start()
        self.addCleanup(patch.stopall)

    def receive(self, text="/ai question", msg="1", **extra):
        event = dict(
            type=main.GROUP,
            conversation_id="group",
            message_id=msg,
            sender_open_dingtalk_id="u",
            content=text,
        )
        main.handle({**event, **extra}, self.config, self.db, self.send)

    def test_receipt_order_and_deduplication(self):
        event = dict(
            type=main.GROUP,
            conversation_id="group",
            message_id="1",
            sender_open_dingtalk_id="u",
            content="/report B000000001",
        )
        self.send.side_effect = [TimeoutError(), True]

        def analyze(*args, **kwargs):
            self.assertEqual(self.send.call_count, 1)
            self.assertTrue(self.send.call_args.kwargs["receipt"])
            return {"reply": "done", "status": "completed"}, "tid", []

        self.ask.side_effect = analyze
        with self.assertLogs(level="WARNING"):
            for _ in range(2):
                main.handle(event, self.config, self.db, self.send, live=True)
        self.assertEqual(self.send.call_count, 2)
        self.assertIn("done", self.send.call_args.args[2])
        self.assertEqual(self.db.db.execute("SELECT status FROM events").fetchone()[0], "sent")
        self.send.side_effect = None
        for cmd in ("/new", "/report", "/ai"):
            main.handle(dict(event, content=cmd, message_id=cmd), self.config, self.db, self.send, live=True)
        self.assertEqual(self.send.call_count, 5)

    def test_interruption(self):
        self.ask.side_effect = KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            self.receive("/report ASIN")
        self.assertEqual(self.db.db.execute("SELECT state FROM tasks").fetchone(), ("failed",))
        self.send.assert_not_called()

    def test_quota_feedback(self):
        self.ask.side_effect = task_errors.model_error(
            {"codex_error_info": "usage_limit_exceeded", "message": "secret try again at 7:29 PM."}
        )
        with self.assertLogs(level="ERROR") as logs:
            self.receive("/report B000000001")
        body = self.send.call_args.args[2]
        self.assertIn("额度已用尽", body)
        self.assertIn("7:29 PM", body)
        self.assertNotIn("secret", body + str(logs.output))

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

    def test_currency_and_status(self):
        self.ask.return_value = ({"reply": "$532.35 及 $40", "status": "partial"}, "tid", [])
        self.receive()
        self.assertIn("532.35 美元", self.send.call_args.args[-1])
        self.assertNotIn("$", self.send.call_args.args[-1])
        self.assertEqual(self.db.db.execute("SELECT state FROM tasks").fetchone()[0], "partial")

    def test_mention(self):
        self.ask.return_value = ({"reply": "<@123> @所有人", "status": "completed"}, "tid", [])
        self.receive()
        self.assertNotIn("@", self.send.call_args.args[-1])

    def test_native_billing(self):
        item = {"result": {"structuredContent": {"billing": {"chargedUnits": 1, "remainingUnits": 7}}}}
        self.ask.return_value = (
            {"reply": "answer", "status": "completed"},
            "tid",
            [codex_client.billing_note(item)],
        )
        self.receive("/ai 查一下美国站竞品")
        self.assertIn("扣 1 次，剩余 7 次", self.send.call_args.args[-1])
        self.assertEqual(self.ask.call_args.args[0], "查一下美国站竞品")

    @patch("tools.readonly_sql.psycopg.connect")
    def test_read_only_guards(self, connect):
        for script in (
            "DELETE FROM example",
            "select 1; select 2",
            "select 1 into new_table",
            "WITH x AS (UPDATE t SET a=1 RETURNING *) SELECT * FROM x",
            "SELECT * FROM t FOR UPDATE",
            "select set_config('a','b',true)",
            "BEGIN",
            "COPY t TO STDOUT",
            "select from",
        ):
            with self.subTest(script=script):
                self.assertIn("error", pg.query({}, script))
        connect.assert_not_called()

    def test_free_table_selection(self):
        pg.validate("WITH x AS (SELECT id FROM a.orders) SELECT count(*) FROM x JOIN b.skus USING(id)")
        pg.validate("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
        pg.validate("SELECT ';' AS separator;")

    def test_fallback_billing(self):
        item = {"result": {"content": [{"text": '{"billing":{"chargedUnits":2}}'}]}}
        self.assertEqual(codex_client.billing_note(item), "卖家精灵本次扣 2 次")

    def test_native_config(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"TEST_KEY": "private-value"}):
            path = Path(tmp)
            (path / "config.toml").write_text(
                '[mcp_servers.unrelated]\ncommand="other"\n[mcp_servers.ss_mcp]\n'
                'url="https://example.org/mcp"\nenv_http_headers={key="TEST_KEY"}'
            )
            env = {}
            raw = codex_client.model_config(path, {"SELLER_ENABLED": "1", "JIEQI_RO_PGDATABASE": "demo"}, env)
            config = tomllib.loads(raw)
            self.assertEqual(set(config["mcp_servers"]), {"ss_mcp"})
            self.assertIn("外部市场数据自主验证规则.md", config["developer_instructions"])
            allowed = config["mcp_servers"]["ss_mcp"]["enabled_tools"]
            self.assertCountEqual(allowed, codex_client.SELLER_TOOLS)
            self.assertTrue({"keyword_aba_trend", "asin_detail", "keepa_trend"} <= set(allowed))
            self.assertNotIn("external_call", allowed)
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

        def key():
            args = run.call_args.args[0]
            return args[args.index("--idempotency-key") + 1]

        final_key = key()
        dingtalk.reply(self.config, "id", "received", receipt=True)
        receipt_key = key()
        self.assertNotEqual(final_key, receipt_key)
        dingtalk.reply(self.config, "id", "received", receipt=True)
        self.assertEqual(key(), receipt_key)
        with self.assertRaises(PermissionError):
            dingtalk.reply({"DINGTALK_CHAT_ID": " "}, "id", "hello")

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


class CliCompatibility(unittest.TestCase):
    @patch("codex_client.subprocess.run")
    @patch("codex_client.executable", return_value="codex")
    def test_usage_error_event(self, executable, run):
        run.return_value.stdout = b'{"type":"turn.failed","error":{"code":"usage_limit_exceeded"}}'
        with self.assertRaises(task_errors.TaskError) as ctx:
            codex_client.run_turn("test", None, Path("."), {}, [])
        self.assertEqual(ctx.exception.code, "model_quota")

    @patch("codex_client.subprocess.run")
    @patch("codex_client.executable", return_value="codex")
    def test_metadata_fallback(self, executable, run):
        tid = "01234567-1234-1234-1234-123456789abc"
        warning = dict(
            type="error",
            message="Model metadata for `demo` not found. "
            "Defaulting to fallback metadata; this can degrade performance and cause issues.",
        )
        sql = '{"postgres_sql":"SELECT 42"}'

        def execute(item, end="turn.completed", code=0):
            events = [
                dict(type="thread.started", thread_id=tid),
                dict(type="item.completed", item=item),
                dict(type="turn.started"),
                dict(type="item.completed", item=dict(type="agent_message", text=sql)),
                dict(type=end),
            ]
            run.return_value.stdout = b"\n".join(json.dumps(e).encode() for e in events)
            run.return_value.returncode = code
            return codex_client.run_turn("test", tid, Path("."), {}, [])

        with self.assertLogs(level="DEBUG"):
            self.assertEqual(execute(warning), (sql, tid))
            for item in [
                dict(warning, severity="error"),
                dict(warning, message="permission denied"),
                dict(type="unexpected_tool"),
            ]:
                with self.assertRaises(RuntimeError):
                    execute(item)
            with self.assertRaises(RuntimeError):
                execute(warning, end="turn.failed")
            with self.assertRaises(RuntimeError):
                execute(warning, code=1)


class Modes(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(main, "ROOT", self.root).start()
        patch("main.logging.basicConfig").start()
        self.listen = patch("dingtalk.listen").start()
        self.reply = patch("dingtalk.reply", return_value=True).start()

    def start(self, mode, group="group"):
        with (
            patch("sys.argv", ["main.py", mode]),
            patch("main.dotenv_values", return_value={"DINGTALK_CHAT_ID": group}),
        ):
            main.main()

    def test_local_without_group(self):
        with patch("builtins.input", side_effect=["/new", EOFError]), patch("main.preview") as preview:
            self.start("--local", "")
        preview.assert_called_once()
        self.listen.assert_not_called()
        self.reply.assert_not_called()
        self.assertFalse((self.root / "data").exists())

    def test_check_only(self):
        with patch("dingtalk.executable", return_value="dws"), patch("dingtalk.subprocess.run") as run:
            self.start("--check")
        run.assert_called_once()
        self.assertIn("--dry-run", run.call_args.args[0])
        self.listen.assert_not_called()
        self.reply.assert_not_called()
        self.assertFalse((self.root / "data").exists())

    def test_live_auto_reply(self):
        self.listen.return_value = (
            e
            for e in [
                dict(
                    type=main.GROUP,
                    conversation_id="group",
                    sender_open_dingtalk_id="u",
                    message_id="1",
                    content="/ai hello",
                )
            ]
        )
        with patch("main.ask", return_value=({"reply": "world", "status": "completed"}, "tid", [])):
            self.start("--live")
        self.listen.assert_called_once()
        self.assertEqual(self.reply.call_count, 2)
        self.assertIn("问题已受理", self.reply.call_args_list[0].args[2])
        self.reply.assert_called_with({"DINGTALK_CHAT_ID": "group"}, "1", "广告助手 · world")

    def test_invalid_group(self):
        with patch("sys.stderr"), patch("dingtalk.check") as check:
            for mode in ("--live", "--check"):
                for group in (None, "", "  ", "one,two", "one two"):
                    with self.assertRaises(SystemExit) as exc:
                        self.start(mode, group)
                    self.assertEqual(exc.exception.code, 2)
        check.assert_not_called()
        self.listen.assert_not_called()
        self.reply.assert_not_called()
        self.assertFalse((self.root / "data").exists())
