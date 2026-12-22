"""DWS group transport. The gateway sends replies in live mode only."""
import json
import subprocess
import uuid

from codex_client import executable


def command(config):
    args = [executable("dws")]
    if config.get("DINGTALK_PROFILE"):
        args += ["--profile", config["DINGTALK_PROFILE"]]
    return args


def subscription(config):
    return command(config) + ["event", "+listen-im", "--kind", "group",
                              "--chat-id", config["DINGTALK_CHAT_ID"], "-f", "ndjson"]


def check(config):
    subprocess.run(subscription(config) + ["--dry-run"], check=True, timeout=45)


def listen(config):
    args = subscription(config)
    with subprocess.Popen(args, stdout=subprocess.PIPE) as proc:
        try:
            for line in proc.stdout:
                try:
                    event = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if isinstance(event, dict):
                    yield event
            raise RuntimeError("DWS 监听已退出，请检查登录和订阅权限。")
        finally:
            if proc.poll() is None:
                proc.terminate()


def reply(config, msg, answer, *, receipt=False):
    chat = config["DINGTALK_CHAT_ID"]
    if not chat.strip():
        raise PermissionError("Missing group ID")
    namespace = "dws-receipt" if receipt else "dws"
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"{namespace}:{chat}:{msg}"))
    args = command(config) + ["chat", "+messages-reply", "--as", "user",
                              "--group", chat, "--message-id", msg, "--content", "-",
                              "--body-stdin", "--idempotency-key", key, "--wait-delivery",
                              "--yes", "-f", "json"]
    result = subprocess.run(args, input=answer.encode(), capture_output=True,
                            check=True, timeout=10 if receipt else 60)
    response = json.loads(result.stdout)
    data = response.get("data", response)
    return (response.get("success") is not False
            and data.get("success") is not False
            and data.get("conversationId", chat) == chat
            and str(data.get("deliveryStatus")).lower() in {"delivered", "success", "sent"})
