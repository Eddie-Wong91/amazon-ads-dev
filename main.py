import argparse
from itertools import count
import logging
import re

from dotenv import dotenv_values

from codex_client import ROOT, ask
import dingtalk
from session import Sessions
from sources import UsageError, lookup

GROUP = "user_im_message_receive_group"


def handle(event, config, sessions, send):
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
    match = re.fullmatch(r"/ai(?:\s+(.+))?", text.strip(), re.S)
    reset = text.strip() == "/new"
    if not (match or reset) or not sessions.claim(chat, msg):
        return
    note = ""
    if reset:
        sessions.bind(chat, user, None)
        answer = "下一次提问将开启新的 Codex 会话。"
    elif not match[1] or len(match[1]) > 2000:
        answer = "请发送 /ai 加问题，问题限 2000 字。"
    else:
        question = match[1].strip()
        thread = sessions.thread(chat, user)
        try:
            facts, note = lookup(question, config)
            answer, started = ask(question, thread, sessions.home(chat, user), facts)
            # The native thread has already advanced, regardless of delivery.
            sessions.bind(chat, user, started)
            if len(answer) > 1200:
                answer = answer[:1180] + "…（已截断，请分项追问）"
        except UsageError as exc:
            answer = str(exc)
        except Exception as exc:
            logging.error("分析失败 %s", type(exc).__name__)
            answer = "本次分析失败，请检查数据源和模型服务。若会话无法恢复，可用 /new 开始新会话。"
            if question.split()[0] == "竞品" and not note:
                note = "卖家精灵扣次状态未知，请核实后再试。"
    body = "广告助手 · " + answer + ("\n" + note if note else "")
    body = body.replace("<@", "＜＠").replace("@所有人", "＠所有人")
    try:
        delivered = send(config, msg, body)
    except Exception as exc:
        logging.error("回复状态未知 %s", type(exc).__name__)
        delivered = False
    status = "sent" if delivered else "unknown"
    sessions.finish(chat, msg, status)
    logging.info("消息处理结果 %s", status)


def main():
    parser = argparse.ArgumentParser()
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--local", action="store_true", help="终端模拟群聊，仅本次进程保留记录")
    modes.add_argument("--check", action="store_true", help="预演指定群的 DWS 订阅")
    modes.add_argument("--live", action="store_true", help="启用群监听和引用回复")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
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
    if args.live and config.get("DINGTALK_REPLY") != "1":
        parser.error("仅在允许群内自动回复后配置 DINGTALK_REPLY=1。")
    (ROOT / "data").mkdir(exist_ok=True)
    sessions = Sessions(ROOT / "data/sessions.db") if args.live else None
    for event in dingtalk.listen(config, args.check):
        handle(event, config, sessions, dingtalk.reply)


def preview(config, msg, body):
    print(body)
    return True


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
