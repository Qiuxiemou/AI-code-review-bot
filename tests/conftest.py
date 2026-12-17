import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "bench"), str(ROOT), str(ROOT / "source")]

import pytest


@pytest.fixture(autouse=True)
def clear_config(monkeypatch):
    for key in (
        "REVIEW_CONTEXT_FILES",
        "REVIEW_POLICY_JSON",
        "GEMINI_API_KEY",
        "GEMINI_MODEL",
    ):
        monkeypatch.delenv(key, raising=False)
