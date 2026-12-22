import argparse
from itertools import count
import logging
import re

from dotenv import dotenv_values

from codex_client import ROOT, ask
import dingtalk
import daily_report
import store_reports
from report_delivery import deliver
from settings import CHAT
from session import Sessions
from task_errors import describe

GROUP = "user_im_message_receive_group"


def acknowledge(send, config, msg, report):
    kind = "日报任务" if report else "问题"
    try:
        if send(config, msg, f"广告助手 · {kind}已受理，正在处理，请勿重复发送。", receipt=True):
            logging.info("受理通知已送达")
            return
    except Exception as exc:
        logging.warning("受理通知异常 %s", type(exc).__name__)
    logging.warning("受理通知送达未确认，继续处理任务")


def failure(exc):
    error = describe(exc)
    logging.error("任务失败 %s %s", error.code, type(exc).__name__)
    return error


def run_stores(scope, question, config, sessions, chat, user, thread, live, bills):
    expected = scope["expected"]
    if scope["mode"] == "combined":
        scope["comparison"] = store_reports.comparison(config, scope)
        jobs = [("所有店铺汇总", "跨店汇总")]
    else:
        jobs = scope["shops"].items()
    messages = []
    for index, (account, name) in enumerate(jobs):
        task = dict(scope, expected=dict(expected, account=account), label=name)
        # Reuse the native thread for market context, never replay question history.
        options = dict(config, SELLER_ENABLED="0") if messages else config
        try:
            result, thread, _ = ask(question, thread, sessions.home(chat, user), options,
                                    report=True, bills=bills, scope=task)
            sessions.bind(chat, user, thread)
            if isinstance(result, daily_report.Report):
                messages.append(deliver(config, result, live))
            else:
                messages.append(f"{name} · {result[:180]}")
        except Exception as exc:
            error = failure(exc)
            messages.append(f"{name} · 日报未完成。{error.message}")
            if error.code in {"model_quota", "model_auth", "model_rate", "db_connection"}:
                skipped = list(scope["shops"].values())[index+1:] if scope["mode"] == "separate" else []
                if skipped:
                    messages.append("未执行店铺：" + "、".join(skipped))
                break
    return "\n\n".join(messages)


def handle(event, config, sessions, send, *, live=False):
    chat = event.get("conversation_id")
    user = event.get("sender_open_dingtalk_id")
    msg = event.get("message_id")
    text = event.get("content")
    if (event.get("type") != GROUP or event.get("forward_messages")
            or not all(isinstance(v, str) and v.strip() for v in (chat, user, msg, text))
            or chat != config.get("DINGTALK_CHAT_ID")):
        return
    allowed = (config.get("DINGTALK_ALLOWED_USERS") or "").strip()
    if allowed and user not in {s.strip() for s in allowed.split(",")}:
        return
    match = re.fullmatch(r"/(ai|report)(?:\s+(.+))?", text.strip(), re.S)
    reset = text.strip() == "/new"
    if not (match or reset) or not sessions.claim(chat, msg):
        return
    note = ""
    if reset:
        sessions.bind(chat, user, None)
        answer = "下一次提问将开启新的 Codex 会话。"
    elif not match[2] and match[1] == "report":
        answer = "请发送 /report ASIN [YYYY-MM-DD]，可补充站点和账户。"
    elif not match[2] or len(match[2]) > 2000:
        answer = "请发送 /ai 加问题，问题限 2000 字。"
    else:
        question = match[2].strip()
        report = match[1] == "report" or daily_report.is_daily(question)
        if live:
            acknowledge(send, config, msg, report)
        bills = []
        try:
            thread = sessions.thread(chat, user)
            try:
                scope = store_reports.scope_for(question) if report else None
            except ValueError as exc:
                answer = "日报未生成。" + str(exc)
            else:
                if scope:
                    answer = run_stores(scope, question, config, sessions, chat, user, thread, live, bills)
                else:
                    answer, started, bills = ask(question, thread, sessions.home(chat, user), config,
                                                 report=report, bills=bills)
                    sessions.bind(chat, user, started)
                    if report and isinstance(answer, daily_report.Report):
                        answer = deliver(config, answer, live)
                    elif len(answer) > CHAT["max_message_chars"]:
                        answer = answer[:max(0, CHAT["max_message_chars"] - 20)] + "…（已截断，请分项追问）"
        except Exception as exc:
            answer = ("日报未完成。" if report else "本次分析未完成。") + failure(exc).message
        note = "\n".join(bills)
    body = "广告助手 · " + answer + ("\n" + note if note else "")
    body = body.replace("<@", "＜＠").replace("@所有人", "＠所有人")
    try:
        delivered = send(config, msg, body)
    except Exception as exc:
        logging.error("回复状态未知 %s", type(exc).__name__)
        delivered = False
    status = "sent" if delivered else "unknown"
    sessions.finish(chat, msg, status)
    logging.info("最终回复投递状态 %s", status)


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--local", action="store_true", help="终端模拟群聊，仅本次进程保留记录")
    modes.add_argument("--check", action="store_true", help="预演指定群的 DWS 订阅")
    modes.add_argument("--live", action="store_true", help="启用群监听和引用回复")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", force=True)
    config = dotenv_values(ROOT / ".env", interpolate=False, encoding='utf-8-sig')
    if args.local:
        config["DINGTALK_CHAT_ID"] = "demo"
        config["DINGTALK_ALLOWED_USERS"] = ""
        sessions = Sessions(":memory:")
        try:
            for i in count(1):
                try:
                    line = input("> ")
                except EOFError:
                    return
                handle(dict(type=GROUP, conversation_id="demo", sender_open_dingtalk_id="local",
                            message_id=str(i), content=line), config, sessions, preview)
        finally:
            sessions.close()
        return
    chat = (config.get("DINGTALK_CHAT_ID") or "").strip()
    if not chat or any(c.isspace() or c == "," for c in chat):
        parser.error("请在 .env 指定单个 DINGTALK_CHAT_ID。")
    config["DINGTALK_CHAT_ID"] = chat
    if args.check:
        dingtalk.check(config)
        return

    (ROOT / "data").mkdir(exist_ok=True)
    sessions = Sessions(ROOT / "data/sessions.db")
    try:
        for event in dingtalk.listen(config):
            handle(event, config, sessions, dingtalk.reply, live=True)
    finally:
        sessions.close()


def preview(config, msg, body):
    print(body)
    return True


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
