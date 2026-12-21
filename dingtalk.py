"""DWS group transport. Only a live, explicitly enabled run can send."""
import json
import subprocess
import uuid

from codex_client import executable


def command(config):
    args = [executable("dws")]
    if config.get("DINGTALK_PROFILE"):
        args += ["--profile", config["DINGTALK_PROFILE"]]
    return args


def listen(config, check=False):
    args = command(config) + ["event", "+listen-im", "--kind", "group",
                              "--chat-id", config["DINGTALK_CHAT_ID"], "-f", "ndjson"]
    if check:
        subprocess.run(args + ["--dry-run"], check=True, timeout=45)
        return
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


def reply(config, msg, answer):
    chat = config["DINGTALK_CHAT_ID"]
    if config.get("DINGTALK_REPLY") != "1" or not chat:
        raise PermissionError("Replies disabled")
    key = str(uuid.uuid5(uuid.NAMESPACE_URL, f"dws:{chat}:{msg}"))
    args = command(config) + ["chat", "+messages-reply", "--as", "user",
                              "--group", chat, "--message-id", msg, "--content", "-",
                              "--body-stdin", "--idempotency-key", key, "--wait-delivery",
                              "--yes", "-f", "json"]
    result = subprocess.run(args, input=answer.encode(), capture_output=True,
                            check=True, timeout=60)
    response = json.loads(result.stdout)
    data = response.get("data", response)
    return (response.get("success") is not False
            and data.get("success") is not False
            and data.get("conversationId", chat) == chat
            and str(data.get("deliveryStatus")).lower() in {"delivered", "success", "sent"})
