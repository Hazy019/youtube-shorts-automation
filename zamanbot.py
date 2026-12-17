# -*- coding: utf-8 -*-
"""زمان أول — Telegram bot for the Tunisian nostalgia reels.

Thin config wrapper over reelbot.py: same commands, different pipeline.
    /reel            -> random nostalgia topic
    /reel <topic>    -> your topic

Local run:  python zamanbot.py      (reads ZAMAN_BOT_TOKEN from .env)
Deploy:     Railway service `zaman` with REEL_BOT_TOKEN + BOT_ENTRY=zamanbot.py
"""
import os
import sys

# Must be set before importing reelbot (it reads them at import time).
if os.getenv("ZAMAN_BOT_TOKEN") and not os.getenv("REEL_BOT_TOKEN"):
    os.environ["REEL_BOT_TOKEN"] = os.getenv("ZAMAN_BOT_TOKEN")
os.environ.setdefault("REEL_STYLE", "zaman")
os.environ.setdefault("REEL_RUNNER", "run_zaman.py")
os.environ.setdefault("REEL_KEEP_GLOB", "zaman_*.mp4")
os.environ.setdefault("REEL_CAPTION_TAGS", "#زمان_أول #تونس #ذكريات #shorts")
os.environ.setdefault("REEL_RENDER_TIMEOUT", "2400")

import reelbot  # noqa: E402

if __name__ == "__main__":
    sys.exit(reelbot.main())
