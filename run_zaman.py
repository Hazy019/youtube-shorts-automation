# -*- coding: utf-8 -*-
"""زمان أول — nostalgia reel runner (Tunisian darija + retro AI stills).

Pipeline:
    1. Gemini writes a 5-beat darija script (src/ai/zaman_brain.py)
    2. edge-tts speaks it with a Tunisian voice
    3. one AI still per beat, turned into a slow Ken Burns clip
    4. Remotion renders the 9:16 video locally
    5. the MP4 lands in review/zaman_<ts>.mp4  (never uploaded)

Env:
    REEL_TOPIC        optional user topic
    ZAMAN_TTS_VOICE   default ar-TN-HediNeural
    IMAGE_PROVIDERS   default cloudflare,gemini,pollinations
    SKIP_UPLOAD / RENDER_MODE are implied (this runner never uploads)
"""
import os
import re
import sys
import json
import time
import math
import glob
import shutil
import hashlib
import traceback
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

from src.ai.zaman_brain import generate_zaman_package  # noqa: E402
from src.ai.tts import generate_voiceover  # noqa: E402
from src.media.assets import get_sfx_urls, get_bgm_url  # noqa: E402
from src.media.builder import make_cloud_video  # noqa: E402
from src.media.retro_assets import generate_image, stage_clip  # noqa: E402

REVIEW_DIR = os.path.join(ROOT, "review")
TMP_DIR = os.path.join(ROOT, "temp_zaman")
MAX_SECONDS = float(os.getenv("ZAMAN_MAX_SECONDS", "50"))
STYLE = os.getenv(
    "ZAMAN_STYLE",
    "1980s Tunisia nostalgia, warm faded Kodak film photograph, soft window light, "
    "visible grain, muted colors, shallow depth of field, no text, no logos, no watermark",
)


def retime_segments(segments, duration):
    """Stretch the beats over the real spoken duration, by word count."""
    if not segments or duration <= 0:
        return segments
    weights = [max(1, len((s.get("voiceover") or "").split())) for s in segments]
    total = sum(weights)
    t = 0.0
    for seg, w in zip(segments, weights):
        d = duration * w / total
        seg["start"] = round(t, 2)
        seg["end"] = round(t + d, 2)
        t += d
    return segments


def _clean_between(keep_path):
    """Delete the stills and clips of this run, but never the final video."""
    for pat in ("*.jpg", "*.png", "*.mp4"):
        for f in glob.glob(os.path.join(TMP_DIR, pat)):
            try:
                os.remove(f)
            except Exception:
                pass
    for f in glob.glob(os.path.join(ROOT, "hazy-remotion-cloud", "public", "media", "retro_*.mp4")):
        try:
            os.remove(f)
        except Exception:
            pass


def make_stills(package):
    """One AI still per beat. Returns {index: path}."""
    segs = package["segments"]
    os.makedirs(TMP_DIR, exist_ok=True)
    fake = (os.getenv("ZAMAN_FAKE_STILL") or "").strip()
    if fake and os.path.exists(fake):
        print(f"  [zaman] QA mode: reusing {os.path.basename(fake)} for every beat")
        return {i: fake for i in range(len(segs))}
    seed_base = int(hashlib.md5(package["topic"].encode("utf-8")).hexdigest()[:6], 16)

    def one(i, seg):
        prompt = (seg.get("visual_query") or package.get("search_keyword") or
                  "old tunisian grocery shop shelf")
        prompt = f"{prompt}. {STYLE}"
        out = os.path.join(TMP_DIR, f"still_{i}.jpg")
        for attempt in range(2):
            if generate_image(prompt, out, seed=seed_base + i * 7 + attempt):
                return i, out
            time.sleep(2)
        return i, None

    results = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        for i, path in pool.map(lambda a: one(*a), list(enumerate(segs))):
            results[i] = path
    return results


def build_clips(package, stills, per_clip):
    urls, tag = [], str(int(time.time()))[-6:]
    for i, seg in enumerate(package["segments"]):
        src = stills.get(i)
        if not src:
            continue
        url = stage_clip(src, max(2.0, per_clip), variant=i, tag=f"{tag}{i}")
        if url:
            urls.append(url)
        else:
            print(f"  [zaman] clip {i} failed, skipping")
    return urls


def main():
    os.makedirs(REVIEW_DIR, exist_ok=True)
    topic = (os.getenv("REEL_TOPIC") or "").strip()
    if not topic:
        topic = os.getenv("ZAMAN_TOPIC", "").strip()
    if topic:
        print(f"[TOPIC OVERRIDE] User topic: {topic}")

    print("✨ ZAMAN FRESH RUN: writing darija script with Gemini…")
    try:
        package = generate_zaman_package(topic or None)
    except Exception as e:
        print(f"ABORTING: zaman brain failed -> {e}")
        traceback.print_exc()
        return 1

    with open(os.path.join(ROOT, "temp_recovery_zaman.json"), "w", encoding="utf-8") as fh:
        json.dump(package, fh, ensure_ascii=False, indent=2)

    print(f"Topic acquired: {package['topic']}")
    print(f"📌 {package.get('title', '')}")

    segments = package["segments"]
    script = " ".join(s.get("voiceover", "") for s in segments)

    os.environ.setdefault("ZAMAN_TTS_VOICE", "ar-TN-HediNeural")
    os.environ["TTS_VOICE"] = os.getenv("ZAMAN_TTS_VOICE", "ar-TN-HediNeural")
    os.environ.setdefault("TTS_RATE", "-2%")
    os.environ.setdefault("TTS_PITCH", "+0Hz")

    audio_url, duration, word_ts, err = generate_voiceover(script, category="zaman")
    if not audio_url:
        print(f"ABORTING: voiceover failed -> {err}")
        return 1
    retime_segments(segments, duration)
    duration = min(duration, MAX_SECONDS)
    print(f"  Voiceover: {duration:.1f}s • {len(segments)} beats")

    print("🖼  Generating retro stills…")
    stills = make_stills(package)
    if not stills or all(v is None for v in stills.values()):
        print("ABORTING: no still could be generated (check CF_ACCOUNT_ID / CF_API_TOKEN).")
        return 1

    per_clip = duration / max(1, len([v for v in stills.values() if v]))
    clip_urls = build_clips(package, stills, per_clip)
    if not clip_urls:
        print("ABORTING: stills were created but no clip could be encoded.")
        return 1
    print(f"  {len(clip_urls)} moving clips staged")

    sfx_urls = []
    bgm_url = ""
    try:
        sfx_urls = get_sfx_urls(num_sfx=max(7, len(segments))) or []
    except Exception as e:
        print(f"  ⚠ SFX unavailable: {e}")
    try:
        bgm_url = get_bgm_url(category="zaman") or ""
    except Exception as e:
        print(f"  ⚠ BGM unavailable: {e}")

    seed_src = package["topic"] + script
    render_seed = int(hashlib.md5(seed_src.encode("utf-8")).hexdigest()[:8], 16)

    print("🎬 Rendering with Remotion…")
    final, render_err = make_cloud_video(
        audio_url,
        clip_urls,
        sfx_urls,
        bgm_url,
        segments,
        duration,
        category="zaman",
        render_seed=render_seed,
        word_timestamps=word_ts,
    )
    if not final:
        print(f"ABORTING: render failed -> {str(render_err)[:600]}")
        return 1

    out = os.path.join(REVIEW_DIR, f"zaman_{int(time.time())}.mp4")
    if os.path.exists(final) and os.path.abspath(final) != os.path.abspath(out):
        shutil.copy(final, out)
    elif not os.path.exists(out):
        out = final

    size_mb = os.path.getsize(out) / (1024 * 1024) if os.path.exists(out) else 0
    try:
        with open(out[:-4] + ".json", "w", encoding="utf-8") as fh:
            json.dump({
                "topic": package.get("topic"),
                "title": package.get("title"),
                "description": package.get("description"),
                "tags": package.get("tags"),
            }, fh, ensure_ascii=False)
    except Exception as e:
        print(f"  ⚠ could not write meta: {e}")
    print(f"\n[REVIEW MODE] SKIP_UPLOAD enabled -> upload skipped.")
    print(f"  Video saved for review: {out}  ({size_mb:.1f} MB)")

    _clean_between(out)
    try:
        os.remove(os.path.join(ROOT, "temp_recovery_zaman.json"))
    except Exception:
        pass
    print("ZAMAN DONE")
    return 0


if __name__ == "__main__":
    sys.exit(main())
