"""Bounded local cross-encoder. Only the explicit provisioning command may download."""
from functools import lru_cache
from hashlib import file_digest
from math import isfinite
from pathlib import Path
from threading import BoundedSemaphore

MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"
REVISION = "1427fd652930e4ba29e8149678df786c240d8825"
WEIGHTS_SHA256 = "5daeca2481a76b5976a2bdc32f0a78532b6716da4f8cd3ff59460ef8d2f359b4"
WINDOW = 12
RANK_WEIGHT = 0.65
_slot = BoundedSemaphore(1)


def provision():
    from huggingface_hub import snapshot_download
    folder = snapshot_download(MODEL, revision=REVISION, token=False, max_workers=3,
                               allow_patterns=["*.json", "model.safetensors", "sentencepiece.bpe.model"],
                               ignore_patterns=["*/*"])
    with (Path(folder) / "model.safetensors").open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != WEIGHTS_SHA256:
            raise ValueError("Invalid cross-encoder weights")


@lru_cache(maxsize=1)
def _load():
    from huggingface_hub import hf_hub_download
    from transformers import AutoModelForSequenceClassification, AutoTokenizer
    # A snapshot directory avoids cache metadata writes in the read-only Wiki sandbox.
    folder = Path(hf_hub_download(MODEL, "config.json", revision=REVISION, local_files_only=True)).parent
    options = dict(local_files_only=True, trust_remote_code=False)
    tokenizer = AutoTokenizer.from_pretrained(folder, **options)
    model = AutoModelForSequenceClassification.from_pretrained(folder, use_safetensors=True, **options)
    return tokenizer, model.eval()


def score(query, documents):
    if not 1 <= len(documents) <= WINDOW:
        raise ValueError("Invalid candidate window")
    if not _slot.acquire(timeout=2):
        raise TimeoutError("Reranker busy")
    try:
        import torch
        tokenizer, model = _load()
        scores = []
        with torch.inference_mode():
            for start in range(0, len(documents), 4):
                batch = documents[start:start+4]
                inputs = tokenizer([query[:1000]] * len(batch), [doc[:3000] for doc in batch],
                                   padding=True, truncation=True, max_length=256, return_tensors="pt")
                scores.extend(model(**inputs).logits.flatten().tolist())
        if len(scores) != len(documents) or not all(map(isfinite, scores)):
            raise ValueError("Invalid cross-encoder scores")
        return scores
    finally:
        _slot.release()


if __name__ == "__main__":
    provision()
    score("PING", ["Redis responds to PING with PONG."])
    print("Reranker ready", MODEL, REVISION)
