"""행정규칙 별지 가운데 본문 자료(요율표)만 별표처럼 읽는다(crawler#99). fixture 는 law.go.kr 실제 상세 응답이다."""
import copy
import json
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.adrule.history_import import missing_form_tables
from scripts.core.annex_audit import (
    KINDS, PROJECTION, StoredDocument, absent_annexes, document_body, find_gaps, missing_count, repair_document, stored_documents,
)
from scripts.core.annex_units import data_form_references, has_fill_in, is_blank_form, is_data_form_unit, stored_body, table_has_values
from scripts.core.database.change_detector import ArticleDiffBuilder
from scripts.core.database.memory_db import MemoryDB
from scripts.core.flows.refresh_current_status_flow import comparable_articles
from scripts.core.lawgokr_annex import Annex, _form_verdict, adrule_annexes, annex_articles, collect_annex_articles, law_annexes
from scripts.core.run_report import start_run_report
from scripts.migrations import annex_reextract
from scripts.notify.daily_summary import annex_lines

RECORDS = json.loads((Path(__file__).parent / "fixtures" / "adrule_form_annexes.json").read_text(encoding="utf-8"))


def _unit(record):
    return record["AdmRulService"]["별표"]["별표단위"][0]


def _body(record):
    return record["AdmRulService"]["조문내용"]


def _annexes(record, body=None):
    return adrule_annexes(record, _body(record) if body is None else body)


def _with_units(*units, body="요율은 별지와 같다."):
    return {"AdmRulService": {"조문내용": body, "별표": {"별표단위": list(units)}}}


def _form(number="0000", title="요율표", text="| 업종 | 요율 |", **extra):
    return {"별표구분": "별지", "별표번호": number, "별표제목": title, "별표내용": text,
            "별표서식PDF파일링크": "/LSW/flDownload.do?flSeq=1", **extra}


def _parsed(text, status="complete"):
    return lambda data, name: {"structured_text": text, "extraction_status": status, "is_success": True}


class DataFormAnnexTest(unittest.TestCase):
    def test_rate_table_form_is_read_as_annex(self):
        for key, ext in (("rate_2026", "pdf"), ("rate_2015", "hwp")):
            with self.subTest(key):
                (annex,) = _annexes(RECORDS[key])
                self.assertEqual(annex.article_number, "별표-별지")
                self.assertTrue(annex.title.startswith("[별지] "))
                self.assertTrue(annex.file_name.endswith(f".{ext}"))
                self.assertTrue(annex.url.startswith("https://www.law.go.kr/"))

    def test_blank_forms_are_still_excluded(self):
        for key in ("accident_form", "pension_form"):
            with self.subTest(key):
                self.assertEqual(_annexes(RECORDS[key]), [])

    def test_form_blanks_block_even_when_body_says_same_as_the_form(self):
        record = copy.deepcopy(RECORDS["rate_2026"])
        _unit(record)["별표내용"] = [["[별지]", "신청인                    (서명 또는 인)"]]
        self.assertFalse(is_data_form_unit(_unit(record), _body(record), 1))

    def test_table_with_no_values_is_a_blank_form(self):
        # 리뷰 재현: 빈 보고 표(연번·사업장명 머리 칸만 있고 값 없음). 본문이 "별지와 같다"여도 자료가 아니다.
        unit = _unit(RECORDS["accident_form"])
        self.assertTrue(is_blank_form("\n".join(unit["별표내용"][0])))
        self.assertFalse(is_data_form_unit(unit, "사고 현황은 별지와 같다.", 1))
        self.assertEqual(_annexes(RECORDS["accident_form"], "사고 현황은 별지와 같다."), [])

    def test_rate_table_stays_data(self):
        unit = _unit(RECORDS["rate_2026"])
        self.assertFalse(is_blank_form("\n".join(unit["별표내용"][0])))
        self.assertTrue(is_data_form_unit(unit, _body(RECORDS["rate_2026"]), 1))

    def test_blank_and_filled_markdown_tables(self):
        head = "| 연번 | 사업장명 |\n| --- | --- |\n"
        for rows, blank in (("", True), ("|  |  |", True), ("| 1 |  |\n| 2 |  |", True), ("| 1 | 가나상사 |", False),
                            ("| 광업 | 35 |", False)):
            self.assertEqual(is_blank_form(head + rows), blank, rows)
        self.assertFalse(is_blank_form("표 없는 글"))

    def test_fill_in_words_are_standalone_tokens_within_a_line(self):
        for text in ("고용노동부장관 귀하", "○○ 귀  중", "귀\u3000하", "접수 번호", "(서명 또는 인)", "서명 또는 날인",
                     "신청인 ( 인 )", "20  년    월    일", "│귀하│"):
            with self.subTest(text):
                self.assertTrue(has_fill_in(text))
        for text in ("직장에 복귀하는 근로자", "귀중품 보관", "귀하의 사업장", "원인 규명 후 복귀\n하역업", "요율 귀\n중장비",
                     "서명 또는 인증", "접수번호를 부여", "(서명란 삭제)", "당해 년\n\n월\n\n일"):
            with self.subTest(text):
                self.assertFalse(has_fill_in(text))

    def test_heading_only_api_text_is_checked_on_file_text(self):
        record = _with_units(_form(title="사고 현황", text="[별지]\n사고 현황"))
        blank = "| 연번 | 사업장명 |\n| --- | --- |\n|  |  |"
        with patch("scripts.core.lawgokr_annex.requests.get"):
            self.assertEqual(annex_articles(_annexes(record), extract=_parsed(blank)), [])

    def test_readable_text_is_saved_with_partial_quality(self):
        head = "| 업종 | 요율 |\n| --- | --- |"
        cases = (("머리줄과 값 partial", _form(text=""), "partial", head + "\n| 광업 | 35 |"),
                 ("글만 failed", _form(text=""), "failed", "머리글만"))
        for name, unit, status, text in cases:
            with self.subTest(name):
                report = start_run_report("adrule")
                with patch("scripts.core.lawgokr_annex.requests.get"):
                    rows, failed = collect_annex_articles("adrule", _with_units(unit), Mock(), body="요율은 별지와 같다.",
                                                          extract=_parsed(text, status))
                self.assertEqual(([r["annex"]["pdf_extraction_status"] in {"partial", "failed"} for r in rows], failed),
                                 ([True], 0))
                self.assertEqual((report.annex_counts["partial"], report.annex_counts["form_rejected"]), (1, 0))

    def test_form_with_empty_text_is_skipped_without_failing_the_document(self):
        for text, status in (("", "complete"), ("<br>", "complete")):
            with self.subTest(f"{text!r} {status}"):
                report = start_run_report("adrule")
                with patch("scripts.core.lawgokr_annex.requests.get"):
                    rows, failed = collect_annex_articles("adrule", _with_units(_form(text="")), Mock(),
                                                          body="요율은 별지와 같다.", extract=_parsed(text, status))
                self.assertEqual((rows, failed, report.annex_counts["form_empty"]), ([], 0, 1))
        (line,) = annex_lines({"adrule": {"annex": dict(report.annex_counts)}})
        self.assertIn("내용 없이 뺀 별지 1", line)
        # 문서는 저장되고, 과거본 넣기는 '저장 실패'가 아니라 별지 표 누락 보류로 본다.
        self.assertEqual(missing_form_tables([{"article_number": "1", "content": "요율은 별지와 같다."}]), ["별지"])

    def test_extraction_failure_and_empty_annex_still_fail(self):
        annex = {"별표구분": "별표", "별표번호": "0001", "별표제목": "별표", "별표서식PDF파일링크": "/x"}
        failed_parse = lambda data, name: {"structured_text": "", "extraction_status": "failed", "is_success": False}
        for record, extract in ((_with_units(_form(text="")), failed_parse), (_with_units(annex), _parsed(""))):
            with patch("scripts.core.lawgokr_annex.requests.get"):
                rows, failed = collect_annex_articles("adrule", record, Mock(), body="요율은 별지와 같다.", extract=extract)
            self.assertEqual((rows, failed), ([], 1))

    def test_blank_file_table_is_replaced_by_the_api_table(self):
        # 2단 요율표 PDF 를 잘못 읽어 값 칸이 비어도 API 별표 글(선 그림 표)에 값이 있으면 그 글을 저장한다.
        api = _annexes(RECORDS["rate_2026"])[0].layout.strip()
        blank = "| 사업종류 | 요율 |\n| --- | --- |\n|  |  |"
        for status in ("complete", "partial"):
            with self.subTest(status), patch("scripts.core.lawgokr_annex.requests.get"):
                (row,) = annex_articles(_annexes(RECORDS["rate_2026"]), extract=_parsed(blank, status))
                self.assertEqual(row["content"], api)
                self.assertEqual((row["annex"]["pdf_extraction_status"], row["annex"]["source_file"]), ("api_text", ""))
                self.assertIn("석탄광업 및 채석업                        │185", row["content"])

    def test_empty_file_text_is_replaced_by_the_api_table(self):
        api = _annexes(RECORDS["rate_2026"])[0].layout.strip()
        for text, status in (("", "complete"), ("<br>", "complete"), ("", "partial"), ("", "failed")):
            with self.subTest(f"{text!r} {status}"):
                report = start_run_report("adrule")
                with patch("scripts.core.lawgokr_annex.requests.get"):
                    (row,) = annex_articles(_annexes(RECORDS["rate_2026"]), extract=_parsed(text, status))
                self.assertEqual((row["content"], row["annex"]["pdf_extraction_status"]), (api, "api_text"))
                self.assertEqual(report.annex_counts["form_empty"], 0)

    def test_form_verdict_table(self):
        data = "| 업종 | 요율 |\n| --- | --- |\n| 광업 | 35 |"
        blank = "| 업종 | 요율 |\n| --- | --- |\n|  |  |"
        api = Annex("별표-별지", "[별지] 요율", "u", "f.pdf", layout="광업 35")   # 줄 글(2021 모양)
        no_api = Annex("별표-별지", "[별지] 요율", "u", "f.pdf", layout="")
        blank_api = Annex("별표-별지", "[별지] 요율", "u", "f.pdf", layout=blank)  # 빈 서식인 API 글은 '없음'
        title_only = Annex("별표-별지1", "[별지 1] 산재 요율", "u", "f.pdf", layout="[별지 제1호]\n\n 산재요율 \n〔별지〕 산재 요율")
        table = (  # (파일 글, 상태, API 글 있음, API 글 없음)
            ("신청인 (서명 또는 인)", "complete", "rejected", "rejected"),
            ("신청인 (서명 또는 인)", "partial", "rejected", "rejected"),
            ("", "partial", "api", "failed"),
            ("", "failed", "api", "failed"),
            ("", "complete", "api", "empty"),
            (blank, "complete", "api", "rejected"),
            (blank, "partial", "api", "rejected"),
            (data, "complete", "file", "file"),
            (data, "partial", "file", "file"),
            ("표 없는 글", "complete", "file", "file"),
            ("표 없는 글", "failed", "file", "file"),
        )
        for content, status, with_api, without in table:
            with self.subTest(f"{content!r} {status}"):
                self.assertEqual([_form_verdict(a, content, status) for a in (api, no_api, blank_api, title_only)],
                                 [with_api, without, without, without])

    def test_blank_file_table_uses_plain_line_api_text(self):
        (annex,) = _annexes(RECORDS["rate_2021"])
        with patch("scripts.core.lawgokr_annex.requests.get"):
            (row,) = annex_articles([annex], extract=_parsed("| 업종 | 요율 |\n| --- | --- |\n|  |  |"))
        self.assertEqual((row["content"], row["annex"]["pdf_extraction_status"]), (annex.layout.strip(), "api_text"))

    def test_empty_file_text_is_replaced_by_plain_line_api_text(self):
        # 2021년 요율 고시의 API 글은 선 그림 표가 아닌 줄 글이다.
        (annex,) = _annexes(RECORDS["rate_2021"])
        self.assertIsNone(table_has_values(annex.layout))
        with patch("scripts.core.lawgokr_annex.requests.get"):
            (row,) = annex_articles([annex], extract=_parsed(""))
        self.assertEqual((row["content"], row["annex"]["pdf_extraction_status"]), (annex.layout.strip(), "api_text"))
        self.assertIn("석탄광업 및 채석업", row["content"])

    def test_partial_extraction_with_no_text_is_a_failure(self):
        # 일부만 읽어 글이 0 이면(스캔본) '내용 없음'이 아니라 다시 받을 추출 실패다.
        report = start_run_report("adrule")
        with patch("scripts.core.lawgokr_annex.requests.get"):
            rows, failed = collect_annex_articles("adrule", RECORDS["rate_2015"], Mock(),
                                                  body=_body(RECORDS["rate_2015"]), extract=_parsed("", "partial"))
        self.assertEqual((rows, failed, report.annex_counts["form_empty"]), ([], 1, 0))

    def test_reextract_reports_a_rejected_form_instead_of_crashing(self):
        db = MemoryDB()
        meta = {"is_active": True, "source_url": "https://x?admRulSeq=d"}
        db["adrule"].insert_many([
            {"_id": 1, "doc_id": "d", "article_number": "1", "content": "요율은 별지와 같다.", "metadata": meta},
            {"_id": 2, "doc_id": "d", "article_number": "별표-별지", "content": "\uf000",
             "metadata": {**meta, "is_annex": True}}])
        lines = []
        with patch("scripts.core.lawgokr_annex.requests.get"):
            totals = annex_reextract.run(
                db, annex_reextract.parse_args(["--extract", "--collections", "adrule"]),
                fetch=lambda *a: _with_units(_form(text="")), interval=0, out=lines.append,
                extract=_parsed("| 연번 |\n| --- |\n|  |"))
        self.assertEqual((totals["adrule"]["held"], totals["adrule"]["errors"]), (1, 0))
        self.assertIn("    ? 보류: 넣지 않음(빈 서식/내용 없음)", lines)

    def test_fill_in_form_is_dropped_even_when_partial(self):
        with patch("scripts.core.lawgokr_annex.requests.get"):
            self.assertEqual(annex_articles(_annexes(_with_units(_form(text=""))),
                                            extract=_parsed("신청인 (서명 또는 인)", "partial")), [])

    def test_rejected_form_is_counted_not_failed(self):
        report = start_run_report("adrule")
        with patch("scripts.core.lawgokr_annex.requests.get"):
            rows, failed = collect_annex_articles(
                "adrule", _with_units(_form(text="")), Mock(), body="요율은 별지와 같다.",
                extract=_parsed("| 업종 | 요율 |\n| --- | --- |\n|  |  |"))
        self.assertEqual((rows, failed, report.annex_counts["form_rejected"]), ([], 0, 1))
        (line,) = annex_lines({"adrule": {"annex": dict(report.annex_counts)}})
        self.assertIn("빈 서식으로 뺀 별지 1", line)

    def test_form_rows_are_not_new_against_a_version_without_them(self):
        body, annex = {"article_number": "1", "content": "a"}, {"article_number": "별표1", "content": "x"}
        form = {"article_number": "별표-별지", "content": "요율"}

        def changed(old, new):
            return [(d["article_number"], d["change_type"]) for d in ArticleDiffBuilder.build(old, new)]

        self.assertEqual(changed(*comparable_articles([body, annex], [body, annex, form])), [])  # 승격 경로
        self.assertEqual(changed([body], [body, form]), [])                                     # 시행 예정 경로
        self.assertEqual(changed([body], [body, annex, form]), [("별표1", "신설")])              # 진짜 별표는 그대로
        self.assertEqual(changed([body, form], [body, {**form, "content": "새 요율"}]), [("별표-별지", "개정")])
        self.assertEqual(changed([body, form], [body]), [])                                     # 새 판본에 별지 저장 실패
        self.assertEqual(changed([body, form], [body, annex]), [("별표1", "신설")])

    def test_form_or_deleted_title_is_excluded(self):
        for title in ("지급 신청서", "현황 통보 서식", "삭제 <2025. 1. 1.>"):
            unit = {**_unit(RECORDS["rate_2026"]), "별표제목": title}
            self.assertFalse(is_data_form_unit(unit, "요율은 별지와 같다.", 1), title)

    def test_only_the_referred_number_is_read(self):
        unit = {"별표구분": "별지", "별표번호": "0002", "별표제목": "요율표"}
        self.assertTrue(is_data_form_unit(unit, "요율은 별지 제2호와 같다.", 3))
        self.assertFalse(is_data_form_unit(unit, "요율은 별지 제1호와 같다.", 3))
        self.assertFalse(is_data_form_unit(unit, "요율은 별지와 같다.", 3))
        self.assertFalse(is_data_form_unit(unit, "별지 제2호 서식에 따라 제출한다.", 3))

    def test_references(self):
        self.assertEqual(data_form_references('"산재보험료율"은 별지와 같다.'), {""})
        for body in ("이 경우 사고사례 전파 서식은 별지와 같다.", "신청서는 [별지 1]과 같다.",
                     "통보양식은 별지 서식과 같다.", "별지와 같은 신청서를 낸다.", "별지 제3호서식에 따른다."):
            self.assertEqual(data_form_references(body), set(), body)

    def test_form_rows_keep_their_own_number_apart_from_annexes(self):
        annex = {"별표구분": "별표", "별표번호": "0001", "별표제목": "진짜 별표", "별표내용": "글"}
        record = _with_units(annex, _form("0001"), body="요율은 별지 제1호와 같다.")
        self.assertEqual([(a.article_number, a.title) for a in _annexes(record)],
                         [("별표1", "[별표 1] 진짜 별표"), ("별표-별지1", "[별지 1] 요율표")])

    def test_branch_numbers(self):
        self.assertEqual(data_form_references("요율은 별지 제1호의2와 같다."), {"1의2"})
        self.assertEqual(data_form_references("요율은 별지 1의2와 같다."), {"1의2"})
        record = _with_units(_form("0001"), _form("0001", 별표가지번호="02"), body="요율은 별지 제1호의2와 같다.")
        self.assertEqual([a.article_number for a in _annexes(record)], ["별표-별지1의2"])

    def test_form_subject_with_any_opening_bracket(self):
        for opening in "([<【〔「":
            self.assertEqual(data_form_references(f"통보 서식은 {opening}별지 1과 같다."), set(), opening)

    def test_deleted_forms_are_not_counted(self):
        record = _with_units(_form("0001"), _form("0002", title="삭제 <2025. 1. 1.>", text=""))
        self.assertEqual([a.article_number for a in _annexes(record)], ["별표-별지1"])

    def test_reference_is_read_from_the_stored_body_only(self):
        pointer = _with_units(_form(), body="자세한 내용은 상단의 첨부파일 버튼을 이용하십시오.")
        self.assertEqual([a.article_number for a in _annexes(pointer, "요율은 별지와 같다.")], ["별표-별지"])
        self.assertEqual(_annexes(_with_units(_form()), "첨부 원문 본문"), [])
        rows = [{"article_number": "1", "content": "본문"}, {"article_number": "별표", "content": "별지와 같다."}]
        self.assertEqual(stored_body(rows), "본문")
        self.assertEqual(missing_form_tables(rows), [])

    def test_collected_rows_use_the_stored_body(self):
        with patch("scripts.core.lawgokr_annex.requests.get"):
            rows, failed = collect_annex_articles("adrule", _with_units(_form(), body=""), Mock(),
                                                  extract=_parsed("| 업종 | 요율 |"), body="요율은 별지와 같다.")
        self.assertEqual(([r["article_number"] for r in rows], failed), (["별표-별지"], 0))

    def test_form_without_api_text_is_checked_on_file_text(self):
        record = _with_units(_form(text=""))
        for text, expected in (("| 업종 | 요율 |", 1), ("신청인        (서명 또는 인)", 0)):
            with self.subTest(text), patch("scripts.core.lawgokr_annex.requests.get"):
                self.assertEqual(len(annex_articles(_annexes(record), extract=_parsed(text))), expected)
    def test_form_without_file_or_text_is_not_saved(self):
        unit = _form(text="", 별표서식PDF파일링크="")
        self.assertEqual(_annexes(_with_units(unit)), [])

    def test_law_forms_are_not_read(self):
        record = {"법령": {"별표": {"별표단위": [_unit(RECORDS["rate_2026"])]}}}
        self.assertEqual(law_annexes(record), [])

    def test_audit_counts_annexes_without_form_rows(self):
        annex = {"별표구분": "별표", "별표번호": "0000", "별표제목": "진짜 별표", "별표내용": "글"}
        found = _annexes(_with_units(annex, _form()))
        self.assertEqual([a.article_number for a in absent_annexes(found, {"별표-별지"})], ["별표"])
        self.assertEqual([a.article_number for a in absent_annexes(found, {"별표"})], ["별표-별지"])
        self.assertEqual(absent_annexes(found, {"별표", "별표-별지"}), [])
        self.assertEqual(missing_count(Counter({"별표": 1}), {"별표-별지"}), 1)

    def test_daily_audit_does_not_fetch_form_rows(self):
        record = _with_units(_form(text=""))
        stored = StoredDocument("d", [{"article_number": "1", "metadata": {"source_url": "https://x?admRulSeq=d"}}])
        gaps, _, _ = find_gaps(KINDS["adrule"], [stored], {"d"}, None, lambda *a: record)
        self.assertEqual(gaps, [])
        self.assertTrue(repair_document(Mock(), KINDS["adrule"], stored, record).unmatched)

    def test_manual_fill_reads_body_on_demand_and_reports_rejected(self):
        db = MemoryDB()
        db["adrule"].insert_many([{"_id": 1, "doc_id": "d", "article_number": "1", "content": "요율은 별지와 같다.",
                                   "metadata": {"is_active": True}}])
        (stored,) = stored_documents(db["adrule"], {})
        self.assertNotIn("content", PROJECTION)  # 일일 대조는 본문을 읽지 않는다
        body = document_body(db["adrule"], KINDS["adrule"], "d")
        self.assertEqual(body, "요율은 별지와 같다.")
        repo = Mock()
        blank = "| 연번 | 사업장명 |\n| --- | --- |\n|  |  |"
        with patch("scripts.core.lawgokr_annex.requests.get"):
            result = repair_document(repo, KINDS["adrule"], stored, _with_units(_form(text="")),
                                     extract=_parsed(blank), body=body)
        self.assertEqual((result.rejected, result.filled, result.failures), (["별표-별지"], [], []))
        repo.upsert_with_change_detection.assert_not_called()

    def test_history_import_finds_the_table_by_row_number(self):
        rows = [{"article_number": "1", "content": "요율은 별지 제1호의2와 같다."}]
        self.assertEqual(missing_form_tables(rows), ["별지 1의2"])
        rows.append({"article_number": "별표-별지1의2", "content": "| 업종 | 요율 |"})
        self.assertEqual(missing_form_tables(rows), [])


if __name__ == "__main__":
    unittest.main()
