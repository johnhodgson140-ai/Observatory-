"""Stands in for FlareSense, so tests need no model. Its scores for the saved files are the real
model's own, from tests/fixtures/callisto/scores.json."""

import json
import sys
from pathlib import Path

SCORES = json.loads((Path(__file__).parent / "fixtures/callisto/scores.json").read_text("utf-8"))


def main(fault: str) -> None:
    jobs = [json.loads(line) for line in sys.stdin]
    if fault == "crash":
        print("something broke", file=sys.stderr)
        sys.exit(3)
    if fault == "nonsense":
        print("hello")
        return
    for job in jobs[1:] if fault == "one_missing" else jobs:
        if not Path(job["path"]).exists():
            sys.exit(4)
        if fault == "unreadable":
            print(json.dumps({"id": job["id"], "error": "the picture is blank"}))
        else:
            score = 7 if fault == "impossible" else SCORES[job["name"]]
            print(json.dumps({"id": job["id"], "score": score}))


if __name__ == "__main__":
    main(sys.argv[1])
