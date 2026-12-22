import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import codex_client as client
import daily_report as dr
import readonly_sql
from task_errors import TaskError
from test_reports import sample


TIMEOUT = {"error": "查询超时", "sqlstate": "57014"}


class ReportQueries(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.addCleanup(patch.stopall)
        patch.object(dr, "ROOT", self.root).start()
        (self.root / "report_instructions.md").write_text("test")
        self.daily = dr.Report("B000000001")
        self.gateway = client.ReportQueries(self.daily)
        self.query = patch.object(client, "query").start()
        self.log = self.assertLogs(level="WARNING")

    def run_sql(self, sql="SELECT 1", module="06", plan=False, left=5):
        return self.gateway.execute({}, sql, client.REPORT, module, plan, left)

    def test_rewrite_success(self):
        self.query.side_effect = [TIMEOUT, {"plan_only":True}, {"rows":[[1]]}]
        with self.log:
            self.assertEqual(self.run_sql()["action"], "rewrite")
        self.assertTrue(self.run_sql("SELECT 2", plan=True)["plan_only"])
        self.assertEqual(self.query.call_args.kwargs, {"plan": True})
        self.assertEqual(self.run_sql("SELECT 2")["rows"], [[1]])
        self.assertFalse(self.daily.query_warnings)

    def test_no_duplicate_retry_and_missing_results(self):
        self.query.return_value = TIMEOUT
        with self.log:
            self.run_sql()
            self.assertEqual(self.run_sql("SELECT 1;")["action"], "skip_optional")
        self.run_sql("SELECT 3")
        self.query.assert_called_once()

    def test_core_and_connection_errors(self):
        self.query.return_value = TIMEOUT
        with self.log, self.assertRaises(TaskError):
            self.run_sql(module=None)
            self.run_sql("SELECT 2", module=None)
        self.query.return_value = {"error":"connection", "sqlstate":None}
        with self.assertRaises(TaskError):
            self.run_sql()
        self.assertIn("error", self.run_sql(module="01"))

    def test_truncated_and_permission(self):
        self.query.side_effect = [{"truncated":True}, {"sqlstate":"42501","error":"权限不足"}]
        with self.log:
            self.assertEqual(self.run_sql(left=0)["action"], "skip_optional")
            self.assertEqual(self.run_sql(module="07")["action"], "skip_optional")

    @patch("codex_client.run_turn")
    def test_partial_report_after_timeout(self, turn):
        self.query.side_effect = [TIMEOUT, TIMEOUT]
        turn.side_effect = [(json.dumps(item), "id") for item in [
            {"postgres_sql":"SELECT 1","optional_module":"06"},
            {"postgres_sql":"SELECT 2","optional_module":"06"}, sample()]]
        with self.log, patch.dict("os.environ", {"OPENAI_API_KEY":"demo","CODEX_HOME":str(self.root)}):
            report, _, _ = client.ask("B000000001", None, self.root/"base",
                                      {"JIEQI_RO_PGDATABASE":"db"}, report=True)
        self.assertEqual(json.loads(turn.call_args.args[0])["queries_left"], 28)
        self.assertEqual(len(report.tables), 10)
        self.assertIn("06", report.summary)
        self.assertIn("查询超时", report.archive().read_text(encoding="utf-8"))
        self.assertIsNone(report.tables["06"][-1][1])

    @patch("readonly_sql.psycopg.connect")
    def test_plan_guard(self, connect):
        for sql in ("DELETE FROM t", "EXPLAIN ANALYZE SELECT 1", "SELECT 1; SELECT 2"):
            self.assertIn("error", readonly_sql.query({}, sql, plan=True))
        sql = ("WITH s AS (SELECT * FROM rpt.ads_api_search_term_day) "
               "SELECT * FROM s JOIN obj.ads_api_target_snapshot USING(profile_id)")
        self.assertEqual(readonly_sql.query({}, sql, client.REPORT, report=True)["action"], "split_query")
        connect.assert_not_called()
        rows = list(readonly_sql.plan_rows({"Node Type":"Aggregate","Plans":[
            {"Node Type":"Seq Scan","Relation Name":"t","Filter":"secret"}]}))
        self.assertEqual(len(rows), 2)
        self.assertNotIn("secret", str(rows))
