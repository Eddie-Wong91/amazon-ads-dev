"""Upload only a freshly rendered local Word report. Never accept a path from the agent."""

import hashlib
import re
from urllib.parse import quote

from tools import sheets


def publish(config, directory):
    if not config.get("DINGTALK_CHAT_ID", "").strip():
        raise ValueError("未配置群")
    state = directory / "word_delivery.json"
    node = None

    def checkpoint(stage):
        tmp = state.with_suffix(".tmp")
        tmp.write_text(sheets.encode({"stage": stage, "nodeId": node}), encoding="utf-8")
        tmp.replace(state)

    # Unique name, no overwrite target. The upload command requires a cwd-relative path.
    source = directory / "report.docx"
    filename = f"{directory.name}_{directory.parents[1].name[:8]}.docx"
    if not source.is_file() or not source.stat().st_size:
        raise ValueError("缺少本地 Word 文件")
    with state.open("x", encoding="utf-8") as f:
        f.write(sheets.encode({"stage": "uploading"}))
    upload = directory / filename
    upload.hardlink_to(source)
    try:
        result = sheets.call(config, ["drive", "+upload", "--file", filename], write=True, cwd=directory)
    finally:
        upload.unlink()
    if result.get("ok") is not True or result.get("outcome") != "success":
        raise RuntimeError("未确认上传结果")
    nodes = {o["nodeId"] for o in sheets.objects(result.get("data")) if o.get("nodeId")}
    if len(nodes) != 1:
        raise RuntimeError("未确认文件节点")
    node = nodes.pop()
    checkpoint("uploaded")
    meta = sheets.call(config, ["drive", "info", "--node", node]).get("result") or {}
    name = meta.get("name")
    if (
        meta.get("fileId") != node
        or not (name == filename or f"{name}.{meta.get('extension')}" == filename)
        or int(meta.get("fileSize") or 0) != source.stat().st_size
    ):
        raise RuntimeError("文件名称或大小未确认")
    if re.fullmatch("[a-fA-F0-9]{32}", meta.get("md5") or ""):
        with source.open("rb") as file:
            if hashlib.file_digest(file, "md5").hexdigest() != meta["md5"].lower():
                raise RuntimeError("文件摘要不一致")
    checkpoint("verified")
    sheets.call(
        config,
        ["drive", "permission", "set-share-scope", "--node", node, "--visibility", "PRIVATE"],
        write=True,
    )
    sheets.private(config, node)
    sheets.share_reader(config, node)
    checkpoint("shared")
    return "https://alidocs.dingtalk.com/i/nodes/" + quote(node, safe="")
