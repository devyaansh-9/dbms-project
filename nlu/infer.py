"""
Runtime inference wrapper around the trained ChatbotNLUModel. chatbot.py
loads a process-wide singleton via get_engine() and falls back to the
original rule-based keyword matchers whenever the checkpoint hasn't been
trained yet (fresh clone) or fails to load for any reason -- the app must
keep working either way.
"""

import re
import torch

from nlu.labels import SYMPTOM_LABELS, CLUSTER_LABELS, NER_ID2TAG, CHECKPOINT_DIR, NONE_CLUSTER_IDX
from nlu.model import ChatbotNLUModel

MAX_LEN = 48
SYMPTOM_THRESHOLD = 0.5
CLUSTER_CONFIDENCE_THRESHOLD = 0.4
NER_CONFIDENCE_THRESHOLD = 0.75  # a non-"O" tag must clear this or it's dropped back to "O"


class NLUEngine:
    def __init__(self, checkpoint_dir=CHECKPOINT_DIR, device=None):
        self.device = device or ("cuda" if torch.cuda.is_available() else "cpu")
        from transformers import DistilBertTokenizerFast
        self.tokenizer = DistilBertTokenizerFast.from_pretrained(checkpoint_dir)
        self.model = ChatbotNLUModel.from_checkpoint(checkpoint_dir, device=self.device)

    @torch.no_grad()
    def predict(self, text: str) -> dict:
        text = text or ""
        enc = self.tokenizer(
            text, truncation=True, max_length=MAX_LEN, padding="max_length",
            return_offsets_mapping=True, return_special_tokens_mask=True, return_tensors="pt",
        )
        offsets = enc.pop("offset_mapping")[0].tolist()
        special_mask = enc.pop("special_tokens_mask")[0].tolist()
        enc = {k: v.to(self.device) for k, v in enc.items()}

        out = self.model(enc["input_ids"], enc["attention_mask"])

        symptom_probs = torch.sigmoid(out["symptom_logits"])[0].tolist()
        ranked = sorted(
            ((p, s) for p, s in zip(symptom_probs, SYMPTOM_LABELS) if p > SYMPTOM_THRESHOLD),
            reverse=True,
        )
        symptoms = [s for _, s in ranked]
        if "weakness" in symptoms and ("muscle_weakness" in symptoms or "fatigue" in symptoms):
            symptoms = [s for s in symptoms if s != "weakness"]

        cluster_probs = torch.softmax(out["cluster_logits"], dim=-1)[0]
        cluster_idx = int(cluster_probs.argmax())
        cluster = None
        if cluster_idx != NONE_CLUSTER_IDX and float(cluster_probs[cluster_idx]) >= CLUSTER_CONFIDENCE_THRESHOLD:
            cluster = CLUSTER_LABELS[cluster_idx]

        ner_probs = torch.softmax(out["ner_logits"][0], dim=-1)
        ner_confidence, ner_pred = ner_probs.max(dim=-1)
        ner_pred = ner_pred.tolist()
        ner_confidence = ner_confidence.tolist()
        for i, (tag_id, conf) in enumerate(zip(ner_pred, ner_confidence)):
            if tag_id != 0 and conf < NER_CONFIDENCE_THRESHOLD:
                ner_pred[i] = 0  # "O"
        name, age, phone = self._decode_entities(text, offsets, special_mask, ner_pred)

        return {"symptoms": symptoms, "cluster": cluster, "name": name, "age": age, "phone": phone}

    def _decode_entities(self, text, offsets, special_mask, ner_pred):
        spans = {"NAME": [], "AGE": [], "PHONE": []}
        current_label, current_start, current_end = None, None, None

        def flush():
            if current_label is not None:
                spans[current_label].append((current_start, current_end))

        for (start, end), is_special, tag_id in zip(offsets, special_mask, ner_pred):
            if is_special or start == end:
                continue
            tag = NER_ID2TAG[tag_id]
            if tag == "O":
                flush()
                current_label = None
                continue
            prefix, _, label = tag.partition("-")
            if prefix == "B" or label != current_label:
                flush()
                current_label, current_start, current_end = label, start, end
            else:
                current_end = end
        flush()

        name = text[spans["NAME"][0][0]:spans["NAME"][0][1]].strip() if spans["NAME"] else None
        age = None
        if spans["AGE"]:
            raw = text[spans["AGE"][0][0]:spans["AGE"][0][1]]
            m = re.search(r"\d{1,3}", raw)
            if m and 0 < int(m.group()) < 120:
                age = int(m.group())
        phone = None
        if spans["PHONE"]:
            raw = " ".join(text[s:e] for s, e in spans["PHONE"])
            from chatbot import parse_phone
            phone = parse_phone(raw)

        return (name.title() if name else None), age, phone


_engine = None
_load_failed = False


def get_engine():
    """Process-wide lazy singleton. Returns None (without raising) if the
    model hasn't been trained yet or fails to load, so callers can fall
    back to the rule-based path."""
    global _engine, _load_failed
    if _engine is not None:
        return _engine
    if _load_failed:
        return None
    try:
        _engine = NLUEngine()
        return _engine
    except Exception:
        _load_failed = True
        return None
