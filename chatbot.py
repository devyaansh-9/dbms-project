"""
Neurology Assistant Chatbot — Dialogue Engine
Task: "Neurology Assistant Chatbot for Patient Screening and Reception"

This is a self-contained, rule-based (no external AI API) conversational
engine: a finite-state dialogue manager + keyword-based symptom/intent
extraction + a small bilingual (English/Hindi) phrase bank + AES-based
(Fernet) field encryption helpers for PHI at rest.

Two conversation styles are supported, matched to two different reference
specs, and reconciled into one engine:

  1. DIAGNOSTIC TRIAGE — a small set of symptom clusters (tremor/Parkinson's,
     seizure, memory, standalone dizziness, standalone fatigue,
     treatment-resistant headache, vague/sensory complaints, grip
     weakness) each ask 1-2 targeted clinical follow-ups and end in a
     specific verdict/recommendation (sometimes "see a neurologist
     urgently", sometimes "no need to see a neurologist"). This is
     checked first, using fairly specific trigger phrases so it doesn't
     swallow the more generic cases below.

  2. STRUCTURED INTAKE — for a plain, non-clustered symptom mention (e.g.
     "I've had a headache for a few days" with no other cues), the bot
     falls through to a straightforward duration -> severity(1-10) ->
     additional symptoms -> history -> "here's a summary, is this
     correct?" flow that produces a doctor-facing report.

After a triage verdict, the bot offers to prepare a formal report (name/
age/gender/severity/history) for the doctor — bridging back into the
structured-intake machinery so both styles end at the same encrypted
symptom_report used by the rest of the app.

Design notes:
  - No ORM, no external NLU service. Symptom & intent "understanding" is
    done with hand-built keyword matchers — transparent, fast, and it
    needs no training data or GPU, which fits a course-project deployment
    with zero recurring API cost.
  - Speech I/O is handled entirely client-side by the browser's built-in
    Web Speech API (SpeechRecognition / SpeechSynthesis) — see
    static/chatbot.js. This module only ever sees text.
  - FAQ ("receptionist") intents are checked on every turn so the patient
    can ask about appointments/directions/services mid-conversation
    without losing their place (context-aware interruption + resume).
"""

import json
import os
import re
from cryptography.fernet import Fernet

# ─────────────────────────────────────────────
# Encryption (PHI at rest)
# ─────────────────────────────────────────────
_KEY_FILE = os.path.join(os.path.dirname(__file__), "chatbot_secret.key")


def _load_key() -> bytes:
    if os.path.exists(_KEY_FILE):
        with open(_KEY_FILE, "rb") as f:
            return f.read()
    key = Fernet.generate_key()
    with open(_KEY_FILE, "wb") as f:
        f.write(key)
    return key


_FERNET = Fernet(_load_key())


def encrypt_text(value) -> str:
    """Encrypt a string (or JSON-able value) for storage. None-safe."""
    if value is None:
        return None
    if not isinstance(value, str):
        value = json.dumps(value)
    return _FERNET.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_text(token):
    """Decrypt a stored token back to plaintext. None/invalid-safe."""
    if not token:
        return token
    try:
        return _FERNET.decrypt(token.encode("utf-8")).decode("utf-8")
    except Exception:
        return "[unreadable]"


# ─────────────────────────────────────────────
# Language detection (offline, deterministic)
# ─────────────────────────────────────────────
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
_LATIN = re.compile(r"[A-Za-z]{2,}")


def detect_lang(text: str, fallback: str = "en") -> str:
    if not text:
        return fallback
    if _DEVANAGARI.search(text):
        return "hi"
    if _LATIN.search(text):
        return "en"
    return fallback


def _has_any(text, words):
    t = (text or "").lower()
    return any(w in t for w in words)


# ─────────────────────────────────────────────
# Trained-model integration (nlu/) — a fine-tuned DistilBERT that jointly
# predicts symptoms, triage cluster, and name/age/phone entities, trained
# on synthetic data distilled from the keyword banks below (see
# nlu/synthetic_data.py). Used for English messages whenever a checkpoint
# has been trained (nlu/checkpoint/, produced by `python -m nlu.train`);
# falls back to the keyword/regex functions in this file otherwise (no
# checkpoint yet, Hindi text, or any load error) so the app always works
# even on a fresh clone before training has been run.
# ─────────────────────────────────────────────
import functools


@functools.lru_cache(maxsize=256)
def _nlu_predict(text: str):
    try:
        from nlu.infer import get_engine
    except Exception:
        return None
    engine = get_engine()
    if engine is None:
        return None
    return engine.predict(text)


# ─────────────────────────────────────────────
# Symptom keyword bank (English + Hindi substrings)
# ─────────────────────────────────────────────
SYMPTOM_KEYWORDS = {
    "headache":             ["headache", "head pain", "migraine", "सिर दर्द", "सिरदर्द"],
    "fever":                ["fever", "high temperature", "बुखार"],
    "dizziness":             ["dizzy", "dizziness", "vertigo", "light headed", "lightheaded", "चक्कर"],
    "numbness":             ["numb", "numbness", "tingling", "pins and needles", "सुन्न"],
    "weakness":             ["weak", "weakness", "कमजोर"],
    "fatigue":               ["fatigue", "tired", "exhausted", "थकान"],
    "muscle_weakness":       ["muscle weakness", "muscle pain", "मांसपेशियों में कमजोरी"],
    "blurred_vision":       ["blurry", "blurred vision", "vision problem", "double vision", "धुंधला"],
    "sensitivity_to_light": ["sensitivity to light", "photophobia", "light hurts", "रोशनी से परेशानी"],
    "loss_of_appetite":      ["loss of appetite", "no appetite", "not hungry", "भूख न लगना"],
    "seizure":              ["seizure", "fit", "convulsion", "दौरा", "मिर्गी"],
    "memory_loss":          ["memory loss", "forgetful", "forgetting things", "याददाश्त", "भूलने"],
    "speech_difficulty":    ["slurred speech", "difficulty speaking", "trouble speaking", "बोलने में दिक्कत"],
    "tremor":               ["tremor", "shaking", "shivering", "कंपकंपी", "कंपन"],
    "insomnia":             ["insomnia", "trouble sleeping", "can't sleep", "cant sleep", "sleep problem", "नींद न आना", "नींद की समस्या"],
    "nausea":               ["nausea", "vomiting", "feeling sick", "उल्टी", "मतली"],
    "balance_issue":        ["balance", "unsteady", "falling down", "संतुलन"],
}

CRITICAL_SYMPTOMS = {"seizure", "speech_difficulty", "blurred_vision"}

SYMPTOM_LABEL_HI = {
    "headache": "सिर दर्द",
    "fever": "बुखार",
    "dizziness": "चक्कर",
    "numbness": "सुन्नपन",
    "weakness": "कमजोरी",
    "fatigue": "थकान",
    "muscle_weakness": "मांसपेशियों में कमजोरी",
    "blurred_vision": "धुंधली दृष्टि",
    "sensitivity_to_light": "रोशनी से परेशानी",
    "loss_of_appetite": "भूख न लगना",
    "seizure": "दौरा",
    "memory_loss": "याददाश्त की कमी",
    "speech_difficulty": "बोलने में दिक्कत",
    "tremor": "कंपकंपी",
    "insomnia": "नींद की समस्या",
    "nausea": "मतली",
    "balance_issue": "संतुलन की समस्या",
}


def humanize(symptom_key: str, lang: str = "en") -> str:
    if lang == "hi" and symptom_key in SYMPTOM_LABEL_HI:
        return SYMPTOM_LABEL_HI[symptom_key]
    return (symptom_key or "").replace("_", " ")


def _extract_symptoms_rule(text: str):
    t = (text or "").lower()
    hits = []  # (position_in_text, symptom_key) so results follow patient's own wording order
    for symptom, keywords in SYMPTOM_KEYWORDS.items():
        best_pos = None
        for kw in keywords:
            pos = t.find(kw.lower())
            if pos != -1 and (best_pos is None or pos < best_pos):
                best_pos = pos
        if best_pos is not None:
            hits.append((best_pos, symptom))
    hits.sort(key=lambda h: h[0])
    found = [s for _, s in hits]
    # Prefer the more specific resolved form over the generic "weakness"
    # bucket when both matched (e.g. "muscle weakness" contains "weak").
    if "weakness" in found and ("muscle_weakness" in found or "fatigue" in found):
        found = [s for s in found if s != "weakness"]
    return found


def extract_symptoms(text: str, lang: str = "en"):
    pred = _nlu_predict(text) if lang == "en" else None
    if pred is not None:
        return pred["symptoms"]
    return _extract_symptoms_rule(text)


# Symptoms whose plain-language name is too vague to screen on directly —
# the bot asks a clarifying question and resolves to a specific sub-type,
# exactly as in the "I'm feeling weak" example.
AMBIGUOUS_SYMPTOMS = {
    "weakness": {
        "prompt": {
            "en": "Can you describe the weakness in more detail? For example, does it feel like fatigue or muscle weakness?",
            "hi": "क्या आप कमजोरी के बारे में अधिक विस्तार से बता सकते हैं? उदाहरण के लिए, क्या यह थकान जैसा महसूस होता है या मांसपेशियों की कमजोरी जैसा?",
        },
        "resolve": {
            "fatigue": "fatigue", "tired": "fatigue", "थकान": "fatigue",
            "muscle": "muscle_weakness", "मांसपेश": "muscle_weakness",
        },
        "default": "fatigue",
    },
}

# Suggested related symptoms shown in the "any other symptoms?" follow-up.
ADDITIONAL_SUGGESTIONS = {
    "headache":          {"en": "nausea or sensitivity to light", "hi": "मतली या रोशनी से परेशानी"},
    "dizziness":         {"en": "nausea or blurred vision", "hi": "मतली या धुंधली दृष्टि"},
    "fatigue":           {"en": "fever or loss of appetite", "hi": "बुखार या भूख न लगना"},
    "muscle_weakness":   {"en": "fever or loss of appetite", "hi": "बुखार या भूख न लगना"},
    "fever":             {"en": "chills or body ache", "hi": "ठंड लगना या शरीर में दर्द"},
    "numbness":          {"en": "tingling or weakness", "hi": "झनझनाहट या कमजोरी"},
    "blurred_vision":    {"en": "headache or dizziness", "hi": "सिर दर्द या चक्कर"},
    "seizure":           {"en": "confusion or memory loss", "hi": "भ्रम या याददाश्त की कमी"},
    "memory_loss":       {"en": "confusion or headaches", "hi": "भ्रम या सिर दर्द"},
    "speech_difficulty": {"en": "weakness or numbness", "hi": "कमजोरी या सुन्नपन"},
    "tremor":            {"en": "stiffness or balance issues", "hi": "अकड़न या संतुलन की समस्या"},
    "insomnia":          {"en": "fatigue or headaches", "hi": "थकान या सिर दर्द"},
    "nausea":            {"en": "headache or dizziness", "hi": "सिर दर्द या चक्कर"},
    "balance_issue":     {"en": "dizziness or weakness", "hi": "चक्कर या कमजोरी"},
}
DEFAULT_SUGGESTION = {"en": "any other symptoms you've noticed", "hi": "कोई अन्य लक्षण जो आपने देखे हों"}


def suggestion_for(symptom_key, lang):
    d = ADDITIONAL_SUGGESTIONS.get(symptom_key, DEFAULT_SUGGESTION)
    return d.get(lang) or d.get("en")


# ─────────────────────────────────────────────
# Reception / FAQ intents
# ─────────────────────────────────────────────
FAQ_INTENTS = {
    "appointment": (
        ["appointment", "book a slot", "schedule my", "अपॉइंटमेंट"],
        {
            "en": "🗓️ Neurology OPD runs Mon–Sat, 10:00 AM – 1:00 PM. Please confirm your slot at the reception desk (2nd floor), or ask our staff to book one for you.",
            "hi": "🗓️ न्यूरोलॉजी ओपीडी सोम-शनि, सुबह 10:00 - दोपहर 1:00 बजे तक चलती है। कृपया रिसेप्शन डेस्क (दूसरी मंजिल) पर अपना स्लॉट कन्फर्म करें।",
        },
    ),
    "directions": (
        ["where is", "direction", "located", "how do i get", "किधर है", "कहाँ है"],
        {
            "en": "🧭 The Neurology Department is on the 2nd floor, next to the main elevator. Follow the blue signage from the main entrance.",
            "hi": "🧭 न्यूरोलॉजी विभाग दूसरी मंजिल पर, मुख्य लिफ्ट के पास है। मुख्य प्रवेश द्वार से नीले साइनेज का अनुसरण करें।",
        },
    ),
    "services": (
        ["what services", "facilities", "what do you offer", "सेवाएं", "सुविधाएं"],
        {
            "en": "🏥 Neurology services include OPD consultations, EEG, MRI/CT scans, physiotherapy, and emergency neuro-critical care.",
            "hi": "🏥 न्यूरोलॉजी सेवाओं में ओपीडी परामर्श, ईईजी, एमआरआई/सीटी स्कैन, फिजियोथेरेपी और आपातकालीन न्यूरो-क्रिटिकल केयर शामिल हैं।",
        },
    ),
    "waiting": (
        ["waiting time", "how long will i wait", "queue", "प्रतीक्षा समय"],
        {
            "en": "⏱️ Current average waiting time is approximately 20–30 minutes depending on the queue.",
            "hi": "⏱️ वर्तमान औसत प्रतीक्षा समय कतार के आधार पर लगभग 20-30 मिनट है।",
        },
    ),
    "hours": (
        ["visiting hours", "opening hours", "hospital timing", "hospital hours", "अस्पताल का समय"],
        {
            "en": "🕐 Hospital visiting hours are 9:00 AM – 8:00 PM daily. Neurology OPD: Mon–Sat, 10 AM – 1 PM.",
            "hi": "🕐 अस्पताल के मिलने का समय प्रतिदिन सुबह 9:00 - रात 8:00 बजे तक है।",
        },
    ),
}


def match_faq(text: str, lang: str):
    t = (text or "").lower()
    for _intent, (keywords, replies) in FAQ_INTENTS.items():
        for kw in keywords:
            if kw.lower() in t:
                return replies.get(lang) or replies["en"]
    return None


# ─────────────────────────────────────────────
# DIAGNOSTIC TRIAGE CLUSTERS
# ─────────────────────────────────────────────
# Each cluster is checked (in order — more specific first) against the
# patient's opening message. A match means we skip the generic intake and
# run a short, symptom-specific 1-2 question clinical exchange ending in a
# verdict. Trigger phrases are deliberately narrow so a plain, undecorated
# symptom mention (e.g. just "headache") falls through to the ordinary
# structured intake instead.

def _v(en, hi):
    return {"en": en, "hi": hi}


# Bilingual keyword sets shared by the resolve() functions below, so a
# patient's Hindi answer ("हाँ, कभी-कभी अकड़न महसूस होती है") is scored the
# same way an equivalent English answer would be.
_YES = ["yes", "हाँ", "हां"]
_NO = ["no ", "no,", "no.", "नहीं"]
_KW_REST_ANS = ["rest", "resting", "still", "sitting", "आराम", "रुक"]
_KW_STIFF_SLOW_BALANCE = ["stiff", "slow", "balance", "अकड़न", "धीमी", "संतुलन"] + _YES
_KW_STRESS = ["stress", "busy", "work", "tired", "तनाव", "व्यस्त", "काम", "थक"]
_KW_CONFUSION_CONCERN = ["confus", "concentrat", "word", "worse", "frequent", "भ्रम", "ध्यान", "शब्द", "बढ़", "अक्सर"]
_KW_NAUSEA_VISION = ["nausea", "vision", "मतली", "दृष्टि"]
_KW_HEADACHE_FAINT_BALANCE = ["headache", "faint", "balance", "सिर दर्द", "बेहोशी", "संतुलन"]
_KW_POST_SEIZURE = ["confus", "loss of conscious", "memory loss", "भ्रम", "बेहोशी", "याददाश्त"] + _YES
_KW_NERVE_SYMPTOMS = ["weak", "numb", "tingl", "कमजोर", "सुन्न", "झनझनाहट"] + _YES
_KW_FREQUENT = ["daily", "often", "frequent", "every day", "रोज", "अक्सर"]
_KW_LIGHT_ASSOC = ["nausea", "light", "vision", "मतली", "रोशनी", "दृष्टि"] + _YES
_KW_RELIEVED = ["goes away", "relieved", "better", "ठीक हो"] + _YES
_KW_NOT_RELIEVED = ["doesn't", "does not", "नहीं"]
_KW_WEAK_PAIN_NUMB = ["weak", "pain", "numb", "कमजोर", "दर्द", "सुन्न"] + _YES
_KW_PROGRESSIVE = ["worse", "worsening", "progress", "बढ़"]
_KW_WORSENING = ["worse", "worsening", "increasing", "बढ़"]


def _resolve_tremor(q1, q2, lang):
    rest = _has_any(q1, _KW_REST_ANS)
    other = _has_any(q2, _KW_STIFF_SLOW_BALANCE)
    if rest and other:
        return _v(
            "These symptoms are suggestive of Parkinson's disease. A neurologist consultation is strongly advised.",
            "ये लक्षण पार्किंसंस रोग की ओर संकेत करते हैं। न्यूरोलॉजिस्ट से परामर्श करने की दृढ़ता से सलाह दी जाती है।",
        )[lang]
    return _v(
        "Tremors that occur mainly during activity, without stiffness or slowness, are less typical of Parkinson's disease, but should still be evaluated. Consult a neurologist for a thorough assessment.",
        "गतिविधि के दौरान होने वाला कंपन, बिना अकड़न या धीमेपन के, पार्किंसंस के लिए कम विशिष्ट है, लेकिन फिर भी जांच जरूरी है। पूरी जांच के लिए न्यूरोलॉजिस्ट से परामर्श करें।",
    )[lang]


def _resolve_memory(q1, q2, lang):
    stress = _has_any(q2, _KW_STRESS)
    concerning = _has_any(q2, _KW_CONFUSION_CONCERN)
    if concerning and not stress:
        return _v(
            "Frequent forgetfulness accompanied by confusion or difficulty concentrating can indicate a neurological issue. It is recommended to consult a neurologist.",
            "भ्रम या ध्यान केंद्रित करने में कठिनाई के साथ बार-बार भूलना एक न्यूरोलॉजिकल समस्या का संकेत हो सकता है। न्यूरोलॉजिस्ट से परामर्श करने की सलाह दी जाती है।",
        )[lang]
    return _v(
        "Occasional forgetfulness due to stress is common. Try stress management techniques. If it worsens, consult a general physician.",
        "तनाव के कारण कभी-कभी भूलना सामान्य है। तनाव प्रबंधन तकनीकों को आजमाएं। यदि यह बढ़े, तो सामान्य चिकित्सक से परामर्श करें।",
    )[lang]


def _resolve_dizziness(q1, q2, lang):
    concerning = _has_any(q1, _KW_NAUSEA_VISION) or _has_any(q2, _KW_HEADACHE_FAINT_BALANCE)
    if concerning:
        return _v(
            "Dizziness accompanied by these symptoms may indicate an underlying neurological issue. It is recommended to consult a neurologist.",
            "इन लक्षणों के साथ चक्कर आना एक अंतर्निहित न्यूरोलॉजिकल समस्या का संकेत हो सकता है। न्यूरोलॉजिस्ट से परामर्श करने की सलाह दी जाती है।",
        )[lang]
    return _v(
        "Your dizziness might be due to low blood pressure or dehydration. Drink plenty of fluids and monitor your symptoms.",
        "आपका चक्कर आना निम्न रक्तचाप या निर्जलीकरण के कारण हो सकता है। भरपूर तरल पदार्थ पिएं और अपने लक्षणों पर नज़र रखें।",
    )[lang]


def _resolve_seizure(q1, q2, lang):
    post_symptoms = _has_any(q2, _KW_POST_SEIZURE)
    if post_symptoms:
        return _v(
            "A seizure and post-episode confusion indicate an urgent need to see a neurologist.",
            "दौरा और उसके बाद भ्रम की स्थिति तत्काल न्यूरोलॉजिस्ट से मिलने की आवश्यकता दर्शाती है।",
        )[lang]
    return _v(
        "Any new seizure requires an urgent neurologist evaluation, even without confusion afterward.",
        "किसी भी नए दौरे के लिए, बाद में भ्रम न होने पर भी, तत्काल न्यूरोलॉजिस्ट मूल्यांकन आवश्यक है।",
    )[lang]


def _resolve_fatigue(q1, q2, lang):
    other = _has_any(q2, _KW_NERVE_SYMPTOMS)
    if other:
        return _v(
            "Fatigue accompanied by muscle weakness, numbness, or tingling could be nerve-related. It is recommended to consult a neurologist.",
            "मांसपेशियों की कमजोरी, सुन्नपन, या झनझनाहट के साथ थकान तंत्रिका से संबंधित हो सकती है। न्यूरोलॉजिस्ट से परामर्श करने की सलाह दी जाती है।",
        )[lang]
    return _v(
        "Persistent fatigue without other symptoms is unlikely to be nerve-related. Consider seeing a general physician for further evaluation.",
        "अन्य लक्षणों के बिना लगातार थकान तंत्रिका से संबंधित होने की संभावना कम है। आगे के मूल्यांकन के लिए सामान्य चिकित्सक से मिलने पर विचार करें।",
    )[lang]


def _resolve_headache(q1, q2, lang):
    frequent = _has_any(q1, _KW_FREQUENT)
    associated = _has_any(q2, _KW_LIGHT_ASSOC)
    if frequent and associated:
        return _v(
            "These frequent headaches with sensitivity to light and nausea may indicate a neurological condition. Consult a neurologist.",
            "रोशनी के प्रति संवेदनशीलता और मतली के साथ ये बार-बार होने वाले सिर दर्द एक न्यूरोलॉजिकल स्थिति का संकेत हो सकते हैं। न्यूरोलॉजिस्ट से परामर्श करें।",
        )[lang]
    return _v(
        "Infrequent headaches without other symptoms are usually not a cause for concern, but consult a general physician if they persist.",
        "अन्य लक्षणों के बिना कभी-कभार होने वाला सिर दर्द आमतौर पर चिंता का कारण नहीं है, लेकिन यदि यह बना रहे तो सामान्य चिकित्सक से परामर्श करें।",
    )[lang]


def _resolve_sensation_rest(q1, q2, lang):
    relieved = _has_any(q2, _KW_RELIEVED) and not _has_any(q2, _KW_NOT_RELIEVED)
    if relieved:
        return _v(
            "This may be due to repetitive strain. Adjust your posture and take breaks while working. No need to see a neurologist.",
            "यह बार-बार होने वाले तनाव (repetitive strain) के कारण हो सकता है। अपनी मुद्रा ठीक करें और काम के दौरान ब्रेक लें। न्यूरोलॉजिस्ट से मिलने की आवश्यकता नहीं है।",
        )[lang]
    return _v(
        "Persistent tingling that doesn't improve with rest should be evaluated. Consult a neurologist.",
        "लगातार झनझनाहट जो आराम करने पर भी ठीक नहीं होती, उसकी जांच होनी चाहिए। न्यूरोलॉजिस्ट से परामर्श करें।",
    )[lang]


def _resolve_sensation_associated(q1, q2, lang):
    associated = _has_any(q2, _KW_WEAK_PAIN_NUMB)
    if associated:
        return _v(
            "Tingling associated with weakness, pain, or numbness may indicate a nerve issue. Consult a neurologist.",
            "कमजोरी, दर्द, या सुन्नपन के साथ झनझनाहट एक तंत्रिका समस्या का संकेत हो सकती है। न्यूरोलॉजिस्ट से परामर्श करें।",
        )[lang]
    return _v(
        "Occasional tingling without other symptoms might be due to posture or pressure on nerves. Monitor it and adjust your position. No need to see a neurologist.",
        "अन्य लक्षणों के बिना कभी-कभार झनझनाहट मुद्रा या तंत्रिकाओं पर दबाव के कारण हो सकती है। इस पर नज़र रखें और अपनी स्थिति समायोजित करें। न्यूरोलॉजिस्ट से मिलने की आवश्यकता नहीं है।",
    )[lang]


def _resolve_grip(q1, q2, lang):
    progressive = _has_any(q1, _KW_PROGRESSIVE)
    other = _has_any(q2, _KW_WEAK_PAIN_NUMB)
    if progressive or other:
        return _v(
            "Weakness and loss of grip strength suggest a neurological issue. Consult a neurologist.",
            "कमजोरी और पकड़ की शक्ति में कमी एक न्यूरोलॉजिकल समस्या का संकेत देती है। न्यूरोलॉजिस्ट से परामर्श करें।",
        )[lang]
    return _v(
        "Mild, stable grip weakness without other symptoms may not be urgent, but it's worth monitoring and mentioning to a doctor at your next visit.",
        "अन्य लक्षणों के बिना हल्की, स्थिर पकड़ कमजोरी तत्काल नहीं हो सकती, लेकिन इस पर नज़र रखें और अगली मुलाकात में डॉक्टर को बताएं।",
    )[lang]


def _resolve_combo(answer, lang):
    worsening = _has_any(answer, _KW_WORSENING)
    if worsening:
        return _v(
            "Worsening dizziness and fatigue may indicate an underlying condition. It is recommended to consult a neurologist.",
            "बढ़ता हुआ चक्कर और थकान एक अंतर्निहित स्थिति का संकेत हो सकते हैं। न्यूरोलॉजिस्ट से परामर्श करने की सलाह दी जाती है।",
        )[lang]
    return _v(
        "Stable dizziness and fatigue are less concerning, but stay hydrated and monitor your symptoms. If they worsen, consult a neurologist.",
        "स्थिर चक्कर और थकान कम चिंताजनक हैं, लेकिन हाइड्रेटेड रहें और अपने लक्षणों पर नज़र रखें। यदि वे बढ़ें, तो न्यूरोलॉजिस्ट से परामर्श करें।",
    )[lang]


# (id, detect(text)->bool, q1, q2, resolve(q1_ans, q2_ans, lang)->str)
# Bilingual keyword sets used by the cluster detectors below (English +
# Hindi substrings, mirroring SYMPTOM_KEYWORDS' approach).
_KW_TREMOR = ["tremor", "shak", "कंपन", "कंपकंपी"]
_KW_HAND = ["hand", "हाथ"]
_KW_PARKINSON = ["parkinson", "पार्किंसंस"]
_KW_MUSCLE_WEAK = ["muscle weakness", "मांसपेशियों में कमजोरी"]
_KW_SEIZURE = ["seizure", "convulsion", "fit", "दौरा", "मिर्गी", "ऐंठन"]
_KW_FORGET = ["forget", "forgetful", "memory", "भूल", "याददाश्त"]
_KW_HEADACHE = ["headache", "सिर दर्द", "सिरदर्द"]
_KW_TREATMENT = ["medication", "prescribed", "not working", "isn't working", "treatment", "दवा", "इलाज", "काम नहीं कर रही"]
_KW_DIZZY = ["dizz", "vertigo", "चक्कर"]
_KW_TIRED = ["tired", "fatigue", "exhausted", "थक", "थकान"]
_KW_GRIP = ["grip", "पकड़"]
_KW_STRENGTH = ["weak", "strength", "strongly", "कमजोर", "ताकत"]
_KW_SENSATION = ["sensation", "strange", "संवेदना", "अजीब"]
_KW_TINGLE_NAMED = ["tingl", "numb", "burning", "झनझनाहट", "सुन्न", "जलन"]

TRIAGE_CLUSTERS = [
    (
        "tremor_parkinsons",
        lambda t: _has_any(t, _KW_TREMOR) and (_has_any(t, _KW_HAND) or _has_any(t, _KW_PARKINSON) or _has_any(t, _KW_MUSCLE_WEAK)),
        _v("Are the tremors more noticeable at rest, or do they occur during activities?",
           "क्या कंपन आराम करते समय अधिक होता है, या यह गतिविधियों के दौरान होता है?"),
        _v("Have you noticed other symptoms like stiffness, slowness in movement, or difficulty with balance?",
           "क्या आपने अकड़न, धीमी गति, या संतुलन में कठिनाई जैसे अन्य लक्षण देखे हैं?"),
        _resolve_tremor,
    ),
    (
        "seizure",
        lambda t: _has_any(t, _KW_SEIZURE),
        _v("Was this your first seizure, and how long did it last?",
           "क्या यह आपका पहला दौरा था, और यह कितनी देर तक रहा?"),
        _v("Did you experience confusion, loss of consciousness, or memory loss afterward?",
           "क्या बाद में आपको भ्रम, बेहोशी, या याददाश्त की कमी महसूस हुई?"),
        _resolve_seizure,
    ),
    (
        "memory",
        lambda t: _has_any(t, _KW_FORGET),
        _v("Can you tell me more about what you're forgetting? Is it names, tasks, or where you place things?",
           "क्या आप बता सकते हैं कि आप क्या भूल रहे हैं? क्या यह नाम, काम, या चीज़ें रखने की जगह है?"),
        _v("How long has this been happening? Are you experiencing confusion, difficulty concentrating, or trouble finding the right words?",
           "यह कब से हो रहा है? क्या आपको भ्रम, ध्यान केंद्रित करने में कठिनाई, या सही शब्द खोजने में परेशानी हो रही है?"),
        _resolve_memory,
    ),
    (
        "headache_resistant",
        lambda t: _has_any(t, _KW_HEADACHE) and _has_any(t, _KW_TREATMENT),
        _v("How often do you get headaches, and where is the pain located?",
           "आपको कितनी बार सिर दर्द होता है, और दर्द कहाँ होता है?"),
        _v("Are the headaches accompanied by nausea, sensitivity to light, or vision changes?",
           "क्या सिर दर्द के साथ मतली, रोशनी के प्रति संवेदनशीलता, या दृष्टि में बदलाव होता है?"),
        _resolve_headache,
    ),
    (
        "dizziness_standalone",
        lambda t: _has_any(t, _KW_DIZZY) and not _has_any(t, _KW_TIRED),
        _v("Does the dizziness occur when standing, moving, or at rest? Is it accompanied by nausea or vision issues?",
           "क्या चक्कर खड़े होने, हिलने, या आराम करते समय आता है? क्या इसके साथ मतली या दृष्टि संबंधी समस्या है?"),
        _v("Have you experienced any headaches, fainting, or balance problems?",
           "क्या आपको सिर दर्द, बेहोशी, या संतुलन की समस्या हुई है?"),
        _resolve_dizziness,
    ),
    (
        "fatigue_standalone",
        lambda t: _has_any(t, _KW_TIRED) and not _has_any(t, _KW_DIZZY),
        _v("When did the tiredness start, and is it constant or fluctuating?",
           "थकान कब शुरू हुई, और क्या यह लगातार है या घटती-बढ़ती रहती है?"),
        _v("Do you have any other symptoms, like muscle weakness, numbness, or tingling?",
           "क्या आपको मांसपेशियों की कमजोरी, सुन्नपन, या झनझनाहट जैसे अन्य लक्षण हैं?"),
        _resolve_fatigue,
    ),
    (
        "grip_weakness",
        lambda t: _has_any(t, _KW_GRIP) or (_has_any(t, _KW_HAND) and _has_any(t, _KW_STRENGTH)),
        _v("When did you notice this, and is it getting worse over time?",
           "आपने इसे कब नोटिस किया, और क्या यह समय के साथ बढ़ रहा है?"),
        _v("Have you experienced numbness, pain, or weakness in your hand or arm?",
           "क्या आपको अपने हाथ या बांह में सुन्नपन, दर्द, या कमजोरी महसूस हुई है?"),
        _resolve_grip,
    ),
    (
        "sensation_vague",
        lambda t: _has_any(t, _KW_SENSATION) and not _has_any(t, _KW_TINGLE_NAMED),
        _v("Can you describe these sensations? Are they tingling, numbness, or burning?",
           "क्या आप इन संवेदनाओं का वर्णन कर सकते हैं? क्या यह झनझनाहट, सुन्नपन, या जलन है?"),
        None,  # dynamic — chosen at runtime based on the q1 answer
        None,
    ),
    (
        "tingling_intermittent",
        lambda t: _has_any(t, _KW_TINGLE_NAMED),
        _v("When did this start, and how often does it occur?",
           "यह कब शुरू हुआ, और यह कितनी बार होता है?"),
        _v("Is the tingling associated with weakness, pain, or numbness?",
           "क्या झनझनाहट के साथ कमजोरी, दर्द, या सुन्नपन भी है?"),
        _resolve_sensation_associated,
    ),
]


def find_cluster(cluster_id):
    for c in TRIAGE_CLUSTERS:
        if c[0] == cluster_id:
            return c
    return None


def _detect_cluster_rule(text):
    t = (text or "").lower()
    for cluster in TRIAGE_CLUSTERS:
        cid, detect = cluster[0], cluster[1]
        if detect(t):
            return cid
    return None


def detect_cluster(text, lang: str = "en"):
    pred = _nlu_predict(text) if lang == "en" else None
    if pred is not None:
        return pred["cluster"]
    return _detect_cluster_rule(text)


# ─────────────────────────────────────────────
# Bilingual phrase bank
# ─────────────────────────────────────────────
TXT = {
    "greeting": {
        "en": "👋 Hello! I'm Nova, your medical assistant chatbot for the Neurology department. I'll ask you a few questions to help the doctor understand your condition better. What's bothering you today?",
        "hi": "👋 नमस्ते! मैं नोवा हूं, न्यूरोलॉजी विभाग की मेडिकल असिस्टेंट चैटबॉट। डॉक्टर को आपकी स्थिति बेहतर समझने में मदद के लिए मैं कुछ सवाल पूछूंगी। आज आपको क्या तकलीफ है?",
    },
    "triage_generic_q1": {
        "en": "Can you describe your symptoms in more detail? Are you feeling pain, dizziness, fatigue, or anything unusual?",
        "hi": "क्या आप अपने लक्षणों के बारे में विस्तार से बता सकते हैं? क्या आपको दर्द, चक्कर, थकान, या कुछ असामान्य महसूस हो रहा है?",
    },
    "triage_combo_q": {
        "en": "How long have you been feeling this way? Has the tiredness or dizziness gotten worse over time?",
        "hi": "आप कब से ऐसा महसूस कर रहे हैं? क्या थकान या चक्कर समय के साथ बढ़ा है?",
    },
    "triage_generic_fallback": {
        "en": "I'm sorry, I couldn't quite identify a specific symptom in that. Could you describe what you're feeling — for example pain, dizziness, tingling, or fatigue?",
        "hi": "क्षमा करें, मुझे उसमें कोई विशेष लक्षण नहीं मिला। कृपया बताएं कि आप क्या महसूस कर रहे हैं — जैसे दर्द, चक्कर, झनझनाहट, या थकान।",
    },
    "triage_offer_report": {
        "en": "Would you like me to prepare a detailed pre-consultation report for the doctor with your details?",
        "hi": "क्या आप चाहेंगी/चाहेंगे कि मैं डॉक्टर के लिए आपके विवरण के साथ एक विस्तृत परामर्श-पूर्व रिपोर्ट तैयार करूं?",
    },
    "triage_offer_invalid": {
        "en": "Sorry, could you answer with a simple yes or no — shall I prepare a report for the doctor?",
        "hi": "क्षमा करें, कृपया हां या नहीं में बताएं — क्या मैं डॉक्टर के लिए रिपोर्ट तैयार करूं?",
    },
    "triage_declined": {
        "en": "No problem. Feel free to reach out any time if your symptoms change, or ask me about appointments, directions, or hospital services.",
        "hi": "कोई बात नहीं। यदि आपके लक्षण बदलें तो कभी भी संपर्क करें, या मुझसे अपॉइंटमेंट, दिशा-निर्देश, या अस्पताल सेवाओं के बारे में पूछें।",
    },
    "intake_name": {
        "en": "Sure. To include this in your report, may I have your name?",
        "hi": "ठीक है। रिपोर्ट में शामिल करने के लिए, कृपया अपना नाम बताएं?",
    },
    "ask_age": {
        "en": "Nice to meet you, {name}. Could you tell me your age?",
        "hi": "आपसे मिलकर अच्छा लगा, {name}। कृपया अपनी उम्र बताएं।",
    },
    "ask_age_invalid": {
        "en": "Please enter a valid age in numbers (e.g. 35).",
        "hi": "कृपया अपनी उम्र संख्या में बताएं (जैसे 35)।",
    },
    "ask_phone": {
        "en": "Thanks. And what's the best phone number to reach you on (10 digits)?",
        "hi": "धन्यवाद। आपसे संपर्क करने के लिए सबसे अच्छा फोन नंबर क्या है (10 अंक)?",
    },
    "ask_phone_invalid": {
        "en": "Please enter a valid 10-digit phone number.",
        "hi": "कृपया एक मान्य 10 अंकों का फोन नंबर बताएं।",
    },
    "ask_gender": {
        "en": "Thank you. What is your gender? (Male / Female / Other)",
        "hi": "धन्यवाद। आपका लिंग क्या है? (पुरुष / महिला / अन्य)",
    },
    "ask_gender_invalid": {
        "en": "Please choose: Male, Female, or Other.",
        "hi": "कृपया चुनें: पुरुष, महिला, या अन्य।",
    },
    "ask_symptoms": {
        "en": "Please describe the symptoms you're experiencing today.",
        "hi": "कृपया बताएं कि आज आपको कौन से लक्षण महसूस हो रहे हैं।",
    },
    "ask_symptoms_fallback": {
        "en": "I'm sorry, I couldn't quite identify a specific symptom in that. Could you describe it differently? For example: \"I have a headache\" or \"I'm feeling dizzy.\"",
        "hi": "क्षमा करें, मुझे उसमें कोई विशेष लक्षण नहीं मिला। कृपया अलग तरीके से बताएं। उदाहरण: \"मुझे सिर दर्द है\" या \"मुझे चक्कर आ रहे हैं।\"",
    },
    "ask_duration": {
        "en": "I'm sorry to hear that. Can you tell me how long the {symptom} has been bothering you?",
        "hi": "यह सुनकर दुख हुआ। कृपया बताएं कि आपको {symptom} कब से परेशान कर रहा है?",
    },
    "ask_severity": {
        "en": "On a scale of 1-10, how severe is your {symptom}?",
        "hi": "1 से 10 के पैमाने पर, आपका {symptom} कितना गंभीर है?",
    },
    "ask_severity_invalid": {
        "en": "Please enter a number from 1 to 10.",
        "hi": "कृपया 1 से 10 के बीच एक संख्या बताएं।",
    },
    "ask_additional": {
        "en": "Thank you. Do you have any other symptoms, such as {suggestion}?",
        "hi": "धन्यवाद। क्या आपको कोई अन्य लक्षण हैं, जैसे {suggestion}?",
    },
    "ask_history": {
        "en": "Do you have any ongoing medical conditions or take any medications regularly? If none, type 'none'.",
        "hi": "क्या आपको कोई चल रही चिकित्सा स्थिति है या आप नियमित रूप से कोई दवा लेते हैं? यदि नहीं, तो 'कुछ नहीं' लिखें।",
    },
    "ask_confirm_invalid": {
        "en": "Sorry, could you confirm with a simple yes or no — is that summary correct?",
        "hi": "क्षमा करें, कृपया हां या नहीं में बताएं — क्या यह सारांश सही है?",
    },
    "confirm_no_followup": {
        "en": "No problem, let's get that right. Could you describe your symptoms again?",
        "hi": "कोई बात नहीं, आइए इसे ठीक करते हैं। कृपया अपने लक्षण फिर से बताएं।",
    },
    "completed": {
        "en": "✅ Please share this summary with the doctor during your appointment. I've also forwarded it to the neurology team ahead of your consultation.\n\nUrgency assessment: {urgency}.\n\nIs there anything else I can help with — appointment timings, directions, or hospital services?",
        "hi": "✅ कृपया अपनी अपॉइंटमेंट के दौरान यह सारांश डॉक्टर के साथ साझा करें। मैंने इसे न्यूरोलॉजी टीम को भी भेज दिया है।\n\nतात्कालिकता आकलन: {urgency}।\n\nक्या मैं किसी और चीज़ में मदद कर सकती हूं — अपॉइंटमेंट समय, दिशा-निर्देश, या अस्पताल सेवाएं?",
    },
    "completed_followup": {
        "en": "I'm here if you need appointment info, directions, or hospital services. You can also say 'new patient' to start a fresh conversation.",
        "hi": "यदि आपको अपॉइंटमेंट जानकारी, दिशा-निर्देश, या अस्पताल सेवाओं की आवश्यकता हो तो मैं यहां हूं। नई बातचीत शुरू करने के लिए 'नया रोगी' कहें।",
    },
    "fallback_generic": {
        "en": "Sorry, I didn't quite catch that. Could you rephrase?",
        "hi": "क्षमा करें, मैं समझ नहीं पाई। कृपया फिर से बताएं।",
    },
}


def tr(key: str, lang: str, ctx: dict, **kwargs) -> str:
    template = TXT.get(key, {}).get(lang) or TXT.get(key, {}).get("en") or ""
    data = {"name": ctx.get("name", ""), **kwargs}
    try:
        return template.format(**data)
    except Exception:
        return template


RESTART_PHRASES = ["new patient", "restart", "नया रोगी", "नई जांच", "नई बातचीत"]


# ─────────────────────────────────────────────
# Parsing helpers
# ─────────────────────────────────────────────
def parse_age(text: str):
    m = re.search(r"\d{1,3}", text or "")
    if m:
        v = int(m.group())
        if 0 < v < 120:
            return v
    return None


def parse_gender(text: str):
    t = (text or "").strip().lower()
    if re.search(r"\bfemale\b", t) or "महिला" in t or "स्त्री" in t:
        return "Female"
    if re.search(r"\bmale\b", t) or "पुरुष" in t:
        return "Male"
    if re.search(r"\bother\b", t) or "अन्य" in t:
        return "Other"
    return None


def parse_phone(text: str):
    """Bare-answer phone parse: strip everything but digits and accept a
    plain 10-digit Indian mobile number, with or without a country code."""
    digits = re.sub(r"\D", "", text or "")
    if len(digits) == 12 and digits.startswith("91"):
        digits = digits[2:]
    elif len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        return digits
    return None


# ─────────────────────────────────────────────
# Opportunistic entity extraction — lets a patient volunteer their name,
# age, or phone number unprompted (e.g. "I am Devyaansh Das and I have a
# headache") without waiting for the dedicated intake question. Deliberately
# cue-based/conservative so it doesn't misfire on duration ("for 3 days"),
# severity ("7 out of 10"), or generic descriptions.
# ─────────────────────────────────────────────
_NAME_TRIGGER = re.compile(
    r"\b(?:my name is|i am|i'm|iam|this is|myself)\s+"
    r"([A-Za-z][A-Za-z'\-]*(?:\s+[A-Za-z][A-Za-z'\-]*){0,3})",
    re.IGNORECASE,
)
_NAME_STOPWORDS = {
    "and", "who", "since", "because", "but", "having", "feeling", "suffering",
    "experiencing", "not", "sure", "fine", "ok", "okay", "good", "also",
    "currently", "really", "very", "so", "i", "a", "an",
}


def _extract_name_rule(text: str):
    """Cue-based name extraction (e.g. 'I am Devyaansh Das'). Returns None
    rather than guessing when the trigger phrase is immediately followed by
    a non-name word (e.g. 'I am feeling dizzy')."""
    if not text:
        return None
    m = _NAME_TRIGGER.search(text)
    if not m:
        return None
    words = []
    for w in m.group(1).split():
        cleaned = w.strip(".,!")
        if cleaned.lower() in _NAME_STOPWORDS:
            break
        words.append(cleaned)
    if not words:
        return None
    return " ".join(words)[:100]


def extract_name(text: str, lang: str = "en"):
    pred = _nlu_predict(text) if lang == "en" else None
    if pred is not None:
        return pred["name"]
    return _extract_name_rule(text)


_AGE_PATTERN = re.compile(
    r"\b(\d{1,3})\s*(?:years?\s*old|yrs?\s*old|y\.?o\.?\b)"
    r"|\bage(?:\s+is)?\s*[:\-]?\s*(\d{1,3})\b"
    r"|\baged\s*(\d{1,3})\b",
    re.IGNORECASE,
)


def _extract_age_rule(text: str):
    """Cue-based age extraction (e.g. '25 years old', 'age is 25'). Ignores
    bare numbers so it doesn't collide with durations or severity scores."""
    if not text:
        return None
    m = _AGE_PATTERN.search(text)
    if not m:
        return None
    val = next((g for g in m.groups() if g), None)
    if val:
        v = int(val)
        if 0 < v < 120:
            return v
    return None


def extract_age(text: str, lang: str = "en"):
    pred = _nlu_predict(text) if lang == "en" else None
    if pred is not None:
        return pred["age"]
    return _extract_age_rule(text)


_PHONE_DIGITS_PATTERN = re.compile(r"(?:\+?91[\s\-]?)?(?:\d[\s\-]?){10}\d?")


def _extract_phone_rule(text: str):
    """Cue-free but length-gated: only a contiguous ~10-digit run counts, so
    it won't collide with short numbers like severity or duration."""
    if not text:
        return None
    for m in _PHONE_DIGITS_PATTERN.finditer(text):
        candidate = parse_phone(m.group())
        if candidate:
            return candidate
    return None


def extract_phone(text: str, lang: str = "en"):
    pred = _nlu_predict(text) if lang == "en" else None
    if pred is not None:
        return pred["phone"]
    return _extract_phone_rule(text)


def parse_severity(text: str):
    m = re.search(r"\d{1,2}", text or "")
    if m:
        v = int(m.group())
        if 1 <= v <= 10:
            return v
    return None


_DURATION_PATTERN = re.compile(
    r"(?:for|since)?\s*((?:\d+|a|an|few|couple(?:\s+of)?|one|two|three|four|five|six|seven|eight|nine|ten|several)\s*"
    r"(?:second|seconds|minute|minutes|day|days|week|weeks|month|months|hour|hours|year|years))",
    re.IGNORECASE,
)


def extract_duration(text: str):
    """Opportunistically pull a duration phrase out of free text, e.g.
    'I've been feeling it for a week' -> 'a week' (the bare quantity+unit,
    since callers already supply their own 'for'/'since' connector).
    Returns None if no clear duration phrase is present (caller should
    ask explicitly)."""
    m = _DURATION_PATTERN.search(text or "")
    return m.group(1).strip() if m else None


YES_WORDS = ["yes", "yeah", "yep", "correct", "right", "sure", "confirm", "हाँ", "हां", "ठीक है", "सही"]
NO_WORDS = ["no", "nope", "not correct", "wrong", "incorrect", "नहीं", "ग़लत", "गलत"]


def parse_confirm(text: str):
    t = (text or "").strip().lower()
    if any(w in t for w in NO_WORDS):
        return False
    if any(w in t for w in YES_WORDS):
        return True
    return None


def compute_urgency(details):
    if not details:
        return "Low"
    max_sev = max(d.get("severity", 0) or 0 for d in details)
    has_critical = any(d.get("symptom") in CRITICAL_SYMPTOMS for d in details)
    if has_critical and max_sev >= 6:
        return "Critical"
    if max_sev >= 8:
        return "High"
    if max_sev >= 5:
        return "Medium"
    return "Low"


def build_symptom_list(ctx: dict):
    """Flatten ctx's primary + additional symptoms into the structured
    list format used for urgency scoring and the doctor-facing report."""
    lst = []
    if ctx.get("primary_symptom"):
        lst.append({
            "symptom": ctx["primary_symptom"],
            "frequency": "Chief complaint",
            "severity": ctx.get("severity", 0),
            "duration": ctx.get("duration") or "Not specified",
        })
    for s in ctx.get("additional_symptoms", []):
        lst.append({"symptom": s, "frequency": "Associated symptom", "severity": None, "duration": None})
    return lst


def _join_list_en(items):
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _join_list_hi(items):
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    return "، ".join(items[:-1]) + f" और {items[-1]}"


def build_summary(ctx: dict, lang: str) -> str:
    """Reproduces the reference spec's own summary format:
    'Thank you for sharing this information. Here's a summary: You've
    been experiencing dizziness for 3 days with a severity of 7/10. You
    also mentioned nausea and blurred vision. Is this correct?'"""
    sym = humanize(ctx.get("primary_symptom", ""), lang)
    dur = ctx.get("duration") or ("an unspecified duration" if lang == "en" else "अनिर्दिष्ट अवधि")
    sev = ctx.get("severity", "—")
    extra_labels = [humanize(s, lang) for s in ctx.get("additional_symptoms", [])]

    if lang == "hi":
        line = f"आपको {dur} से {sym} हो रहा है, जिसकी गंभीरता {sev}/10 है।"
        if extra_labels:
            line += f" आपने {_join_list_hi(extra_labels)} का भी उल्लेख किया।"
        return f"धन्यवाद, यह जानकारी साझा करने के लिए। यहां एक सारांश है: {line} क्या यह सही है?"

    line = f"You've been experiencing {sym} for {dur} with a severity of {sev}/10."
    if extra_labels:
        line += f" You also mentioned {_join_list_en(extra_labels)}."
    return f"Thank you for sharing this information. Here's a summary: {line} Is this correct?"


# ─────────────────────────────────────────────
# Prompt re-display (used when an FAQ interrupts the flow)
# ─────────────────────────────────────────────
def current_prompt(state: str, ctx: dict, lang: str) -> str:
    if state == "clarify_symptom":
        spec = AMBIGUOUS_SYMPTOMS.get(ctx.get("_ambiguous", "weakness"), {})
        return spec.get("prompt", {}).get(lang) or spec.get("prompt", {}).get("en") or ""
    if state == "confirm":
        return build_summary(ctx, lang)
    if state == "triage_q1":
        cluster = find_cluster(ctx.get("cluster"))
        if cluster:
            return cluster[2].get(lang) or cluster[2]["en"]
    if state == "triage_q2":
        if ctx.get("cluster") == "fatigue_dizziness_combo":
            return tr("triage_combo_q", lang, ctx)
        cluster = find_cluster(ctx.get("cluster"))
        if cluster:
            q2 = ctx.get("_dynamic_q2") or (cluster[3] and (cluster[3].get(lang) or cluster[3]["en"]))
            if q2:
                return q2
    if state == "triage_vague_q1":
        return tr("triage_generic_q1", lang, ctx)
    if state == "triage_offer_report":
        return tr("triage_offer_report", lang, ctx)

    sym = humanize(ctx.get("primary_symptom", ""), lang)
    mapping = {
        "triage_entry": ("greeting", {}),
        "intake_name": ("intake_name", {}),
        "ask_age": ("ask_age", {}),
        "ask_phone": ("ask_phone", {}),
        "ask_gender": ("ask_gender", {}),
        "ask_symptoms": ("ask_symptoms", {}),
        "ask_duration": ("ask_duration", {"symptom": sym}),
        "ask_severity": ("ask_severity", {"symptom": sym}),
        "ask_additional": ("ask_additional", {"suggestion": suggestion_for(ctx.get("primary_symptom"), lang)}),
        "ask_history": ("ask_history", {}),
    }
    key, extra = mapping.get(state, ("completed_followup", {}))
    return tr(key, lang, ctx, **extra)


# ─────────────────────────────────────────────
# Shared helper: process a free-text symptom description the same way
# whether it's reached from the plain intake path or a fallback/retry.
# ─────────────────────────────────────────────
def _handle_symptom_text(user_text, ctx, lang):
    syms = extract_symptoms(user_text, lang)
    if not syms:
        ctx["retry"] = ctx.get("retry", 0) + 1
        if ctx["retry"] < 3:
            return "ask_symptoms", ctx, tr("ask_symptoms_fallback", lang, ctx), False
        syms = ["general concern"]
    ctx["retry"] = 0
    primary = syms[0]
    ctx["_candidate_extra"] = syms[1:]

    if primary in AMBIGUOUS_SYMPTOMS:
        ctx["_ambiguous"] = primary
        spec = AMBIGUOUS_SYMPTOMS[primary]
        prompt = spec["prompt"].get(lang) or spec["prompt"]["en"]
        return "clarify_symptom", ctx, prompt, False

    ctx["primary_symptom"] = primary
    return "ask_duration", ctx, tr("ask_duration", lang, ctx, symptom=humanize(primary, lang)), False


# ─────────────────────────────────────────────
# Identity intake — name/age/phone/gender are collected in this order, but
# any field already known (typically volunteered up front and picked up by
# _apply_opportunistic_extraction) is skipped automatically.
# ─────────────────────────────────────────────
_IDENTITY_FIELDS = ["name", "age", "phone", "gender"]
_IDENTITY_STATE = {"name": "intake_name", "age": "ask_age", "phone": "ask_phone", "gender": "ask_gender"}


def _next_identity(ctx, lang, after):
    """Return the (state, ctx, prompt, False) tuple for the first missing
    identity field, or `after()` if every field is already known (or was
    explicitly given up on after repeated invalid answers)."""
    skipped = ctx.get("_skipped_fields", [])
    for field in _IDENTITY_FIELDS:
        if not ctx.get(field) and field not in skipped:
            state = _IDENTITY_STATE[field]
            return state, ctx, tr(state, lang, ctx), False
    return after()


def _after_identity(ctx, lang):
    """Where to go once every identity field is known. Distinguishes the
    two call sites (before severity for the triage path / just before the
    final summary for the plain intake path) by whether history has
    already been captured, rather than a separate flag."""
    if "history" in ctx:
        return "confirm", ctx, build_summary(ctx, lang), False
    if ctx.get("_from_triage"):
        return "ask_severity", ctx, tr("ask_severity", lang, ctx, symptom=humanize(ctx.get("primary_symptom", ""), lang)), False
    return "ask_symptoms", ctx, tr("ask_symptoms", lang, ctx), False


def _enter_ask_history(ctx, lang):
    """Skip the history question if an uploaded document already supplied
    it (main.py merges document fields into ctx before this state is next
    reached) -- same 'don't ask what's already known' policy as identity."""
    if ctx.get("history"):
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))
    return "ask_history", ctx, tr("ask_history", lang, ctx), False


def _apply_opportunistic_extraction(user_text, ctx, lang="en"):
    """Pick up name/age/phone whenever a patient volunteers them unprompted,
    regardless of what the bot actually asked this turn."""
    if not ctx.get("name"):
        n = extract_name(user_text, lang)
        if n:
            ctx["name"] = n
    if not ctx.get("age"):
        a = extract_age(user_text, lang)
        if a:
            ctx["age"] = a
    if not ctx.get("phone"):
        p = extract_phone(user_text, lang)
        if p:
            ctx["phone"] = p
    return ctx


# ─────────────────────────────────────────────
# Core dialogue state machine
# ─────────────────────────────────────────────
def handle_turn(state: str, ctx: dict, user_text: str, lang: str):
    """
    Advance the conversation by one turn.
    Returns (new_state, new_ctx, bot_reply, completed_flag)
    completed_flag is True exactly on the turn a report is finalised.
    """
    user_text = (user_text or "").strip()
    ctx = dict(ctx or {})
    ctx = _apply_opportunistic_extraction(user_text, ctx, lang)

    # Restart shortcut once a conversation has concluded
    if state in ("completed", "triage_done") and any(p in user_text.lower() for p in RESTART_PHRASES):
        return "triage_entry", {}, tr("greeting", lang, {}), False

    # Receptionist FAQ can interrupt almost any state without losing progress
    faq_answer = match_faq(user_text, lang)
    if faq_answer and state not in ("triage_entry",):
        pending = current_prompt(state, ctx, lang)
        return state, ctx, f"{faq_answer}\n\n{pending}", False

    # ── Entry point: route to a diagnostic cluster, a plain symptom, or the vague opener ──
    if state == "triage_entry":
        if faq_answer:
            return "triage_done", ctx, faq_answer, False

        cluster_id = detect_cluster(user_text, lang)
        if cluster_id:
            ctx["cluster"] = cluster_id
            cluster = find_cluster(cluster_id)
            q1 = cluster[2].get(lang) or cluster[2]["en"]
            return "triage_q1", ctx, q1, False

        plain_syms = extract_symptoms(user_text, lang)
        if plain_syms:
            return _handle_symptom_text(user_text, ctx, lang)

        return "triage_vague_q1", ctx, tr("triage_generic_q1", lang, ctx), False

    if state == "triage_vague_q1":
        combo = extract_symptoms(user_text, lang)
        if "fatigue" in combo and "dizziness" in combo:
            ctx["cluster"] = "fatigue_dizziness_combo"
            return "triage_q2", ctx, tr("triage_combo_q", lang, ctx), False

        cluster_id = detect_cluster(user_text, lang)
        if cluster_id:
            ctx["cluster"] = cluster_id
            cluster = find_cluster(cluster_id)
            q1 = cluster[2].get(lang) or cluster[2]["en"]
            return "triage_q1", ctx, q1, False

        if combo:
            return _handle_symptom_text(user_text, ctx, lang)

        ctx["retry"] = ctx.get("retry", 0) + 1
        if ctx["retry"] >= 3:
            return _handle_symptom_text(user_text, ctx, lang)
        return state, ctx, tr("triage_generic_fallback", lang, ctx), False

    if state == "triage_q1":
        cluster_id = ctx.get("cluster")
        cluster = find_cluster(cluster_id)
        ctx["_q1_answer"] = user_text

        if cluster_id == "sensation_vague":
            activity = _has_any(user_text, ["computer", "typing", "repetitive", "using my", "hours", "keyboard", "work", "कंप्यूटर", "टाइपिंग", "काम"])
            if activity:
                ctx["_dynamic_q2"] = "Does it go away after you rest the affected area?" if lang == "en" else "क्या यह प्रभावित हिस्से को आराम देने पर ठीक हो जाता है?"
                ctx["_resolver"] = "sensation_rest"
            else:
                ctx["_dynamic_q2"] = "Is the tingling associated with weakness, pain, or numbness?" if lang == "en" else "क्या झनझनाहट के साथ कमजोरी, दर्द, या सुन्नपन भी है?"
                ctx["_resolver"] = "sensation_associated"
            return "triage_q2", ctx, ctx["_dynamic_q2"], False

        q2 = cluster[3].get(lang) or cluster[3]["en"]
        return "triage_q2", ctx, q2, False

    if state == "triage_q2":
        cluster_id = ctx.get("cluster")
        q1_answer = ctx.get("_q1_answer", "")

        if cluster_id == "fatigue_dizziness_combo":
            verdict = _resolve_combo(user_text, lang)
        elif ctx.get("_resolver") == "sensation_rest":
            verdict = _resolve_sensation_rest(q1_answer, user_text, lang)
        elif ctx.get("_resolver") == "sensation_associated":
            verdict = _resolve_sensation_associated(q1_answer, user_text, lang)
        else:
            cluster = find_cluster(cluster_id)
            verdict = cluster[4](q1_answer, user_text, lang) if cluster else tr("fallback_generic", lang, ctx)

        ctx["_verdict"] = verdict
        ctx["_q2_answer"] = user_text
        reply = f"{verdict}\n\n{tr('triage_offer_report', lang, ctx)}"
        return "triage_offer_report", ctx, reply, False

    if state == "triage_offer_report":
        yn = parse_confirm(user_text)
        if yn is None:
            return state, ctx, tr("triage_offer_invalid", lang, ctx), False
        if yn is False:
            return "triage_done", ctx, tr("triage_declined", lang, ctx), False

        # Seed the formal intake with what we already learned during triage.
        cluster_id = ctx.get("cluster")
        cluster_to_symptom = {
            "tremor_parkinsons": "tremor",
            "seizure": "seizure",
            "memory": "memory_loss",
            "headache_resistant": "headache",
            "dizziness_standalone": "dizziness",
            "fatigue_standalone": "fatigue",
            "fatigue_dizziness_combo": "dizziness",
            "grip_weakness": "weakness",
            "sensation_vague": "numbness",
            "tingling_intermittent": "numbness",
        }
        ctx["primary_symptom"] = cluster_to_symptom.get(cluster_id, "general concern")
        combined = f"{ctx.get('_q1_answer', '')} {ctx.get('_q2_answer', '')}"
        dur = extract_duration(combined)
        ctx["duration"] = dur
        extra = [s for s in extract_symptoms(combined, lang) if s != ctx["primary_symptom"]]
        ctx["additional_symptoms"] = list(dict.fromkeys(extra))
        ctx["_from_triage"] = True
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "triage_done":
        return state, ctx, tr("completed_followup", lang, ctx), False

    if state == "intake_name":
        if not user_text:
            return state, ctx, tr("intake_name", lang, ctx), False
        if not ctx.get("name"):
            ctx["name"] = user_text[:100]
        ctx["retry"] = 0
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "ask_age":
        if not ctx.get("age"):
            age = parse_age(user_text)
            if age is None:
                ctx["retry"] = ctx.get("retry", 0) + 1
                if ctx["retry"] >= 3:
                    ctx["age"], ctx["retry"] = None, 0
                    ctx["_skipped_fields"] = ctx.get("_skipped_fields", []) + ["age"]
                    return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))
                return state, ctx, tr("ask_age_invalid", lang, ctx), False
            ctx["age"] = age
        ctx["retry"] = 0
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "ask_phone":
        if not ctx.get("phone"):
            phone = parse_phone(user_text)
            if phone is None:
                ctx["retry"] = ctx.get("retry", 0) + 1
                if ctx["retry"] >= 3:
                    ctx["phone"], ctx["retry"] = None, 0
                    ctx["_skipped_fields"] = ctx.get("_skipped_fields", []) + ["phone"]
                    return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))
                return state, ctx, tr("ask_phone_invalid", lang, ctx), False
            ctx["phone"] = phone
        ctx["retry"] = 0
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "ask_gender":
        if not ctx.get("gender"):
            g = parse_gender(user_text)
            if g is None:
                ctx["retry"] = ctx.get("retry", 0) + 1
                if ctx["retry"] >= 3:
                    ctx["gender"], ctx["retry"] = "Not specified", 0
                else:
                    return state, ctx, tr("ask_gender_invalid", lang, ctx), False
            else:
                ctx["gender"], ctx["retry"] = g, 0
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "ask_symptoms":
        return _handle_symptom_text(user_text, ctx, lang)

    if state == "clarify_symptom":
        amb = ctx.get("_ambiguous", "weakness")
        spec = AMBIGUOUS_SYMPTOMS.get(amb, {})
        t = user_text.lower()
        resolved = None
        for kw, key in spec.get("resolve", {}).items():
            if kw in t:
                resolved = key
                break
        if not resolved:
            resolved = spec.get("default", amb)
        ctx["primary_symptom"] = resolved

        dur = extract_duration(user_text)
        if dur:
            ctx["duration"] = dur
            return "ask_severity", ctx, tr("ask_severity", lang, ctx, symptom=humanize(resolved, lang)), False
        return "ask_duration", ctx, tr("ask_duration", lang, ctx, symptom=humanize(resolved, lang)), False

    if state == "ask_duration":
        ctx["duration"] = user_text.rstrip(" .!।") if user_text else None
        return "ask_severity", ctx, tr("ask_severity", lang, ctx, symptom=humanize(ctx.get("primary_symptom", ""), lang)), False

    if state == "ask_severity":
        s = parse_severity(user_text)
        if s is None:
            ctx["retry"] = ctx.get("retry", 0) + 1
            if ctx["retry"] < 3:
                return state, ctx, tr("ask_severity_invalid", lang, ctx, symptom=humanize(ctx.get("primary_symptom", ""), lang)), False
            s = 5
        ctx["retry"] = 0
        ctx["severity"] = s

        if ctx.get("_from_triage"):
            return _enter_ask_history(ctx, lang)
        suggestion = suggestion_for(ctx.get("primary_symptom"), lang)
        return "ask_additional", ctx, tr("ask_additional", lang, ctx, suggestion=suggestion), False

    if state == "ask_additional":
        primary = ctx.get("primary_symptom")
        negations = ("no", "none", "nothing", "nope", "नहीं", "कुछ नहीं")
        if user_text.strip().lower() in negations:
            extra = []
        else:
            extra = [s for s in extract_symptoms(user_text, lang) if s != primary]
        extra = list(dict.fromkeys(ctx.get("_candidate_extra", []) + extra))
        ctx["additional_symptoms"] = extra
        return _enter_ask_history(ctx, lang)

    if state == "ask_history":
        # A document can arrive mid-turn, after this question was already
        # asked but before it's answered -- append rather than overwrite so
        # an uploaded document's history isn't lost to a same-turn race.
        prior = ctx.get("history")
        negations = ("no", "none", "nothing", "nope", "नहीं", "कुछ नहीं")
        if user_text and user_text.strip().lower() not in negations:
            ctx["history"] = f"{prior}; {user_text}" if prior else user_text
        elif not prior:
            ctx["history"] = "None reported"
        return _next_identity(ctx, lang, lambda: _after_identity(ctx, lang))

    if state == "confirm":
        yn = parse_confirm(user_text)
        if yn is None:
            return state, ctx, tr("ask_confirm_invalid", lang, ctx), False
        if yn is False:
            for k in ("primary_symptom", "duration", "severity", "additional_symptoms", "_candidate_extra", "_ambiguous", "_from_triage"):
                ctx.pop(k, None)
            ctx["retry"] = 0
            return "ask_symptoms", ctx, tr("confirm_no_followup", lang, ctx), False
        urgency = compute_urgency(build_symptom_list(ctx))
        ctx["urgency"] = urgency
        return "completed", ctx, tr("completed", lang, ctx, urgency=urgency), True

    if state == "completed":
        return state, ctx, tr("completed_followup", lang, ctx), False

    # Unknown state safety net
    return "triage_entry", {}, tr("greeting", lang, {}), False
