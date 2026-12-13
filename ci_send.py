# -*- coding: utf-8 -*-
"""Send the newest rendered reel to Telegram from a CI runner.

Used by .github/workflows/render-*.yml after the render step.
"""
import argparse
import glob
import json
import os
import subprocess
import sys

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

MAX_MB = 45


def compress(path):
    if os.path.getsize(path) <= MAX_MB * 1024 * 1024:
        return path
    out = path[:-4] + "_tg.mp4"
    print(f"compressing {os.path.getsize(path)/1e6:.0f} MB -> {out}")
    r = subprocess.run(
        ["ffmpeg", "-y", "-v", "error", "-i", path, "-vf", "scale=720:1280",
         "-c:v", "libx264", "-crf", "31", "-preset", "veryfast",
         "-maxrate", "900k", "-bufsize", "1800k",
         "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out],
        capture_output=True, text=True,
    )
    if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 10_000:
        return out
    print("compression failed:", (r.stderr or "")[-300:])
    return path


def caption_for(video, emoji, tags):
    meta = video[:-4] + ".json"
    if os.path.exists(meta):
        try:
            data = json.load(open(meta, encoding="utf-8"))
            title = (data.get("title") or data.get("topic") or "").strip()
            desc = (data.get("description") or "").strip()
            if title:
                text = f"{emoji} {title}"
                if desc:
                    text += "\n\n" + desc
                return text[:1000]
        except Exception as e:
            print("meta unreadable:", e)
    return f"{emoji} ريل جديد\n\n{tags}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chat-id", required=True)
    ap.add_argument("--prefix", default="")
    ap.add_argument("--token-env", default="REEL_BOT_TOKEN")
    ap.add_argument("--emoji", default="🌙")
    ap.add_argument("--tags", default="")
    args = ap.parse_args()

    if args.chat_id in ("", "0"):
        print("chat id 0 -> not sending (test run)")
        return 0

    token = (os.getenv(args.token_env) or "").strip()
    if not token:
        print(f"{args.token_env} missing")
        return 1

    files = glob.glob(os.path.join("review", f"{args.prefix}*.mp4"))
    if not files:
        print("no rendered mp4 in review/")
        return 1
    video = max(files, key=os.path.getmtime)
    print("sending:", video, f"{os.path.getsize(video)/1e6:.1f} MB")

    video = compress(video)
    caption = caption_for(video, args.emoji, args.tags)
    api = f"https://api.telegram.org/bot{token}"

    with open(video, "rb") as fh:
        r = requests.post(
            f"{api}/sendVideo",
            data={"chat_id": args.chat_id, "caption": caption,
                  "supports_streaming": "true", "width": 1080, "height": 1920},
            files={"video": (os.path.basename(video), fh, "video/mp4")},
            timeout=600,
        )
    if r.ok and r.json().get("ok"):
        print("video sent")
        return 0

    print("sendVideo failed:", r.text[:300])
    with open(video, "rb") as fh:
        r2 = requests.post(
            f"{api}/sendDocument",
            data={"chat_id": args.chat_id, "caption": caption},
            files={"document": (os.path.basename(video), fh, "video/mp4")},
            timeout=600,
        )
    print("sendDocument:", r2.status_code, r2.text[:200])
    return 0 if r2.ok and r2.json().get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
