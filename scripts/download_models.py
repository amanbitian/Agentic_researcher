"""Fetch the three optional local models: pinned revisions, and only the files that are loaded.

    python scripts/download_models.py     about 5.3 GB into the Hugging Face cache, then prints the settings

Nothing runs this by itself. `bge-m3` ships only a PyTorch `.bin`; transformers loads it weights-only.
"""
from __future__ import annotations

import os
from pathlib import Path

SHARED = ["config.json", "special_tokens_map.json", "tokenizer.json", "tokenizer_config.json"]
MODELS = {
    "embedding_model": ("BAAI/bge-m3", "5617a9f61b028005a4858fdac845db406aefb181", [
        *SHARED, "1_Pooling/config.json", "config_sentence_transformers.json", "modules.json", "pytorch_model.bin",
        "sentence_bert_config.json", "sentencepiece.bpe.model"]),
    "reranker_model": ("BAAI/bge-reranker-v2-m3", "953dc6f6f85a1b2dbfca4c34a2796e7dde08d41e", [
        *SHARED, "model.safetensors", "sentencepiece.bpe.model"]),
    "nli_model": ("cross-encoder/nli-deberta-v3-base", "6c749ce3425cd33b46d187e45b92bbf96ee12ec7", [
        *SHARED, "added_tokens.json", "model.safetensors", "spm.model"]),
}


def main() -> None:
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    from huggingface_hub import snapshot_download

    lines = []
    for setting, (name, revision, files) in MODELS.items():
        folder = Path(snapshot_download(name, revision=revision, allow_patterns=files))
        missing = [f for f in files if not (folder / f).is_file()]
        if missing:
            raise SystemExit(f"{name}: missing {missing}")
        size = sum((folder / f).stat().st_size for f in files)
        print(f"{name}: {len(files)} files, {size / 1e9:.2f} GB")
        lines.append(f'{setting} = "{folder.as_posix()}"')
    print("\nAdd to agentic.toml:\n\n[retrieval]\nrerank = false\n" + "\n".join(lines))
    print("\nrerank = true switches the cross-encoder on; see docs/evaluation.md for what it measured here.")


if __name__ == "__main__":
    main()
