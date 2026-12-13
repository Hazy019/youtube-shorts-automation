# -*- coding: utf-8 -*-
"""زمان أول — script engine for nostalgic Tunisian heritage reels.

Same JSON contract as src/ai/brain.py, but the voice is Tunisian darija and
every segment carries a `visual_query`: an English prompt for a retro AI still.
"""
import os
import json
import random
import re
import time

from src.ai.brain import (
    client,
    MODELS,
    clean_json_response,
    validate_full_package,
    _get_supabase,
    fetch_used_topics,
)

ZAMAN_NICHES = [
    ("منتوجات الأكل", "شوكولا، بسكويت، مشروب غازي، صلصة، سردينة — الحاجة اللي كانت في الدكانة."),
    ("العلبة والقارورة", "تغليف قديم، قارورة زجاج، علبة صفيح، ورقة تغليف — التفاصيل الصغيرة."),
    ("التلفزة والإشهار", "فواصل، كارطون، مسلسل رمضان، إشهار قديم، صوت الأذان في التلفزة."),
    ("المدرسة", "المحفظة، الكرّاسة، الطابلة الخشبية، المعلم، العطلة."),
    ("الصيف والبحر", "سوق البلاج، المصطاف، عطلة الصيف، الفريكاسي على الشاطئ."),
    ("الدار", "الفرشيطة، الكانون، الراديو، الفطور، غسيل الدار."),
    ("القهوة", "قهوة عربي، كارطة، تلفزة القهوة، سهرة الشتاء."),
    ("الطريق والنقل", "البوسطة، التاكسي، الكميون، محطة البنزين القديمة."),
]

_SCHEMA = """{
  "topic": "شوكولاتة الورقة الزرقاء",
  "category": "zaman",
  "search_keyword": "vintage tunisian grocery shelf",
  "backup_keywords": ["retro candy shop", "old glass bottles shelf"],
  "title": "شكون يتفكّر شوكولاتة الورقة الزرقاء؟",
  "description": "حاجة صغيرة من الصغر، رجّعتلك ريحة الدكانة.\\n\\nشني أول حاجة تفكّرتها؟\\n\\n#زمان_أول #تونس #ذكريات #shorts",
  "pinned_comment": "اكتب في التعليق: شني الحاجة اللي ما تنساهاش من عند الدكانة؟",
  "tags": ["زمان أول", "تونس", "ذكريات", "التسعينات", "الثمانينات", "تراث", "nostalgia", "tunisia", "shorts", "retro"],
  "segments": [
    {
      "role": "hook",
      "start": 0.0,
      "end": 3.0,
      "text": "تفكّرها؟",
      "voiceover": "شكون يتفكّر هالحاجة؟ كانت في كل دكانة.",
      "visual_query": "1980s tunisian grocery shop shelf, blue wrapped chocolate bars, glass jars, warm film photo, grain, no text, no logos",
      "text_effect": "pop",
      "position": "top",
      "highlight_word": "تفكّرها"
    },
    {
      "role": "stakes",
      "start": 3.0,
      "end": 9.0,
      "text": "بـ 100 مليم",
      "voiceover": "كنّا نتصوّرو بالفكّة، ونقعدو نتسناوها من العشية.",
      "visual_query": "close up of small coin and paper wrapped candy on old wooden counter, 1980s, warm light, film grain, no text",
      "text_effect": "typewriter",
      "position": "center",
      "highlight_word": "الفكّة"
    },
    {
      "role": "build",
      "start": 9.0,
      "end": 28.0,
      "text": "ريحة الدكانة",
      "voiceover": "الريحة، الورقة، والصوت وقت تتفتح... حاجة صغيرة أما رجّعتلنا الدار.",
      "visual_query": "hands unwrapping old candy on a dusty shop counter, 1980s tunisia, faded colors, film grain, no faces, no text",
      "text_effect": "glow",
      "position": "center",
      "highlight_word": "الريحة"
    },
    {
      "role": "payoff",
      "start": 28.0,
      "end": 40.0,
      "text": "ما تتنساش",
      "voiceover": "موش خاطرها أحلى حاجة... خاطرها وقتها كان أسهل.",
      "visual_query": "empty retro shop at sunset, old shelves, warm dust light, nostalgic film photograph, grain, no text",
      "text_effect": "slide",
      "position": "center",
      "highlight_word": "وقتها"
    },
    {
      "role": "button",
      "start": 40.0,
      "end": 45.0,
      "text": "اكتبها",
      "voiceover": "اكتب في التعليق شني أول حاجة تفكّرتها، وابعثها لصاحبك اللي يفكّر معاك.",
      "visual_query": "vintage tunisian street cafe at dusk, warm lamps, 1980s film photo, grain, no faces, no text",
      "text_effect": "bounce",
      "position": "bottom",
      "highlight_word": "التعليق"
    }
  ]
}"""


def build_prompt(topic=None):
    if topic:
        theme = (f"الموضوع المطلوب من المستخدم (التزم به): {topic}")
    else:
        name, focus = random.choice(ZAMAN_NICHES)
        theme = f"الزاوية: [{name}] — {focus}"
        print(f"  [ZAMAN] niche: {name}")

    used = fetch_used_topics(category="zaman", limit=40)
    forbidden = "\n".join(f"• {t}" for t in used) if used else "(ما فماش)"

    return f"""أنت كاتب محتوى تونسي محترف لقناة «زمان أول» على يوتيوب شورتس.
المطلوب: فيديو ذكريات ٣٥-٤٥ ثانية، يرجّع للمشاهد التونسي حاجة من الصغر.

{theme}
الجمهور: تونسيين بين ٢٥ و٤٥، يحبّو الذكريات والضحك، ما يحبّوش الوعظ ولا السياسة.
اللغة: **دارجة تونسية بالحروف العربية**، بسيطة، كيما تحكي لصاحبك في القهوة.

ممنوع تكرّر (سبق نشرها):
{forbidden}

قواعد إلزامية:
١) topic: ٢-٤ كلمات تونسية تصف الحاجة بالضبط.
٢) segments: خمس لقطات بالضبط بالأدوار hook, stakes, build, payoff, button.
٣) text: ١-٣ كلمات كبيرة لكل لقطة (هذا اللي يظهر على الشاشة).
٤) voiceover: دارجة تونسية، مجموع ٧٠-١١٠ كلمة، جُمل قصيرة.
٥) hook: لازم يوقف التمرير في أول ٣ ثواني — سؤال ذكري («شكون يتفكّر...؟») ولا تفصيل صغير.
٦) visual_query: **بالإنجليزية**، وصف تصويرة ريترو (٥-٨ كلمات) للمشهد: مكان/حاجة من الثمانينات-التسعينات في تونس، إضاءة دافية، grain، بلا وجوه وبلا كتابة وبلا لوغو.
٧) لا تختلق تواريخ ولا أسعار دقيقة ولا تفاصيل على الشركات. كان ما متأكدش، احكي على الذكرى بصفة عامة.
٨) ما تذكرش ماركة بالاسم كان ما هي معروفة برشة؛ وصف الحاجة عامة (مثال: «شوكولا بالورقة الزرقاء»).
٩) title أقل من ٦٠ حرف، تونسي وجاذب.
١٠) description: سطرين + سؤال للتفاعل + هاشتاقات (#زمان_أول #تونس #ذكريات #shorts).
١١) pinned_comment: سؤال يخلّي الناس تحكي على ذكرياتها.
١٢) tags: ١٠-١٥ كلمة مفتاحية.
١٣) التوقيت: hook ينتهي قبل ٣.٥ ثانية، المجموع ≤ ٤٥ ثانية، بلا تداخل.
١٤) text_effect من: pop, glitch, typewriter, bounce, glow, slide. position من: top, center, bottom.

أعد JSON صحيح فقط، بلا شرح، بلا ```.

المثال (نفس البنية بالضبط):
{_SCHEMA}
"""


def generate_zaman_package(topic=None):
    prompt = build_prompt(topic)
    last_err = "no attempt"
    for model in MODELS:
        for attempt in range(2):
            try:
                resp = client.models.generate_content(model=model, contents=prompt)
                if not resp or not resp.text:
                    last_err = "empty response"
                    break
                package = json.loads(clean_json_response(resp.text))
                ok, reason = validate_full_package(package)
                if not ok:
                    last_err = reason
                    print(f"  [zaman] invalid package ({reason}) — retry")
                    continue

                package["category"] = "zaman"
                clean = []
                for seg in package["segments"]:
                    clean.append({
                        "role": seg.get("role"),
                        "start": seg.get("start"),
                        "end": seg.get("end"),
                        "text": seg.get("text"),
                        "voiceover": seg.get("voiceover"),
                        "visual_query": seg.get("visual_query") or "",
                        "text_effect": seg.get("text_effect"),
                        "position": seg.get("position"),
                        "highlight_word": seg.get("highlight_word"),
                        "reference": seg.get("reference", ""),
                    })
                package["segments"] = clean[:5]

                db = _get_supabase()
                if db:
                    try:
                        db.table("videos").insert({
                            "topic": package["topic"],
                            "title": package["title"],
                            "script": " ".join(s["voiceover"] for s in package["segments"]),
                            "category": "zaman",
                            "payload": package,
                            "tiktok_status": "INITIALIZED",
                        }).execute()
                    except Exception as e:
                        print(f"  [zaman] supabase insert skipped: {e}")

                print(f"  [zaman] topic: {package['topic'][:70]}")
                return package
            except json.JSONDecodeError as e:
                last_err = f"bad JSON: {e}"
                print("  [zaman] bad JSON — retry")
            except Exception as e:
                last_err = str(e)
                if "429" in last_err or "503" in last_err or "UNAVAILABLE" in last_err:
                    time.sleep(8)
                elif "API_KEY" in last_err.upper() or "PERMISSION" in last_err.upper():
                    raise RuntimeError(f"Gemini auth error: {last_err}")
                else:
                    break
    raise RuntimeError(f"zaman brain failed: {last_err[:200]}")
