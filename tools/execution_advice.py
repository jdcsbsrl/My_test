"""Print read-only execution advice from a JSON result list or summary on stdin."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.auto_test.core.execution_advice import build_execution_advice_report  # noqa: E402


def main() -> int:
    try:
        document = json.load(sys.stdin)
        rows = document.get("current_scenario_results") if isinstance(document, dict) else document
        if not isinstance(rows, list):
            raise ValueError("Expected a result list or execution summary")
    except ValueError as error:
        print(f"Invalid advice input: {error}", file=sys.stderr)
        return 2
    report = build_execution_advice_report(rows)
    if any(report["input_counts"].values()):
        print(json.dumps({"advice_input_counts": report["input_counts"]}), file=sys.stderr)
    print(json.dumps(report["advice"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
