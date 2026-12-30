"""Say which known type each question means. Reads and writes JSON; no network.

    echo '["How soon can you join?"]' | python predict.py MODEL_FOLDER
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import onnxruntime
from tokenizers import Tokenizer


class Matcher:
    def __init__(self, folder: Path):
        self.kinds = json.loads((folder / "kinds.json").read_text(encoding="utf-8"))
        self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
        self.tokenizer.enable_truncation(96)
        self.tokenizer.enable_padding()
        options = onnxruntime.SessionOptions()
        options.intra_op_num_threads = 2
        self.session = onnxruntime.InferenceSession(
            str(folder / "model.onnx"), options, providers=["CPUExecutionProvider"]
        )

    def __call__(self, questions: list[str]) -> list[list[tuple[str, float]]]:
        found = []
        for start in range(0, len(questions), 16):
            tokens = self.tokenizer.encode_batch(questions[start:start + 16])
            scores = self.session.run(None, {
                "input_ids": np.array([item.ids for item in tokens]),
                "attention_mask": np.array([item.attention_mask for item in tokens]),
            })[0]
            chances = np.exp(scores - scores.max(axis=1, keepdims=True))
            chances /= chances.sum(axis=1, keepdims=True)
            found += [
                [(self.kinds[place], round(float(row[place]), 4))
                 for place in np.argsort(-row)[:3]]
                for row in chances
            ]
        return found


if __name__ == "__main__":
    json.dump(Matcher(Path(sys.argv[1]))(json.load(sys.stdin)), sys.stdout)
