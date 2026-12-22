"""Read a candidate JSON document from stdin and print a registration preflight."""

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.auto_test.core.candidate_admission import assess_candidate  # noqa: E402


def main() -> int:
    try:
        result = assess_candidate(json.load(sys.stdin))
    except (ValueError, TypeError, OSError) as exc:
        print(f"Invalid candidate: {exc}", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["ready_for_registration_review"] else 2


if __name__ == "__main__":
    sys.stdin.reconfigure(encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    raise SystemExit(main())
