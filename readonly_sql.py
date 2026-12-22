"""Execute one transient, model-authored PostgreSQL query without exposing credentials."""
import json

import psycopg
from pglast import ast, parse_sql, Error
from pglast.visitors import Visitor

from settings import CHAT

MAX_ROWS = CHAT["sql_max_rows"]
MAX_CHARS = CHAT["sql_max_chars"]


class SelectOnly(Visitor):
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
    SelectOnly()(statements)


def query(config, script, limits=CHAT):
    try:
        validate(script)
    except (Error, ValueError):
        return {"error": "只允许一条只读 SELECT 或 WITH SELECT，请核对语法。"}
    params = {key: config["JIEQI_RO_PG" + key.upper()]
              for key in ("host", "port", "user", "password", "sslmode")}
    try:
        with psycopg.connect(**params, dbname=config["JIEQI_RO_PGDATABASE"],
                             connect_timeout=5, options="-c default_transaction_read_only=on "
                             f"-c statement_timeout={limits['sql_timeout_seconds'] * 1000} -c lock_timeout=3000") as conn:
            conn.read_only = True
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
