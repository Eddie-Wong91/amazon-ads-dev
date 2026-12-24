"""Client for the task-scoped local tool process. JSON only, no network or credentials."""

import json
import time
from pathlib import Path
from uuid import uuid4


def invoke(**request):
    prefix = Path(__file__).resolve().parents[1] / (".call-" + uuid4().hex)
    tmp = prefix.with_suffix(".tmp")
    tmp.write_text(json.dumps(request, ensure_ascii=False), encoding="utf8")
    tmp.replace(prefix.with_suffix(".request"))
    reply = prefix.with_suffix(".reply")
    deadline = time.monotonic() + (1200 if request["tool"] == "sheet" else 95)
    while not reply.exists():
        if time.monotonic() >= deadline:
            raise SystemExit("工具未及时返回，请检查任务状态，不要重复发布。")
        time.sleep(0.15)
    data = json.loads(reply.read_bytes())
    reply.unlink()
    if data.get("error"):
        raise SystemExit(json.dumps(data, ensure_ascii=False))
    return data
