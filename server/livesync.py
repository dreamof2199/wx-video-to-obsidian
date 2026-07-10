#!/usr/bin/env python3
# 经本地 obsidian-sync-mcp（MCP Streamable-HTTP）把笔记加密写入 LiveSync CouchDB
import json
import os
import time
import urllib.request

MCP_URL = os.environ.get("MCP_URL", "http://127.0.0.1:8787/mcp")


def _post(body, session=None):
    data = json.dumps(body).encode()
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream"}
    if session:
        headers["Mcp-Session-Id"] = session
    req = urllib.request.Request(MCP_URL, data=data, headers=headers)
    resp = urllib.request.urlopen(req, timeout=90)
    sid = resp.headers.get("mcp-session-id") or session
    raw = resp.read().decode(errors="replace")
    result = None
    if raw.strip().startswith("{"):
        result = json.loads(raw)
    else:
        for line in raw.splitlines():
            if line.startswith("data:"):
                try:
                    result = json.loads(line[5:].strip())
                except Exception:
                    pass
    return sid, result


def call_tool(tool, args):
    sid, _ = _post({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                    "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                               "clientInfo": {"name": "clip-server", "version": "1"}}})
    _post({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)
    _, res = _post({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                    "params": {"name": tool, "arguments": args}}, sid)
    if res and "error" in res:
        raise RuntimeError(f"MCP {tool} 失败: {res['error']}")
    return res


def _tool_text(res):
    """从 MCP 工具返回里取正文文本；返回 (text, is_error)。"""
    result = (res or {}).get("result") or {}
    content = result.get("content") or [{}]
    text = content[0].get("text", "") if content else ""
    return text, bool(result.get("isError"))


def read_note(path):
    """读回笔记内容；不存在/读失败返回 None（区别于空串）。"""
    try:
        text, is_err = _tool_text(call_tool("read_note", {"path": path}))
    except Exception:
        return None
    low = text.lower()
    if is_err or "not found" in low or "does not exist" in low or "no such" in low:
        return None
    return text


def _verify(path, content):
    """读回并确认正文确实落库：内容非空且长度≥原文的 90%。"""
    got = read_note(path)
    if got is None:
        return False
    a, b = got.strip(), content.strip()
    return len(a) >= max(len(b) * 0.9, len(b) - 20)


def write_note(path, content, verify=True, attempts=4, read_retries=3):
    """可靠写入：写→读回校验→失败重试。

    - 每次 attempt：调 write_note，再最多 read_retries 次读回校验（读本身可能抖动）。
    - 任一次读回校验通过即成功返回 MCP 的写入回执文本。
    - attempts 次仍无法确认落库 → 抛 RuntimeError（由上层落本地兜底 + 告警）。
    verify=False 时退回旧行为（只写不校验），用于不需强一致的场景。
    """
    last_msg = ""
    for i in range(attempts):
        try:
            res = call_tool("write_note", {"path": path, "content": content})
            last_msg, _ = _tool_text(res)
        except Exception as e:
            last_msg = f"写入调用异常: {e}"
            time.sleep(1.0 + i)
            continue
        if not verify:
            return last_msg
        for r in range(read_retries):
            if _verify(path, content):
                return last_msg
            time.sleep(0.5 + 0.5 * r)
        time.sleep(1.0 + i)  # 写了但没校验到 → 退避后整体重试
    raise RuntimeError(f"写入后 {attempts} 次校验均未确认落库（path={path}，最后回执：{last_msg[:80]}）")
