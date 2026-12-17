"""Use the same read-only pipeline as the worker, including same-SHA CI."""

import sys

from worker.publish_review import run_ai_review


def main():
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python -m worker.test_llm_review PR_NUMBER")
    return run_ai_review(int(sys.argv[1]), publish=False)


if __name__ == "__main__":
    main()
