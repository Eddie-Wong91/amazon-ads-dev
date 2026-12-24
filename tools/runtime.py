"""Short-lived tool host. Only data crosses the sandbox, never executable code or paths."""

import json
import os
import re
import sys
import time
from pathlib import Path
from threading import Thread

from dotenv import dotenv_values

from settings import DATABASE, ROOT
from tools import readonly_sql, sheets


class Runtime:
    def __init__(self, config, directory, live):
        self.config = config
        self.directory = directory
        self.live = live
        self.remaining = DATABASE["max_sql_queries"]
        self.published = {}

    def handle(self, request):
        tool = request["tool"]
        if tool == "pg":
            if not self.config.get("JIEQI_RO_PGDATABASE"):
                return {"error": "数据库未配置"}
            if self.remaining <= 0:
                return {"error": "本次任务查询次数已用尽"}
            self.remaining -= 1
            result = readonly_sql.query(
                self.config, request["sql"], DATABASE, plan=request.get("plan") is True
            )
            return {**result, "queries_left": self.remaining}
        if tool != "sheet" or request["action"] not in ("validate", "publish"):
            return {"error": "不支持的操作"}
        book = request["book"]
        try:
            sheets.validate(book)
        except ValueError as exc:
            return {"error": str(exc)}
        title = book["title"]
        if title.casefold() in self.published:
            return {"error": "同名文档已处理，请勿重复创建"}
        folder = self.directory / "output" / title
        if (
            not title.strip(" .")
            or title != title.strip(" .")
            or folder.resolve().parent != self.directory.resolve() / "output"
        ):
            return {"error": "文档名称无效"}
        sheets.archive(book, folder)
        if request["action"] == "validate":
            return {"status": "validated"}
        if not self.live:
            return {"status": "local"}
        self.published[title.casefold()] = None
        try:
            link = sheets.publish(self.config, book, folder)
        except Exception:
            return {"error": "在线写入、内容或权限未确认。已保存本地文件，请勿重复发布。"}
        self.published[title.casefold()] = link
        return {"status": "shared", "url": link}


def serve(work, directory, live):
    config = dotenv_values(ROOT / ".env", interpolate=False, encoding="utf-8-sig")
    group = sys.stdin.buffer.readline().decode("utf8").strip()
    if live and (not group or group != config.get("DINGTALK_CHAT_ID")):
        raise SystemExit("Group has changed")
    runtime = Runtime(config, directory, live)

    # A closed pipe also stops the host if the gateway exits abruptly.
    def watch_parent():
        os.read(sys.stdin.fileno(), 1)
        (directory / "stop").touch()

    Thread(target=watch_parent, daemon=True).start()
    (directory / "ready").touch()
    while not (directory / "stop").exists():
        for path in work.glob(".call-*.request"):
            if not re.fullmatch(r"\.call-[a-f0-9]{32}\.request", path.name):
                continue
            busy = path.with_suffix(".busy")
            path.replace(busy)
            started = time.monotonic()
            tool = "invalid"
            try:
                if busy.is_symlink() or busy.stat().st_nlink != 1 or busy.stat().st_size > 16000000:
                    raise ValueError
                request = json.loads(busy.read_bytes().decode("utf-8-sig"))
                tool = request["tool"] if request["tool"] in ("pg", "sheet") else "invalid"
                result = runtime.handle(request)
            except Exception:
                result = {"error": "工具请求无效或执行失败，请检查参数和配置。"}
            busy.unlink()
            with (directory / "execution.log").open("a", encoding="utf8") as log:
                print(
                    tool,
                    "error" if result.get("error") else "ok",
                    round(time.monotonic() - started, 2),
                    file=log,
                )
            tmp = work / (".result-" + path.stem)
            with tmp.open("x", encoding="utf8") as f:
                json.dump(result, f, ensure_ascii=False, default=str)
            tmp.replace(path.with_suffix(".reply"))
        time.sleep(0.15)


if __name__ == "__main__":
    serve(Path(sys.argv[1]), Path(sys.argv[2]), sys.argv[3] == "live")
