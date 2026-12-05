"""Training-data safety tests run without optional ML dependencies."""
import json
import tempfile
import unittest
from pathlib import Path

from scripts.train_hinata_llm import encode_example, load_examples, validate_datasets


class TokenizerStub:
    eos_token_id = 0

    def encode(self, text, **kwargs):
        return [ord(c) for c in text]


class LlmTrainingTests(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "samples.jsonl"
            path.write_text(text, encoding="utf-8")
            return load_examples(path)

    def test_valid_jsonl(self):
        row = {"prompt": "Hello", "response": "Hi"}
        self.assertEqual(self.load(json.dumps(row)), [row])

    def test_empty_rejected(self):
        with self.assertRaises(ValueError):
            self.load("\n")

    def test_invalid_fields_rejected(self):
        for row in [{"prompt": "hi"}, {"prompt": "hi", "response": 3},
                    {"prompt": " ", "response": "hi"},
                    {"prompt": "hi", "response": "hi", "private": "secret"}]:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.load(json.dumps(row))

    def test_prompt_leakage_rejected(self):
        with self.assertRaises(ValueError):
            validate_datasets([{"prompt": "Hello"}], [{"prompt": " hello "}])

    def test_disjoint_prompts_allowed(self):
        validate_datasets([{"prompt": "Hello"}], [{"prompt": "Bye"}])

    def test_only_response_is_supervised(self):
        result = encode_example(TokenizerStub(), {"prompt": "Hi", "response": "Yes"}, 128)
        self.assertEqual(result["labels"][-4:], [89, 101, 115, 0])
        self.assertTrue(all(x == -100 for x in result["labels"][:-4]))
        self.assertEqual(len(result["labels"]), len(result["input_ids"]))

    def test_no_silent_truncation(self):
        with self.assertRaises(ValueError):
            encode_example(TokenizerStub(), {"prompt": "Long prompt", "response": "Yes"}, 5)
