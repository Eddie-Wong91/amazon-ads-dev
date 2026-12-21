import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch, Mock

import codex_client
import dingtalk
import main
from session import Sessions
from sources import lookup, UsageError


class Gateway(unittest.TestCase):
    def setUp(self):
        self.config = dict(DINGTALK_CHAT_ID="group", DINGTALK_REPLY="1")
        self.db = Sessions(":memory:")
        self.addCleanup(self.db.db.close)
        self.send = Mock(return_value=True)
        self.ask = patch("main.ask", return_value="answer").start()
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

    def test_history(self):
        for i in range(8):
            self.receive(msg=str(i))
        self.assertEqual(len(self.ask.call_args.args[1]), 6)
        self.receive(msg="8", sender_open_dingtalk_id="v")
        self.assertEqual(self.ask.call_args.args[1], [])
        self.receive("/new", "9")
        self.assertEqual(self.db.history("group", "u"), [])
        self.assertTrue(self.db.history("group", "v"))

    def test_unknown_no_repeat(self):
        self.send.side_effect = TimeoutError()
        with self.assertLogs(level="ERROR"):
            self.receive()
        self.receive()
        self.send.assert_called_once()
        self.assertEqual(self.db.history("group", "u"), [])
        self.assertEqual(self.db.db.execute("SELECT status FROM events").fetchone()[0], "unknown")

    def test_persistence(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "sessions.db"
            db = Sessions(path)
            self.assertTrue(db.claim("a", "1"))
            db.db.close()
            db = Sessions(path)
            self.assertFalse(db.claim("a", "1"))
            self.assertTrue(db.claim("b", "1"))
            db.db.close()

    def test_no_leak(self):
        self.ask.side_effect = RuntimeError("secret")
        with self.assertLogs(level="ERROR") as log:
            self.receive()
        self.assertNotIn("secret", str(log.output))
        self.assertNotIn("secret", self.send.call_args.args[-1])
        self.assertFalse(self.db.history("group", "u"))

    def test_mention(self):
        self.ask.return_value = "<@123> @所有人"
        self.receive()
        self.assertNotIn("@", self.send.call_args.args[-1])

    def test_disabled(self):
        self.receive("/ai 竞品 US B000000000")
        self.receive("/ai 广告 B000000000 2026-01-01", "2")
        self.ask.assert_not_called()

    @patch("sources.seller")
    def test_billing(self, seller):
        self.config["SELLER_ENABLED"] = "1"
        seller.return_value = {"billing": {"chargedUnits": 1, "remainingUnits": 7}, "items": []}
        self.receive("/ai 竞品 US B000000000")
        self.receive("/ai 竞品 US B000000000")
        seller.assert_awaited_once()
        self.assertIn("扣 1 次，剩余 7 次", self.send.call_args.args[-1])

    @patch("sources.daily")
    def test_ads(self, daily):
        self.config["ADS_ACCOUNT_ID"] = "acct"
        with self.assertRaises(UsageError):
            lookup("广告 B000000000 2026-02-30", self.config)
        daily.assert_not_called()
        lookup("广告 B000000000 2026-02-01", self.config)
        daily.assert_called_once_with(self.config, "B000000000", "2026-02-01")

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
            self.assertEqual(codex_client.ask("question", []), "ok")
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
                codex_client.ask("question", [])
