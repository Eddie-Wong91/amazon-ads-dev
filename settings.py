"""Shared runtime limits. The selected mode comes from the gateway, never the model."""

import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SETTINGS = tomllib.loads((ROOT / "settings.toml").read_text(encoding="utf-8-sig"))
CHAT = SETTINGS["chat"]
DATABASE = SETTINGS["database"]
DELIVERY = SETTINGS["delivery"]
for key in ("max_sql_queries", "sql_max_rows", "sql_max_chars", "sql_timeout_seconds"):
    if type(DATABASE[key]) is not int or DATABASE[key] <= 0:
        raise ValueError(key)
if CHAT["max_message_chars"] < 100 or CHAT["codex_timeout_seconds"] < 1:
    raise ValueError("chat limits")
if DELIVERY["output_format"] not in ("local", "dingtalk_sheet"):
    raise ValueError("delivery")
