import os
import re
import sys
import json
import time
import random
import requests
from google import genai
from google.genai import types
from dotenv import load_dotenv

load_dotenv()

# Windows consoles default to cp1252 and crash on Arabic/emoji output.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

# ══════════════════════════════════════════════════════════════════
# VERIFIED MODEL IDs — from your Google AI Studio dashboard
# (Hazy-chanel-bot project, April 2026 screenshot)
#
# ACTIVE models on your account:
#   gemini-3-flash-preview        →  5 RPM,  20 RPD  (best quality)
#   gemini-2.5-flash              →  5 RPM,  20 RPD  (great quality)
#   gemini-2.5-flash-lite          → 10 RPM,  20 RPD  (good quality)
#   gemini-3.1-flash-lite-preview → 15 RPM, 500 RPD  (best fallback volume)
#
# DEAD models on your account (limit: 0 — never call these):
#   ✗ gemini-2.0-flash
#   ✗ gemini-2.0-flash-lite
# ══════════════════════════════════════════════════════════════════
MODELS = [
    "gemini-3-flash-preview",          # best quality,  5 RPM,  20 RPD
    "gemini-2.5-flash",                # great quality, 5 RPM,  20 RPD
    "gemini-2.5-flash-lite",           # good quality, 10 RPM,  20 RPD
    "gemini-3.1-flash-lite-preview",   # 500 RPD — high-volume last-resort
]

RPM_RETRIES_PER_MODEL = 3   # max waits on RPM before moving to next model
MAX_503_RETRIES       = 3   # max retries on 503 (capacity) before skipping model
BASE_503_WAIT         = 20  # seconds — doubles each retry: 20, 40, 80


def _parse_retry_delay(err_str: str) -> int:
    """Extract retryDelay from Gemini error body. Default 65s."""
    m = re.search(r"retryDelay[': ]+([0-9]+)s", err_str)
    return int(m.group(1)) + 5 if m else 65


def _is_daily_quota_exhausted(err_str: str) -> bool:
    """
    True when the daily quota is genuinely gone — meaning waiting won't help.

    Two cases:
      1. 'limit: 0'      → model is deprecated/disabled on this account.
      2. PerDay violation with retryDelay > 3600s → quota resets tomorrow.

    A short retryDelay (seconds) with a 429 = RPM hit only. That IS
    recoverable by waiting, so we return False for those.
    """
    has_zero_limit = "limit: 0" in err_str
    has_per_day    = "PerDay" in err_str or "per_day" in err_str.lower()
    delay          = _parse_retry_delay(err_str)
    return has_zero_limit or (has_per_day and delay > 3600)


_api_key = os.getenv("GEMINI_API_KEY")
if not _api_key:
    raise EnvironmentError("GEMINI_API_KEY not found in environment.")
client = genai.Client(api_key=_api_key)

_supabase = None


def _get_supabase():
    global _supabase
    if _supabase is None:
        try:
            from supabase import create_client
            url = os.getenv("SUPABASE_URL")
            key = os.getenv("SUPABASE_KEY")
            if url and key:
                _supabase = create_client(url, key)
        except Exception as e:
            print(f"Supabase init failed (non-fatal): {e}")
    return _supabase


def with_supabase_retry(operation, max_attempts=3):
    """Wrapper to handle transient network issues with Supabase."""
    for attempt in range(max_attempts):
        try:
            return operation.execute()
        except Exception as e:
            if attempt == max_attempts - 1:
                raise e
            print(f"  Supabase error (attempt {attempt+1}/{max_attempts}): {e}. Retrying...")
            time.sleep(2)



def clean_json_response(text):
    text = text.strip()
    
    # 1. Try regex extraction of markdown code blocks
    # Look for ```json <content> ``` or ``` <content> ```
    match = re.search(r'```json\s*(.*?)\s*```', text, re.DOTALL)
    if not match:
        match = re.search(r'```\s*(.*?)\s*```', text, re.DOTALL)
        
    if match:
        cleaned = match.group(1).strip()
        # Double check if this cleaned text is valid-looking JSON
        if cleaned.startswith('{') and cleaned.endswith('}'):
            return cleaned
        if cleaned.startswith('[') and cleaned.endswith(']'):
            return cleaned
            
    # 2. Fallback: Find the outermost curly braces or square brackets
    start_obj = text.find('{')
    end_obj = text.rfind('}')
    
    start_arr = text.find('[')
    end_arr = text.rfind(']')
    
    # Determine whether we have a valid-looking object or array
    has_obj = start_obj != -1 and end_obj != -1 and end_obj > start_obj
    has_arr = start_arr != -1 and end_arr != -1 and end_arr > start_arr
    
    if has_obj and has_arr:
        # If both are present, pick the outer one
        if start_obj < start_arr:
            return text[start_obj:end_obj + 1].strip()
        else:
            return text[start_arr:end_arr + 1].strip()
    elif has_obj:
        return text[start_obj:end_obj + 1].strip()
    elif has_arr:
        return text[start_arr:end_arr + 1].strip()
        
    # If no braces/brackets found, just return original stripped text
    return text



def validate_full_package(data):
    required = ["topic", "search_keyword", "backup_keywords", "title",
                "description", "segments", "tags", "pinned_comment"]
    if not all(k in data for k in required):
        return False, f"Missing keys — found {list(data.keys())}"
    if not isinstance(data.get("backup_keywords", []), list):
        return False, "backup_keywords must be a list"
    if not isinstance(data.get("pinned_comment"), str) or not data["pinned_comment"].strip():
        return False, "pinned_comment must be a non-empty string"
    if not isinstance(data["segments"], list) or len(data["segments"]) < 5:
        return False, f"Need >=5 segments, got {len(data.get('segments', []))}"
    seg_keys = ["start", "end", "text", "voiceover",
                "text_effect", "position", "highlight_word"]
    valid_effects = ("pop", "glitch", "typewriter", "bounce", "glow", "slide")
    
    # ── Duration, Role & Hook Validation ──────────────────────────────────────
    roles = ["hook", "stakes", "build", "payoff", "button"]
    for i, s in enumerate(data["segments"]):
        # Auto-fill missing non-critical keys
        if "role" not in s:
            s["role"] = roles[min(i, len(roles) - 1)]
        if "visual_query" not in s or not s["visual_query"]:
            s["visual_query"] = data.get("search_keyword", "digital security server")
        if "text_effect" not in s or s["text_effect"] not in valid_effects:
            s["text_effect"] = "pop" if i == 0 else "typewriter"
        if "position" not in s:
            s["position"] = "top" if i == 0 else ("bottom" if i == len(data["segments"]) - 1 else "center")
        if "highlight_word" not in s or not s["highlight_word"]:
            words = s.get("text", "").split()
            s["highlight_word"] = words[0] if words else ""

        # Check required fields
        if not all(k in s for k in ["text", "voiceover"]):
            return False, f"Segment {i} missing text or voiceover"
        
        # Auto-compute start/end if missing
        if "start" not in s:
            s["start"] = 0.0 if i == 0 else data["segments"][i-1].get("end", 0.0)
        if "end" not in s:
            # Approx 2.2 words per second + 0.5s pause
            vo_len = len(s.get("voiceover", "").split())
            duration_est = max(2.5, round(vo_len / 2.2, 1))
            s["end"] = s["start"] + duration_est

        # Force Hook constraints (Segment 0)
        if i == 0 and s.get("end", 99) > 3.5:
            s["end"] = 3.5
            if len(data["segments"]) > 1:
                data["segments"][1]["start"] = max(3.5, data["segments"][1].get("start", 3.5))

        # Force Shorts constraint (MAX 59.0s)
        if s.get("start", 0) >= 59.0:
            print(f"  Warning: Truncating segment {i} (starts at {s['start']}s >= 59s)")
            data["segments"] = data["segments"][:i]
            break
        
        if s.get("end", 0) > 59.0:
            print(f"  Warning: Capping segment {i} end time at 59.0s (was {s['end']}s)")
            s["end"] = 59.0
            data["segments"] = data["segments"][:i+1] # This is the last valid segment
            break

    return True, None


def fetch_analytics_feedback():
    db = _get_supabase()
    if not db:
        return ""
    try:
        winners = (db.table("videos").select("topic, script")
                   .gte("avg_view_pct", 75)
                   .order("avg_view_pct", desc=True).limit(3).execute())
        losers  = (db.table("videos").select("topic, script")
                   .lt("avg_view_pct", 40)
                   .order("avg_view_pct", desc=False).limit(3).execute())
        feedback = ""
        if winners.data:
            feedback += f"\nHIGH RETENTION (emulate):\n{winners.data}"
        if losers.data:
            feedback += f"\nLOW RETENTION (avoid):\n{losers.data}"
        return feedback
    except Exception as e:
        print(f"Analytics feedback skipped: {e}")
        return ""


def fetch_used_topics(category=None, limit=75):
    """
    Fetches past topics and titles from Supabase, isolated by channel/category,
    providing a deep memory window (15-20+ days) to prevent topic repetition.
    """
    db = _get_supabase()
    if not db:
        return []
    try:
        query = db.table("videos").select("topic, title")
        if category:
            query = query.eq("category", category)
        rows = query.order("created_at", desc=True).limit(limit).execute()

        seen = set()
        used = []
        for v in rows.data:
            t = (v.get("topic") or "").strip()
            title = (v.get("title") or "").strip()
            if t and t.lower() not in seen:
                seen.add(t.lower())
                used.append(t)
            if title and title.lower() not in seen:
                seen.add(title.lower())
                used.append(title)
        return used
    except Exception as e:
        print(f"Topic fetch skipped: {e}")
        return []


# ══════════════════════════════════════════════════════════════════
# PROMPT SPLIT PATTERN — PREVENTS "Invalid format specifier" CRASH
#
# Python f-strings treat { } as format tokens. JSON uses { } for
# objects. Mixing them causes: Invalid format specifier '0.0, "end"...'
#
# Fix: _JSON_SCHEMA_EXAMPLE is a plain str constant — never inside
# an f-string. build_master_prompt() builds the dynamic f-string
# section, then concatenates the plain example at the end.
# ══════════════════════════════════════════════════════════════════

_JSON_SCHEMA_EXAMPLE = """{
  "topic": "سكينة القلب عند ضيق الصدر",
  "category": "islamic",
  "hook_style": "verse",
  "verse_ref": "13:28",
  "search_keyword": "peaceful nature sky",
  "backup_keywords": ["quran peaceful mosque", "sunrise clouds calm", "calm ocean sunset"],
  "title": "آية واحدة تُطفئ القلق",
  "description": "تذكير قصير يطمئن القلب ويردّ الروح إلى ربها.\n\n#القرآن #تذكير #سكينة #نور_اليقين #shorts",
  "pinned_comment": "اكتب «آمين» إذا لمستك الرسالة، وشاركها مع من تحب.",
  "tags": ["القرآن", "تذكير", "سكينة", "رقائق", "أذكار", "نور اليقين", "إسلاميات", "shorts", "quran", "islamic reminder"],
  "segments": [
    {
      "role": "hook",
      "start": 0.0,
      "end": 3.0,
      "text": "للقلق دواء",
      "voiceover": "إذا ضاق صدرك... فاسمع هذه الآية.",
      "visual_query": "peaceful sunrise sky clouds",
      "text_effect": "pop",
      "position": "top",
      "highlight_word": "دواء"
    },
    {
      "role": "stakes",
      "start": 3.0,
      "end": 9.0,
      "text": "مو شغلك",
      "voiceover": "تعبان من كثر التفكير... وتحس أن ما في أحد يفهمك؟",
      "visual_query": "calm ocean waves sunset",
      "text_effect": "typewriter",
      "position": "center",
      "highlight_word": "التفكير"
    },
    {
      "role": "build",
      "start": 9.0,
      "end": 28.0,
      "text": "اسمع الآية",
      "voiceover": "قال الله: [VERSE]... تخيّل قلبك يرتاح لما يذكر ربه.",
      "visual_query": "beautiful mosque soft light",
      "text_effect": "glow",
      "position": "center",
      "highlight_word": "يرتاح",
      "reference": "الرعد 28"
    },
    {
      "role": "payoff",
      "start": 28.0,
      "end": 42.0,
      "text": "طمأنينة",
      "voiceover": "الطمأنينة مو شي تشتريه... شي يرجع لك كل ما ذكرت الله.",
      "visual_query": "peaceful nature forest light",
      "text_effect": "slide",
      "position": "center",
      "highlight_word": "الطمأنينة"
    },
    {
      "role": "button",
      "start": 42.0,
      "end": 48.0,
      "text": "شاركها",
      "voiceover": "إذا وصلت لقلبك... اكتب آمين، وأرسلها لواحد يحتاجها الليلة.",
      "visual_query": "night sky stars calm",
      "text_effect": "bounce",
      "position": "bottom",
      "highlight_word": "آمين"
    }
  ]
}"""




def build_master_prompt(
    category: str,
    theme: str,
    examples: str,
    keyword_hint: str,
    sfx_style: str,
    pace_guide: str,
    forbidden_topics: str,
    analytics_feedback: str
) -> str:
    """
    Builds the Gemini prompt by concatenating an f-string (dynamic variables)
    with a plain string (JSON schema example). The plain string is never
    inside the f-string, so its curly braces cannot trigger format errors.
    """
    dynamic_section = f"""أنت كاتب محتوى إسلامي محترف لقناة «نور اليقين» على يوتيوب شورتس.
المطلوب: فيديو تذكير قرآني مؤثر (٣٠-٤٥ ثانية) موجّه لجمهور الخليج، بأسلوب هادئ يلمس القلب.

الفئة: {category.upper()}
التوجيه/الموضوع: {theme}
أسلوب المؤثرات الصوتية: {sfx_style}
الإيقاع: {pace_guide}
الجمهور: شباب وشابات الخليج، متعبون نفسياً، يبحثون عن الطمأنينة. لا توبيخ، لا وعظ مباشر، لغة دافئة وبسيطة.

ملاحظات الأداء السابقة (استفد منها):
{analytics_feedback if analytics_feedback else "لا توجد بيانات أداء بعد — اتبع أفضل الممارسات."}

ممنوع تكرار هذه المواضيع (سبق نشرها):
{forbidden_topics}

أعد الحزمة كاملة بصيغة JSON فقط، بلا أي نص خارج JSON.

أمثلة على النَّفَس المطلوب (لا تنسخها حرفياً):
{examples}

====================
قواعد إلزامية
====================
١) topic: عنوان داخلي قصير (١-٢ كلمة) يصف الفكرة، بلا تكرار للمواضيع الممنوعة.
٢) segments: خمس لقطات بالضبط بالأدوار: hook ثم stakes ثم build ثم payoff ثم button، وكل لقطة فيها كل الحقول المطلوبة في المثال.
٣) النص المكتوب (text): ١-٣ كلمات فقط لكل لقطة، كبير وواضح، بلا جُمل طويلة.
٤) التعليق الصوتي (voiceover): عربية فصحى مبسّطة، مجموع الفيديو ٧٠-١١٠ كلمات، جُمل قصيرة تنفَّس.
٥) اللقطة الأولى (hook) لازم توقف التمرير في أول ٣ ثوانٍ: سؤال، أو مفارقة، أو وعد صادق.
٦) الآية: اختر آية واحدة تناسب الموضوع، واكتب [VERSE] مكان نصها في اللقطة الثالثة (build)، واملأ verse_ref بصيغة "سورة:آية" بالأرقام مثل "13:28".
٧) لا تكتب نص الآية من ذاكرتك في أي حقل — [VERSE] فقط، لأن النظام يجلب النص الرسمي تلقائياً.
٨) حقل reference في لقطة build: اسم السورة ورقم الآية بالعربية (مثال: "الرعد 28").
٩) visual_query: كلمات إنجليزية (٢-٥) لمشاهد طبيعية هادئة من Pexels تناسب كل لقطة (سماء، بحر، جبال، مسجد، غيوم، نجوم). لا وجوه ولا حشود.
١٠) title: عنوان يوتيوب جاذب بلا مبالغة، أقل من ٦٠ حرفاً.
١١) description: سطرين + سؤال للتفاعل + من ٥ إلى ٨ هاشتاقات عربية + #shorts.
١٢) tags: ١٠-١٥ كلمة مفتاحية عربية/إنجليزية (quran, islamic reminder, تذكير...).
١٣) pinned_comment: تعليق مثبّت يدعو للتفاعل ويذكّر بكتابة «آمين» أو مشاركة الفيديو.
١٤) التوقيت: hook ينتهي عند ٣.٥ ثانية كحد أقصى، والمجموع لا يتجاوز ٤٥ ثانية، ولا تتداخل الأوقات.
١٥) text_effect من: pop, glitch, typewriter, bounce, glow, slide. وposition من: top, center, bottom.
١٦) highlight_word: كلمة واحدة من text تُبرز على الشاشة.

إذا كان في التوجيه موضوع محدّد من المستخدم فالتزم به حرفياً ولا تحِد عنه.
أعد JSON صحيحاً فقط. بلا أي شرح. بلا ```.
"""

    # Plain string concatenation — no f-string interpolation.
    # JSON curly braces are safe here.
    return dynamic_section + _JSON_SCHEMA_EXAMPLE


ISLAMIC_SUB_NICHES = [
    ("آيات السكينة", "آية واحدة تُذهب القلق والحزن، مع موقف يعيشه المشاهد."),
    ("أدعية الفرج", "دعاء مأثور قصير يواسي قلباً متعباً في لحظة ضيق."),
    ("قصص القرآن", "مشهد من قصة قرآنية قصيرة يُستخرج منه درس عملي للحياة اليومية."),
    ("أسماء الله الحسنى", "اسم واحد من أسماء الله يُشرح بمعناه العملي في حياة الإنسان."),
    ("حسن الظن بالله", "تذكير بأن الفرج قريب، وموقف يبدّل نظرة المشاهد للبلاء."),
    ("الرقائق", "كلمة قصيرة تليق بالقلب: زهد، يقين، توبة، بلا تخويف."),
    ("الأذكار اليومية", "ذكر بسيط يفعله المشاهد في يومه (قبل النوم، عند الهم، بعد الفجر) بثمرته.")
]



QURAN_API = "https://api.alquran.cloud/v1/ayah/{ref}/ar"


def _fetch_quran_ayah(ref):
    """Fetch the exact Quran text for a 'surah:ayah' ref. Returns (text, surah_name, ayah) or None."""
    try:
        r = requests.get(QURAN_API.format(ref=ref), timeout=15)
        if r.status_code != 200:
            print(f"  Quran fetch: HTTP {r.status_code} for {ref}")
            return None
        d = (r.json() or {}).get("data") or {}
        text = (d.get("text") or "").strip()
        surah_name = ((d.get("surah") or {}).get("name") or "").strip()
        ayah = d.get("numberInSurah")
        if not text:
            return None
        return text, surah_name, ayah
    except Exception as e:
        print(f"  Quran fetch failed for {ref}: {e}")
        return None


def _enrich_with_quran(package):
    """Replace [VERSE] with the exact verse text from a fixed source and attach references."""
    ref = (package.get("verse_ref") or "").strip()
    if not ref:
        return package
    fetched = _fetch_quran_ayah(ref)
    if not fetched:
        return package
    text, surah_name, ayah = fetched
    # Clean diacritics and the leading "سورة" for the on-screen reference
    clean_name = re.sub(r"[\u0610-\u061A\u064B-\u065F\u0670\u06D6-\u06ED\u08D3-\u08FF]", "", surah_name or "")
    clean_name = clean_name.replace("سورة", "").replace("سُورَة", "").replace("سُورَةُ", "").strip()
    display = f"{clean_name} {ayah}" if clean_name and ayah else ref
    injected = False
    for seg in package.get("segments", []):
        for key in ("voiceover", "text"):
            val = seg.get(key) or ""
            if "[VERSE]" in val:
                seg[key] = val.replace("[VERSE]", text)
                injected = True
        if seg.get("role") == "build" or seg.get("reference"):
            seg["reference"] = display
    desc = package.get("description") or ""
    if display not in desc:
        package["description"] = (desc.rstrip() + f"\n\n[QURAN] {display}").strip()
    package["verse_text"] = text
    package["verse_display"] = display
    print(f"  Quran source: {display} ({'injected exact text' if injected else 'reference attached only'})")
    return package

def generate_full_package(category, local_excludes=None):
    """
    Generates a complete video production package via Gemini.

    Error handling strategy:
      503 UNAVAILABLE  - capacity overload, NOT quota. Retry same model
                         with exponential backoff up to MAX_503_RETRIES.
      429 RPM limit    - wait the suggested retryDelay, retry same model.
      429 daily quota  - skip to next model immediately (no wait will help).
      404 NOT_FOUND    - model string invalid, skip immediately.
      Auth error       - fatal, raise immediately.
    """
    # Force Islamic niche (single-channel Quran/reminder focus)
    category = "islamic"

    raw_used = fetch_used_topics(category=category, limit=75)
    if local_excludes:
        for ex in local_excludes:
            if ex and ex not in raw_used:
                raw_used.insert(0, ex)

    # Deduplicate while preserving recency order
    seen = set()
    used_topics = []
    for item in raw_used:
        norm = item.strip().lower()
        if norm not in seen:
            seen.add(norm)
            used_topics.append(item.strip())
    used_topics = used_topics[:60]
    feedback = fetch_analytics_feedback()

    niche_name, niche_focus = random.choice(ISLAMIC_SUB_NICHES)
    print(f"  [TOPIC ROTATION] Islamic sub-niche: {niche_name}")
    theme = (
        "تذكير قرآني قصير يلمس القلب ويصنع سكينة، موجّه لجمهور خليجي. "
        f"الزاوية: [{niche_name}] — {niche_focus} "
        "المطلوب: فكرة واحدة صادقة تُذكّر الناس بالله بلطف، بلا وعظ مباشر ولا تخويف."
    )

    # Topic requested by a user through the Telegram bot (/reel <topic>)
    requested = (os.getenv("REEL_TOPIC") or "").strip()
    if requested:
        niche_name = "طلب المستخدم"
        print(f"  [TOPIC OVERRIDE] User topic: {requested}")
        theme = (
            f"الموضوع المطلوب من المستخدم (التزم به حرفياً ولا تحِد عنه): {requested}\n"
            "ابنِ التذكير القرآني كله حول هذا الموضوع بالضبط. اختر آية مناسبة له مع مرجعها الصحيح."
        )

    examples = (
        "- «إذا ضاق صدرك... فاسمع هذه الآية.»\n"
        "- «تعبان من التفكير؟ القرآن جاوب على سؤالك قبل ١٤٠٠ سنة.»\n"
        "- «آية واحدة... تُطفئ الليل كله.»\n"
        "- «ما تحتاج حلّاً لكل شي... تحتاج سكينة.»"
    )
    keyword_hint = (
        "اختر كلمة بحث إنجليزية من ٢-٤ كلمات لمشاهد Pexels هادئة (سماء، بحر، جبال، غيوم، مسجد، نجوم). "
        "مثال: 'peaceful mosque', 'sunset clouds', 'ocean calm', 'night sky stars', 'mountain sunrise'. "
        "لا وجوه ولا أشخاص. واملأ backup_keywords بثلاث بدائل احتياطية."
    )
    sfx_style = "مؤثرات خفيفة جداً — انتقال ناعم (whoosh) وصوت صفحة، بلا موسيقى صاخبة."
    pace_guide = "هدوء تام. لقطة كل ٣-٥ ثوانٍ. توقف بسيط قبل الآية وبعدها. بلا تسريع."
    feedback += "\nهاشتاقات القناة الثابتة: #القرآن #تذكير #سكينة #رقائق #نور_اليقين #shorts"

    forbidden_str = "\n".join(f"• {t}" for t in used_topics) if used_topics else "(لا شيء بعد)"

    prompt = build_master_prompt(
        category=category,
        theme=theme,
        examples=examples,
        keyword_hint=keyword_hint,
        sfx_style=sfx_style,
        pace_guide=pace_guide,
        forbidden_topics=forbidden_str,
        analytics_feedback=feedback,
    )

    time.sleep(3)  # burst protection before first call
    last_err = "No attempts made"

    for model_id in MODELS:
        consecutive_503 = 0  # reset per model

        for rpm_attempt in range(RPM_RETRIES_PER_MODEL):
            try:
                if rpm_attempt == 0:
                    print(f"Brain [{model_id}]")
                else:
                    print(f"Brain [{model_id}] (RPM retry {rpm_attempt}/{RPM_RETRIES_PER_MODEL - 1})")

                response = client.models.generate_content(
                    model=model_id,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        temperature=0.85,
                        response_mime_type="application/json"
                    )
                )

                if not response or not response.text:
                    last_err = f"Empty/blocked response from {model_id}"
                    print(f"  Warning: {last_err} — trying next model")
                    break

                package = json.loads(clean_json_response(response.text))
                ok, reason = validate_full_package(package)
                if not ok:
                    last_err = f"Validation failed: {reason}"
                    print(f"  Warning: {last_err} — trying next model")
                    break

                # ── DOOM REPETITION SAFETY CHECK ────────────────────────────
                generated_topic = package.get("topic", "").lower()
                if "doom" in generated_topic and "minecraft" in generated_topic:
                    last_err = "Model returned the 'Doom/Minecraft' example topic."
                    print(f"  Warning: {last_err} — forcing retry with next model.")
                    # Add to excludes so it doesn't happen again
                    used_topics.append(package.get("topic"))
                    break

                # Attach the exact Quran text + reference (was never called before)
                package = _enrich_with_quran(package)

                # Persist to Supabase (Enables Self-Healing Recovery)
                db = _get_supabase()
                if db:
                    try:
                        full_script = " ".join(s["voiceover"] for s in package["segments"])
                        with_supabase_retry(
                            db.table("videos").insert({
                                "topic":    package["topic"],
                                "title":    package["title"],
                                "script":   full_script,
                                "category": category, # Pro Move: Isolated channel recovery
                                "payload":  package,  # Pro Move: Full recovery of timing/keywords
                                "tiktok_status": "INITIALIZED", 
                            })
                        )
                    except Exception as e:
                        print(f"  Supabase insert skipped: {e}")

                print(f"  Topic: {package['topic'][:70]}")
                print(f"  B-roll keyword: {package.get('search_keyword', '?')}")
                return package  # ✅ SUCCESS

            except json.JSONDecodeError as e:
                last_err = f"JSON parse error: {e}"
                print(f"  {model_id}: Bad JSON — trying next model")
                break

            except Exception as e:
                last_err = str(e)
                upper    = last_err.upper()

                # ── Fatal auth errors — never retry ─────────────────────────
                if "API_KEY" in upper or "INVALID" in upper or "PERMISSION" in upper:
                    raise RuntimeError(f"Gemini auth error: {last_err}")

                # ── 503: Capacity overload — NOT a quota issue ───────────────
                # This model is busy, not out of quota. Retry with backoff.
                # Each 503 retry does NOT consume an rpm_attempt slot.
                if "503" in upper or "UNAVAILABLE" in upper:
                    consecutive_503 += 1
                    if consecutive_503 <= MAX_503_RETRIES:
                        wait = BASE_503_WAIT * (2 ** (consecutive_503 - 1))
                        print(f"  {model_id}: Overloaded (503) — waiting {wait}s, retry {consecutive_503}/{MAX_503_RETRIES}...")
                        time.sleep(wait)
                        continue  # retry same model without burning rpm_attempt
                    else:
                        print(f"  {model_id}: Still overloaded after {MAX_503_RETRIES} retries — trying next model.")
                        break

                # ── 429: Quota issues ────────────────────────────────────────
                if "429" in upper or "RESOURCE_EXHAUSTED" in upper:

                    # Daily/disabled quota: no wait will fix this today
                    if _is_daily_quota_exhausted(last_err):
                        print(f"  {model_id}: Daily quota exhausted or model disabled — trying next model.")
                        break

                    # RPM limit: wait the suggested delay and retry same model
                    wait = _parse_retry_delay(last_err)
                    if rpm_attempt < RPM_RETRIES_PER_MODEL - 1:
                        print(f"  {model_id}: RPM limit — waiting {wait}s then retrying...")
                        time.sleep(wait)
                        # loop continues to next rpm_attempt
                    else:
                        print(f"  {model_id}: RPM retries exhausted — trying next model.")
                        time.sleep(5)
                        break

                elif "404" in upper or "NOT_FOUND" in upper:
                    print(f"  {model_id}: Model not found (404) — trying next model.")
                    time.sleep(2)
                    break

                else:
                    print(f"  {model_id}: Unexpected error: {last_err[:120]} — trying next model.")
                    time.sleep(5)
                    break

    raise RuntimeError(f"Gemini: All models exhausted. Last error: {last_err}")