"""Train the question matcher from questions.tsv and measure it on test.tsv.

Run through setup.sh. Uses only the processor, a fixed seed and pinned files, so
the same computer gives the same model.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import random
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
import torch
from onnxruntime.quantization import quantize_dynamic
from predict import Matcher
from transformers import AutoModel, AutoTokenizer

HERE = Path(__file__).resolve().parent
BASE = "https://huggingface.co/BAAI/bge-small-en-v1.5/resolve/5c38ec7c405ec4b44b94cc5a9bb96e735b38267a/"
FILES = {
    "config.json": "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750",
    "tokenizer.json": "d241a60d5e8f04cc1b2b3e9ef7a4921b27bf526d9f6050ab90f9267a1f9e5c66",
    "model.safetensors": "3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad",
}
SEED, LENGTH, BATCH = 20261230, 96, 32


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while block := source.read(1 << 20):
            digest.update(block)
    return digest.hexdigest()


def base_model(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    for name, digest in FILES.items():
        if not digest:
            raise SystemExit(f"{name} has no pinned sha256.")
        path = folder / name
        if not path.exists():
            part = folder / f"{name}.part"
            try:
                with urllib.request.urlopen(BASE + name, timeout=60) as source:
                    with part.open("wb") as target:
                        while block := source.read(1 << 20):
                            target.write(block)
                if _sha256(part) != digest:
                    raise SystemExit(f"{name} is not the expected file. Run again.")
                part.replace(path)
            finally:
                part.unlink(missing_ok=True)
        elif _sha256(path) != digest:
            path.unlink()
            raise SystemExit(f"{name} is not the expected file. Run again.")
    return folder


def rows(path: Path) -> list[tuple[str, str]]:
    lines = path.read_text(encoding="utf-8").splitlines()
    return [tuple(line.split("\t")[:2]) for line in lines if line]


class Classifier(torch.nn.Module):
    def __init__(self, base: Path, count: int):
        super().__init__()
        self.encoder = AutoModel.from_pretrained(
            base, add_pooling_layer=False, attn_implementation="sdpa"
        )
        self.drop = torch.nn.Dropout(0.1)
        self.head = torch.nn.Linear(self.encoder.config.hidden_size, count)

    def forward(self, input_ids, attention_mask):
        state = self.encoder(input_ids=input_ids, attention_mask=attention_mask)
        return self.head(self.drop(state.last_hidden_state[:, 0]))


def batches(data) -> list:
    """Shuffled batches of similar length: much less padding, so much faster."""
    order, found = random.sample(data, len(data)), []
    for start in range(0, len(order), BATCH * 10):
        near = sorted(order[start:start + BATCH * 10], key=lambda row: len(row[1]))
        found += [near[at:at + BATCH] for at in range(0, len(near), BATCH)]
    return random.sample(found, len(found))


def train(data, kinds, base: Path, epochs: int) -> Classifier:
    random.seed(SEED)
    torch.manual_seed(SEED)
    torch.use_deterministic_algorithms(True)
    tokenizer = AutoTokenizer.from_pretrained(base)
    model = Classifier(base, len(kinds))
    counts = np.array([sum(kind == name for kind, _ in data) for name in kinds])
    weights = torch.tensor((counts.max() / np.maximum(counts, 1)) ** 0.5).float()
    loss_of = torch.nn.CrossEntropyLoss(weight=weights, label_smoothing=0.1)
    optimizer = torch.optim.AdamW([
        {"params": model.encoder.parameters(), "lr": 5e-5},
        {"params": model.head.parameters(), "lr": 1e-3},
    ], weight_decay=0.01)
    steps = epochs * -(-len(data) // BATCH)
    schedule = torch.optim.lr_scheduler.LambdaLR(
        optimizer, lambda step: min((step + 1) / (steps * 0.1), 1 - step / steps)
    )
    model.train()
    for epoch in range(epochs):
        total = 0.0
        for batch in batches(data):
            tokens = tokenizer(
                [text for _, text in batch], padding=True, truncation=True,
                max_length=LENGTH, return_tensors="pt",
            )
            loss = loss_of(
                model(tokens["input_ids"], tokens["attention_mask"]),
                torch.tensor([kinds.index(kind) for kind, _ in batch]),
            )
            optimizer.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
            optimizer.step()
            schedule.step()
            total += loss.item() * len(batch)
        print(f"round {epoch + 1}/{epochs}: loss {total / len(data):.3f}", flush=True)
    return model.eval()


def save(model: Classifier, kinds, base: Path, output: Path) -> None:
    output.mkdir(parents=True, exist_ok=True)
    ids = torch.ones((2, 8), dtype=torch.long)
    with tempfile.TemporaryDirectory(dir=output) as folder:
        full = Path(folder) / "full.onnx"
        torch.onnx.export(
            model, (ids, ids), full, dynamo=False, opset_version=17,
            input_names=["input_ids", "attention_mask"], output_names=["scores"],
            dynamic_axes={
                "input_ids": {0: "n", 1: "length"},
                "attention_mask": {0: "n", 1: "length"}, "scores": {0: "n"},
            },
        )
        quantize_dynamic(full, output / "model.onnx")
    (output / "tokenizer.json").write_bytes((base / "tokenizer.json").read_bytes())
    (output / "kinds.json").write_text(json.dumps(kinds), encoding="utf-8")


def measure(output: Path, test) -> dict:
    """`a|b` in the test file means that both types are right."""
    found = Matcher(output)([text for _, text in test])
    known = [(want.split("|"), got) for (want, _), got in zip(test, found)
             if want != "none"]
    other = [got for (want, _), got in zip(test, found) if want == "none"]
    wrong = sum(got[0][0] not in ("none", *want) for want, got in known)
    return {
        "known": len(known),
        "right first": sum(got[0][0] in want for want, got in known),
        "right in three": sum(
            any(kind in want for kind, _ in got) for want, got in known
        ),
        "wrong suggestion": wrong,
        "other": len(other),
        "wrong suggestion for other": sum(got[0][0] != "none" for got in other),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--base", type=Path, required=True, help="Download folder")
    parser.add_argument("--data", type=Path, default=HERE / "questions.tsv")
    parser.add_argument("--test", type=Path, default=HERE / "test.tsv")
    parser.add_argument("--rounds", type=int, default=5)
    args = parser.parse_args()
    torch.set_num_threads(4)
    kinds = list(json.loads((HERE / "types.json").read_text(encoding="utf-8")))
    base = base_model(args.base)
    model = train(rows(args.data), kinds, base, args.rounds)
    save(model, kinds, base, args.output)
    report = measure(args.output, rows(args.test))
    digest = hashlib.sha256((args.output / "model.onnx").read_bytes()).hexdigest()
    print(json.dumps({**report, "sha256": digest}, indent=1))


if __name__ == "__main__":
    main()
