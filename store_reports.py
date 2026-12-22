"""Resolve configured shops and calculate comparable metrics from advertised-product facts."""
from datetime import date, datetime, timedelta
from decimal import Decimal
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from readonly_sql import query
from task_errors import TaskError, check_database
from settings import ROOT, REPORT


def scope_for(question):
    if not re.search(r"(所有|全部|各个|全部的|所有的)\s*(店铺|店|账户)|全店铺|多店铺|跨店铺|各店铺|全店汇总", question):
        return None
    per_shop = re.search(r"每[个家]?店铺?.{0,10}一份|各[出一]|分别.{0,6}(生成|出报)|独立日报", question)
    combined = re.search(r"汇总|综合日报|合并|一份.*横向对比", question)
    split = per_shop or (not combined and re.search(r"分别|独立|逐店|分店出报", question))
    mode = "separate" if split else "combined"
    asins = set(re.findall(r"(?<![A-Z0-9])[A-Z0-9]{10}(?![A-Z0-9])", question.upper()))
    if len(asins) != 1:
        raise ValueError("多店日报请指定一个 ASIN。")
    asin = asins.pop()
    path = ROOT / "knowledge" / "产品档案.md"
    if not path.exists():
        raise ValueError("请先配置产品档案。")
    shops = {}
    aliases = {"美国站":"US", "英国站":"UK", "日本站":"JP", "德国站":"DE", "加拿大站":"CA",
               "法国站":"FR", "澳洲站":"AU", "澳大利亚站":"AU", "意大利站":"IT", "西班牙站":"ES"}
    codes = set(re.findall(r"(?<![A-Z0-9])[A-Z]{2}(?![A-Z0-9])", question.upper()))
    codes.update(code for name, code in aliases.items() if name in question)
    # Common business abbreviations are not marketplace selectors.
    codes -= {"AI", "ID", "SP", "SB", "SD"}
    if len(codes) > 1:
        raise ValueError("一次只能汇总一个站点。")
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if len(cells) < 7 or cells[2] != asin or (codes and cells[1] not in codes):
            continue
        account, market, _, name, _, zone, currency = cells[:7]
        if not (re.fullmatch("[0-9]+", account) and re.fullmatch("[A-Z]{2}", market)
                and re.fullmatch("[A-Z]{3}", currency) and zone and name):
            raise ValueError("请补全产品档案中的 profile_id、站点、店铺、时区和币种。")
        if account in shops or any(s["name"] == name for s in shops.values()):
            raise ValueError("产品档案中的账户或店铺重复，请核对。")
        shops[account] = dict(name=name, marketplace=market, timezone=zone, currency=currency)
    if not shops:
        raise ValueError("产品档案未匹配到该 ASIN 和站点，请核对。")
    if len({(s["marketplace"], s["timezone"], s["currency"]) for s in shops.values()}) != 1:
        raise ValueError("请限定同一站点、报告时区和币种。")
    first = next(iter(shops.values()))
    days = re.findall(r"\d{4}-\d\d-\d\d", question)
    try:
        today = datetime.now(ZoneInfo(first["timezone"])).date()
        day = date.fromisoformat(days[0]) if days else today - timedelta(days=1)
        if len(days) > 1 or day >= today or (not days and re.search("前天|前日|今天|今日日报|上周|月\\d+日", question)):
            raise ValueError
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("请核对报告时区，指定一个已结束的日期 YYYY-MM-DD，或使用昨日。") from None
    meta = {k: first[k] for k in ("marketplace", "timezone", "currency")}
    meta.update(asin=asin, report_date=day.isoformat())
    return dict(mode=mode, expected=meta, shops={k:v["name"] for k,v in shops.items()})


def comparison(config, scope):
    if not config.get("JIEQI_RO_PGDATABASE"):
        raise TaskError("db_config", "汇总日报需要配置只读数据库。")
    meta, shops = scope["expected"], scope["shops"]
    end = date.fromisoformat(meta["report_date"])
    start = end - timedelta(days=6)
    # All interpolated dimensions have strict alphanumeric/date validation in scope_for.
    profiles = ",".join(f"'{p}'" for p in shops)
    metrics = "impressions clicks total_cost purchases purchases_promoted sales".split()
    sums = ", ".join(f"CASE WHEN count({m})=count(*) THEN sum({m}) END" for m in metrics)
    result = query(config, f"""
        SELECT profile_id, report_date, bool_or(partial IS NOT FALSE OR
               currency_code IS DISTINCT FROM '{meta["currency"]}'), {sums}
        FROM rpt.ads_api_advertised_product_day
        WHERE scenario='production' AND country_code='{meta["marketplace"]}'
          AND advertised_product_id='{meta["asin"]}' AND profile_id IN ({profiles})
          AND report_date BETWEEN DATE '{start}' AND DATE '{end}'
        GROUP BY profile_id, report_date""", REPORT)
    check_database(result)
    if result.get("error") or result.get("truncated"):
        raise TaskError("db_incomplete", "分店查询结果不完整，请检查数据库或缩小范围。")
    facts = {(p, d): values for p, d, invalid, *values in result["rows"] if not invalid}
    if not any(d == end for p, d in facts):
        raise TaskError("missing_data", "报告日所有配置店铺均缺少可核验实绩，请更换日期。")
    rows, totals = [], []
    for label, offset, length in [("昨日",0,1), ("前日",1,1), ("近3天",0,3), ("近7天",0,7)]:
        days = [end - timedelta(days=i+offset) for i in range(length)]
        covered = []
        for p, name in shops.items():
            missing = [d.isoformat() for d in days if (p,d) not in facts]
            if missing:
                rows.append([name, p, label, "缺报或不完整，未计入 " + "、".join(missing)] + [None]*10)
                continue
            data = [facts[p,d] for d in days]
            covered.extend(data)
            rows.append([name, p, label, "已覆盖", *calculate(data)])
        values = calculate(covered)
        totals.append(values)
        rows.append(["合计", "—", label, f"覆盖 {len(covered)//length}/{len(shops)} 店", *values])
    return dict(rows=rows, totals=totals)


def calculate(data):
    if not data:
        return [None]*10
    def total(col):
        return None if None in col else sum(map(Decimal, col))

    def number(x):
        return float(round(x, 2)) if x is not None else None

    def ratio(n, d, pct=False):
        if n is None or not d:
            return None
        return f"{100*n/d:.2f}%" if pct else number(n/d)

    views, clicks, cost, orders, promoted, sales = map(total, zip(*data))
    return [number(views), number(clicks), ratio(clicks, views, True), number(cost),
            number(orders), number(promoted), ratio(cost, clicks),
            ratio(promoted, clicks, True), ratio(cost, promoted), number(sales)]
