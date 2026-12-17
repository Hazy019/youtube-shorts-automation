# -*- coding: utf-8 -*-
"""Retro heritage assets: AI-generated stills + still-to-video clips.

Image providers (tried in order, override with IMAGE_PROVIDERS):
    cloudflare  -> Workers AI  (CF_ACCOUNT_ID + CF_API_TOKEN)          FREE tier
    gemini      -> Google Gemini image models (GEMINI_API_KEY)         paid
    pollinations-> image.pollinations.ai (free, rate limited)

Clips: a still is turned into a 1080x1920 @30fps mp4 with a slow
Ken Burns move, then staged in Remotion's public/media folder.
"""
import os
import base64
import subprocess
import sys
import time
import urllib.parse

import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

W, H = 1080, 1920
FPS = 30
PUBLIC_MEDIA = os.path.abspath("hazy-remotion-cloud/public/media")


# ── Image providers ───────────────────────────────────────────────────────
def _cloudflare(prompt, seed):
    """Workers AI.

    Model schemas differ and change over time (SDXL + Lightning were retired
    on 2026-11-20). Current, verified set:

      @cf/leonardo/lucid-origin  JSON {prompt, width, height} -> base64 in JSON
      @cf/black-forest-labs/flux-1-schnell  JSON {prompt, steps} -> base64 in JSON
                                              (rejects seed/width/height)
      @cf/leonardo/phoenix-1.0   JSON {prompt, width, height} -> raw image bytes

    None of them take a seed any more, so `seed` is only used for the prompt.
    """
    acct = (os.getenv("CF_ACCOUNT_ID") or "").strip()
    token = (os.getenv("CF_API_TOKEN") or "").strip()
    if not (acct and token):
        return None

    # 832x1472 is 9:16, so the still is not cropped away on the vertical render.
    portrait = {"width": 832, "height": 1472}
    attempts = [
        ("@cf/leonardo/lucid-origin", {"prompt": prompt, **portrait}),
        ("@cf/black-forest-labs/flux-1-schnell", {"prompt": prompt, "steps": 8}),
        ("@cf/leonardo/phoenix-1.0", {"prompt": prompt, **portrait}),
    ]
    for mid, payload in attempts:
        url = f"https://api.cloudflare.com/client/v4/accounts/{acct}/ai/run/{mid}"
        try:
            r = requests.post(
                url,
                headers={"Authorization": f"Bearer {token}"},
                json=payload,
                timeout=180,
            )
        except Exception as e:
            print(f"  [cf] {mid} request failed: {e}")
            continue

        ctype = r.headers.get("content-type", "")
        if r.status_code == 200 and ctype.startswith("image"):
            return r.content
        if r.status_code == 200:
            try:
                data = (r.json().get("result") or {}).get("image")
                if data:
                    return base64.b64decode(data)
                print(f"  [cf] {mid}: no image in payload")
            except Exception as e:
                print(f"  [cf] {mid}: unreadable response: {e}")
            continue

        print(f"  [cf] {mid} HTTP {r.status_code}: {r.text[:200]}")
        if r.status_code == 401:
            break  # bad token — next model will fail the same way
    return None


def _gemini(prompt, seed):
    key = (os.getenv("GEMINI_API_KEY") or "").strip()
    if not key:
        return None
    try:
        from google import genai

        client = genai.Client(api_key=key)
        model = os.getenv("GEMINI_IMAGE_MODEL", "gemini-2.5-flash-image")
        r = client.models.generate_content(model=model, contents=prompt)
        for cand in (r.candidates or []):
            for part in (getattr(getattr(cand, "content", None), "parts", None) or []):
                data = getattr(part, "inline_data", None)
                if data is not None and getattr(data, "data", None):
                    return data.data
        print("  [gemini] no image returned")
    except Exception as e:
        print(f"  [gemini] {type(e).__name__}: {str(e)[:160]}")
    return None


def _pollinations(prompt, seed):
    url = ("https://image.pollinations.ai/prompt/" + urllib.parse.quote(prompt)
           + f"?width={W}&height={H}&model=flux&nologo=true&seed={seed}")
    try:
        r = requests.get(url, timeout=180)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image"):
            return r.content
        print(f"  [pollinations] HTTP {r.status_code}: {r.text[:120]}")
    except Exception as e:
        print(f"  [pollinations] {e}")
    return None


PROVIDERS = {
    "cloudflare": _cloudflare,
    "gemini": _gemini,
    "pollinations": _pollinations,
}


def generate_image(prompt, out_path, seed=0):
    """Ask the first working provider for one image. Returns path or None."""
    order = (os.getenv("IMAGE_PROVIDERS") or "cloudflare,gemini,pollinations").split(",")
    for name in [p.strip().lower() for p in order if p.strip()]:
        fn = PROVIDERS.get(name)
        if not fn:
            continue
        t0 = time.time()
        data = fn(prompt, seed)
        if data and len(data) > 5000:
            with open(out_path, "wb") as fh:
                fh.write(data)
            print(f"  🖼  image via {name} ({len(data)/1024:.0f} KB, {time.time()-t0:.1f}s)")
            return out_path
        print(f"  [img] {name} produced nothing ({time.time()-t0:.1f}s)")
    return None


# ── Still -> moving clip ──────────────────────────────────────────────────
def _kenburns_filter(seconds, variant):
    frames = max(2, int(seconds * FPS))
    # 1.25x oversample is enough for a 1.12 max zoom and keeps the stills sharp.
    bw, bh = int(W * 1.25), int(H * 1.25)
    if variant % 3 == 0:      # slow zoom in, centred
        z = "min(zoom+0.0007,1.12)"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    elif variant % 3 == 1:    # slow zoom out
        z = "if(lte(zoom,1.0),1.12,max(1.001,zoom-0.0007))"
        x = "iw/2-(iw/zoom/2)"
        y = "ih/2-(ih/zoom/2)"
    else:                     # gentle sideways drift
        z = "1.10"
        x = f"(iw-iw/zoom)*(on/{frames})"
        y = "ih/2-(ih/zoom/2)"
    return (
        f"scale={bw}:{bh}:force_original_aspect_ratio=increase,"
        f"crop={bw}:{bh},"
        f"zoompan=z='{z}':x='{x}':y='{y}':d={frames}:s={W}x{H}:fps={FPS},"
        "eq=saturation=0.88:contrast=1.04:gamma=0.98,"
        "noise=alls=6:allf=t+u,"
        "format=yuv420p"
    )


def make_clip(image_path, out_path, seconds, variant=0):
    """Turn a still into a video clip with a subtle camera move."""
    frames = max(2, int(seconds * FPS))
    cmd = [
        "ffmpeg", "-y", "-i", image_path,
        "-vf", _kenburns_filter(seconds, variant),
        "-frames:v", str(frames), "-r", str(FPS),
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
        "-pix_fmt", "yuv420p", "-movflags", "+faststart", out_path,
    ]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore")
    if r.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) < 20000:
        print("  [ffmpeg] clip failed:", (r.stderr or "")[-400:])
        return None
    return out_path


def stage_clip(image_path, seconds, variant, tag):
    """Create the clip inside Remotion's public/media and return its URL."""
    os.makedirs(PUBLIC_MEDIA, exist_ok=True)
    name = f"retro_{tag}_{int(time.time())}_{variant}.mp4"
    out = os.path.join(PUBLIC_MEDIA, name)
    if make_clip(image_path, out, seconds, variant):
        return f"/public/media/{name}"
    return None
