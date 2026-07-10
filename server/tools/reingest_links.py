#!/usr/bin/env python3
# 批量重灌：把一批视频号分享链接逐条 POST 到 /clip 重新生成笔记（串行队列会自动排队）。
# 用途：找回丢失笔记的原始分享链接后，批量补跑。
# 用法：python3 tools/reingest_links.py links.txt
#   links.txt：每行一个分享链接（# 开头的行忽略）
#   环境：CLIP_URL（默认 http://127.0.0.1:8010/clip）、CLIP_API_TOKEN（鉴权，与服务端一致）
import json
import os
import sys
import time
import urllib.request

CLIP_URL = os.environ.get("CLIP_URL", "http://127.0.0.1:8010/clip")
TOKEN = os.environ.get("CLIP_API_TOKEN", "")


def submit(url):
    body = json.dumps({"url": url, "token": TOKEN}).encode()
    req = urllib.request.Request(CLIP_URL, data=body, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def main():
    if len(sys.argv) != 2:
        sys.exit("用法: python3 tools/reingest_links.py links.txt")
    links = [l.strip() for l in open(sys.argv[1], encoding="utf-8")
             if l.strip() and not l.strip().startswith("#")]
    print(f"待重灌 {len(links)} 条，逐条入队…")
    for i, url in enumerate(links, 1):
        try:
            res = submit(url)
            print(f"  [{i}/{len(links)}] {res} ← {url[:50]}")
        except Exception as e:
            print(f"  [{i}/{len(links)}] 入队失败: {e} ← {url[:50]}")
        time.sleep(0.3)
    print("全部入队完成。用 curl $CLIP_URL/../queue 观察 done/failed 进度。")


if __name__ == "__main__":
    main()
