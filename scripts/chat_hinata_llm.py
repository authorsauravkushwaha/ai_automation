"""Generate from an experimental local Hugging Face checkpoint; no tool execution."""
from __future__ import annotations

import argparse
import os
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", type=Path, required=True)
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--max-new-tokens", type=int, default=64)
    args = parser.parse_args()
    if not args.model.is_dir():
        parser.error("--model must be an existing local checkpoint directory")
    if not 1 <= args.max_new_tokens <= 1024:
        parser.error("--max-new-tokens must be 1..1024")
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    import torch
    from train_hinata_llm import format_prompt
    from transformers import AutoModelForCausalLM, AutoTokenizer

    tokenizer = AutoTokenizer.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    model = AutoModelForCausalLM.from_pretrained(args.model, local_files_only=True, trust_remote_code=False)
    inputs = tokenizer(format_prompt(args.prompt), return_tensors="pt", add_special_tokens=False)
    context = getattr(model.config, "max_position_embeddings", 2048)
    if inputs.input_ids.shape[1] + args.max_new_tokens > context:
        parser.error("prompt plus generated tokens exceeds model context")
    model.eval()
    with torch.no_grad():
        result = model.generate(**inputs, max_new_tokens=args.max_new_tokens, do_sample=False,
                                pad_token_id=tokenizer.eos_token_id)
    print(tokenizer.decode(result[0, inputs.input_ids.shape[1]:], skip_special_tokens=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
