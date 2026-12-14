"""행정규칙 별지 가운데 본문 자료(요율표)만 별표처럼 읽는다(crawler#99). fixture 는 law.go.kr 실제 상세 응답이다."""
import copy
import json
import unittest
from pathlib import Path

from scripts.adrule.history_import import missing_form_tables
from scripts.core.annex_audit import absent_annexes
from scripts.core.annex_units import data_form_references, is_data_form_unit
from scripts.core.lawgokr_annex import adrule_annexes, law_annexes

RECORDS = json.loads((Path(__file__).parent / "fixtures" / "adrule_form_annexes.json").read_text(encoding="utf-8"))


def _unit(record):
    return record["AdmRulService"]["별표"]["별표단위"][0]


def _body(record):
    return record["AdmRulService"]["조문내용"]


class DataFormAnnexTest(unittest.TestCase):
    def test_rate_table_form_is_read_as_annex(self):
        for key, ext in (("rate_2026", "pdf"), ("rate_2015", "hwp")):
            with self.subTest(key):
                (annex,) = adrule_annexes(RECORDS[key])
                self.assertEqual(annex.article_number, "별표")
                self.assertTrue(annex.title.startswith("[별지] "))
                self.assertTrue(annex.file_name.endswith(f".{ext}"))
                self.assertTrue(annex.url.startswith("https://www.law.go.kr/"))

    def test_blank_forms_are_still_excluded(self):
        for key in ("accident_form", "pension_form"):
            with self.subTest(key):
                self.assertEqual(adrule_annexes(RECORDS[key]), [])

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

    def test_annex_units_keep_their_numbers(self):
        record = copy.deepcopy(RECORDS["rate_2026"])
        annex = {"별표구분": "별표", "별표번호": "0000", "별표제목": "진짜 별표", "별표내용": "글"}
        record["AdmRulService"]["별표"]["별표단위"] = [_unit(record), annex]
        rows = adrule_annexes(record)
        self.assertEqual([(a.article_number, a.title.split("]")[0]) for a in rows],
                         [("별표", "[별표"), ("별표-2", "[별지")])

    def test_law_forms_are_not_read(self):
        record = {"법령": {"별표": {"별표단위": [_unit(RECORDS["rate_2026"])]}}}
        self.assertEqual(law_annexes(record), [])

    def test_stored_row_is_not_missing_again(self):
        self.assertEqual(absent_annexes(adrule_annexes(RECORDS["rate_2026"]), {"별표"}), [])

    def test_history_import_finds_the_table_by_row_title(self):
        rows = [{"article_number": "1", "content": "요율은 별지와 같다."}]
        self.assertEqual(missing_form_tables(rows), ["별지"])
        rows.append({"article_number": "별표", "article_title": "[별지] 산재보험료율", "content": "| 업종 | 요율 |"})
        self.assertEqual(missing_form_tables(rows), [])


if __name__ == "__main__":
    unittest.main()
