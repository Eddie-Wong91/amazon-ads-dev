"""Local stdio MCP. Credentials and the report allowlist stay in the project .env."""
from datetime import date
from pathlib import Path

from dotenv import dotenv_values
from mcp.server.fastmcp import FastMCP
import psycopg
from psycopg import sql
from psycopg.rows import dict_row

server = FastMCP("postgres")
CONFIG = dotenv_values(Path(__file__).with_name(".env"), interpolate=False, encoding="utf-8-sig")
REPORTS = {s.strip() for s in (CONFIG.get("PG_REPORTS") or "").split(",") if s.strip()}
BASE = ("advertiser_account_id", "country_code", "currency_code", "profile_id",
        "ad_product", "report_date", "report_id")
DIMENSIONS = set(BASE) | set("""
    campaign_id campaign_name ad_group_id ad_id store_id site_id advertised_product_id
    advertised_product_sku converted_product_id placement_classification search_term
    targeting targeting_match_type ad_group_target_id product_relevance campaign_country
""".split())
METRICS = set("""
    total_cost clicks impressions purchases purchases_promoted purchases_halo
    purchases_from_clicks sales sales_promoted sales_halo sales_from_clicks
    units_sold units_sold_promoted new_to_brand_purchases new_to_brand_sales
    invalid_clicks invalid_impressions gross_clicks viewable_impressions add_to_cart
""".split())


def connect():
    params = {k: CONFIG["JIEQI_RO_PG" + k.upper()]
              for k in ("host", "port", "user", "password", "sslmode")}
    return psycopg.connect(**params, dbname=CONFIG["JIEQI_RO_PGDATABASE"],
                            row_factory=dict_row, connect_timeout=5,
                            options="-c default_transaction_read_only=on -c statement_timeout=10000")


def columns(conn, table):
    schema, name = table.split(".")
    return {r["column_name"] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_schema=%s AND table_name=%s",
        (schema, name))}


@server.tool()
def list_reports() -> dict:
    """列出可查询的 PostgreSQL 广告报表、可筛选维度和可汇总指标。"""
    try:
        with connect() as conn:
            result = {}
            for table in sorted(REPORTS):
                fields = columns(conn, table)
                if set(BASE) <= fields:
                    result[table] = {"dimensions": sorted(fields & DIMENSIONS),
                                     "metrics": sorted(fields & METRICS)}
            return result
    except (KeyError, ValueError, psycopg.Error):
        return {"error": "请检查报表配置及数据库连接。"}


@server.tool()
def query_report(table: str, start: date, end: date, metrics: list[str],
                 group_by: list[str], filters: dict[str, str]) -> dict:
    """按日期区间汇总一张报表，最多31天。filters 为维度等值条件，如 advertised_product_id。
    必须提供 metrics，group_by 和 filters 可用 [] 和 {}。按第一指标降序返回最多100组。
    始终按账户、站点、币种、profile、广告类型、日期和报表ID分组，报表版本可能重叠，勿重复相加。
    """
    if table not in REPORTS or not 0 <= (end - start).days < 31:
        return {"error": "请选择已授权的报表和最多31个自然日。"}
    dims = list(dict.fromkeys([*BASE, *group_by]))
    if (not metrics or len(set(metrics)) != len(metrics) or not set(metrics) <= METRICS
            or not (set(dims) | set(filters)) <= DIMENSIONS):
        return {"error": "请先用 list_reports 核对维度和指标。"}
    if account := CONFIG.get("ADS_ACCOUNT_ID"):
        if filters.get("advertiser_account_id", account) != account:
            return {"error": "超出配置的账户范围。"}
        filters = {**filters, "advertiser_account_id": account}
    try:
        with connect() as conn:
            if not (set(dims) | set(filters) | set(metrics)) <= columns(conn, table):
                return {"error": "该表没有请求的字段。"}
            groups = sql.SQL(", ").join(map(sql.Identifier, dims))
            sums = sql.SQL(", ").join(sql.SQL("SUM({0}) AS {0}, COUNT({0}) AS {1}").format(
                sql.Identifier(m), sql.Identifier(m + "_count")) for m in metrics)
            conditions = sql.SQL("").join(sql.SQL(" AND {} = %s").format(sql.Identifier(k))
                                          for k in filters)
            statement = sql.SQL("""
                SELECT {groups}, {sums}, count(*) AS row_count,
                       bool_or(report_content_partial OR warning_date_limited
                               OR warning_no_permission) AS partial
                FROM {table}
                WHERE scenario='production' AND origin='real' AND report_status='COMPLETED'
                  AND report_date BETWEEN %s AND %s {conditions}
                GROUP BY {groups} ORDER BY {first} DESC NULLS LAST, {groups} LIMIT 101
            """).format(groups=groups, sums=sums, table=sql.Identifier(*table.split(".")),
                        conditions=conditions, first=sql.Identifier(metrics[0]))
            rows = conn.execute(statement, (start, end, *filters.values())).fetchall()
            return {"rows": rows[:100], "truncated": len(rows) > 100,
                    "note": "指标_count 小于 row_count 表示有空值。截断、缺日或部分数据不能当完整周期。"}
    except (KeyError, ValueError, psycopg.Error):
        return {"error": "查询失败，请核查字段、筛选值或缩短日期范围。"}


if __name__ == "__main__":
    server.run(transport="stdio")
