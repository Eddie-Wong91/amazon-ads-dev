from datetime import date, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import daily_report as dr
import main
import report_delivery as delivery
from session import Sessions
import store_reports as stores
from test_reports import sample


class Stores(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.addCleanup(patch.stopall)
        patch.object(stores, "ROOT", root).start()
        patch.object(dr, "ROOT", root).start()
        (root / "knowledge").mkdir()
        self.path = root / "knowledge" / "产品档案.md"
        self.path.write_text("".join(
            f"| {i} | US | B000000001 | 店{i} | 型号 | America/Los_Angeles | USD |\n"
            for i in range(4)), encoding="utf-8")
        self.question = "请生成美国站 B000000001 所有店铺 2026-10-13 日报"
        self.cfg = dict(DINGTALK_CHAT_ID="demo", SELLER_ENABLED="1", JIEQI_RO_PGDATABASE="demo")
        self.facts = [(str(i), date(2026, 10, 13)-timedelta(days=j), i == 3, *metrics)
                      for i, metrics in enumerate([(100,10,30,4,2,66), (300,90,60,15,8,120),
                                                   (0,0,0,0,0,0), (999,500,75,8,8,99)])
                      for j in range(7) if not (i == 1 and j == 4)]

    def test_scope(self):
        self.assertIsNone(stores.scope_for("US B000000001 店1"))
        self.assertTrue(dr.is_daily(self.question))
        self.assertEqual(stores.scope_for(self.question)["mode"], "combined")
        self.assertEqual(stores.scope_for(self.question+"，每家店铺生成一份")["mode"], "separate")
        self.assertEqual(stores.scope_for(self.question+"，汇总所有店铺，分别分析各店铺")["mode"], "combined")
        for bad in ("所有店铺", self.question+" CA", self.question+" B000000002"):
            with self.assertRaises(ValueError):
                stores.scope_for(bad)
        self.path.write_text(self.path.read_text(encoding="utf-8").replace("USD", "EUR", 1), encoding="utf-8")
        with self.assertRaises(ValueError):
            stores.scope_for(self.question)

    @patch("store_reports.query")
    def test_comparison(self, query):
        scope = stores.scope_for(self.question)
        for bad in ({"error": "timeout"}, {"rows": [], "truncated": True}, {"rows": []}):
            query.return_value = bad
            with self.assertRaises(stores.TaskError):
                stores.comparison(self.cfg, scope)
        query.return_value = {"rows": self.facts}
        comparison = stores.comparison(self.cfg, scope)
        self.assertEqual(comparison["totals"][0], [400,100,"25.00%",90,19,10,.9,"10.00%",9,186])
        self.assertEqual(comparison["totals"][3][0], 700)
        self.assertIsNone(comparison["rows"][2][-2])
        self.assertIn("3/4", comparison["rows"][4][3])
        self.assertIn("2/4", comparison["rows"][-1][3])
        self.assertIsNone(stores.calculate([[12,0,0,0,None,0]])[7])

    @patch("report_delivery.call")
    @patch("store_reports.query")
    def test_combined_archive_and_delivery(self, query, call):
        scope = stores.scope_for(self.question)
        query.return_value = {"rows": self.facts}
        scope.update(comparison=stores.comparison(self.cfg, scope), label="跨店汇总")
        scope["expected"]["account"] = "所有店铺汇总"
        report = dr.Report(self.question, scope)
        item = sample()
        with self.assertRaises(ValueError):
            report.accept(item)
        item["metadata"].update(scope["expected"])
        with self.assertRaises(ValueError):
            report.accept(item)
        for part in item["modules"][1:]:
            part["rows"][0][0] = "跨店｜对比"
        report.accept(item)
        self.assertEqual(report.tables["01"][7][2], "10.00%")
        self.assertIn("3/4", report.summary)
        self.assertEqual(report.archive().read_text(encoding="utf-8").count("<table>"), 11)
        def fake(config, args, payload=None, **kwargs):
            if args[1] == "create-with-data":
                self.assertEqual(len(json.loads(args[args.index("--sheets")+1])), 11)
                return {"nodeId":"demo"}
            if args[1] == "list":
                return [{"name":delivery.tab_name(k), "sheetId":k} for k in report.columns]
            if args[1] == "table-get":
                k = args[args.index("--sheet-id")+1]
                return {"columns":report.columns[k], "data":[None]*(12 if k=="01" else len(report.tables[k]))}
            return {}
        call.side_effect = fake
        self.assertTrue(delivery.publish(self.cfg, report).endswith("demo"))

    @patch("main.ask")
    def test_quota_stops_batch(self, ask):
        ask.side_effect = stores.TaskError("model_quota", "额度已用尽")
        sessions = Sessions(":memory:")
        self.addCleanup(sessions.close)
        scope = stores.scope_for(self.question+"分别分析")
        with self.assertLogs(level="ERROR"):
            body = main.run_stores(scope, self.question, self.cfg, sessions, "demo", "u", None, True, [])
        self.assertIn("额度已用尽", body)
        self.assertIn("未执行店铺：店1、店2、店3", body)
        ask.assert_called_once()

    @patch("report_delivery.publish")
    @patch("main.ask")
    def test_separate(self, ask, publish):
        def respond(q, thread, home, config, *, scope, **kw):
            if scope["label"] == "店2":
                return "缺少数据", "tid", []
            report = dr.Report(q, scope)
            item = sample()
            item["metadata"].update(scope["expected"])
            report.accept(item)
            return report, "tid", []
        ask.side_effect = respond
        publish.side_effect = lambda cfg, rep: "https://example.org/" + rep.meta["account"]
        sessions = Sessions(":memory:")
        self.addCleanup(sessions.close)
        event = dict(type=main.GROUP, conversation_id="demo", sender_open_dingtalk_id="u",
                     message_id="1", content="/ai "+self.question+"，分别分析")
        send = Mock(return_value=True)
        for _ in range(2):
            main.handle(event, self.cfg, sessions, send, live=True)
        self.assertEqual(ask.call_count, 4)
        self.assertEqual([c.args[3]["SELLER_ENABLED"] for c in ask.call_args_list], ["1","0","0","0"])
        self.assertEqual(publish.call_count, 3)
        self.assertEqual(send.call_count, 2)
        self.assertIn("日报任务已受理", send.call_args_list[0].args[2])
        self.assertIn("店2 · 缺少数据", send.call_args.args[2])
        self.assertIn("https://example.org/3", send.call_args.args[2])
