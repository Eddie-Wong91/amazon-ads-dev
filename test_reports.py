import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import codex_client
import daily_report as dr
import main
import report_delivery as delivery
from session import Sessions
from settings import REPORT


def sample():
    meta = dict(zip(dr.FIELDS, ["demo", "US", "B000000001", "2026-10-13",
                               "America/Los_Angeles", "USD", "10/14", "pending"]))
    parts = []
    for key, columns in dr.COLUMNS.items():
        names = dr.OVERVIEW if key == "01" else ["=demo<script>"]
        parts.append(dict(id=key, rows=[[label] + [None] * (len(columns)-1) for label in names]))
    return dict(type="daily_report", metadata=meta, summary="摘要", modules=parts)


class Daily(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(dr, "ROOT", self.home).start()
        (self.home / "report_instructions.md").write_text("test")
        self.daily = dr.Report("B000000001 2026-10-13")

    def test_intent(self):
        self.assertTrue(dr.is_daily("帮我生成这个ASIN昨天的完整广告分析日报"))
        self.assertFalse(dr.is_daily("解释一下日报第 3 项"))
        self.assertFalse(dr.is_daily("如何生成日报"))
        self.assertFalse(dr.is_daily("不要生成日报"))

    def test_limits(self):
        config = {"JIEQI_RO_PGDATABASE": "db"}
        rules = codex_client.developer_instructions(config, REPORT)
        for name in ("max_sql_queries", "sql_max_rows", "sql_max_chars"):
            self.assertIn(str(REPORT[name]), rules)
        self.assertIn('"high"', codex_client.model_config(self.home, config, {}, REPORT))

    def test_batch(self):
        data = sample()
        parts = data.pop("modules")
        self.assertEqual(self.daily.accept(dict(**data, modules=parts[:9])), ["10"])
        with self.assertRaises(ValueError):
            self.daily.archive()
        with self.assertRaises(ValueError):
            self.daily.accept(dict(**data, modules=parts[:1]))
        self.assertFalse(self.daily.accept(dict(type="daily_report", modules=parts[9:])))
        html = self.daily.archive().read_text(encoding="utf-8")
        self.assertEqual(html.count("<table>"), 10)
        self.assertNotIn("<script>", html)
        self.assertEqual(len(dr.COLUMNS["01"]), 9)
        self.assertEqual(len(dr.COLUMNS["10"]), 10)

    def test_invalid(self):
        data = sample()
        data["metadata"]["asin"] = "B000000002"
        with self.assertRaises(ValueError):
            self.daily.accept(data)
        data = sample()
        data["modules"][0]["rows"].pop()
        with self.assertRaises(ValueError):
            self.daily.accept(data)
        data = sample()
        data["modules"][9]["rows"][0].pop()
        with self.assertRaises(ValueError):
            self.daily.accept(data)
        self.assertEqual(self.daily.tables, {})

    @patch("codex_client.query")
    @patch("codex_client.run_turn")
    def test_sql_then_two_batches(self, turn, query):
        data = sample()
        parts = data.pop("modules")
        turn.side_effect = [('{"postgres_sql":"select 42"}', "id"),
                            (json.dumps(dict(**data, modules=parts[:5])), "id"),
                            (json.dumps(dict(**data, modules=parts[5:])), "id")]
        query.return_value = {"rows": [[42]]}
        with patch.dict("os.environ", {"OPENAI_API_KEY": "test", "CODEX_HOME": str(self.home)}):
            result, _, _ = codex_client.ask("B000000001", None, self.home / "work",
                                           {"JIEQI_RO_PGDATABASE": "db"}, report=True)
        self.assertEqual(len(result.tables), 10)
        self.assertEqual(query.call_args.args[2], REPORT)
        self.assertEqual(json.loads(turn.call_args.args[0])["remaining_modules"][0], "06")
        self.assertEqual(turn.call_args.args[1], "id")

    @patch("codex_client.query")
    @patch("codex_client.run_turn")
    def test_recover_between_batches(self, turn, query):
        data = sample()
        parts = data.pop("modules")
        sql = json.dumps({"postgres_sql": "SELECT 'a\u200db'"}, ensure_ascii=False)
        replies = [sql+"extra", '{"type":"daily_report"},"modules":[]}',
                   json.dumps(dict(**data, modules=parts[:3])), "bad", "bad",
                   "\ufeff"+sql+"\u200d\n", "bad", json.dumps(dict(**data, modules=parts[3:]))]
        turn.side_effect = [(reply, "id") for reply in replies]
        query.return_value = {"rows": [[1]]}
        with self.assertLogs(level="WARNING"), patch.dict(
                "os.environ", {"OPENAI_API_KEY":"dummy", "CODEX_HOME":str(self.home)}):
            result, _, _ = codex_client.ask("B000000001", None, self.home/"work",
                                            {"JIEQI_RO_PGDATABASE":"db"}, report=True)
        query.assert_called_once()
        self.assertEqual(query.call_args.args[1], "SELECT 'a\u200db'")
        self.assertEqual(len(result.tables), 10)
        retry = json.loads(turn.call_args.args[0])
        self.assertEqual(retry["saved_modules"], ["01", "02", "03"])
        self.assertIn("04", retry["remaining_modules"])

    @patch("codex_client.query")
    @patch("codex_client.run_turn")
    def test_stop_after_three_consecutive_invalid_outputs(self, turn, query):
        data = sample()
        data["modules"] = data["modules"][:3]
        turn.side_effect = [(json.dumps(data), "id")] + [('{"postgres_sql":"SELECT 1"}secret', "id")]*3
        with self.assertLogs(level="WARNING") as log, patch.dict(
                "os.environ", {"OPENAI_API_KEY":"dummy", "CODEX_HOME":str(self.home)}):
            result, _, _ = codex_client.ask("B000000001", None, self.home/"work",
                                            {"JIEQI_RO_PGDATABASE":"db"}, report=True)
        self.assertIn("3/10", result)
        self.assertIn("JSON", result)
        self.assertNotIn("secret", result+str(log.output))
        query.assert_not_called()

    @patch("report_delivery.publish")
    @patch("main.ask")
    def test_local_and_live(self, ask, publish):
        db = Sessions(":memory:")
        self.addCleanup(db.close)
        self.daily.accept(sample())
        ask.return_value = self.daily, "tid", ["扣次"]
        send = Mock(return_value=True)
        event = dict(type=main.GROUP, conversation_id="cid", sender_open_dingtalk_id="u",
                     message_id="1", content="/report B000000001 2026-10-13")
        config = {"DINGTALK_CHAT_ID":"cid"}
        main.handle(event, config, db, send)
        publish.assert_not_called()
        self.assertTrue(ask.call_args.kwargs["report"])
        self.assertIn("report.html", send.call_args.args[2])
        event.update(message_id="2", content="/ai 请生成昨天的完整日报")
        publish.return_value = "https://example.org/report"
        main.handle(event, config, db, send, live=True)
        main.handle(event, config, db, send, live=True)
        self.assertEqual(publish.call_count, 1)
        self.assertIn("https://example.org/report", send.call_args.args[2])

    @patch("report_delivery.call")
    def test_publishing(self, call):
        self.daily.accept(sample())
        def fake(config, args, payload=None, **kwargs):
            if args[1] == "create-with-data":
                return {"result":{"nodeId":"node"}}
            if args[1] == "list":
                return {"sheets":[{"name":delivery.tab_name(k), "sheetId": k} for k in dr.SCHEMA]}
            if args[1] == "table-put":
                self.assertEqual(len(payload), 10)
                self.assertTrue(payload[1]["data"][0][0].startswith("'="))
            if args[1] == "table-get":
                k = args[args.index("--sheet-id")+1]
                return {"columns":dr.COLUMNS[k], "data": [None] * (12 if k=="01" else 1)}
            return {}
        call.side_effect = fake
        cfg = {"DINGTALK_CHAT_ID": "cid"}
        self.assertTrue(delivery.publish(cfg, self.daily).endswith("/node"))
        self.assertEqual(json.loads(call.call_args.args[1][-1]),
                         [{"type":"CONVERSATION", "id":"cid", "roleId":"READER"}])
        self.assertEqual(sum(c.args[1][1]=="update" for c in call.call_args_list), 10)
        with self.assertRaises(FileExistsError):
            delivery.publish(cfg, self.daily)

    @patch("report_delivery.call", side_effect=TimeoutError())
    def test_publish_failure(self, call):
        self.daily.accept(sample())
        with self.assertLogs(level="ERROR"):
            message = delivery.deliver({"DINGTALK_CHAT_ID":"cid"}, self.daily, True)
        self.assertIn("未确认", message)
        self.assertNotIn("https://", message)
        self.assertTrue((self.daily.directory/"report.html").exists())
        call.assert_called_once()
