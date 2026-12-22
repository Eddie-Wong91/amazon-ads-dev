"""Only these messages may cross the diagnostic boundary into group replies."""
import json
import re
import subprocess


class TaskError(RuntimeError):
    def __init__(self, code, message):
        super().__init__(code)
        self.code = code
        self.message = message


def model_error(event):
    text = json.dumps(event, ensure_ascii=False).lower()
    if any(term in text for term in ("usage_limit_exceeded", "hit your usage limit", "insufficient_quota")):
        match = re.search(r"try again at (\d{1,2}:[0-5]\d(?:\s?[ap]m)?)\b", text)
        retry = f"服务提示可在 {match[1].upper()} 后重试（服务端时间）。" if match else "请在额度恢复后重试。"
        return TaskError("model_quota", "Codex 模型调用额度已用尽。" + retry)
    if any(term in text for term in ("rate_limit", "rate limit", "too many requests", "http 429")):
        return TaskError("model_rate", "Codex 请求过于频繁，请稍后重试。")
    if any(term in text for term in ("unauthorized", "invalid_api_key", "authentication", "401 unauthorized")):
        return TaskError("model_auth", "Codex 身份验证失败，请管理员检查模型登录或密钥配置。")
    if any(term in text for term in ("context_length_exceeded", "context window", "context length")):
        return TaskError("context", "Codex 会话上下文过长，请发送 /new 后重新提问。")
    if "timeout" in text or "timed out" in text:
        return TaskError("model_timeout", "Codex 响应超时，请稍后重试或缩小分析范围。")
    return TaskError("model_failed", "Codex 模型请求失败，请稍后重试。若持续失败，请管理员检查模型服务。")


def check_database(result):
    if not result.get("error"):
        return
    state = result.get("sqlstate")
    if state == "57014":
        raise TaskError("db_timeout", "PostgreSQL 查询超时，请缩小日期范围或减少分析店铺。")
    if state == "42501":
        raise TaskError("db_permission", "PostgreSQL 只读账户权限不足，请管理员核对查询权限。")
    if "sqlstate" in result and (not state or state.startswith(("08", "28", "3D", "57P"))):
        raise TaskError("db_connection", "PostgreSQL 连接失败，请管理员检查数据库服务、网络和账户配置。")
    # SQL syntax and schema errors can still be corrected by the model.


def describe(exc):
    if isinstance(exc, TaskError):
        return exc
    if isinstance(exc, subprocess.TimeoutExpired):
        return model_error("timeout")
    if isinstance(exc, FileNotFoundError):
        return TaskError("missing_file", "缺少程序或配置文件，请管理员检查 Codex CLI 和项目配置。")
    if isinstance(exc, PermissionError):
        return TaskError("file_permission", "本地文件访问受限，请管理员检查项目目录权限。")
    if isinstance(exc, KeyError):
        return TaskError("configuration", "服务缺少必要配置或返回字段，请管理员检查配置和接口版本。")
    return TaskError("internal", "服务处理异常，请管理员查看本次任务日志。")
