#!/usr/bin/env python3
# 对账补写：扫 notes_backup/ 里的每份 md，凡 CouchDB 里读不回的就用可靠写入重推。
# 用途：任何一次写库静默失败后，跑一遍即可把本地兜底的笔记补回库，无需重新下载视频。
# 用法：python3 tools/resync_backups.py [--folder wx_video] [--dry]
#   环境：MCP_URL（默认 http://127.0.0.1:8787/mcp）、NOTES_BACKUP_DIR（默认 ../notes_backup）
import os
import sys
import glob

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import livesync  # noqa: E402

BACKUP_DIR = os.environ.get(
    "NOTES_BACKUP_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "notes_backup"),
)


def main():
    folder = "wx_video"
    dry = "--dry" in sys.argv
    if "--folder" in sys.argv:
        folder = sys.argv[sys.argv.index("--folder") + 1]

    files = sorted(glob.glob(os.path.join(BACKUP_DIR, "*.md")))
    files = [f for f in files if not f.endswith(".FAILED.md")]
    print(f"本地备份 {len(files)} 份，逐条对账 CouchDB…")
    ok = missing = fixed = failed = 0
    for f in files:
        name = os.path.basename(f)[:-3].replace("__", "/")
        path = name if "/" in name else f"{folder}/{name}"
        if not path.endswith(".md"):
            path += ".md"
        content = open(f, encoding="utf-8").read()
        got = livesync.read_note(path)
        if got is not None and len(got.strip()) >= len(content.strip()) * 0.9:
            ok += 1
            continue
        missing += 1
        print(f"  缺: {path}", "(dry)" if dry else "→ 重推")
        if dry:
            continue
        try:
            livesync.write_note(path, content)
            fixed += 1
        except Exception as e:
            failed += 1
            print(f"    重推失败: {e}")
    print(f"完成：已在库 {ok}，缺失 {missing}，补回 {fixed}，仍失败 {failed}")


if __name__ == "__main__":
    main()
