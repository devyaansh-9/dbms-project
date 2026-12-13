"""
Synthetic training-data generator for the NLU model.

Strategy (all data is generated locally, no manual labeling by hand for the
bulk of it):

  1. "Distilled" examples: build sentences out of chatbot.py's own English
     symptom/cluster keyword banks, then label them by *running the existing
     rule-based extract_symptoms()/detect_cluster()* on the generated text.
     This guarantees the neural model's symptom/cluster labels line up with
     the deterministic triage-verdict routing those functions still drive
     downstream in chatbot.py.
  2. "Paraphrase" examples: a modest hand-written set of symptom descriptions
     that intentionally do NOT contain the literal keywords (e.g. "my head
     is pounding" for headache, "the room keeps spinning" for dizziness),
     manually labeled. These teach the model to generalize beyond exact
     keyword matching -- the actual point of training a model "instead of"
     pure rule matching.
  3. Entity-bearing examples: name/age/phone are inserted with exactly known
     character spans (we control the template), so BIO tags are exact, no
     alignment guesswork needed. These are mixed with (1)/(2) and also
     generated standalone (identity-only, no symptom) since that's what the
     bot's dedicated ask_name/ask_age/ask_phone turns look like.
  4. Negative examples: FAQ/small-talk sentences with no symptoms/entities,
     so the model doesn't force-fit unrelated text.
"""

import random
import chatbot as cb
from nlu.labels import SYMPTOM_LABELS, CLUSTER_LABELS

# ── English-only phrase pools (Hindi stays on the rule-based path) ──
def _english_phrases(keywords):
    return [k for k in keywords if not cb._DEVANAGARI.search(k)]


SYMPTOM_PHRASES = {sym: _english_phrases(kws) for sym, kws in cb.SYMPTOM_KEYWORDS.items()}

# Hand-written paraphrases the keyword matcher would NOT catch -- the actual
# generalization signal for the model, manually labeled.
PARAPHRASES = {
    "headache": ["my head is pounding", "splitting pain in my head", "throbbing pain behind my eyes",
                 "my skull feels like it's going to burst"],
    "dizziness": ["the room keeps spinning", "everything feels like it's tilting", "I feel woozy when I stand up"],
    "fatigue": ["I have zero energy lately", "I can barely keep my eyes open all day", "I'm drained all the time"],
    "numbness": ["my fingers feel dead", "there's a weird tingling crawling feeling in my leg"],
    "nausea": ["my stomach keeps turning", "I feel like I'm going to throw up"],
    "seizure": ["I blacked out and my body was jerking uncontrollably", "I lost control of my body for a minute"],
    "memory_loss": ["I keep blanking on things I just did", "my mind feels foggy and I lose my train of thought"],
    "tremor": ["my hands won't stop shaking on their own", "there's an uncontrollable jitter in my fingers"],
    "insomnia": ["I've been lying awake all night unable to drift off", "sleep just won't come no matter what I try"],
    "balance_issue": ["I keep swaying and almost falling over", "I can't walk in a straight line anymore"],
    "blurred_vision": ["everything looks fuzzy and out of focus", "my eyesight keeps going blurry in waves"],
    "speech_difficulty": ["my words keep coming out jumbled", "I'm struggling to get my sentences out clearly"],
}

# Paraphrased symptoms that map onto a triage cluster all by themselves
# (the cluster's rule-based detector needs only this one keyword group) --
# used to teach the cluster head that paraphrases route the same way exact
# keywords do, not just the symptom head.
PARAPHRASE_CLUSTER_MAP = {
    "seizure": "seizure",
    "memory_loss": "memory",
    "dizziness": "dizziness_standalone",
    "fatigue": "fatigue_standalone",
    "numbness": "tingling_intermittent",
}

SYMPTOM_TEMPLATES = [
    "I have {s}", "I've had {s}", "I've been having {s}", "I'm dealing with {s}",
    "I'm experiencing {s}", "Lately I've noticed {s}", "I feel {s}", "I'm feeling {s}",
    "Doctor, I have {s}", "I keep getting {s}", "{s_cap} has been bothering me",
    "I've had {s} for a while now", "I woke up with {s}",
]

FIRST_NAMES = [
    "Devyaansh", "Aarav", "Vivaan", "Aditya", "Vihaan", "Arjun", "Sai", "Reyansh",
    "Ishaan", "Kabir", "Rohan", "Karthik", "Rahul", "Amit", "Manoj", "Sanjay",
    "Priya", "Ananya", "Diya", "Saanvi", "Aadhya", "Kavya", "Ishita", "Riya",
    "Neha", "Sneha", "Pooja", "Anjali", "Meera", "Kriti", "John", "Sarah",
]
LAST_NAMES = [
    "Das", "Sharma", "Verma", "Gupta", "Iyer", "Nair", "Reddy", "Rao",
    "Kumar", "Singh", "Mehta", "Joshi", "Patel", "Chatterjee", "Bose", "Kapoor",
]

NAME_TEMPLATES = ["I am {n}", "my name is {n}", "I'm {n}", "this is {n}", "myself {n}"]
AGE_TEMPLATES = ["{a} years old", "I am {a} years old", "age is {a}", "aged {a}", "I'm {a} years old"]
PHONE_TEMPLATES = ["my number is {p}", "call me at {p}", "you can reach me at {p}", "contact number {p}", "my phone is {p}"]

NEGATIVE_SENTENCES = [
    "What are your visiting hours?", "Where is the neurology department?",
    "How do I book an appointment?", "What services do you offer?",
    "How long is the waiting time today?", "Thank you for your help",
    "Can you tell me the hospital timings?", "I'd like directions to the OPD",
    "Hello", "Good morning", "Is the doctor available now?",
]

# Bare short answers with NO cue words -- exactly what a severity/duration/
# confirm-yes-no reply looks like. Without these as explicit negatives, the
# model has no counter-example for "isolated short number" and can guess it
# means AGE just because a lone digit is unusual input.
BARE_NUMBER_ANSWERS = [str(n) for n in range(1, 11)] + [
    "3 days", "a week", "2 weeks", "a few days", "since yesterday", "5 hours",
    "yes", "no", "none", "male", "female", "other", "not really", "sometimes",
]

CONNECTORS = [" and ", ", ", ". ", " — ", " "]


def _append(text_parts, spans, fragment, label=None):
    start = sum(len(p) for p in text_parts)
    text_parts.append(fragment)
    if label:
        spans.append((start, start + len(fragment), label))


def _make_name_age_phone_clause(rng, want_name, want_age, want_phone):
    """Build one fragment carrying whichever of name/age/phone are requested,
    with exact char spans relative to the fragment itself."""
    parts, spans = [], []
    clauses = []
    if want_name:
        name = f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}" if rng.random() < 0.6 else rng.choice(FIRST_NAMES)
        tmpl = rng.choice(NAME_TEMPLATES)
        prefix, _, _ = tmpl.partition("{n}")
        clauses.append((prefix, name, "NAME"))
    if want_age:
        age = rng.randint(3, 95)
        tmpl = rng.choice(AGE_TEMPLATES)
        prefix, _, _ = tmpl.partition("{a}")
        clauses.append((prefix, str(age), "AGE"))
    if want_phone:
        phone = str(rng.choice("6789")) + "".join(str(rng.randint(0, 9)) for _ in range(9))
        tmpl = rng.choice(PHONE_TEMPLATES)
        prefix, _, _ = tmpl.partition("{p}")
        clauses.append((prefix, phone, "PHONE"))
    rng.shuffle(clauses)
    for i, (prefix, value, label) in enumerate(clauses):
        if i > 0:
            _append(parts, spans, rng.choice([", ", " and "]))
        _append(parts, spans, prefix)
        _append(parts, spans, value, label)
    return "".join(parts), spans


def _symptom_sentence(rng, symptom_keys, use_paraphrase=False):
    frags = []
    for i, sym in enumerate(symptom_keys):
        if use_paraphrase and sym in PARAPHRASES and rng.random() < 0.5:
            phrase = rng.choice(PARAPHRASES[sym])
            frags.append(phrase)
        else:
            options = SYMPTOM_PHRASES.get(sym) or [sym.replace("_", " ")]
            phrase = rng.choice(options)
            frags.append(phrase)
    body = rng.choice(CONNECTORS[:3]).join(frags) if len(frags) > 1 else frags[0]
    tmpl = rng.choice(SYMPTOM_TEMPLATES)
    return tmpl.format(s=body, s_cap=body[:1].upper() + body[1:])


# A few of chatbot.py's trigger keywords are deliberately truncated stems
# for substring matching (e.g. "tingl" matches "tingling"/"tingle") rather
# than full words -- swap in a natural surface form when building sentences.
_STEM_FIX = {"shak": "shaking", "dizz": "dizzy", "tingl": "tingling"}


def _naturalize(word):
    return _STEM_FIX.get(word, word)


def _cluster_sentence(rng, cluster_id):
    """Build a sentence designed to trip the given cluster's rule-based
    detector, using the same keyword pools chatbot.py's detectors check."""
    kw_map = {
        "tremor_parkinsons": (cb._KW_TREMOR, [cb._KW_HAND, cb._KW_PARKINSON, cb._KW_MUSCLE_WEAK]),
        "seizure": (cb._KW_SEIZURE, None),
        "memory": (cb._KW_FORGET, None),
        "headache_resistant": (cb._KW_HEADACHE, [cb._KW_TREATMENT]),
        "dizziness_standalone": (cb._KW_DIZZY, None),
        "fatigue_standalone": (cb._KW_TIRED, None),
        "grip_weakness": (cb._KW_GRIP, None),
        "sensation_vague": (cb._KW_SENSATION, None),
        "tingling_intermittent": (cb._KW_TINGLE_NAMED, None),
    }
    primary, extras = kw_map[cluster_id]
    words = [_naturalize(rng.choice(_english_phrases(primary)))]
    if extras:
        words.append(_naturalize(rng.choice(_english_phrases(rng.choice(extras)))))
    tmpl = rng.choice(SYMPTOM_TEMPLATES)
    body = " and ".join(words)
    return tmpl.format(s=body, s_cap=body[:1].upper() + body[1:])


def _label_from_text(text):
    symptoms = cb.extract_symptoms(text)
    cluster = cb.detect_cluster(text) or "none"
    return symptoms, cluster


def generate_dataset(n_examples=9000, seed=13):
    rng = random.Random(seed)
    examples = []

    n_cluster = int(n_examples * 0.25)
    n_plain = int(n_examples * 0.27)
    n_paraphrase = int(n_examples * 0.09)
    n_paraphrase_cluster = int(n_examples * 0.07)
    n_identity_only = int(n_examples * 0.12)
    n_negative = int(n_examples * 0.05)
    n_bare_number = int(n_examples * 0.06)
    n_combo = (n_examples - n_cluster - n_plain - n_paraphrase - n_paraphrase_cluster
               - n_identity_only - n_negative - n_bare_number)

    cluster_ids = [c for c in CLUSTER_LABELS if c != "none"]

    # 1. Cluster-triggering sentences (self-labeled via the rule engine).
    for _ in range(n_cluster):
        cid = rng.choice(cluster_ids)
        text = _cluster_sentence(rng, cid)
        symptoms, cluster = _label_from_text(text)
        examples.append({"text": text, "symptoms": symptoms, "cluster": cluster, "entities": []})

    # 2. Plain keyword-based symptom sentences, 1-2 symptoms (self-labeled).
    for _ in range(n_plain):
        k = rng.choice([1, 1, 2])
        syms = rng.sample(SYMPTOM_LABELS, k)
        text = _symptom_sentence(rng, syms, use_paraphrase=False)
        symptoms, cluster = _label_from_text(text)
        examples.append({"text": text, "symptoms": symptoms, "cluster": cluster, "entities": []})

    # 3. Paraphrased sentences (manually labeled -- the generalization signal).
    for _ in range(n_paraphrase):
        sym = rng.choice(list(PARAPHRASES.keys()))
        text = _symptom_sentence(rng, [sym], use_paraphrase=True)
        examples.append({"text": text, "symptoms": [sym], "cluster": "none", "entities": []})

    # 3b. Paraphrased sentences that should ALSO route to a triage cluster --
    #     manually labeled since the rule engine can't self-label these.
    for _ in range(n_paraphrase_cluster):
        sym = rng.choice(list(PARAPHRASE_CLUSTER_MAP.keys()))
        text = _symptom_sentence(rng, [sym], use_paraphrase=True)
        examples.append({"text": text, "symptoms": [sym], "cluster": PARAPHRASE_CLUSTER_MAP[sym], "entities": []})

    # 4. Name/age/phone volunteered with no symptom mention (identity turns).
    for _ in range(n_identity_only):
        want = rng.choice([
            (True, False, False), (False, True, False), (False, False, True),
            (True, True, False), (True, False, True), (True, True, True),
        ])
        text, spans = _make_name_age_phone_clause(rng, *want)
        examples.append({"text": text, "symptoms": [], "cluster": "none", "entities": spans})

    # 5. Negative / FAQ-ish sentences.
    for _ in range(n_negative):
        examples.append({"text": rng.choice(NEGATIVE_SENTENCES), "symptoms": [], "cluster": "none", "entities": []})

    # 5b. Bare short answers (severity/duration/yes-no/gender replies with no
    #     cue words) -- explicit counter-examples so the model doesn't guess
    #     a lone digit must be an age.
    for _ in range(n_bare_number):
        examples.append({"text": rng.choice(BARE_NUMBER_ANSWERS), "symptoms": [], "cluster": "none", "entities": []})

    # 6. Combined: identity clause + symptom clause in one message -- the
    #    exact "I am X and I have Y" shape this model exists to handle.
    for _ in range(n_combo):
        want = rng.choice([
            (True, False, False), (True, True, False), (True, False, True),
            (True, True, True), (False, True, False), (False, False, True),
        ])
        id_text, id_spans = _make_name_age_phone_clause(rng, *want)
        use_para = rng.random() < 0.3
        forced_symptoms, forced_cluster = None, None
        branch = rng.random()
        if branch < 0.35:
            cid = rng.choice(cluster_ids)
            sym_text = _cluster_sentence(rng, cid)
        elif branch < 0.5:
            sym = rng.choice(list(PARAPHRASE_CLUSTER_MAP.keys()))
            phrase = rng.choice(PARAPHRASES[sym])
            sym_text = phrase[0].upper() + phrase[1:]
            forced_symptoms, forced_cluster = [sym], PARAPHRASE_CLUSTER_MAP[sym]
        else:
            k = rng.choice([1, 1, 2])
            syms = rng.sample(SYMPTOM_LABELS, k)
            sym_text = _symptom_sentence(rng, syms, use_paraphrase=use_para)

        connector = rng.choice([" and ", ", ", ". "])
        if rng.random() < 0.5:
            text = id_text + connector + sym_text[0].lower() + sym_text[1:]
            offset = 0
        else:
            text = sym_text + connector + id_text[0].lower() + id_text[1:]
            offset = len(sym_text + connector)
        shifted_spans = [(s + offset, e + offset, lab) for (s, e, lab) in id_spans]

        if forced_cluster:
            symptoms, cluster = forced_symptoms, forced_cluster
        else:
            symptoms, cluster = _label_from_text(sym_text)
            if not use_para and not symptoms:
                symptoms, cluster = _label_from_text(text)
        examples.append({"text": text, "symptoms": symptoms, "cluster": cluster, "entities": shifted_spans})

    rng.shuffle(examples)
    return examples


if __name__ == "__main__":
    data = generate_dataset(20)
    for ex in data:
        print(ex)
