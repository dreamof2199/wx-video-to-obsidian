#!/usr/bin/env python3
# 企业微信自建应用：回调消息 AES 解密/URL验证 + 主动发消息。
# 环境变量：WX_CORPID WX_SECRET WX_TOKEN WX_AESKEY(43位EncodingAESKey) WX_AGENTID
import base64
import hashlib
import json
import os
import struct
import time
import urllib.request
import uuid
import xml.etree.ElementTree as ET

from Crypto.Cipher import AES


def configured():
    return bool(os.environ.get("WX_CORPID") and os.environ.get("WX_TOKEN") and os.environ.get("WX_AESKEY"))


def _aeskey():
    return base64.b64decode(os.environ["WX_AESKEY"] + "=")


def _sign(ts, nonce, encrypt):
    token = os.environ["WX_TOKEN"]
    return hashlib.sha1("".join(sorted([token, ts, nonce, encrypt])).encode()).hexdigest()


def _decrypt(encrypt_b64):
    key = _aeskey()
    cipher = AES.new(key, AES.MODE_CBC, key[:16])
    plain = cipher.decrypt(base64.b64decode(encrypt_b64))
    plain = plain[:-plain[-1]]                       # 去 PKCS7 padding
    msg_len = struct.unpack(">I", plain[16:20])[0]   # random(16)+len(4)+msg+corpid
    return plain[20:20 + msg_len].decode("utf-8")


def verify_url(msg_sig, ts, nonce, echostr):
    if _sign(ts, nonce, echostr) != msg_sig:
        return None
    return _decrypt(echostr)


def parse_message(msg_sig, ts, nonce, body):
    encrypt = ET.fromstring(body).find("Encrypt").text
    if _sign(ts, nonce, encrypt) != msg_sig:
        return None
    root = ET.fromstring(_decrypt(encrypt))
    return {"from": root.findtext("FromUserName"),
            "type": root.findtext("MsgType"),
            "content": (root.findtext("Content") or "").strip()}


_tok = {"v": "", "exp": 0.0}


def _get_token():
    if _tok["v"] and time.time() < _tok["exp"]:
        return _tok["v"]
    url = ("https://qyapi.weixin.qq.com/cgi-bin/gettoken"
           f"?corpid={os.environ['WX_CORPID']}&corpsecret={os.environ['WX_SECRET']}")
    d = json.loads(urllib.request.urlopen(url, timeout=10).read())
    _tok["v"] = d["access_token"]
    _tok["exp"] = time.time() + d.get("expires_in", 7200) - 200
    return _tok["v"]


def _can_send(touser):
    if not configured() or not touser:
        return False
    if not os.environ.get("WX_AGENTID") or not os.environ.get("WX_SECRET"):
        print("[wecom] 未配 WX_AGENTID/WX_SECRET，跳过主动发送", flush=True)
        return False
    return True


def _send(touser, msgtype, payload):
    body = json.dumps({"touser": touser, "msgtype": msgtype,
                       "agentid": int(os.environ["WX_AGENTID"]), msgtype: payload},
                      ensure_ascii=False).encode()
    url = f"https://qyapi.weixin.qq.com/cgi-bin/message/send?access_token={_get_token()}"
    with urllib.request.urlopen(urllib.request.Request(
            url, data=body, headers={"Content-Type": "application/json"}), timeout=10) as r:
        d = json.loads(r.read())
    if d.get("errcode", 0) != 0:
        raise RuntimeError(f"message/send {msgtype} 返回 {d.get('errcode')} {d.get('errmsg')}")


def send_text(touser, text):
    if not _can_send(touser):
        return
    try:
        _send(touser, "text", {"content": text})
    except Exception as e:
        print("[wecom] 发送失败:", e, flush=True)


def _upload_file(path):
    # 上传临时素材（3 天有效）→ media_id。multipart 字段名必须是 media
    boundary = "----clip" + uuid.uuid4().hex
    fname = os.path.basename(path)
    with open(path, "rb") as f:
        data = f.read()
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"media\"; filename=\"{fname}\"; "
            f"filelength={len(data)}\r\nContent-Type: application/octet-stream\r\n\r\n").encode() \
        + data + f"\r\n--{boundary}--\r\n".encode()
    url = f"https://qyapi.weixin.qq.com/cgi-bin/media/upload?access_token={_get_token()}&type=file"
    req = urllib.request.Request(url, data=body,
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=30) as r:
        d = json.loads(r.read())
    if not d.get("media_id"):
        raise RuntimeError(f"media/upload 返回 {d.get('errcode')} {d.get('errmsg')}")
    return d["media_id"]


def send_file(touser, path):
    """把本地文件作为文件消息发给 touser。失败时退回发一条文字提示，返回是否成功。"""
    if not _can_send(touser):
        return False
    try:
        _send(touser, "file", {"media_id": _upload_file(path)})
        return True
    except Exception as e:
        print("[wecom] 发文件失败:", e, flush=True)
        send_text(touser, f"⚠️ 文件发送失败：{e}")
        return False
