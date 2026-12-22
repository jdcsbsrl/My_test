"""Print offline stability metrics from a JSON array or JSONL of attempt records."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.auto_test.core.execution_metrics import summarize_execution_metrics  # noqa: E402


def main() -> int:
    try:
        text = sys.stdin.read()
        try:
            rows = json.loads(text)
        except json.JSONDecodeError:
            rows = [json.loads(line) for line in text.splitlines() if line.strip()]
        else:
            if isinstance(rows, dict) and {"run_id", "scenario_id", "attempt"} <= rows.keys():
                rows = [rows]
        if not isinstance(rows, list):
            raise ValueError("Expected attempt records")
        result = summarize_execution_metrics(rows)
    except (ValueError, TypeError) as error:
        print(f"Invalid metrics input: {error}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
