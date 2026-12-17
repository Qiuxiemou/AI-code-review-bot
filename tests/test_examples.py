"""Small counterexamples adapted from reviewed snippets. No upstream test runs."""

import pytest
from io_data import added_lines, rows


@pytest.fixture(scope="module")
def code():
    return {
        r["id"]: {
            (i, n): s.strip()
            for i, f in enumerate(r["files"])
            for _, n, s in added_lines([f])
        }
        for r in rows()
        if r["id"] in {"Q003", "Q068", "Q018", "Q025"}
    }


def test_limit_at_four_hundred_thousand(code):
    assert "lastCount >=" in code["Q003"][0, 125]
    assert "expected: 800000" in code["Q003"][2, 207]
    assert min(400000 * 1.2, 400000 + 75000) == 475000


def test_drag_across_two_neighbours(code):
    def move(start, end):
        items = list("ABC")
        items.insert(end, items.pop(start))
        return "".join(items)

    assert code["Q068"][4, 142] == "moveItem(newIndex, oldIndex);"
    assert move(2, 0) == "CAB" and move(0, 2) == "BCA"


def test_sequence_regression(code):
    assert "Equal(0, firstDescriptor.Sequence)" in code["Q018"][2, 140]
    assert "Equal(0, secondDescriptor.Sequence)" in code["Q018"][2, 144]


def test_invitation_states(code):
    assert code["Q025"][3, 588] == "accepted: true,"
    states = [{"accepted": False}]
    assert any(not v["accepted"] for v in states)
    assert not any(v["accepted"] for v in states)
