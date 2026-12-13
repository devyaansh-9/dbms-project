"""
Label vocabularies shared between synthetic data generation, training, and
inference. Pulled from chatbot.py's existing keyword banks so the trained
model targets exactly the symptoms/clusters the rest of the app already
knows how to render verdicts and phrase-bank replies for.
"""

import chatbot as cb

# Multi-label symptom classification targets (16 classes).
SYMPTOM_LABELS = list(cb.SYMPTOM_KEYWORDS.keys())

# Single-label triage-cluster classification targets, plus a catch-all
# "none" class for plain/undecorated symptom mentions.
CLUSTER_LABELS = [c[0] for c in cb.TRIAGE_CLUSTERS] + ["none"]
NONE_CLUSTER_IDX = CLUSTER_LABELS.index("none")

# BIO tagging scheme for the entity-extraction head.
NER_TAGS = ["O", "B-NAME", "I-NAME", "B-AGE", "I-AGE", "B-PHONE", "I-PHONE"]
NER_TAG2ID = {t: i for i, t in enumerate(NER_TAGS)}
NER_ID2TAG = {i: t for i, t in enumerate(NER_TAGS)}

MODEL_NAME = "distilbert-base-uncased"
CHECKPOINT_DIR = __file__.replace("labels.py", "checkpoint")
