"""수집·정비 도구의 실패 삼킴 정리(#94) — 옮긴 지적 8건과 분류표(A 읽기 실패·B 정상 생략·C 경고)."""
from unittest.mock import Mock

import pytest

from scripts.core import annex_audit, law_history as lh
from scripts.core.annex_units import unreadable_annex_parts
from scripts.core.law_meta import law_document_meta, unreadable_meta_parts
from scripts.core.lawgokr_annex import (
    adrule_annexes, adrule_attachment_files, collect_annex_articles, skipped_annexes, unreadable_annexes,
)
from scripts.core.run_report import start_run_report


def hist_row(ef, mst="1", code="연혁", law_id="L"):
    return {"법령ID": law_id, "시행일자": ef, "법령일련번호": mst, "현행연혁코드": code, "공포일자": "20200101"}


# 지적 1 — 어차피 빠질 행은 못 읽은 행으로 세지 않는다
def test_unreadable_history_rows_are_counted_after_history_and_since_year_filters():
    rows = [hist_row("", code="현행"), hist_row("깨짐", code="시행예정"),     # 현행·시행예정(일일 수집 몫)
            hist_row("2010", mst=""),                                        # 기준 연도 이전(꼬리가 깨져도)
            hist_row("20200101", mst="")]                                    # 남은 연혁 행인데 일련번호가 없다
    versions, stats = lh.plan_versions(rows, "L", 2015)
    assert versions == []
    assert (stats["not_history"], stats["before_since"], stats["unreadable_rows"]) == (2, 1, 1)


# 지적 3 — 모양을 보지 않아 칸이 말없이 빠지던 것
@pytest.mark.parametrize("law, label", [
    ({"제개정이유": "글", "기본정보": {}}, "제개정이유 칸을 읽을 수 없음"),
    ({"제개정이유": ["글"]}, "제개정이유 칸을 읽을 수 없음"),
    ({"기본정보": "글"}, "기본정보 칸을 읽을 수 없음"),
    ({"기본정보": {"조문시행일자문자열": ["20260101:제1조"]}}, "조문시행일자문자열 값을 읽을 수 없음"),
    ({"기본정보": {"법령명약칭": {"a": 1}}}, "법령명약칭 값을 읽을 수 없음"),
])
def test_wrong_shaped_meta_blocks_are_reported(law, label):
    assert label in unreadable_meta_parts({"법령": law})


def test_well_shaped_meta_blocks_are_not_reported():
    law = {"제개정이유": {"제개정이유내용": "글"}, "기본정보": {"법령명약칭": "약칭", "조문시행일자문자열": ""}}
    assert unreadable_meta_parts({"법령": law}) == []
    assert unreadable_meta_parts({"법령": {"제개정이유": "", "기본정보": {}}}) == []


# 지적 4 — 행정규칙 첨부파일이 객체가 아니어도 저장 전체가 끝나지 않는다
@pytest.mark.parametrize("files", ["글", ["a.pdf"], 3])
def test_non_object_attachment_block_is_a_read_failure_not_an_exception(files):
    record = {"AdmRulService": {"첨부파일": files}}
    assert adrule_attachment_files(record, lambda stem: True) == {}
    assert adrule_annexes(record, "") == []
    assert unreadable_annexes("adrule", record) == ["첨부파일 칸을 읽을 수 없음"]
    assert skipped_annexes("adrule", record) == {}
    report = start_run_report("adrule")
    rows, failed = collect_annex_articles("adrule", record, Mock(), doc_id="9", title="고시")
    assert (rows, failed) == ([], 1)
    assert "9" in "".join(report.document_details)


def test_attachment_block_is_not_checked_when_units_are_readable():
    record = {"AdmRulService": {"별표": {"별표단위": [{"별표번호": "0001", "별표내용": "| 표 |"}]}, "첨부파일": "글"}}
    assert unreadable_annexes("adrule", record) == []


# 지적 5 — 법제처에 그렇게 올라간 자료는 날마다 실패로 남지 않는다(C 경고)
def test_source_less_annex_and_mismatched_attachments_are_warnings_not_failures():
    law = {"법령": {"별표": {"별표단위": [{"별표번호": "0001", "별표구분": "별표", "별표제목": "파일도 본문도 없음"}]}}}
    assert unreadable_annexes("law", law) == []
    assert skipped_annexes("law", law) == {"no_source": 1}
    adrule = {"AdmRulService": {"첨부파일": {"첨부파일링크": "http://x/a", "첨부파일명": ["[별표 1] 기준.hwp", "[별표 2] 표.hwp"]}}}
    assert unreadable_annexes("adrule", adrule) == []
    assert skipped_annexes("adrule", adrule)["attachment_mismatch"] == 1
    report = start_run_report("law")
    rows, failed = collect_annex_articles("law", law, Mock(), doc_id="1", title="법")
    assert (rows, failed) == ([], 0)
    assert report.annex_counts["no_source"] == 1 and not report.document_details


def test_deleted_slot_is_counted_separately_from_source_less_annex():
    units = [{"별표번호": "0001", "별표구분": "별표", "별표제목": "삭제 <2020. 1. 1.>"},
             {"별표번호": "0002", "별표구분": "별표", "별표제목": "[별표 2] 표"}]
    assert skipped_annexes("law", {"법령": {"별표": {"별표단위": units}}}) == {"deleted_slot": 1, "no_source": 1}


# 지적 6 — 연혁은 별표 파일을 받지 않으므로 파일 링크 값은 검사하지 않는다
def test_history_does_not_check_annex_link_values():
    unit = {"별표번호": "0001", "별표구분": "별표", "별표제목": "표", "별표내용": "| 표 |", "별표서식PDF파일링크": {"a": 1}}
    record = {"법령": {"조문": {"조문단위": []}, "별표": {"별표단위": [unit]}}}
    assert unreadable_annexes("law", record) == ["별표 0001 의 별표서식PDF파일링크 값을 읽을 수 없음"]  # 수집은 파일을 받는다
    assert lh.unreadable_version_parts(record) == []                                              # 연혁은 받지 않는다
    assert unreadable_annex_parts(record["법령"], links=False) == []


def test_history_still_checks_form_link_values_because_it_stores_them():
    form = {"별표번호": "0001", "별표구분": "서식", "별표제목": "서식", "별표서식PDF파일링크": {"a": 1}}
    record = {"법령": {"별표": {"별표단위": [form]}}}
    assert unreadable_meta_parts(record) == ["서식 0001 의 별표서식PDF파일링크 값을 읽을 수 없음"]


def test_history_counts_unreadable_elements_for_the_stored_row_comparison():
    law = {"조문": {"조문단위": [{"조문번호": "1"}, "깨짐", {"항": ["깨짐"]}]}}
    problems, count = lh.version_unreadable({"법령": law})
    assert count == 2 and problems == ["조문·항·호·목 중 읽을 수 없는 원소 2개"]
    assert lh.version_unreadable({"법령": {"조문": "깨짐"}}) == (["조문 칸을 읽을 수 없음"], 1)


# 지적 7 — 모든 행에 문서 번호가 없어 목록 실패로 올릴 때는 행 건수를 함께 세지 않는다
def test_all_rows_without_document_number_fail_the_list_without_row_counts():
    report = start_run_report("law")
    with pytest.raises(RuntimeError, match="문서 번호가 없음"):
        annex_audit.listed_annexes([{"별표번호": "000100", "별표종류": "별표"}] * 3)
    assert report.annex_counts["list_row_unreadable"] == 0


def test_some_rows_without_document_number_are_counted_once_each():
    report = start_run_report("law")
    listed = annex_audit.listed_annexes([{"별표번호": "000100", "별표종류": "별표"},
                                         {"별표번호": "000100", "별표종류": "별표", "관련법령일련번호": "1"}])
    assert list(listed) == ["1"] and report.annex_counts["list_row_unreadable"] == 1


# 기존 메타 칸 — 조문단위가 없는 응답이 deleted_articles 를 빈 목록으로 덮지 않는다
def test_response_without_article_units_does_not_overwrite_deleted_articles():
    assert "deleted_articles" not in law_document_meta({"법령": {"조문": {}}})
    assert "deleted_articles" not in law_document_meta({"법령": {"조문": {"조문단위": None}}})
    assert law_document_meta({"법령": {"조문": {"조문단위": [{"조문여부": "조문", "조문내용": "제1조(목적) 가"}]}}})[
        "deleted_articles"] == []
