import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4
from zipfile import ZipFile

from docx import Document
from docx.enum.section import WD_ORIENT
from docx.oxml.ns import qn
from docx.shared import Cm
from openpyxl import load_workbook

import codex_client as cli
from tools import sheets
from tools.runtime import Runtime


def example():
    body = (cli.ROOT / "agent/report_format.md").read_text(encoding="utf8")
    return json.loads(body.split("```json")[1].split("```")[0])


class Reports(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.book = example()
        self.request = {"tool": "sheet", "action": "publish", "book": self.book}
        self.folder = self.root / "output" / self.book["title"]
        self.config = {"DINGTALK_CHAT_ID": "group"}
        self.runtime = Runtime(self.config, self.root, True)

    def fake(self, config, args, payload=None, **kwargs):
        self.assertEqual(config, self.config)
        if args[:2] == ["drive", "+upload"]:
            self.assertEqual(args[2], "--file")
            self.filename = args[3]
            self.assertEqual(Path(self.filename).name, self.filename)
            self.assertTrue(self.filename.endswith(".docx"))
            self.assertEqual(
                (kwargs["cwd"] / self.filename).read_bytes(), (self.folder / "report.docx").read_bytes()
            )
            return {"ok": True, "outcome": "success", "data": {"nodeId": "word"}}
        if args[:2] == ["drive", "info"]:
            return {
                "result": {
                    "fileId": "word",
                    "fileSize": (self.folder / "report.docx").stat().st_size,
                    "name": self.filename,
                }
            }
        if "get-setting" in args:
            return {"shareScope": {"visibility": "PRIVATE"}}
        if "add" in args:
            self.assertEqual(
                json.loads(args[-1]), [{"type": "CONVERSATION", "id": "group", "roleId": "READER"}]
            )
        if "list" in args:
            return {"type": "CONVERSATION", "id": "group", "role": "READER"}
        return {}

    def test_landscape_placement_appendix_without_charts(self):
        columns = [
            "活动原名",
            "位置",
            "曝光",
            "点击",
            "CTR",
            "CPC",
            "花费",
            "推广单",
            "CVR",
            "CPA",
            "曝光占比",
            "点击占比",
        ]
        rows = [
            [f"广告活动-投放组-{n}", "搜索顶部", 100, 5, "5%", 2, 10, 1, "20%", 10, "100%", "100%"]
            for n in range(238)
        ]
        self.book["sheets"] = [{"name": "活动广告位", "columns": columns, "data": rows}]
        self.book["document"]["sections"] = [{"heading": "附录 A", "blocks": [{"table": "活动广告位"}]}]
        result = self.runtime.handle(dict(self.request, action="validate"))
        self.assertEqual(result["charts"], 0)
        doc = Document(self.folder / "report.docx")
        page = doc.sections[0]
        self.assertEqual(page.orientation, WD_ORIENT.LANDSCAPE)
        self.assertAlmostEqual(page.page_width.cm, 29.7, places=1)
        self.assertAlmostEqual(page.page_height.cm, 21, places=1)
        table = doc.tables[0]
        self.assertEqual(len(table.rows), 239)
        self.assertEqual(len(table.columns), 12)
        self.assertEqual(table.rows[-1].cells[0].text, rows[-1][0])
        self.assertIsNotNone(table.rows[0]._tr.trPr.find(qn("w:tblHeader")))
        widths = [c.width for c in table.columns]
        self.assertLess(abs(sum(widths) - (page.page_width - page.left_margin - page.right_margin)), Cm(0.03))
        self.assertGreater(widths[0], widths[3])
        self.assertFalse((self.folder / "word_delivery.json").exists())

    def test_oversized_word_table_cannot_publish(self):
        self.book["document"]["sections"] = [
            {
                "heading": "宽表",
                "blocks": [{"table": {"columns": [f"列{i}" for i in range(13)], "data": [list(range(13))]}}],
            }
        ]
        with patch("tools.sheets.call") as call:
            self.assertIn("12 列", self.runtime.handle(self.request)["error"])
            call.assert_not_called()

    def test_render_local_process(self):
        work = self.root / "work"
        work.mkdir()
        cli.prepare(work)
        self.assertTrue((work / "report_format.md").exists())
        chart = self.book["document"]["sections"][1]["blocks"][1]["chart"]
        self.book["document"]["sections"][1]["blocks"].append({"chart": dict(chart, kind="bar")})
        self.book["sheets"].append(
            {"name": "本地明细", "columns": ["词", "ID"], "data": [["=1+1", 1234567890123456789]]}
        )
        (work / "book.json").write_text(sheets.encode(self.book), encoding="utf8")
        with cli.tool_process(work, self.root, "", False, True):
            proc = subprocess.run(
                [sys.executable, "tools/dingtalk_sheet.py", "publish", "--input", "book.json"],
                cwd=work,
                check=True,
                capture_output=True,
                timeout=60,
            )
        self.assertEqual(
            json.loads(proc.stdout), {"status": "local", "word": True, "excel": "local", "charts": 2}
        )
        doc = Document(self.folder / "report.docx")
        self.assertEqual(len(doc.inline_shapes), 2)
        self.assertEqual(len(doc.tables), 2)
        self.assertIn("转化率下降", doc.paragraphs[3].text)
        with ZipFile(self.folder / "report.docx") as z:
            xml = z.read("word/document.xml").decode()
            self.assertIn("C00000", xml)
            self.assertNotIn("=1+1", xml)
            self.assertNotIn("[[", xml)
        wb = load_workbook(self.folder / "report.xlsx")
        self.assertEqual(wb["本地明细"]["A2"].data_type, "s")
        self.assertEqual(wb["本地明细"]["B2"].value, "1234567890123456789")
        self.assertIsNone(wb["转化趋势"]["D3"].value)
        wb.close()

    @patch("tools.sheets.publish")
    def test_word_only(self, publish):
        self.request["online_sheet"] = True
        self.book["online_sheet"] = True
        with patch("tools.sheets.call", side_effect=self.fake) as call:
            result = self.runtime.handle(dict(self.request, action="validate"))
            self.assertEqual(result["status"], "validated")
            call.assert_not_called()
            self.assertEqual(self.runtime.handle(self.request)["status"], "shared")
            self.assertIn("error", self.runtime.handle(self.request))
            self.assertEqual(sum("+upload" in c.args[1] for c in call.call_args_list), 1)
        publish.assert_not_called()
        self.assertFalse((self.folder / "delivery.json").exists())
        self.assertTrue((self.folder / "report.xlsx").exists())
        result = cli.final_result('{"status":"completed","reply":"ok"}', self.root, True, True)
        self.assertEqual(result["status"], "completed")
        self.assertEqual(len(result["artifacts"]), 1)

    def test_requested_sheet(self):
        runtime = Runtime(self.config, self.root, True, True)

        def done(config, book, folder):
            (folder / "delivery.json").write_text('{"stage":"shared","nodeId":"sheet"}')
            return "https://alidocs.dingtalk.com/i/nodes/sheet"

        with (
            patch("tools.sheets.call", side_effect=self.fake),
            patch("tools.sheets.publish", side_effect=done),
        ):
            self.assertIn("sheet_url", runtime.handle(self.request))
        result = cli.final_result('{"status":"completed","reply":"ok"}', self.root, True, True, True)
        self.assertEqual(len(result["artifacts"]), 2)
        self.assertEqual(result["status"], "completed")

    def test_sheet_failure_keeps_word(self):
        runtime = Runtime(self.config, self.root, True, True)
        with (
            patch("tools.sheets.call", side_effect=self.fake),
            patch("tools.sheets.publish", side_effect=RuntimeError),
        ):
            self.assertIn("error", runtime.handle(self.request))
        result = cli.final_result('{"status":"completed","reply":"ok"}', self.root, True, True, True)
        self.assertEqual(len(result["artifacts"]), 1)
        self.assertEqual(result["status"], "partial")

    def test_invalid_chart_and_missing_word(self):
        chart = self.book["document"]["sections"][1]["blocks"][1]["chart"]
        with patch("tools.sheets.call") as call:
            for bad in ({"series": ["未知"]}, {"marker": "01/01"}, {"kind": "pie"}):
                self.book["document"]["sections"][1]["blocks"][1]["chart"] = dict(chart, **bad)
                self.assertIn("error", self.runtime.handle(self.request))
            del self.book["document"]
            self.assertIn("error", self.runtime.handle(self.request))
            call.assert_not_called()

    def test_unverified_upload_or_permissions(self):
        for phase in ("info", "get-setting", "list"):
            with self.subTest(phase=phase):
                self.book["title"] = phase
                self.folder = self.root / "output" / phase

                def broken(config, args, phase=phase, **kw):
                    return {} if phase in args else self.fake(config, args, **kw)

                with patch("tools.sheets.call", side_effect=broken) as call:
                    self.assertIn("error", self.runtime.handle(self.request))
                    self.assertIn("error", self.runtime.handle(self.request))
                    self.assertTrue((self.folder / "report.docx").is_file())
                    if phase != "list":
                        self.assertFalse(any("add" in c.args[1] for c in call.call_args_list))
        result = cli.final_result('{"status":"completed","reply":"ok"}', self.root, True, True)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["artifacts"], [])

    def test_gateway_routes(self):
        with (
            patch.dict(os.environ, OPENAI_API_KEY="demo", CODEX_HOME=str(self.root)),
            patch.object(cli, "TASKS", self.root / "tasks"),
            patch("codex_client.tool_process") as host,
            patch(
                "codex_client.run_turn", return_value=('{"status":"completed","reply":"ok"}', str(uuid4()))
            ) as turn,
        ):
            for query, live, online, extra in [
                ("日报", True, True, False),
                ("不发在线表格", True, True, False),
                ("日报 --share-sheet", True, True, True),
                ("日报 同时发布在线表格", True, True, True),
                ("日报 --share-sheet", False, False, False),
                ("日报 --local-only", True, False, False),
            ]:
                cli.ask(query, None, self.root / "account", self.config, live=live)
                self.assertEqual(host.call_args.args[-2:], (online, extra))
                self.assertEqual(json.loads(turn.call_args.args[0])["online_sheet"], extra)
