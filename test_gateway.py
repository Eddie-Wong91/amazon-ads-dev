import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import codex_client
import dingtalk
import main
from session import Sessions
import tomllib
import task_errors
import readonly_sql as pg


class Gateway(unittest.TestCase):
    def setUp(self):
        self.config = dict(DINGTALK_CHAT_ID="group")
        self.db = Sessions(":memory:")
        self.addCleanup(self.db.close)
        self.send = Mock(return_value=True)
        self.ask = patch("main.ask", return_value=("answer", "tid", [])).start()
        self.addCleanup(patch.stopall)

    def receive(self, text="/ai question", msg="1", **extra):
        event = dict(type=main.GROUP, conversation_id="group", message_id=msg,
                     sender_open_dingtalk_id="u", content=text)
        main.handle({**event, **extra}, self.config, self.db, self.send)

    def test_receipt_order_and_deduplication(self):
        event = dict(type=main.GROUP, conversation_id="group", message_id="1",
                     sender_open_dingtalk_id="u", content="/report B000000001")
        self.send.side_effect = [TimeoutError(), True]
        def analyze(*args, **kwargs):
            self.assertEqual(self.send.call_count, 1)
            self.assertTrue(self.send.call_args.kwargs["receipt"])
            return "done", "tid", []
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

    def test_quota_feedback(self):
        self.ask.side_effect = task_errors.model_error({
            "codex_error_info":"usage_limit_exceeded", "message":"secret try again at 7:29 PM."})
        with self.assertLogs(level="ERROR") as logs:
            self.receive("/report B000000001")
        body = self.send.call_args.args[2]
        self.assertIn("额度已用尽", body)
        self.assertIn("7:29 PM", body)
        self.assertNotIn("secret", body + str(logs.output))

    def test_database_feedback(self):
        for state, expected in [(None, "db_connection"), ("42501", "db_permission"), ("57014", "db_timeout")]:
            with self.assertRaises(task_errors.TaskError) as ctx:
                task_errors.check_database({"error":"secret", "sqlstate":state})
            self.assertEqual(ctx.exception.code, expected)
        task_errors.check_database({"error":"unknown column", "sqlstate":"42703"})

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

    @patch("readonly_sql.psycopg.connect")
    def test_read_only_guards(self, connect):
        for script in ("DELETE FROM example", "select 1; select 2", "select 1 into new_table",
                       "WITH x AS (UPDATE t SET a=1 RETURNING *) SELECT * FROM x",
                       "SELECT * FROM t FOR UPDATE", "select set_config('a','b',true)",
                       "BEGIN", "COPY t TO STDOUT", "select from"):
            with self.subTest(script=script):
                self.assertIn("error", pg.query({}, script))
        connect.assert_not_called()

    def test_free_table_selection(self):
        pg.validate("WITH x AS (SELECT id FROM a.orders) SELECT count(*) FROM x JOIN b.skus USING(id)")
        pg.validate("SELECT table_name FROM information_schema.tables WHERE table_schema='public'")
        pg.validate("SELECT ';' AS separator;")

    @patch("codex_client.query")
    @patch("codex_client.run_turn")
    def test_sql_resume(self, turn, query):
        turn.side_effect = [('{"postgres_sql":"select 42"}', "id"), ("done", "id")]
        query.return_value = {"rows": [[42]]}
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
                "OPENAI_API_KEY":"dummy", "CODEX_HOME":tmp}):
            config = {"JIEQI_RO_PGDATABASE":"demo"}
            result = codex_client.ask("question", None, Path(tmp)/"test", config)
            self.assertEqual(result, ("done","id",[]))
            query.assert_called_once_with(config, "select 42", codex_client.CHAT)
            self.assertEqual(turn.call_args.args[1], "id")
            self.assertEqual(json.loads(turn.call_args.args[0])["postgres_result"], query.return_value)

    @patch("codex_client.query", return_value={"rows":[]})
    @patch("codex_client.run_turn", return_value=('{"postgres_sql":"SELECT 1"}', "id"))
    def test_limit(self, turn, query):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {
                "OPENAI_API_KEY":"dummy", "CODEX_HOME":tmp}):
            codex_client.ask("question", None, Path(tmp)/"test", {"JIEQI_RO_PGDATABASE":"demo"})
            self.assertEqual(query.call_count, codex_client.MAX_QUERIES)

    def test_fallback_billing(self):
        item = {"result": {"content": [{"text": '{"billing":{"chargedUnits":2}}'}]}}
        self.assertEqual(codex_client.billing_note(item), "卖家精灵本次扣 2 次")

    def test_markdown_instructions(self):
        with TemporaryDirectory() as tmp:
            home = Path(tmp)
            for config in ({}, {"JIEQI_RO_PGDATABASE": "demo"}):
                raw = codex_client.model_config(home, config, {})
                rules = tomllib.loads(raw)["developer_instructions"]
                self.assertIn("ss_mcp", rules)
                self.assertEqual("postgres_sql" in rules, bool(config))
                self.assertNotIn("<!-- postgres:", rules)
                self.assertNotIn("{{", rules)
                if config:
                    for limit in (pg.MAX_ROWS, pg.MAX_CHARS, codex_client.MAX_QUERIES):
                        self.assertIn(str(limit), rules)

    def test_instruction_reload(self):
        with TemporaryDirectory() as tmp, patch.object(codex_client, "ROOT", Path(tmp)):
            doc = Path(tmp) / "developer_instructions.md"
            for revision in ("first", "second"):
                doc.write_text(revision + "<!-- postgres:start -->sql<!-- postgres:end -->",
                               encoding="utf-8-sig")
                self.assertEqual(codex_client.developer_instructions({}), revision)
            doc.write_text("missing markers", encoding="utf-8")
            with self.assertRaises(ValueError):
                codex_client.developer_instructions({})

    def test_native_config(self):
        with TemporaryDirectory() as tmp, patch.dict("os.environ", {"TEST_KEY": "private-value"}):
            path = Path(tmp)
            (path / "config.toml").write_text(
                '[mcp_servers.unrelated]\ncommand="other"\n[mcp_servers.ss_mcp]\n'
                'url="https://example.org/mcp"\nenv_http_headers={key="TEST_KEY"}')
            env = {}
            raw = codex_client.model_config(path, {"SELLER_ENABLED":"1", "JIEQI_RO_PGDATABASE":"demo"}, env)
            self.assertEqual(set(tomllib.loads(raw)["mcp_servers"]), {"ss_mcp"})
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
            return args[args.index("--idempotency-key")+1]
        final_key = key()
        dingtalk.reply(self.config, "id", "received", receipt=True)
        receipt_key = key()
        self.assertNotEqual(final_key, receipt_key)
        dingtalk.reply(self.config, "id", "received", receipt=True)
        self.assertEqual(key(), receipt_key)
        with self.assertRaises(PermissionError):
            dingtalk.reply({"DINGTALK_CHAT_ID": " "}, "id", "hello")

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
        warning = dict(type="error", message="Model metadata for `demo` not found. "
                       "Defaulting to fallback metadata; this can degrade performance and cause issues.")
        sql = '{"postgres_sql":"SELECT 42"}'

        def execute(item, end="turn.completed", code=0):
            events = [dict(type="thread.started", thread_id=tid), dict(type="item.completed", item=item),
                      dict(type="turn.started"), dict(type="item.completed", item=dict(type="agent_message",
                                                                                       text=sql)),
                      dict(type=end)]
            run.return_value.stdout = b"\n".join(json.dumps(e).encode() for e in events)
            run.return_value.returncode = code
            return codex_client.run_turn("test", tid, Path("."), {}, [])

        with self.assertLogs(level="DEBUG"):
            self.assertEqual(execute(warning), (sql, tid))
            for item in [dict(warning, severity="error"), dict(warning, message="permission denied"),
                         dict(type="command_execution")]:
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
        with patch("sys.argv", ["main.py", mode]), patch(
            "main.dotenv_values", return_value={"DINGTALK_CHAT_ID": group}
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
        self.listen.return_value = [dict(type=main.GROUP, conversation_id="group",
            sender_open_dingtalk_id="u", message_id="1", content="/ai hello")]
        with patch("main.ask", return_value=("world", "tid", [])):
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
