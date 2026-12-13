"""
Fine-tunes ChatbotNLUModel on locally generated synthetic data.

Run once (from the project root) to (re)produce the checkpoint the chatbot
loads at runtime:

    python -m nlu.train

Takes a couple of minutes on a laptop GPU, a bit longer on CPU. The
resulting checkpoint directory is git-ignored (it's a few hundred MB of
binary weights) -- every collaborator regenerates it locally instead of
pulling it through git.
"""

import os
import random
import torch
from torch.utils.data import Dataset, DataLoader
import torch.nn as nn

from nlu.labels import SYMPTOM_LABELS, CLUSTER_LABELS, NER_TAGS, NER_TAG2ID, CHECKPOINT_DIR
from nlu.model import ChatbotNLUModel, build_tokenizer
from nlu.synthetic_data import generate_dataset

MAX_LEN = 48


class NLUDataset(Dataset):
    def __init__(self, examples, tokenizer):
        self.examples = examples
        self.tokenizer = tokenizer

    def __len__(self):
        return len(self.examples)

    def __getitem__(self, idx):
        ex = self.examples[idx]
        enc = self.tokenizer(
            ex["text"], truncation=True, max_length=MAX_LEN, padding="max_length",
            return_offsets_mapping=True, return_special_tokens_mask=True,
        )
        ner_labels = [-100] * MAX_LEN
        for tok_idx, ((start, end), is_special) in enumerate(zip(enc["offset_mapping"], enc["special_tokens_mask"])):
            if is_special or start == end:
                continue
            tag = "O"
            for (e_start, e_end, e_label) in ex["entities"]:
                if start >= e_start and end <= e_end:
                    tag = ("B-" if start == e_start else "I-") + e_label
                    break
            ner_labels[tok_idx] = NER_TAG2ID[tag]

        symptom_vec = [1.0 if s in ex["symptoms"] else 0.0 for s in SYMPTOM_LABELS]
        cluster_idx = CLUSTER_LABELS.index(ex["cluster"])

        return {
            "input_ids": torch.tensor(enc["input_ids"]),
            "attention_mask": torch.tensor(enc["attention_mask"]),
            "symptom_labels": torch.tensor(symptom_vec, dtype=torch.float),
            "cluster_label": torch.tensor(cluster_idx, dtype=torch.long),
            "ner_labels": torch.tensor(ner_labels, dtype=torch.long),
        }


def evaluate(model, loader, device):
    model.eval()
    n, sym_correct_bits, sym_total_bits = 0, 0, 0
    cluster_correct = 0
    ner_correct, ner_total = 0, 0
    with torch.no_grad():
        for batch in loader:
            batch = {k: v.to(device) for k, v in batch.items()}
            out = model(batch["input_ids"], batch["attention_mask"])
            n += batch["input_ids"].size(0)

            sym_pred = (torch.sigmoid(out["symptom_logits"]) > 0.5).float()
            sym_correct_bits += (sym_pred == batch["symptom_labels"]).sum().item()
            sym_total_bits += sym_pred.numel()

            cluster_pred = out["cluster_logits"].argmax(dim=-1)
            cluster_correct += (cluster_pred == batch["cluster_label"]).sum().item()

            ner_pred = out["ner_logits"].argmax(dim=-1)
            mask = batch["ner_labels"] != -100
            ner_correct += ((ner_pred == batch["ner_labels"]) & mask).sum().item()
            ner_total += mask.sum().item()

    return {
        "symptom_bit_accuracy": sym_correct_bits / max(sym_total_bits, 1),
        "cluster_accuracy": cluster_correct / max(n, 1),
        "ner_token_accuracy": ner_correct / max(ner_total, 1),
    }


def main(n_examples=9000, epochs=4, batch_size=32, lr=3e-5, seed=13):
    random.seed(seed)
    torch.manual_seed(seed)
    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"Device: {device}")

    print("Generating synthetic dataset...")
    data = generate_dataset(n_examples=n_examples, seed=seed)
    split = int(len(data) * 0.9)
    train_data, val_data = data[:split], data[split:]
    print(f"Train: {len(train_data)}  Val: {len(val_data)}")

    tokenizer = build_tokenizer()
    train_loader = DataLoader(NLUDataset(train_data, tokenizer), batch_size=batch_size, shuffle=True)
    val_loader = DataLoader(NLUDataset(val_data, tokenizer), batch_size=batch_size)

    model = ChatbotNLUModel().to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=lr)
    bce = nn.BCEWithLogitsLoss()
    ce = nn.CrossEntropyLoss()
    ce_ner = nn.CrossEntropyLoss(ignore_index=-100)

    for epoch in range(1, epochs + 1):
        model.train()
        total_loss = 0.0
        for batch in train_loader:
            batch = {k: v.to(device) for k, v in batch.items()}
            optimizer.zero_grad()
            out = model(batch["input_ids"], batch["attention_mask"])
            loss = (
                bce(out["symptom_logits"], batch["symptom_labels"])
                + ce(out["cluster_logits"], batch["cluster_label"])
                + ce_ner(out["ner_logits"].view(-1, len(NER_TAGS)), batch["ner_labels"].view(-1))
            )
            loss.backward()
            optimizer.step()
            total_loss += loss.item()

        metrics = evaluate(model, val_loader, device)
        print(f"Epoch {epoch}/{epochs}  train_loss={total_loss / len(train_loader):.4f}  "
              f"val_symptom_bit_acc={metrics['symptom_bit_accuracy']:.4f}  "
              f"val_cluster_acc={metrics['cluster_accuracy']:.4f}  "
              f"val_ner_token_acc={metrics['ner_token_accuracy']:.4f}")

    os.makedirs(CHECKPOINT_DIR, exist_ok=True)
    model.to("cpu").save(CHECKPOINT_DIR)
    tokenizer.save_pretrained(CHECKPOINT_DIR)
    print(f"Saved checkpoint to {CHECKPOINT_DIR}")


if __name__ == "__main__":
    main()
