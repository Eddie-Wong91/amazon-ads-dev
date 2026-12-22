"""Execute one transient, model-authored PostgreSQL query without exposing credentials."""
import json

import psycopg
from pglast import ast, parse_sql, Error
from pglast.visitors import Visitor

from settings import CHAT

MAX_ROWS = CHAT["sql_max_rows"]
MAX_CHARS = CHAT["sql_max_chars"]


class SelectOnly(Visitor):
    def visit_RangeVar(self, ancestors, node):
        self.tables.add(node.relname)

    def visit_SelectStmt(self, ancestors, node):
        if node.intoClause or node.lockingClause:
            raise ValueError("No SELECT INTO or row locks")

    def visit_CommonTableExpr(self, ancestors, node):
        if not isinstance(node.ctequery, ast.SelectStmt):
            raise ValueError("Modifying CTE")

    def visit_FuncCall(self, ancestors, node):
        name = node.funcname[-1].sval.lower()
        if name in {"set_config", "nextval", "setval", "pg_notify", "lo_import", "lo_export"} or name.startswith(
                ("pg_advisory_", "pg_try_advisory_", "pg_cancel_", "pg_terminate_", "dblink")):
            raise ValueError("Side-effecting function")


def validate(script):
    statements = parse_sql(script)
    if len(statements) != 1 or not isinstance(statements[0].stmt, ast.SelectStmt):
        raise ValueError("Expected one SELECT")
    visitor = SelectOnly()
    visitor.tables = set()
    visitor(statements)
    return visitor.tables


def plan_rows(node):
    """Return costs and access paths without literal values or full predicates."""
    yield [node.get(k) for k in ("Node Type", "Relation Name", "Index Name", "Plan Rows", "Total Cost", "Parent Relationship")]
    for child in node.get("Plans", []):
        yield from plan_rows(child)


def query(config, script, limits=CHAT, *, plan=False, report=False):
    try:
        tables = validate(script)
        if report and not plan and {"ads_api_search_term_day", "ads_api_target_snapshot"} <= tables:
            return {"error": "请分查搜索词和否定快照，先按范围聚合候选词，再查生效否定词。",
                    "action": "split_query"}
    except (Error, ValueError):
        return {"error": "只允许一条只读 SELECT 或 WITH SELECT，请核对语法。"}
    params = {key: config["JIEQI_RO_PG" + key.upper()]
              for key in ("host", "port", "user", "password", "sslmode")}
    try:
        with psycopg.connect(**params, dbname=config["JIEQI_RO_PGDATABASE"],
                             connect_timeout=5, options="-c default_transaction_read_only=on "
                             f"-c statement_timeout={limits['sql_timeout_seconds'] * 1000} -c lock_timeout=3000") as conn:
            conn.read_only = True
            if plan:
                with conn.transaction(force_rollback=True), conn.cursor() as cur:
                    cur.execute("EXPLAIN (FORMAT JSON) " + script)
                    nodes = list(plan_rows(cur.fetchone()[0][0]["Plan"]))
                    rows = []
                    size = 0
                    for node in nodes:
                        size += len(json.dumps(node))
                        if size > limits["sql_max_chars"] or len(rows) >= limits["sql_max_rows"]:
                            break
                        rows.append(node)
                    return {"columns": ["node", "table", "index", "estimated_rows", "cost", "relationship"],
                            "rows": rows, "truncated": len(rows) < len(nodes), "plan_only": True}
            with conn.transaction(force_rollback=True), conn.cursor(name="analysis_query") as cur:
                cur.execute(script)
                rows = []
                size = 0
                for row in cur.fetchmany(limits["sql_max_rows"] + 1):
                    size += len(json.dumps(row, ensure_ascii=False, default=str))
                    if len(rows) == limits["sql_max_rows"] or size > limits["sql_max_chars"]:
                        return {"columns": [col.name for col in cur.description],
                                "rows": rows, "truncated": True}
                    rows.append(row)
                return {"columns": [col.name for col in cur.description],
                        "rows": rows, "truncated": False}
    except psycopg.Error as exc:
        # Avoid passing connection errors or row contents to the model.
        hint = {"42P01": "表不存在", "42703": "字段不存在", "42501": "权限不足",
                "57014": "查询超时", "42883": "函数或操作符不匹配",
                "42702": "字段名不明确", "42803": "检查分组字段"}
        return {"error": hint.get(exc.sqlstate, "只读查询失败"), "sqlstate": exc.sqlstate}
