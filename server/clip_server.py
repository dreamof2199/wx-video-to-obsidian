#!/usr/bin/env python3
# clip-server：视频号链接 → 笔记 → 写入 Obsidian LiveSync vault
# POST /clip {"url": "...", "folder": "wx_video"(可选), "token": "..."} → 入队，立即返回受理
# GET  /health  GET /queue
# 单 worker 串行处理（内存受限的小机器：一次只跑一个 ffmpeg，保护同机生产服务）
import os
import queue
import re
import threading
import traceback
from typing import Optional

from fastapi import FastAPI, Request, Response
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel

import pipeline
import livesync
import notify
import wecom

VAULT_FOLDER = os.environ.get("VAULT_FOLDER", "wx_video")
API_TOKEN = os.environ.get("CLIP_API_TOKEN", "")
# 本地兜底目录：每条生成的 md 先落这里再写库；写库失败的会留一份 <name>.FAILED.md 供重灌
BACKUP_DIR = os.environ.get("NOTES_BACKUP_DIR", os.path.join(os.path.dirname(os.path.abspath(__file__)), "notes_backup"))


def _backup(name, md, failed=False, url=""):
    """把生成的 md 落到本地。failed=True 时另存 .FAILED.md 并把来源链接写进文件头，便于重灌。"""
    try:
        os.makedirs(BACKUP_DIR, exist_ok=True)
        safe = name.replace("/", "__")
        path = os.path.join(BACKUP_DIR, safe + ".md")
        with open(path, "w", encoding="utf-8") as f:
            f.write(md)
        if failed:
            with open(os.path.join(BACKUP_DIR, safe + ".FAILED.md"), "w", encoding="utf-8") as f:
                f.write(f"<!-- 写库失败，来源: {url} -->\n{md}")
        return path
    except Exception as e:
        print(f"[clip] 本地备份失败: {e}", flush=True)
        return None


def _find_notes(keyword="", limit=3):
    """在本地备份里按文件名找笔记（不含 .FAILED.md），新的在前。keyword 为空则取最新。"""
    if not os.path.isdir(BACKUP_DIR):
        return []
    kw = keyword.lower()
    files = [os.path.join(BACKUP_DIR, f) for f in os.listdir(BACKUP_DIR)
             if f.endswith(".md") and not f.endswith(".FAILED.md") and kw in f.lower()]
    return sorted(files, key=os.path.getmtime, reverse=True)[:limit]

app = FastAPI(title="clip-server")
_q: "queue.Queue[tuple]" = queue.Queue()
_stats = {"queued": 0, "done": 0, "failed": 0, "last": ""}


class ClipReq(BaseModel):
    url: str
    folder: Optional[str] = None
    token: Optional[str] = None


def _worker():
    while True:
        url, folder, wx_user = _q.get()
        name = None
        try:
            name, md = pipeline.process(url)
            path = f"{folder}/{name}.md"
            bpath = _backup(name, md)               # 先落本地，无论写库成败都不丢内容
            msg = livesync.write_note(path, md)      # 写→读回校验→重试，确认落库才返回
            _stats["done"] += 1
            _stats["last"] = f"OK {path}"
            print(f"[clip] ✓ {path}: {msg.splitlines()[0][:80] if msg else ''}", flush=True)
            notify.dingtalk(f"✅ 已生成笔记\n{path}\n{url}")
            wecom.send_text(wx_user, f"✅ 已生成笔记\n{path}")
            if wx_user and bpath:
                wecom.send_file(wx_user, bpath)     # 企业微信来源：顺手把 md 文件发回给发送人
        except Exception as e:
            _stats["failed"] += 1
            _stats["last"] = f"FAIL {url}: {e}"
            print(f"[clip] ✗ {url}: {e}\n{traceback.format_exc()}", flush=True)
            es = str(e)
            # 分类：cookie 失效 → 给明确更新指引；写库失败 → 已兜底可补回；其余 → 通用
            if not name and ("401" in es or "Unauthorized" in es
                             or "wx_export_id" in es or "sphCookie" in es):
                hint = ("（元宝 cookie 可能已失效" + ("，也可能是私密/已删除视频" if "401" not in es else "") + "）\n"
                        "更新办法：浏览器登录 yuanbao.tencent.com → F12 Network 复制整段 cookie →\n"
                        "ECS 上更新 /root/clip-server/sph_cookie.env 后 `systemctl restart clip-server`（见 README §4）")
            elif not name and "DashScope" in es:
                hint = ("（视频已下载，但 DashScope 识别调用失败——多为百炼欠费/Key 失效/限流，\n"
                        "检查 bailian.console.aliyun.com 余额与 clip.env 的 DASHSCOPE_API_KEY 后重发）")
            elif name:
                try:
                    _backup(name, md, failed=True, url=url)
                    hint = "（内容已本地兜底，可跑 tools/resync_backups.py 补回）"
                except Exception:
                    hint = ""
            else:
                hint = "（解析/下载阶段失败，无内容产出——多为网络问题，重发即可）"
            notify.dingtalk(f"❌ 处理失败{hint}\n{url}\n原因：{es}")
            wecom.send_text(wx_user, f"❌ 处理失败{hint}：{es}")
        finally:
            _q.task_done()


threading.Thread(target=_worker, daemon=True).start()


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/queue")
def qstatus():
    return {"pending": _q.qsize(), **_stats}


@app.post("/clip")
def clip(req: ClipReq):
    if API_TOKEN and req.token != API_TOKEN:
        return {"ok": False, "error": "unauthorized"}
    if not req.url.startswith("http"):
        return {"ok": False, "error": "url 非法"}
    folder = req.folder or VAULT_FOLDER
    _q.put((req.url, folder, None))
    _stats["queued"] += 1
    return {"ok": True, "accepted": req.url, "folder": folder, "pending": _q.qsize()}


# 钉钉入站：群里 @机器人 发视频号链接 → 自动生成笔记
LINK_RE = re.compile(r"https?://(?:weixin\.qq\.com/sph/\w+|channels\.weixin\.qq\.com/\S+)")


@app.post("/ding/callback")
async def ding_callback(request: Request):
    if not notify.verify_inbound(request.headers.get("timestamp"), request.headers.get("sign")):
        return {"errcode": 1, "errmsg": "bad sign"}
    try:
        body = await request.json()
    except Exception:
        body = {}
    text = (body.get("text") or {}).get("content", "").strip()
    session = body.get("sessionWebhook", "")
    m = LINK_RE.search(text)
    if not m:
        notify.reply(session, "没识别到视频号链接，请把分享链接（https://weixin.qq.com/sph/...）作为文字发给我")
        return {}
    url = m.group(0)
    _q.put((url, VAULT_FOLDER, None))
    _stats["queued"] += 1
    notify.reply(session, f"已收到，正在生成笔记…\n{url}")
    return {}


# 企业微信取笔记指令：「最新」→ 最近一条；「找 关键词」→ 按标题搜，最多发 3 个
WX_CMD_RE = re.compile(r"^\s*(?:(最新)|找\s*(.+?))\s*$")


def _wx_send_notes(user, cmd):
    kw = (cmd.group(2) or "").strip()
    notes = _find_notes(kw, limit=1 if cmd.group(1) else 3)
    if not notes:
        wecom.send_text(user, f"没找到{'含「' + kw + '」的' if kw else ''}笔记")
        return
    if kw:
        wecom.send_text(user, f"找到 {len(notes)} 条（最多发 3 条，最新在前）：\n"
                        + "\n".join(os.path.basename(n) for n in notes))
    for n in notes:
        wecom.send_file(user, n)


# 企业微信自建应用回调：URL 验证(GET) + 收消息(POST)
@app.get("/wx/callback")
def wx_verify(msg_signature: str = "", timestamp: str = "", nonce: str = "", echostr: str = ""):
    if not wecom.configured():
        return PlainTextResponse("wecom not configured", status_code=503)
    plain = wecom.verify_url(msg_signature, timestamp, nonce, echostr)
    return PlainTextResponse(plain or "", status_code=200 if plain else 403)


@app.post("/wx/callback")
async def wx_callback(request: Request, msg_signature: str = "", timestamp: str = "", nonce: str = ""):
    if not wecom.configured():
        return PlainTextResponse("", status_code=503)
    body = (await request.body()).decode("utf-8", "replace")
    try:
        msg = wecom.parse_message(msg_signature, timestamp, nonce, body)
    except Exception as e:
        print("[wx] 解析失败:", e, flush=True)
        return PlainTextResponse("", status_code=403)
    if not msg:
        return PlainTextResponse("", status_code=403)
    user = msg.get("from")
    text = msg.get("content", "")
    m = LINK_RE.search(text)
    if not m:
        cmd = WX_CMD_RE.match(text)
        if cmd:
            # 指令取笔记：放后台线程，避免上传文件拖慢回调（企业微信要求 5 秒内响应）
            threading.Thread(target=_wx_send_notes, args=(user, cmd), daemon=True).start()
        else:
            wecom.send_text(user, "没识别到视频号链接，请把分享链接（https://weixin.qq.com/sph/...）作为文字发给我\n"
                                  "取笔记：发「最新」或「找 关键词」")
        return PlainTextResponse("")
    _q.put((m.group(0), VAULT_FOLDER, user))
    _stats["queued"] += 1
    wecom.send_text(user, f"已收到，正在生成笔记…\n{m.group(0)}")
    return PlainTextResponse("")
