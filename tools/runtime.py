"""Short-lived tool host. Only data crosses the sandbox, never executable code or paths."""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path
from threading import Thread

from dotenv import dotenv_values

from settings import DATABASE, ROOT
from tools import readonly_sql, report, sheets, word_delivery

DELIVERY_ERRORS = (
    OSError, ValueError, RuntimeError, subprocess.SubprocessError, TypeError, KeyError, AttributeError
)


class Runtime:
    def __init__(self, config, directory, live, share_sheet=False):
        self.config = config
        self.directory = directory
        self.live = live
        self.share_sheet = live and share_sheet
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
        except AttributeError:
            return {"error": "工作表结构错误"}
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
        if self.live and request["action"] == "publish" and "document" not in book:
            return {"error": "请补充 document 生成 Word 主报告。仅保存明细可使用 validate。"}
        if (folder / "word_delivery.json").exists() or (folder / "delivery.json").exists():
            return {"error": "已有发布记录，禁止覆盖或再次发布"}
        folder.mkdir(parents=True, exist_ok=True)
        try:
            charts = report.render(book, folder)
            sheets.archive(book, folder)
        except ValueError as exc:
            return {"error": str(exc)[:200]}
        except (TypeError, AttributeError, KeyError, OverflowError):
            return {"error": "报表字段格式错误，请检查 document、blocks、table 和 chart。"}
        summary = {"charts": charts, "word": "document" in book, "excel": "local"}
        if request["action"] == "validate":
            return {"status": "validated", **summary}
        if not self.live:
            return {"status": "local", **summary}
        self.published[title.casefold()] = None
        try:
            link = word_delivery.publish(self.config, folder)
        except DELIVERY_ERRORS:
            return {"error": "Word 上传、回读或群权限未确认，文件已保存在本地。请勿重复发布。"}
        self.published[title.casefold()] = link
        if self.share_sheet:
            try:
                summary["sheet_url"] = sheets.publish(self.config, book, folder)
            except DELIVERY_ERRORS:
                return {"error": "Word 已共享，在线表格交付未确认。请勿重复发布。"}
        return {"status": "shared", "url": link, **summary}


def serve(work, directory, live, share_sheet=False):
    config = dotenv_values(ROOT / ".env", interpolate=False, encoding="utf-8-sig")
    group = sys.stdin.buffer.readline().decode("utf8").strip()
    if live and (not group or group != config.get("DINGTALK_CHAT_ID")):
        raise SystemExit("Group has changed")
    runtime = Runtime(config, directory, live, share_sheet)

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
    mode = sys.argv[3]
    serve(Path(sys.argv[1]), Path(sys.argv[2]), mode in ("word", "both"), mode == "both")
