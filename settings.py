"""Shared runtime limits. The selected mode comes from the gateway, never the model."""
from pathlib import Path
import tomllib

ROOT = Path(__file__).resolve().parent
SETTINGS = tomllib.loads((ROOT / "settings.toml").read_text(encoding="utf-8-sig"))
CHAT = SETTINGS["chat"]
REPORT = SETTINGS["report"]
DELIVERY = REPORT["delivery"]

for mode in (CHAT, REPORT):
    for key in ("max_sql_queries", "sql_max_rows", "sql_max_chars", "sql_timeout_seconds",
                "codex_timeout_seconds"):
        if type(mode[key]) is not int or mode[key] <= 0:
            raise ValueError(key)
    if mode["reasoning_effort"] not in ("low", "medium", "high", "xhigh"):
        raise ValueError("reasoning_effort")
if not 0 < CHAT["max_answer_chars"] <= CHAT["max_message_chars"]:
    raise ValueError("chat length")
if DELIVERY["output_format"] not in ("local", "dingtalk_sheet") or DELIVERY["summary_max_chars"] < 1:
    raise ValueError("report.delivery")
