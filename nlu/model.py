"""
Multi-task DistilBERT: one shared encoder, three heads, trained together so
a single forward pass yields symptoms + triage cluster + name/age/phone
entities for one patient message.
"""

import torch
import torch.nn as nn
from transformers import DistilBertModel, DistilBertTokenizerFast

from nlu.labels import MODEL_NAME, SYMPTOM_LABELS, CLUSTER_LABELS, NER_TAGS


def build_tokenizer():
    return DistilBertTokenizerFast.from_pretrained(MODEL_NAME)


class ChatbotNLUModel(nn.Module):
    def __init__(self, model_name=MODEL_NAME,
                 num_symptoms=len(SYMPTOM_LABELS),
                 num_clusters=len(CLUSTER_LABELS),
                 num_ner_tags=len(NER_TAGS)):
        super().__init__()
        self.backbone = DistilBertModel.from_pretrained(model_name)
        hidden = self.backbone.config.hidden_size
        self.dropout = nn.Dropout(0.1)
        self.symptom_head = nn.Linear(hidden, num_symptoms)
        self.cluster_head = nn.Linear(hidden, num_clusters)
        self.ner_head = nn.Linear(hidden, num_ner_tags)

    def forward(self, input_ids, attention_mask):
        seq = self.backbone(input_ids=input_ids, attention_mask=attention_mask).last_hidden_state
        cls = self.dropout(seq[:, 0])
        return {
            "symptom_logits": self.symptom_head(cls),
            "cluster_logits": self.cluster_head(cls),
            "ner_logits": self.ner_head(self.dropout(seq)),
        }

    @classmethod
    def from_checkpoint(cls, checkpoint_dir, device="cpu"):
        model = cls(model_name=checkpoint_dir)  # backbone re-hydrated from the saved dir too
        state = torch.load(f"{checkpoint_dir}/heads.pt", map_location=device)
        model.symptom_head.load_state_dict(state["symptom_head"])
        model.cluster_head.load_state_dict(state["cluster_head"])
        model.ner_head.load_state_dict(state["ner_head"])
        model.to(device)
        model.eval()
        return model

    def save(self, checkpoint_dir):
        self.backbone.save_pretrained(checkpoint_dir)
        torch.save({
            "symptom_head": self.symptom_head.state_dict(),
            "cluster_head": self.cluster_head.state_dict(),
            "ner_head": self.ner_head.state_dict(),
        }, f"{checkpoint_dir}/heads.pt")
