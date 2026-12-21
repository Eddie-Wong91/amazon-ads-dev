"""Explicit, bounded data lookups. No generated SQL or model-selected tools."""
import asyncio
from datetime import date
import json
import logging
import os
from pathlib import Path
import re
import tomllib

from codex_client import ROOT


def daily(config, asin, day):
    import psycopg
    account = config["ADS_ACCOUNT_ID"]
    if not account:
        raise ValueError("Account required")
    params = {k: config["JIEQI_RO_PG" + k.upper()]
              for k in ("host", "port", "user", "password", "sslmode")}
    sql = (ROOT / "data/daily.sql").read_text(encoding="utf-8-sig")
    with psycopg.connect(**params, dbname=config["JIEQI_RO_PGDATABASE"],
                          connect_timeout=5, options="-c default_transaction_read_only=on "
                          "-c statement_timeout=10000") as conn:
        cur = conn.execute(sql, (account, asin, date.fromisoformat(day)))
        rows = cur.fetchmany(21)
        if len(rows) > 20:
            raise ValueError("Too many results")
        return {"asin": asin, "date": day, "source": "内部广告日报样本，归因与完整性待核对",
                "rows": [dict(zip([col.name for col in cur.description], row)) for row in rows]}


async def seller(site, asin):
    import httpx
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    server = tomllib.loads((home / "config.toml").read_text(encoding="utf-8-sig"))["mcp_servers"]["ss_mcp"]
    logging.getLogger('httpx').setLevel(logging.WARNING)
    headers = {k: os.environ[v] for k, v in server["env_http_headers"].items()}
    if not server["url"].startswith("https://"):
        raise ValueError("HTTPS required")
    async with asyncio.timeout(40), httpx.AsyncClient(headers=headers) as http:
        async with streamable_http_client(server["url"], http_client=http) as (rx, tx, _):
            async with ClientSession(rx, tx) as session:
                await session.initialize()
                result = await session.call_tool("asin_detail", {
                    "marketplace": site, "asins": [asin],
                    "includeFields": ["asin", "title", "brand", "price", "currency",
                                      "rating", "monthlySales", "monthlySalesScope"]})
                if result.isError:
                    raise RuntimeError("Seller lookup failed")
                return result.structuredContent or json.loads(result.content[0].text)


class UsageError(ValueError):
    pass


def lookup(question, config):
    parts = question.split()
    if not parts or parts[0] not in ("广告", "竞品"):
        return "", ""
    if parts[0] == "广告":
        if not config.get("ADS_ACCOUNT_ID"):
            raise UsageError("尚未配置广告账户。")
        if len(parts) < 3 or not re.fullmatch("[A-Z0-9]{10}", parts[1]):
            raise UsageError("用法：/ai 广告 ASIN YYYY-MM-DD [问题]")
        try:
            date.fromisoformat(parts[2])
        except ValueError:
            raise UsageError("请使用有效日期 YYYY-MM-DD。") from None
        return daily(config, parts[1], parts[2]), ""
    if config.get("SELLER_ENABLED") != "1":
        raise UsageError("卖家精灵未启用。")
    if (len(parts) < 3 or parts[1] not in "DE AE IN JP IT MX FR ES BR AU UK US CA".split()
            or not re.fullmatch("[A-Z0-9]{10}", parts[2])):
        raise UsageError("用法：/ai 竞品 US ASIN [问题]")
    data = asyncio.run(seller(parts[1], parts[2]))
    billing = data.get("billing") or {}
    note = f"卖家精灵本次扣 {billing.get('chargedUnits', '未知')} 次"
    if "remainingUnits" in billing:
        note += f"，剩余 {billing['remainingUnits']} 次"
    return {"source": "卖家精灵，月销量为估算", "items": data["items"]}, note
