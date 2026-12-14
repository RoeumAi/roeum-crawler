"""행정규칙 별지 가운데 본문 자료(요율표)만 별표처럼 읽는다(crawler#99). fixture 는 law.go.kr 실제 상세 응답이다."""
import copy
import json
import unittest
from collections import Counter
from pathlib import Path
from unittest.mock import Mock, patch

from scripts.adrule.history_import import missing_form_tables
from scripts.core.annex_audit import absent_annexes, missing_count
from scripts.core.annex_units import data_form_references, is_data_form_unit, stored_body
from scripts.core.lawgokr_annex import adrule_annexes, annex_articles, collect_annex_articles, law_annexes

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


def _parsed(text):
    return lambda data, name: {"structured_text": text, "extraction_status": "complete", "is_success": True}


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
        # 파일 글이 없으면 예외라 저장하지 않는다(다음 실행이 다시 받는다).
        with patch("scripts.core.lawgokr_annex.requests.get"), self.assertRaises(ValueError):
            annex_articles(_annexes(record), extract=_parsed(""))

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

    def test_history_import_finds_the_table_by_row_number(self):
        rows = [{"article_number": "1", "content": "요율은 별지 제1호의2와 같다."}]
        self.assertEqual(missing_form_tables(rows), ["별지 1의2"])
        rows.append({"article_number": "별표-별지1의2", "content": "| 업종 | 요율 |"})
        self.assertEqual(missing_form_tables(rows), [])


if __name__ == "__main__":
    unittest.main()
