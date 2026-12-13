# -*- coding: utf-8 -*-
"""reelbot — a Telegram bot that renders Quran Shorts on demand.

Usage (in Telegram):
    /reel                 -> random topic from the Islamic niche rotation
    /reel <topic>         -> render a reel about *your* topic
    /status               -> queue + current job
    /cancel               -> kill the running render
    /last                 -> re-send the last reel

It runs the existing pipeline in review mode:
    SKIP_UPLOAD=true  RENDER_MODE=local  python run_factory.py --local
so nothing is ever uploaded to YouTube from the bot.

Environment:
    REEL_BOT_TOKEN        Telegram bot token (required)
    REEL_BOT_ADMIN_IDS    comma separated user ids allowed to render (optional)
    GEMINI_API_KEY, SUPABASE_URL, SUPABASE_KEY, PIXABAY_API_KEY  (from .env)
    REMOTION_CONCURRENCY  frames rendered in parallel (default 2 — RAM guard)
"""
import os
import re
import sys
import glob
import json
import time
import shutil
import queue
import signal
import threading
import subprocess
import datetime

import requests
from dotenv import load_dotenv

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
load_dotenv(os.path.join(ROOT, ".env"))

TOKEN = (os.getenv("REEL_BOT_TOKEN") or "").strip()
API = f"https://api.telegram.org/bot{TOKEN}"
ADMIN_IDS = {
    int(x) for x in re.findall(r"\d+", os.getenv("REEL_BOT_ADMIN_IDS") or "")
}
REVIEW_DIR = os.path.join(ROOT, "review")
MAX_TELEGRAM_MB = 45
RENDER_TIMEOUT = int(os.getenv("REEL_RENDER_TIMEOUT", "1800"))

# Which pipeline this instance drives (REEL_STYLE=islamic|zaman).
STYLE = (os.getenv("REEL_STYLE") or "islamic").strip().lower()
RUNNER = (os.getenv("REEL_RUNNER") or "run_factory.py --local").split()
KEEP_GLOB = os.getenv("REEL_KEEP_GLOB") or "review_*.mp4"
CAPTION_TAGS = os.getenv("REEL_CAPTION_TAGS") or "#القرآن #تذكير #نور_اليقين #shorts"

# Where the heavy render runs: "github" = GitHub Actions (free), "local" = this box.
BACKEND = (os.getenv("RENDER_BACKEND") or "local").strip().lower()
GH_REPO = (os.getenv("GH_REPO") or "").strip()
GH_TOKEN = (os.getenv("GH_TOKEN") or "").strip()
GH_WORKFLOW = (os.getenv("GH_WORKFLOW") or "render-reel.yml").strip()
GH_REF = (os.getenv("GH_REF") or "main").strip()
GH_API = "https://api.github.com"
GH_POLL = int(os.getenv("GH_POLL_SECONDS", "20"))

STEP_LABELS = {
    "Set up job": "⚙️ تهيئة السيرفر",
    "Install ffmpeg": "⚙️ تنصيب ffmpeg",
    "Install Python": "⚙️ تنصيب المكتبات",
    "Install Remotion": "⚙️ تنصيب Remotion",
    "Render": "🎬 الرندر (أطول مرحلة)",
    "Send to Telegram": "📤 الإرسال",
    "Upload artifact": "📦 نسخة احتياطية",
}

JOBS = queue.Queue()
CURRENT = {"proc": None, "chat": None, "started": None, "stage": "", "topic": "",
           "run_id": None, "run_url": ""}
LAST = {"path": None, "caption": ""}
LOCK = threading.Lock()

HELP_ISLAMIC = (
    "🌙 <b>نور اليقين — مولّد الريلز</b>\n\n"
    "/reel — ريل بموضوع عشوائي\n"
    "/reel آية عن الصبر عند الفقد — ريل بموضوعك\n"
    "/status — حالة الطابور\n"
    "/cancel — إلغاء الرندر الحالي\n"
    "/last — إعادة آخر ريل\n"
    "/id — ID متاعك (للصلاحيات)\n\n"
    "كل ريل: سكربت قرآني + صوت عربي + مونتاج ٩:١٦ (~٥٠ ثانية).\n"
    "الرندر ياخذ من ٦ إلى ١٢ دقيقة."
)

HELP_ZAMAN = (
    "📻 <b>زمان أول — ذكريات تونس</b>\n\n"
    "/reel — ريل بموضوع عشوائي (دكانة، تلفزة، مدرسة…)\n"
    "/reel شوكولاتة الورقة الزرقاء — ريل بموضوعك\n"
    "/status — حالة الطابور\n"
    "/cancel — إلغاء الرندر الحالي\n"
    "/last — إعادة آخر ريل\n"
    "/id — ID متاعك (للصلاحيات)\n\n"
    "كل ريل: سكربت بالدارجة + صوت تونسي + تصاور ريترو مولّدة + ٩:١٦ (~٤٥ ثانية).\n"
    "الرندر ياخذ من ٦ إلى ١٢ دقيقة."
)

HELP = HELP_ZAMAN if STYLE == "zaman" else HELP_ISLAMIC


# ── Telegram helpers ──────────────────────────────────────────────────────
def tg(method, **params):
    for attempt in range(3):
        try:
            r = requests.post(f"{API}/{method}", data=params, timeout=120)
            data = r.json()
            if not data.get("ok"):
                print(f"[tg] {method} failed: {str(data)[:200]}")
            return data
        except Exception as e:
            print(f"[tg] {method} error ({attempt + 1}/3): {e}")
            time.sleep(3)
    return {"ok": False}


def say(chat_id, text):
    return tg("sendMessage", chat_id=chat_id, text=text[:4000],
              parse_mode="HTML", disable_web_page_preview=True)


def edit(chat_id, message_id, text):
    return tg("editMessageText", chat_id=chat_id, message_id=message_id,
              text=text[:4000], parse_mode="HTML", disable_web_page_preview=True)


def compress(path):
    """Telegram bots accept <=50 MB; shrink to 720x1280 when needed."""
    if os.path.getsize(path) <= MAX_TELEGRAM_MB * 1024 * 1024:
        return path
    out = path[:-4] + "_tg.mp4"
    r = subprocess.run(
        ["ffmpeg", "-y", "-i", path, "-vf", "scale=720:1280",
         "-c:v", "libx264", "-crf", "31", "-preset", "veryfast",
         "-maxrate", "900k", "-bufsize", "1800k",
         "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out],
        capture_output=True, timeout=900,
    )
    if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 10000:
        return out
    print("[ffmpeg] compression failed:", (r.stderr or b"")[-300:])
    return path


def send_video(chat_id, path, caption):
    path = compress(path)
    with open(path, "rb") as fh:
        r = requests.post(
            f"{API}/sendVideo",
            data={"chat_id": chat_id, "caption": caption[:1000],
                  "supports_streaming": "true", "width": 1080, "height": 1920},
            files={"video": (os.path.basename(path), fh, "video/mp4")},
            timeout=900,
        )
    ok = False
    try:
        ok = r.json().get("ok", False)
    except Exception:
        pass
    if not ok:
        print("[tg] sendVideo failed:", r.text[:300])
        with open(path, "rb") as fh:
            r2 = requests.post(
                f"{API}/sendDocument",
                data={"chat_id": chat_id, "caption": caption[:1000]},
                files={"document": (os.path.basename(path), fh, "video/mp4")},
                timeout=900,
            )
        try:
            ok = r2.json().get("ok", False)
        except Exception:
            ok = False
    return ok


# ── Render pipeline ───────────────────────────────────────────────────────
def snapshot_review():
    return set(glob.glob(os.path.join(REVIEW_DIR, "*.mp4")))


def pick_new_video(before):
    files = [f for f in glob.glob(os.path.join(REVIEW_DIR, "*.mp4")) if f not in before]
    if not files:
        return None
    return max(files, key=os.path.getmtime)


def _gh(method, path, **kw):
    return requests.request(
        method, f"{GH_API}{path}",
        headers={
            "Authorization": f"Bearer {GH_TOKEN}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=45, **kw,
    )


def _gh_current_step(run_id):
    try:
        jobs = _gh("GET", f"/repos/{GH_REPO}/actions/runs/{run_id}/jobs").json().get("jobs") or []
        for job in jobs:
            for step in job.get("steps") or []:
                if step.get("status") == "in_progress":
                    return step.get("name") or ""
    except Exception:
        pass
    return ""


def github_render(topic, chat_id, status_id):
    """Dispatch the Actions workflow and follow it until the reel is sent."""
    if not (GH_REPO and GH_TOKEN):
        raise RuntimeError("GH_REPO / GH_TOKEN غير مضبوطين")

    started = time.time()
    r = _gh("POST", f"/repos/{GH_REPO}/actions/workflows/{GH_WORKFLOW}/dispatches",
            json={"ref": GH_REF, "inputs": {"topic": topic or "", "chat_id": str(chat_id)}})
    if r.status_code not in (201, 204):
        raise RuntimeError(f"GitHub dispatch HTTP {r.status_code}: {r.text[:200]}")
    print(f"[gh] dispatched {GH_WORKFLOW}", flush=True)

    marker = f"-{chat_id}-"
    run = None
    for _ in range(24):
        time.sleep(6)
        try:
            runs = _gh("GET", f"/repos/{GH_REPO}/actions/runs",
                       params={"event": "workflow_dispatch", "per_page": 30}).json()
        except Exception as e:
            print("[gh] poll error:", e, flush=True)
            continue
        for item in runs.get("workflow_runs") or []:
            if marker in (item.get("name") or ""):
                run = item
                break
        if run:
            break
    if not run:
        raise RuntimeError("ما لقيتش الرندر في GitHub — عاود جرّب")

    run_id = run["id"]
    with LOCK:
        CURRENT["run_id"] = run_id
        CURRENT["run_url"] = run.get("html_url", "")
    print(f"[gh] run {run_id}: {run.get('html_url')}", flush=True)

    last_label = ""
    while True:
        if time.time() - started > RENDER_TIMEOUT:
            _gh("POST", f"/repos/{GH_REPO}/actions/runs/{run_id}/cancel")
            raise RuntimeError("تجاوز الرندر الوقت المسموح")

        try:
            data = _gh("GET", f"/repos/{GH_REPO}/actions/runs/{run_id}").json()
        except Exception as e:
            print("[gh] status error:", e, flush=True)
            time.sleep(GH_POLL)
            continue

        if data.get("status") == "completed":
            if data.get("conclusion") == "success":
                return None, "", topic
            raise RuntimeError(
                f"فشل الرندر ({data.get('conclusion')})\n{data.get('html_url', '')}")

        step = _gh_current_step(run_id)
        label = next((v for k, v in STEP_LABELS.items() if k in step), step or "⏳ في الطابور")
        mins = int((time.time() - started) // 60)
        secs = int((time.time() - started) % 60)
        if label != last_label:
            last_label = label
            with LOCK:
                CURRENT["stage"] = label
            edit(chat_id, status_id,
                 f"{label}\n⏱ {mins:02d}:{secs:02d}\n"
                 + (f"📌 {topic}\n" if topic else "")
                 + "☁️ الرندر في السحابة (GitHub)")
        time.sleep(GH_POLL)


def render(topic, chat_id, status_id):
    """Run one full render. Returns (video_path, title, topic) or raises.

    In "github" mode the video is sent by the workflow itself, so this
    returns (None, "", topic) once the run is green.
    """
    if BACKEND == "github":
        return github_render(topic, chat_id, status_id)

    os.makedirs(REVIEW_DIR, exist_ok=True)
    before = snapshot_review()

    # Never resume a stale job when the user asked for a specific topic.
    for f in glob.glob(os.path.join(ROOT, "temp_recovery_*.json")):
        try:
            os.remove(f)
        except Exception:
            pass

    env = dict(os.environ)
    env.update({
        "RENDER_MODE": "local",
        "SKIP_UPLOAD": "true",
        "REEL_TOPIC": topic or "",
        "REMOTION_CONCURRENCY": os.getenv("REMOTION_CONCURRENCY", "2"),
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
    })

    started = time.time()
    proc = subprocess.Popen(
        [sys.executable, "-u"] + RUNNER,
        cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, encoding="utf-8", errors="replace", bufsize=1,
    )
    with LOCK:
        CURRENT["proc"] = proc
        CURRENT["chat"] = chat_id
        CURRENT["started"] = started
        CURRENT["stage"] = "بداية"
        CURRENT["topic"] = topic or ""

    tail = []
    last_edit = 0.0
    for line in proc.stdout:
        line = line.rstrip()
        if not line:
            continue
        tail.append(line)
        tail = tail[-60:]
        print(line, flush=True)

        stage = None
        if "Brain [" in line or "FRESH RUN" in line:
            stage = "✍️ كتابة السكربت"
        elif "Quran source" in line:
            stage = "📖 جلب نص الآية"
        elif "Topic acquired" in line:
            stage = "🎙️ توليد الصوت"
        elif "Edge-TTS" in line or "Voiceover" in line:
            stage = "🎙️ توليد الصوت"
        elif "B-Roll" in line or "background video" in line.lower():
            stage = "🎞️ تحميل المشاهد"
        elif "retro stills" in line or "image via" in line:
            stage = "🖼️ توليد التصاور"
        elif "moving clips" in line:
            stage = "🎞️ تحريك التصاور"
        elif "LOCAL RENDER" in line or "Rendering" in line:
            stage = "🎬 المونتاج (أطول مرحلة)"
        elif "REVIEW MODE" in line:
            stage = "✅ جاهز"

        if stage:
            with LOCK:
                CURRENT["stage"] = stage
        now = time.time()
        if stage and now - last_edit > 12:
            last_edit = now
            mins = int((now - started) // 60)
            secs = int((now - started) % 60)
            edit(chat_id, status_id,
                 f"{stage}\n⏱ {mins:02d}:{secs:02d}\n"
                 + (f"📌 {topic}" if topic else ""))

        if now - started > RENDER_TIMEOUT:
            proc.kill()
            raise RuntimeError("تجاوز الرندر الوقت المسموح")

    proc.wait()
    if proc.returncode != 0:
        raise RuntimeError("فشل الرندر:\n" + "\n".join(tail[-8:]))

    video = pick_new_video(before)
    if not video:
        raise RuntimeError("انتهى الرندر بلا ملف فيديو")

    title = ""
    for line in reversed(tail):
        m = re.search(r"Topic acquired:\s*(.+)", line)
        if m:
            title = m.group(1).strip()
            break
    return video, title, topic


def worker():
    while True:
        job = JOBS.get()
        if job is None:
            continue
        chat_id, topic, status_id = job
        try:
            video, title, used_topic = render(topic, chat_id, status_id)
            if not video:
                # GitHub mode: the workflow sent the video itself.
                tg("deleteMessage", chat_id=chat_id, message_id=status_id)
                continue
            caption = ("📻 " if STYLE == "zaman" else "🌙 ") + (title or used_topic or "ريل جديد")
            caption += "\n\n" + CAPTION_TAGS
            edit(chat_id, status_id, "📤 جاري الإرسال…")
            if send_video(chat_id, video, caption):
                LAST["path"] = video
                LAST["caption"] = caption
                tg("deleteMessage", chat_id=chat_id, message_id=status_id)
                # Only purge files this bot produced, never user files.
                keep = {os.path.abspath(video)}
                cutoff = time.time() - 3 * 3600
                for old in glob.glob(os.path.join(REVIEW_DIR, KEEP_GLOB)):
                    if os.path.abspath(old) in keep:
                        continue
                    try:
                        if os.path.getmtime(old) < cutoff:
                            os.remove(old)
                    except Exception:
                        pass
            else:
                edit(chat_id, status_id,
                     "تعذّر الإرسال. الملف موجود على السيرفر:\n" + os.path.basename(video))
        except Exception as e:
            print("[job] failed:", e, flush=True)
            edit(chat_id, status_id, "❌ فشل الرندر\n\n" + str(e)[-800:])
        finally:
            with LOCK:
                CURRENT.update({"proc": None, "chat": None, "started": None,
                                "stage": "", "topic": "", "run_id": None, "run_url": ""})
            JOBS.task_done()


# ── Command handling ──────────────────────────────────────────────────────
def handle(msg):
    chat_id = msg.get("chat", {}).get("id")
    user = msg.get("from", {})
    text = (msg.get("text") or "").strip()
    if not chat_id or not text.startswith("/"):
        return

    if ADMIN_IDS and user.get("id") not in ADMIN_IDS:
        say(chat_id, "هذا البوت خاص. أرسل للآدمن يعطيك الصلاحية.")
        return

    cmd, _, arg = text.partition(" ")
    cmd = cmd.split("@")[0].lower()
    arg = arg.strip()
    print(f"[cmd] {cmd} from {user.get('id')} ({user.get('username') or user.get('first_name')}) chat={chat_id}", flush=True)

    if cmd in ("/start", "/help"):
        say(chat_id, HELP)
        return

    if cmd == "/id":
        say(chat_id, f"👤 ID متاعك: <code>{user.get('id')}</code>\n"
                     f"💬 ID المحادثة: <code>{chat_id}</code>")
        return

    if cmd == "/status":
        with LOCK:
            proc = CURRENT["proc"]
            run_id = CURRENT["run_id"]
            stage = CURRENT["stage"]
            started = CURRENT["started"]
            topic = CURRENT["topic"]
        lines = [f"📋 في الطابور: {JOBS.qsize()}"]
        if proc is not None or run_id:
            mins = int((time.time() - (started or time.time())) // 60)
            lines.append(f"⚙️ يخدم الآن: {stage or '…'} ({mins} دقيقة)")
            if topic:
                lines.append(f"📌 {topic}")
            if run_id:
                lines.append("☁️ الرندر في GitHub Actions")
        else:
            lines.append("😴 ما فماش رندر")
        say(chat_id, "\n".join(lines))
        return

    if cmd == "/cancel":
        with LOCK:
            proc = CURRENT["proc"]
            run_id = CURRENT["run_id"]
        if BACKEND == "github":
            if run_id:
                r = _gh("POST", f"/repos/{GH_REPO}/actions/runs/{run_id}/cancel")
                say(chat_id, "🛑 كنّسلت الرندر." if r.status_code < 300
                    else f"تعذّر الإلغاء ({r.status_code}).")
            else:
                say(chat_id, "ما فماش رندر باش نكنّسلو.")
            return
        if proc and proc.poll() is None:
            proc.kill()
            say(chat_id, "🛑 وقّفت الرندر.")
        else:
            say(chat_id, "ما فماش رندر باش نوقّفه.")
        return

    if cmd == "/last":
        if LAST["path"] and os.path.exists(LAST["path"]):
            send_video(chat_id, LAST["path"], LAST["caption"])
        else:
            say(chat_id, "ما زال ما رندرت ريل في هذه الجلسة.")
        return

    if cmd == "/reel":
        if JOBS.qsize() >= 3:
            say(chat_id, "الطابور عامر (3). استنّى شوية.")
            return
        sent = say(chat_id,
                   ("📥 تسجّل الطلب\n📌 " + arg if arg else "📥 تسجّل الطلب: موضوع حر")
                   + "\n\nغادي نبعثلك الريل هنا كي يكمل.")
        status_id = (sent.get("result") or {}).get("message_id")
        if not status_id:
            return
        JOBS.put((chat_id, arg, status_id))
        say(chat_id, f"⏳ في الطابور ({JOBS.qsize()})")
        return

    say(chat_id, "أمر غير معروف. /help")


def main():
    if not TOKEN:
        print("REEL_BOT_TOKEN missing in .env — add it first.")
        return 1

    print("reelbot starting… bot:", (tg("getMe").get("result") or {}).get("username"))
    threading.Thread(target=worker, daemon=True).start()

    offset = None
    while True:
        try:
            r = requests.get(
                f"{API}/getUpdates",
                params={"timeout": 50, "offset": offset, "allowed_updates": '["message"]'},
                timeout=70,
            )
            data = r.json()
            for upd in data.get("result", []):
                offset = upd["update_id"] + 1
                msg = upd.get("message")
                if msg:
                    threading.Thread(target=handle, args=(msg,), daemon=True).start()
        except KeyboardInterrupt:
            break
        except Exception as e:
            print("[poll]", e)
            time.sleep(5)
    return 0


if __name__ == "__main__":
    sys.exit(main())
