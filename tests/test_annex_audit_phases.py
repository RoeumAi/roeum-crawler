"""annex_audit 단계 함수·annex_compare 단위 시험(정리 전후 동작 고정)."""
from collections import Counter
from unittest.mock import patch

from scripts.core import annex_audit
from scripts.core.annex_audit import FillOutcome, ListOutcome
from scripts.core.annex_compare import same_annex_text
from scripts.core.run_report import start_run_report


def test_same_annex_text_ignores_table_syntax_only():
    assert same_annex_text("| 구분 | 금액 |\n|---|---|\n| 가 | 500 |", "구분 금액\n가 500", one_side_restored=False)
    assert not same_annex_text("금액 500", "금액 600", one_side_restored=False)


def test_same_annex_text_reordered_needs_restored_flag():
    assert not same_annex_text("가 나", "나 가", one_side_restored=False)
    assert same_annex_text("가 나", "나 가", one_side_restored=True)


def test_listed_annexes_counts_both_seq_fields_and_skips_forms():
    rows = [
        {"관련법령일련번호": "11", "별표번호": "000100", "별표종류": "별표"},
        {"관련법령일련번호": "11", "별표번호": "000100", "별표종류": "별표"},
        {"관련행정규칙일련번호": "22", "별표번호": "000200"},
        {"관련법령일련번호": "11", "별표번호": "000300", "별표종류": "서식"},
        {"별표번호": "000400"},
    ]
    assert annex_audit.listed_annexes(rows) == {"11": Counter({"별표1": 2}), "22": Counter({"별표2": 1})}


def test_list_outcome_incomplete_name():
    assert ListOutcome(listed={}).incomplete == ""
    assert ListOutcome(listed={}, has_page_errors=True).incomplete == "list_unknown"
    assert ListOutcome(listed={}, has_page_errors=True, cut_short=True).incomplete == "unchecked"


def test_list_phase_records_total_failure_once():
    report = start_run_report("annex_audit")
    kind = annex_audit.KINDS["law"]
    with patch.object(annex_audit, "fetch_listed_annexes", side_effect=RuntimeError("boom")):
        outcome = annex_audit.list_phase(kind, None, 0, lambda: False)
    assert outcome.listed is None and len(outcome.failed) == 1 and not outcome.has_page_errors
    assert report.annex_counts["check_failed"] == 1


def test_list_phase_page_errors_reported_after_success():
    report = start_run_report("annex_audit")
    kind = annex_audit.KINDS["law"]

    def fake(kind, get, pause_seconds, on_page_error, should_stop):
        on_page_error("1492000", 2, ValueError("x"))
        return {"1": Counter()}

    with patch.object(annex_audit, "fetch_listed_annexes", side_effect=fake):
        outcome = annex_audit.list_phase(kind, None, 0, lambda: False)
    assert outcome.listed == {"1": Counter()} and outcome.has_page_errors and len(outcome.failed) == 1
    assert report.annex_counts["list_page_failed"] == 1


def test_list_phase_stop_listing_latches_cut_short():
    kind = annex_audit.KINDS["law"]
    calls = iter([False, True, False])

    def fake(kind, get, pause_seconds, on_page_error, should_stop):
        assert not should_stop()
        assert should_stop()
        assert should_stop()   # 한 번 멈추면 계속 멈춤
        return {}

    with patch.object(annex_audit, "fetch_listed_annexes", side_effect=fake):
        outcome = annex_audit.list_phase(kind, None, 0, lambda: next(calls))
    assert outcome.cut_short and outcome.incomplete == "unchecked"


def test_make_out_of_time_by_clock_and_stop_at():
    now = [0.0]
    with patch.object(annex_audit, "time_budget_exhausted", return_value=False):
        out = annex_audit.make_out_of_time(lambda: now[0], 10.0, None)
        assert not out()
        now[0] = 10.0
        assert out()
        far = annex_audit.make_out_of_time(lambda: 0.0, 10.0, 0.0)
        assert far()   # stop_at 이 이미 지남


def test_note_fill_totals_records_counts():
    report = start_run_report("annex_audit")
    annex_audit.note_fill_totals(FillOutcome(missing=5, missing_documents=3, deferred=1, partly_deferred=1,
                                             capped=2), 30)
    assert report.annex_counts["missing"] == 5 and report.annex_counts["missing_documents"] == 3
    assert report.annex_counts["deferred_documents"] == 2 and report.annex_counts["unmatched_capped"] == 2


def test_note_unreadable_counts_and_titles():
    report = start_run_report("annex_audit")
    failed = annex_audit.note_unreadable(["a", "b"], {"a": "가법"})
    assert len(failed) == 2 and report.annex_counts["upcoming_unreadable"] == 2
