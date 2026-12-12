import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import unittest


EMAIL = re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.IGNORECASE)


def reject_constant(value):
    raise ValueError(f"Invalid JSON constant: {value}")


def audit(lines):
    seen = {}
    issues = []
    valid = 0
    for number, line in enumerate(lines, 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line, parse_constant=reject_constant)
        except ValueError:
            issues.append({"line": number, "kind": "invalid_json"})
            continue
        if (not isinstance(row, dict) or not isinstance(row.get("prompt"), str)
                or not isinstance(row.get("completion"), str)
                or ("split" in row and not isinstance(row["split"], str))):
            issues.append({"line": number, "kind": "schema"})
            continue
        valid += 1
        prompt = " ".join(row["prompt"].casefold().split())
        key = hashlib.sha256(prompt.encode("utf-8", errors="surrogatepass")).hexdigest()
        split = row.get("split", "").strip() or "unspecified"
        previous = seen.setdefault(key, {})
        if split in previous:
            issues.append({"line": number, "kind": "duplicate_prompt", "first_line": previous[split]})
        other_line = next((first for name, first in previous.items() if name != split), None)
        if other_line is not None:
            issues.append({"line": number, "kind": "split_leakage", "first_line": other_line})
        previous.setdefault(split, number)

        text = row["prompt"] + " " + row["completion"]
        if EMAIL.search(text):
            issues.append({"line": number, "kind": "possible_email", "detail": "value redacted"})
        if not prompt or not row["completion"].strip():
            issues.append({"line": number, "kind": "empty_text"})
        if len(text) > 50_000:
            issues.append({"line": number, "kind": "oversized_text", "characters": len(text)})

    return {
        "valid_rows": valid,
        "unique_prompts": len(seen),
        "issues": issues,
        "issue_counts": dict(sorted(Counter(issue["kind"] for issue in issues).items())),
        "method": "heuristic quality audit; not comprehensive PII detection",
    }


class Tests(unittest.TestCase):
    def test_leakage_and_redaction(self):
        rows = [
            json.dumps({"prompt": "Hello", "completion": "x", "split": "train"}),
            json.dumps({"prompt": " hello ", "completion": "demo@example.test", "split": "test"}),
            "broken",
        ]
        report = audit(iter(rows))
        kinds = [issue["kind"] for issue in report["issues"]]
        self.assertEqual(kinds, ["split_leakage", "possible_email", "invalid_json"])
        self.assertNotIn("demo@example.test", json.dumps(report))

    def test_reports_duplicate_and_leakage_independently(self):
        rows = [
            json.dumps({"prompt": "Straße", "completion": "x", "split": split})
            for split in ("train", "test", " test ")
        ]
        rows.append(json.dumps({"prompt": "STRASSE", "completion": "x", "split": "train"}))
        report = audit(row for row in rows)
        self.assertEqual(report["unique_prompts"], 1)
        self.assertEqual(report["issue_counts"], {"duplicate_prompt": 2, "split_leakage": 3})
        self.assertIn({"line": 3, "kind": "duplicate_prompt", "first_line": 2}, report["issues"])
        self.assertIn({"line": 4, "kind": "split_leakage", "first_line": 2}, report["issues"])

    def test_rejects_nonstandard_json_and_invalid_split(self):
        report = audit([
            '{"prompt":"a","completion":"b","score":NaN}',
            '{"prompt":"a","completion":"b","split":["train"]}',
            '\n',
            '{"prompt":"a","completion":"b"}',
        ])
        self.assertEqual(report["valid_rows"], 1)
        self.assertEqual(report["issue_counts"], {"invalid_json": 1, "schema": 1})


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Audit a local JSONL dataset")
    parser.add_argument("file", nargs="?")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    if args.self_test:
        unittest.main(argv=["audit"])
    elif args.file:
        try:
            with Path(args.file).open(encoding="utf-8-sig") as dataset:
                report = audit(dataset)
        except (OSError, UnicodeError) as error:
            parser.exit(2, f"Cannot read dataset: {error}\n")
        print(json.dumps(report, indent=2))
    else:
        parser.error("Supply dataset.jsonl")
