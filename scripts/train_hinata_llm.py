"""Offline supervised fine-tuning or random-initialized HINATA language-model training.

No chat logs are collected. Supply licensed, consented JSONL data explicitly.
Run with --help; optional dependencies: pip install -e '.[training]'.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
from pathlib import Path
from typing import Any


def load_examples(path: Path) -> list[dict[str, str]]:
    if path.stat().st_size > 100 * 1024 * 1024:
        raise ValueError("Dataset exceeds the 100 MiB in-memory training limit")
    examples = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        row = json.loads(line)
        if not isinstance(row, dict) or set(row) != {"prompt", "response"}:
            raise ValueError(f"Line {number}: expected exactly prompt and response")
        if any(not isinstance(row[key], str) or not row[key].strip() for key in row):
            raise ValueError(f"Line {number}: prompt and response must be nonempty strings")
        if any(len(row[key]) > 100_000 for key in row):
            raise ValueError(f"Line {number}: field too long")
        examples.append(row)
    if not examples:
        raise ValueError("Dataset is empty")
    return examples


def format_prompt(prompt: str) -> str:
    return f"User: {prompt}\nHINATA: "


def validate_datasets(train: list[dict], validation: list[dict]) -> None:
    # Prompt-level overlap catches the same task even when the response differs.
    prompts = {row["prompt"].strip().casefold() for row in train}
    if any(row["prompt"].strip().casefold() in prompts for row in validation):
        raise ValueError("Training and validation prompts overlap; provide a held-out set")


def encode_example(tokenizer, row: dict, context: int) -> dict:
    prefix = tokenizer.encode(format_prompt(row["prompt"]), add_special_tokens=False)
    answer = tokenizer.encode(row["response"], add_special_tokens=False) + [tokenizer.eos_token_id]
    if len(prefix) + len(answer) > context:
        raise ValueError("Example exceeds context; shorten it rather than silently truncating the answer")
    if not prefix or len(answer) < 2:
        raise ValueError("Example must contain prompt and response tokens")
    return {"input_ids": prefix + answer, "labels": [-100] * len(prefix) + answer}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", required=True, choices=["finetune", "scratch"])
    parser.add_argument("--train", type=Path, required=True)
    parser.add_argument("--validation", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--base-model", type=Path, help="Existing local Hugging Face causal-LM directory; not GGUF")
    parser.add_argument("--data-license", required=True, help="Dataset license/permission statement, recorded in manifest")
    parser.add_argument("--base-license", help="Required attribution/license for fine-tuning")
    parser.add_argument("--steps", type=int, default=100)
    parser.add_argument("--context", type=int, default=256)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--learning-rate", type=float, default=0.0001)
    args = parser.parse_args()
    if not 1 <= args.steps <= 1_000_000 or not 32 <= args.context <= 4096:
        parser.error("steps must be 1..1000000 and context 32..4096")
    if not 0 < args.learning_rate <= 0.1:
        parser.error("learning rate must be >0 and <=0.1")
    if args.mode == "finetune" and (not args.base_model or not args.base_license):
        parser.error("fine-tuning requires --base-model and --base-license")
    if args.mode == "scratch" and args.base_model:
        parser.error("scratch mode cannot load base weights")
    if args.output.exists():
        parser.error("output already exists; choose a fresh directory to protect checkpoints")
    train, validation = load_examples(args.train), load_examples(args.validation)
    validate_datasets(train, validation)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    from transformers import AutoModelForCausalLM, AutoTokenizer, GPT2Config, GPT2LMHeadModel

    random.seed(args.seed)
    torch.manual_seed(args.seed)
    model: Any
    if args.mode == "finetune":
        tokenizer = AutoTokenizer.from_pretrained(args.base_model, local_files_only=True, trust_remote_code=False)
        model = AutoModelForCausalLM.from_pretrained(args.base_model, local_files_only=True, trust_remote_code=False)
    else:
        from tokenizers import Tokenizer, decoders, models, pre_tokenizers, trainers
        from transformers import PreTrainedTokenizerFast

        backend = Tokenizer(models.BPE(unk_token="<unk>"))
        backend.pre_tokenizer = pre_tokenizers.ByteLevel(add_prefix_space=False)
        backend.decoder = decoders.ByteLevel()
        backend.train_from_iterator(
            (format_prompt(row["prompt"]) + row["response"] for row in train),
            trainers.BpeTrainer(vocab_size=1024, special_tokens=["<unk>", "<eos>", "<pad>"],
                                initial_alphabet=pre_tokenizers.ByteLevel.alphabet()),
        )
        tokenizer = PreTrainedTokenizerFast(tokenizer_object=backend, unk_token="<unk>",
                                           eos_token="<eos>", pad_token="<pad>")
        model = GPT2LMHeadModel(GPT2Config(
            vocab_size=len(tokenizer), n_positions=args.context, n_ctx=args.context,
            n_embd=128, n_layer=4, n_head=4, eos_token_id=tokenizer.eos_token_id,
            bos_token_id=tokenizer.eos_token_id, pad_token_id=tokenizer.pad_token_id,
        ))
    if tokenizer.eos_token_id is None:
        raise ValueError("Tokenizer must define an EOS token")
    limit = getattr(model.config, "max_position_embeddings", args.context)
    if args.context > limit:
        raise ValueError(f"Requested context exceeds model limit {limit}")
    encoded = [encode_example(tokenizer, row, args.context) for row in train]
    held_out = [encode_example(tokenizer, row, args.context) for row in validation]
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model.to(device)
    optimizer = torch.optim.AdamW(model.parameters(), lr=args.learning_rate)

    def loss_for(row):
        return model(**{key: torch.tensor([value], device=device) for key, value in row.items()}).loss

    def evaluate():
        model.eval()
        with torch.no_grad():
            value = sum(float(loss_for(row)) for row in held_out) / len(held_out)
        return value

    before = evaluate()
    losses = []
    model.train()
    for step in range(args.steps):
        optimizer.zero_grad(set_to_none=True)
        loss = loss_for(random.choice(encoded))
        if not torch.isfinite(loss):
            raise ValueError("Non-finite loss; no checkpoint promoted")
        loss.backward()
        torch.nn.utils.clip_grad_norm_(model.parameters(), 1.0)
        optimizer.step()
        losses.append(float(loss.detach()))
        if step == 0 or (step + 1) % 10 == 0:
            print(json.dumps({"step": step + 1, "train_loss": losses[-1]}), flush=True)
    after = evaluate()
    if not all(map(math.isfinite, [before, after])):
        raise ValueError("Non-finite validation loss; no checkpoint saved")
    args.output.mkdir(parents=True, exist_ok=False)
    model.save_pretrained(args.output, safe_serialization=True)
    tokenizer.save_pretrained(args.output)
    manifest = {
        "schema": "hinata.training/v1", "mode": args.mode,
        "initialization": "random" if args.mode == "scratch" else "pretrained-local",
        "base_model": str(args.base_model) if args.base_model else None,
        "base_license": args.base_license, "data_license": args.data_license,
        "datasets": {name: {"sha256": hashlib.sha256(path.read_bytes()).hexdigest(), "rows": count}
                     for name, path, count in [("train", args.train, len(train)),
                                               ("validation", args.validation, len(validation))]},
        "seed": args.seed, "steps": args.steps, "context": args.context,
        "learning_rate": args.learning_rate, "parameters": model.num_parameters(),
        "torch": torch.__version__, "device": str(device),
        "validation_loss_before": before, "validation_loss_after": after,
        "last_train_loss": losses[-1], "prompt_format": "User: {prompt}\\nHINATA: ",
        "status": "experimental; not approved for assistant deployment",
    }
    (args.output / "training_manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
