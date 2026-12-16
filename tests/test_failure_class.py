"""분류 표(failure_class.REASONS) — 문서 표와 같은지, 코드가 쓰는 사유 코드가 모두 표에 있는지."""
import re
from pathlib import Path

import pytest

from scripts.core.failure_class import REASONS, classify, details, is_empty, outcome, Finding

ROOT = Path(__file__).resolve().parents[1]


def test_doc_table_matches_reasons():
    text = (ROOT / "docs/failure-classification.md").read_text()
    section = text[text.index("\n## 사유 코드\n"):]
    rows = re.findall(r"^\| `(\w+)` \| ([ABC]) \| (.+) \|$", section, re.M)
    assert {code: (cls, desc) for code, cls, desc in rows} == {k: (c, d) for k, (c, d) in REASONS.items()}


def test_every_reason_code_used_in_source_is_in_the_table():
    used = set()
    for path in (ROOT / "scripts").rglob("*.py"):
        used |= set(re.findall(r'Finding\("(\w+)"', path.read_text()))
        used |= set(re.findall(r'outcome\("(\w+)"\)', path.read_text()))
    assert used and used <= set(REASONS)


def test_outcomes_per_class():
    assert {outcome(k) for k, (c, _) in REASONS.items() if c == "A"} == {"fail"}
    assert {outcome(k) for k, (c, _) in REASONS.items() if c == "B"} == {"skip"}
    assert {outcome(k) for k, (c, _) in REASONS.items() if c == "C"} == {"warn"}


def test_unknown_reason_is_an_error():
    with pytest.raises(KeyError):
        classify("made_up")


def test_details_defaults_to_failures_only():
    found = [Finding("unit_unreadable", "a"), Finding("meta_shape", "b")]
    assert details(found) == ["a"] and details(found, "warn") == ["b"] and details(found, "fail", "warn") == ["a", "b"]


@pytest.mark.parametrize("value, empty", [(None, True), ("", True), (" \n", True), ({}, True), ([], True), ((), True),
                                          (0, False), (False, False), ("x", False), ([None], False), ({"a": 1}, False)])
def test_is_empty(value, empty):
    assert is_empty(value) is empty
