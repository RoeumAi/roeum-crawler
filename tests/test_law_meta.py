"""법령 대표 행 metadata(부칙·제개정이유·약칭·담당부서·조문 시행일·삭제 조문): 파서와 백필 도구."""
import unittest

from scripts.core.database.source_versioning import sha256_content
from scripts.core.lawgokr_annex import annexes_from_units, law_annexes, record_findings, skipped_annexes, unreadable_annexes
from scripts.core.run_report import start_run_report
from scripts.core.law_meta import (
    unreadable_meta_parts,
    law_document_meta, parse_article_effective_dates, parse_deleted_articles, parse_addenda, parse_forms, _lines,
)
from scripts.law.logic.scraper import _article_doc_builder
from scripts.migrations import law_meta_backfill as tool
from tests.fakes import FakeDB


def unit(number, text, kind="조문", branch=None, **extra):
    u = {"조문번호": number, "조문내용": text, "조문여부": kind, **extra}
    if branch:
        u["조문가지번호"] = branch
    return u


RECORD = {"법령": {
    "기본정보": {
        "법령명_한글": "근로기준법",
        "법령명약칭": "근기법",
        "연락부서": {"부서단위": [{"부서명": "근로기준정책과 - 임금", "부서연락처": "044-202-7548"},
                                  {"부서명": "여성고용정책과", "부서연락처": ""}]},
        "조문시행일자문자열": "20261208:제13조,제102조,제102조의2,제110조제1호20270101:제44조의4",
    },
    "부칙": {"부칙단위": [{"부칙키": "2007041108372", "부칙공포일자": "20070411",
                          "부칙내용": [["부칙 <제8372호,2007.4.11>", "제1조 (시행일) 이 법은 공포한 날부터 시행한다.  "]]},
                         {"부칙키": "x", "부칙공포일자": "20200101", "부칙내용": [[""]]}]},
    "제개정이유": {"제개정이유내용": [["[일부개정]", "◇ 개정이유", "  본문"]]},
    "조문": {"조문단위": [
        unit("1", "제1장 총칙", kind="전문"),
        unit("1", "제1조(목적) 이 법은 목적이다."),
        unit("35", "제35조 삭제 <2019.1.15>"),
        unit("102", "제102조 삭제 <2026.4.7>"),
        unit("102", "제102조의2  삭제  <2026.4.7>", branch="2"),
        unit("60", "", **{"항": [{"항번호": "③", "항내용": "③ 삭제 <2017.11.28>"}]}),
        unit("9", "제9조 삭제"),
        unit("5", "제5조(삭제된 것처럼 보이는 제목) 삭제 <2020.1.1>이 아니다"),
    ]},
}}


class ParserTest(unittest.TestCase):
    def test_fields(self):
        meta = law_document_meta(RECORD)
        self.assertEqual(meta["abbreviation"], "근기법")
        self.assertEqual(meta["contact_departments"],
                         [{"name": "근로기준정책과 - 임금", "phone": "044-202-7548"}, {"name": "여성고용정책과"}])
        self.assertEqual(meta["revision_reason"], "[일부개정]\n◇ 개정이유\n  본문")
        self.assertEqual(meta["addenda"], [{"key": "2007041108372", "promulgated_on": "2007-04-11",
                                            "text": "부칙 <제8372호,2007.4.11>\n제1조 (시행일) 이 법은 공포한 날부터 시행한다."}])
        self.assertEqual(meta["article_effective_dates"], [
            {"effective": "2026-12-08", "articles": ["제13조", "제102조", "제102조의2", "제110조제1호"]},
            {"effective": "2027-01-01", "articles": ["제44조의4"]}])

    def test_deleted_articles(self):
        self.assertEqual(law_document_meta(RECORD)["deleted_articles"], [
            {"article_number": "9", "deleted_on": None},
            {"article_number": "35", "deleted_on": "2019-01-15"},
            {"article_number": "102", "deleted_on": "2026-04-07", "effective": "2026-12-08"},
            {"article_number": "102.2", "deleted_on": "2026-04-07", "effective": "2026-12-08"},
        ])

    def test_empty_values_make_no_keys_but_deleted_list_stays(self):
        meta = law_document_meta({"법령": {"기본정보": {"법령명약칭": " "}, "조문": {"조문단위": [unit("1", "제1조(목적) 가")]}}})
        self.assertEqual(meta, {"deleted_articles": []})

    def test_singletons_not_lists(self):
        meta = law_document_meta({"법령": {"기본정보": {}, "조문": {"조문단위": unit("3", "제3조 삭제 <2001.2.3>")},
                                           "부칙": {"부칙단위": {"부칙키": "k", "부칙내용": "한 줄"}}}})
        self.assertEqual(meta["deleted_articles"], [{"article_number": "3", "deleted_on": "2001-02-03"}])
        self.assertEqual(meta["addenda"], [{"key": "k", "text": "한 줄"}])

    def test_no_law_body(self):
        for record in (None, {}, {"법령": "없음"}, {"Law": {}}):
            self.assertEqual(law_document_meta(record), {})

    def test_effective_string_garbage(self):
        self.assertEqual(parse_article_effective_dates(""), [])
        self.assertEqual(parse_article_effective_dates("제13조"), [])
        self.assertEqual(parse_article_effective_dates("2026120:제13조"), [])

    def test_lines_flatten(self):
        self.assertEqual(_lines([["a ", ["b"]], "", None, {"x": "c"}]), ["a", "b", "c"])


class DailyBuilderTest(unittest.TestCase):
    def test_only_first_row_gets_document_meta(self):
        doc = {"title": "t", "sub_title": "", "metadata": {"effective": "2026-01-01"}}
        build = _article_doc_builder(doc, "1", "L", None, {"abbreviation": "약"})
        article = {"article_number": "1", "article_number_numeric": 1.0, "article_title": "제1조(a)", "content": "c"}
        self.assertEqual(build(1, article, 2)["metadata"]["abbreviation"], "약")
        self.assertNotIn("abbreviation", build(2, article, 2)["metadata"])
        self.assertNotIn("abbreviation", _article_doc_builder(doc, "1", "L", None)(1, article, 1)["metadata"])


class SaveIntegrationTest(unittest.TestCase):
    """저장 경로(save_to_mongodb → save_articles)를 실제로 거쳐 대표 행에만 칸이 붙는지."""

    def test_first_article_row_only_gets_meta_and_annex_does_not(self):
        from unittest.mock import Mock, patch
        from scripts.law.logic import scraper as law_scraper
        repo = Mock()
        repo.collection.find_one.return_value = None
        repo.collection.find.return_value = []
        repo.upsert_with_change_detection.side_effect = lambda doc: (
            doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []})
        content = "[제1조(목적)]\n가\n\n[제2조(정의)]\n나"
        doc = {"doc_id": "law-1", "title": "테스트법", "sub_title": "", "content": content,
               "metadata": {"source_url": "https://example.invalid"}}
        annex = {"article_number": "별표1", "article_number_numeric": None, "article_title": "[별표 1] 기준",
                 "content": "| a |", "annex": {"source_file": "a.pdf", "pdf_extraction_status": "complete"}}
        record = {"법령": {"기본정보": {"법령ID": "L1", "법령명약칭": "테스트"},
                          "조문": {"조문단위": [unit("3", "제3조 삭제 <2001.2.3>")]}}}
        with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
             patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
             patch.object(law_scraper, "fetch_record", return_value=record), \
             patch.object(law_scraper, "collect_annex_articles", return_value=([annex], 0)):
            self.assertEqual(law_scraper.save_to_mongodb(doc), "new_version")
        saved = [c.args[0] for c in repo.upsert_with_change_detection.call_args_list]
        self.assertEqual([r["article_number"] for r in saved], ["1", "2", "별표1"])
        self.assertEqual([r["metadata"].get("abbreviation") for r in saved], ["테스트", None, None])
        self.assertEqual(saved[0]["metadata"]["deleted_articles"], [{"article_number": "3", "deleted_on": "2001-02-03"}])
        self.assertNotIn("deleted_articles", saved[1]["metadata"])

    def test_meta_parse_exception_saves_rows_and_only_warns(self):
        from unittest.mock import Mock, patch
        from scripts.law.logic import scraper as law_scraper
        repo = Mock()
        repo.collection.find_one.return_value = None
        repo.collection.find.return_value = []
        repo.upsert_with_change_detection.side_effect = lambda doc: (
            doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []})
        doc = {"doc_id": "law-1", "title": "t", "sub_title": "", "content": "[제1조(목적)]\n가",
               "metadata": {"source_url": "https://example.invalid"}}
        with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
             patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
             patch.object(law_scraper, "fetch_record", return_value={"법령": {}}), \
             patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")), \
             patch.object(law_scraper, "collect_annex_articles", return_value=([], 0)):
            report = start_run_report("law")
            self.assertNotEqual(law_scraper.save_to_mongodb(doc), "")
        repo.upsert_with_change_detection.assert_called_once()
        # 해석 예외는 다시 받아도 같다(C): 문서를 실패로 두지 않고 건수만 남긴다
        self.assertNotIn("law:doc:law-1", report.document_details)
        self.assertEqual(report.annex_counts["meta_exception"], 1)

    def test_unreadable_form_unit_fails_the_document(self):
        from unittest.mock import Mock, patch
        from scripts.law.logic import scraper as law_scraper
        repo = Mock()
        repo.collection.find_one.return_value = None
        repo.collection.find.return_value = []
        repo.upsert_with_change_detection.side_effect = lambda doc: (
            doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []})
        doc = {"doc_id": "law-1", "title": "t", "sub_title": "", "content": "[제1조(목적)]\n가",
               "metadata": {"source_url": "https://example.invalid"}}
        record = {"법령": {"별표": {"별표단위": [form("0001", "서식"), "깨짐"]}}}
        with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
             patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
             patch.object(law_scraper, "fetch_record", return_value=record), \
             patch.object(law_scraper, "collect_annex_articles", return_value=([], 0)):
            report = start_run_report("law")
            self.assertEqual(law_scraper.save_to_mongodb(doc), "")
        self.assertEqual(len(repo.upsert_with_change_detection.call_args.args[0]["metadata"]["forms"]), 1)
        self.assertIn("읽을 수 없는 원소 1개", report.document_details["law:doc:law-1"]["detail"])


def form(number, title, branch="00", kind="서식", **extra):
    return {"별표번호": number, "별표가지번호": branch, "별표구분": kind, "별표제목": title, **extra}


FORM_UNITS = [
    form("0001", "과태료의 부과기준", kind="별표", 별표내용="| 표 |"),
    form("0001", "신청서", 별표서식PDF파일링크="/LSW/flDownload.do?flSeq=1", 별표서식파일링크="/LSW/flDownload.do?flSeq=2",
         별표내용=[["■ 서식 글"]]),
    form("0003", "선임 등  보고서", branch="02", 별표서식파일링크="/LSW/flDownload.do?flSeq=3"),
    form("0004", "삭제 &lt;2017. 6. 28.&gt;"),
    form("0000", "번호 없는 서식"),
]


class FormsTest(unittest.TestCase):
    def test_every_form_unit_is_listed_and_annex_is_not(self):
        base = "https://www.law.go.kr/LSW/flDownload.do?flSeq="
        self.assertEqual(parse_forms(FORM_UNITS), [
            {"number": "1", "title": "신청서", "pdf_url": base + "1", "hwp_url": base + "2"},
            {"number": "3의2", "title": "선임 등 보고서", "hwp_url": base + "3"},
            {"number": "4", "title": "삭제 <2017. 6. 28.>", "deleted": True},
            {"title": "번호 없는 서식"},
        ])

    def test_single_unit_list_links_and_garbage(self):
        one = form("0001", "가", 별표서식PDF파일링크=["https://example.invalid/a", "/b"])
        self.assertEqual(parse_forms(one), [{"number": "1", "title": "가", "pdf_url": "https://example.invalid/a"}])
        for value in (None, "", {}, ["글"]):
            self.assertEqual(parse_forms(value), [])

    def test_deleted_only_when_whole_title_is_the_marker(self):
        for title in ("삭제 &lt;2017. 6. 28.&gt;", "삭  제 &lt;2017.6.28&gt;", "삭제&lt; 2017. 6. 28.&gt;", "삭제(2017.6.28)", "삭제"):
            self.assertTrue(parse_forms(form("0001", title))[0].get("deleted"), title)
        # 고용노동부 145개 법령 응답의 실제 삭제 자리 제목(2026-12-08). 전각 괄호·괄호 없는 날짜는 응답에서 보지 못한 대비
        for title in ("삭제 &lt;2010.12.22&gt;", "삭제&lt;2007.3.29&gt;", "삭제 &lt;2014.9.25.&gt;", "삭제 &lt; 2023. 6. 30.&gt;",
                      "삭제 〈2017. 6. 28.〉", "삭제 ＜2017. 6. 28.＞", "삭제（2017.6.28）", "삭제 2017. 6. 28.", "삭제 2017.6.28"):
            self.assertTrue(parse_forms(form("0001", title))[0].get("deleted"), title)
        for title in ("삭제 2017년 정비 신청서", "삭제 2017. 6. 28. 이전 신청서", "삭제신청서", "삭제 요청서", "삭제(개인정보) 신청서", "개인정보 삭제"):
            self.assertNotIn("deleted", parse_forms(form("0001", title))[0], title)

    def test_deleted_marker_survives_punctuation_and_dates(self):
        for title in ("삭제.", "삭제 [2017. 6. 28.]", "삭제 &lt;2017. 6. 28.&gt; &lt;2018. 1. 1.&gt;", "(삭제)",
                      "삭제 ［２０１７．６．２８．］", "삭제 &lt;'17. 6. 28.&gt;"):
            self.assertTrue(parse_forms(form("0001", title))[0].get("deleted"), title)

    def test_deleted_marker_followed_by_bracketed_notes(self):
        # 실제 응답의 꼴(2026-12-08 법령·행정규칙·연혁): '삭제', '<삭제>', '삭제 <날짜>', '삭제(날짜)'
        for title in ("<삭제>", "삭제(99.8.28)", "삭제 &lt;개정 2017.6.28&gt;", "삭제 &lt;2017. 6. 28. 제123호&gt;",
                      "삭제 〈개정 2017.6.28〉 &lt;2018.1.1&gt;", "삭제 [본조 삭제]"):
            self.assertTrue(parse_forms(form("0001", title))[0].get("deleted"), title)
        for title in ("삭제 요청서(근로자용)", "(개정) 삭제 신청서", "&lt;삭제&gt; 신청서"):
            self.assertNotIn("deleted", parse_forms(form("0001", title))[0], title)

    def test_annex_without_file_and_text_and_unreadable_attachment(self):
        empty = {"법령": {"별표": {"별표단위": [form("0003", "표", kind="별표")]}}}
        empty["법령"]["별표"]["별표단위"][0].pop("별표서식PDF파일링크", None)
        empty["법령"]["별표"]["별표단위"][0].pop("별표서식파일링크", None)
        # 법제처에 그렇게 올라간 자료는 다시 받아도 같다 — 실패(A)가 아니라 경고(C) 건수
        self.assertEqual(unreadable_annexes("law", empty), [])
        self.assertEqual(skipped_annexes("law", empty), {"no_source": 1})
        # 추출하지 않는 형식(zip·xlsx·jpg)의 별표 첨부는 실패가 아니라 건수. 같은 이름의 hwp 가 있으면 그것도 아니다
        files = {"첨부파일링크": ["x/a", "x/b", "x/c", "x/d", "x/e"],
                 "첨부파일명": ["[별표 1] 기준.zip", "고시 본문.zip", "[별표 2] 표.xlsx", "[별표 3] 그림.jpg", "[별표 3] 그림.hwp"]}
        record = {"AdmRulService": {"첨부파일": files}}
        self.assertEqual(unreadable_annexes("adrule", record), [])
        self.assertEqual(skipped_annexes("adrule", record), {"unsupported_format": 2})
        files = {"첨부파일링크": "http://x/a", "첨부파일명": ["[별표 1] 기준.hwp", "[별표 1] 기준.zip"]}
        mismatched = {"AdmRulService": {"첨부파일": files}}
        self.assertEqual(unreadable_annexes("adrule", mismatched), [])  # 법제처 자료 그대로라 실패가 아니라 경고 건수
        self.assertEqual(skipped_annexes("adrule", mismatched), {"attachment_mismatch": 1})

    def test_deleted_annex_slot_without_file_is_not_a_failure(self):
        units = [{"별표번호": "0001", "별표구분": "별표", "별표제목": "삭제 &lt;2020. 1. 1.&gt;"},
                 {"별표번호": "0002", "별표구분": "별표", "별표제목": "[별표 2] 삭제", "별표내용": [[""]]}]
        record = {"법령": {"별표": {"별표단위": units}}}
        self.assertEqual(unreadable_annexes("law", record), [])
        self.assertEqual(skipped_annexes("law", record), {"deleted_slot": 2})
        self.assertEqual(law_annexes(record), [])

    def test_deleted_form_title_with_label_prefix(self):
        for title in ("[별지 제3호서식] 삭제 <2017.6.28>", "별지 제3호의2서식 삭제", "<별지 1> 삭제", "별표 2. 삭제"):
            self.assertTrue(parse_forms(form("0001", title))[0].get("deleted"), title)
        for title in ("[별지 제3호서식] 삭제 신청서", "별지 삭제요청서"):
            self.assertNotIn("deleted", parse_forms(form("0001", title))[0], title)

    def test_addenda_given_as_a_list_is_read_not_failed(self):
        addenda = [{"부칙키": "1", "부칙공포일자": "20200101", "부칙내용": "부칙"}]
        record = {"법령": {"부칙": addenda}}
        self.assertEqual(unreadable_meta_parts(record), [])
        self.assertEqual([a["key"] for a in law_document_meta(record)["addenda"]], ["1"])
        self.assertEqual(unreadable_meta_parts({"법령": {"부칙": ["깨짐"]}}), ["부칙단위 중 읽을 수 없는 원소 1개"])
        self.assertEqual(unreadable_meta_parts({"법령": {"부칙": "깨짐"}}), ["부칙단위 중 읽을 수 없는 원소 1개"])

    def test_unreadable_elements_are_skipped_by_both_readers(self):
        units = ["깨짐", None, 3, form("0001", "표", kind="별표", 별표내용="| 표 |"),
                 form("0002", "서식", 별표서식PDF파일링크=[{"content": "/x"}, 5, "/LSW/a"])]
        self.assertEqual([a.article_number for a in annexes_from_units(units)], ["별표1"])
        record = {"법령": {"별표": {"별표단위": units}}}
        self.assertEqual(unreadable_annexes("law", record), ["별표단위 중 읽을 수 없는 원소 3개"])
        self.assertEqual(unreadable_meta_parts(record), [
            "별표단위 중 읽을 수 없는 원소 3개", "서식 0002 의 별표서식PDF파일링크 값을 읽을 수 없음"])
        self.assertEqual(parse_forms(units), [{"number": "2", "title": "서식", "pdf_url": "https://www.law.go.kr/LSW/a"}])
        for block in ("글", ["글"], None):  # 별표 덩어리 모양이 달라도 두 쪽 모두 없는 것으로 본다
            record = {"법령": {"별표": block}}
            self.assertEqual(law_annexes(record), [])
            self.assertNotIn("forms", law_document_meta(record))
            self.assertEqual(bool(unreadable_annexes("law", record)), block is not None)
            self.assertEqual(bool(unreadable_meta_parts(record)), block is not None)

    def test_unreadable_meta_blocks_and_missing_body(self):
        record = {"법령": {"부칙": {"부칙단위": ["깨짐"]}, "기본정보": {"연락부서": {"부서단위": [1]}}, "조문": "깨짐"}}
        self.assertEqual(len(unreadable_meta_parts(record)), 3)
        self.assertEqual(unreadable_meta_parts({"Law": {}}), [])  # 본체 없음은 부르는 쪽이 따로 센다
        self.assertEqual(unreadable_annexes("adrule", {"Law": {}}), [])  # 본체 없음은 다시 받아도 같다(C)
        self.assertEqual([f.reason for f in record_findings("adrule", {"Law": {}})], ["no_body"])
        self.assertEqual(unreadable_annexes("law", None), [])

    def test_every_non_annex_kind_is_a_form_and_annexes_get_the_rest(self):
        units = [form("0001", "서식", kind="서식 "), form("0000", "관계 서식집", kind="부록"), form("0002", "별지", kind="별지"),
                 form("0003", "별표", kind=" 별표 ", 별표내용="| 표 |"), form("0004", "구분 없음", kind="", 별표내용="| 표 |")]
        self.assertEqual([f["title"] for f in parse_forms(units)], ["서식", "관계 서식집", "별지"])
        self.assertEqual([a.article_number for a in annexes_from_units(units)], ["별표3", "별표4"])

    def test_first_non_empty_link_and_https(self):
        one = form("0001", "가", 별표서식PDF파일링크=["", "/LSW/a"], 별표서식파일링크="http://www.law.go.kr/LSW/b")
        self.assertEqual(parse_forms(one), [{"number": "1", "title": "가", "pdf_url": "https://www.law.go.kr/LSW/a",
                                             "hwp_url": "https://www.law.go.kr/LSW/b"}])

    def test_protocol_relative_and_scheme_less_links(self):
        one = form("0001", "가", 별표서식PDF파일링크="//www.law.go.kr/LSW/a", 별표서식파일링크="www.law.go.kr/LSW/b")
        self.assertEqual(parse_forms(one), [{"number": "1", "title": "가", "pdf_url": "https://www.law.go.kr/LSW/a",
                                             "hwp_url": "https://www.law.go.kr/LSW/b"}])

    def test_unicode_digit_number_is_ignored_not_raised(self):
        self.assertEqual(parse_forms(form("²", "가", branch="²")), [{"title": "가"}])

    def test_empty_unit_is_skipped_and_title_is_always_there(self):
        self.assertEqual(parse_forms([form("0000", " "), {"별표구분": "서식"}]), [])
        self.assertNotIn("forms", law_document_meta({"법령": {"별표": {"별표단위": [form("0000", "")]}}}))
        self.assertEqual(parse_forms([form("0002", ""), form("0000", "", 별표서식파일링크="/LSW/a")]),
                         [{"number": "2", "title": ""}, {"title": "", "hwp_url": "https://www.law.go.kr/LSW/a"}])

    def test_annex_rows_use_the_same_link_rule(self):
        for link, expected in (("//www.law.go.kr/LSW/a", "https://www.law.go.kr/LSW/a"),
                               ("www.law.go.kr/LSW/a", "https://www.law.go.kr/LSW/a"),
                               ("http://www.law.go.kr/LSW/a", "https://www.law.go.kr/LSW/a"),
                               (["", "/LSW/a"], "https://www.law.go.kr/LSW/a")):
            unit_ = form("0001", "표", kind="별표", 별표서식PDF파일링크=link)
            self.assertEqual(annexes_from_units(unit_)[0].url, expected, link)

    def test_parser_module_does_not_load_network_stack(self):
        import subprocess
        import sys
        code = ("import sys, scripts.core.law_meta; "
                "print([m for m in ('requests', 'scripts.core.lawgokr_annex') if m in sys.modules])")
        done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        self.assertEqual(done.stdout.strip(), "[]")

    def test_document_meta_has_forms_only_when_present(self):
        self.assertEqual(len(law_document_meta({"법령": {"별표": {"별표단위": FORM_UNITS}}})["forms"]), 4)
        self.assertNotIn("forms", law_document_meta({"법령": {"별표": {"별표단위": FORM_UNITS[:1]}}}))
        self.assertNotIn("forms", law_document_meta(RECORD))

    def test_forms_do_not_change_rows_or_content_hash(self):
        """서식이 있어도 저장 행의 수·본문·content_hash 는 같다(바뀌면 재임베딩된다)."""
        from unittest.mock import Mock, patch
        from scripts.law.logic import scraper as law_scraper

        def save(units):
            repo = Mock()
            repo.collection.find_one.return_value = None
            repo.collection.find.return_value = []
            repo.upsert_with_change_detection.side_effect = lambda doc: (
                doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []})
            doc = {"doc_id": "law-1", "title": "t", "sub_title": "", "content": "[제1조(목적)]\n가\n\n[제2조(정의)]\n나",
                   "metadata": {"source_url": "https://example.invalid"}}
            record = {"법령": {"기본정보": {"법령ID": "L1"}, "별표": {"별표단위": units}}}
            with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
                 patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
                 patch.object(law_scraper, "fetch_record", return_value=record):
                self.assertEqual(law_scraper.save_to_mongodb(doc), "new_version")
            return [c.args[0] for c in repo.upsert_with_change_detection.call_args_list]

        without, with_forms = save([]), save(FORM_UNITS[1:])
        self.assertEqual(len(with_forms[0]["metadata"].pop("forms")), 4)
        self.assertEqual([r["chunk_id"] for r in with_forms], [r["chunk_id"] for r in without])
        self.assertEqual([sha256_content(r["content"]) for r in with_forms],
                         [sha256_content(r["content"]) for r in without])
        self.assertEqual(with_forms, without)  # 대표 행의 forms 말고는 아무것도 다르지 않다


def law_row(_id, doc_id, number, index, **meta):
    return {"_id": _id, "doc_id": doc_id, "article_number": number, "content": "본문", "content_hash": "h",
            "metadata": {"is_active": True, "article_index": index, "updated_at": "2026-10-01",
                         "source_url": f"https://www.law.go.kr/lsInfoP.do?lsiSeq={doc_id.split('-')[0]}", **meta}}


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        self.db["law"].docs += [
            law_row(1, "285279-20261008", "별표1", 0), law_row(2, "285279-20261008", "2", 2),
            law_row(3, "285279-20261008", "1", 1),
            law_row(4, "285279-20261008", "1", 1, search_only=True),
            law_row(5, "111", "1", 0, is_active=False),
            law_row(6, "222", "1", 0),
        ]
        self.calls = []

        def fetch(target, mst):
            self.calls.append((target, mst))
            return RECORD if mst == "285279" else None
        self.fetch = fetch

    def run_tool(self, **kw):
        return tool.run(self.db, fetch=self.fetch, sleep=lambda s: None, out=lambda *a: None, **kw)

    def test_representative_is_first_article_row_not_annex(self):
        rows = [r for r in self.db["law"].docs if r["doc_id"] == "285279-20261008"]
        self.assertEqual(tool.representative(rows)["_id"], 3)

    def test_mst_from_url_then_doc_id(self):
        self.assertEqual(tool.law_mst("285279-20261008", "https://x/?lsiSeq=999"), "999")
        self.assertEqual(tool.law_mst("285279-20261008", None), "285279")
        self.assertIsNone(tool.law_mst("abc", None))

    def test_preview_writes_nothing_and_counts(self):
        before = [dict(r, metadata=dict(r["metadata"])) for r in self.db["law"].docs]
        stat = self.run_tool()
        self.assertEqual(self.db["law"].docs, before)
        self.assertEqual((stat["documents"], stat["to_write"], stat["fetch_failed"]), (2, 1, 1))
        self.assertEqual(sorted(self.calls), [("law", "222"), ("law", "285279")])  # 꺼진 문서·검색 조각은 부르지 않는다

    def test_apply_sets_only_meta_on_representative_and_is_idempotent(self):
        stat = self.run_tool(apply=True)
        self.assertEqual(stat["written"], 1)
        rep = self.db["law"].docs[2]
        self.assertEqual(rep["metadata"]["abbreviation"], "근기법")
        self.assertNotEqual(rep["metadata"]["updated_at"], "2026-10-01")
        self.assertEqual((rep["content"], rep["content_hash"]), ("본문", "h"))
        for other in (0, 1, 3, 4, 5):
            self.assertNotIn("abbreviation", self.db["law"].docs[other]["metadata"])
            self.assertEqual(self.db["law"].docs[other]["metadata"].get("updated_at"), "2026-10-01")
        stamp = rep["metadata"]["updated_at"]
        again = self.run_tool(apply=True)
        self.assertEqual((again["to_write"], again["unchanged"], again["written"]), (0, 1, 0))
        self.assertEqual(rep["metadata"]["updated_at"], stamp)

    def stale_rep(self):
        """원문에서 약칭·서식이 없어진 응답과, 옛 값이 남은 대표 행."""
        law = RECORD["법령"]
        record = {"법령": {**law, "기본정보": {**law["기본정보"], "법령명약칭": ""},
                          "별표": {"별표단위": FORM_UNITS[:1]}}}
        self.fetch = lambda target, mst: record if mst == "285279" else None
        rep = self.db["law"].docs[2]
        rep["metadata"].update(abbreviation="옛 약칭", forms=[{"title": "옛 서식"}])
        return rep

    def test_vanished_keys_are_kept_without_flag(self):
        rep = self.stale_rep()
        stat = self.run_tool(apply=True)
        self.assertEqual((stat["unset_keys"]["forms"], stat["unset_keys"]["abbreviation"]), (1, 1))
        self.assertEqual((rep["metadata"]["abbreviation"], rep["metadata"]["forms"]), ("옛 약칭", [{"title": "옛 서식"}]))
        again = self.run_tool(apply=True)
        self.assertEqual((again["to_write"], again["written"]), (0, 0))

    def test_flag_unsets_confirmed_keys_and_preview_does_not(self):
        rep = self.stale_rep()
        self.run_tool(unset_vanished=True)
        self.assertIn("forms", rep["metadata"])  # 미리 보기는 지우지 않는다
        self.run_tool(apply=True, unset_vanished=True)
        self.assertNotIn("forms", rep["metadata"])
        self.assertNotIn("abbreviation", rep["metadata"])
        self.assertEqual((rep["content"], rep["content_hash"]), ("본문", "h"))

    def test_only_vanished_key_is_still_a_change(self):
        rep = self.stale_rep()
        self.run_tool(apply=True)
        rep["metadata"]["updated_at"] = "2026-10-01"
        stat = self.run_tool(apply=True, unset_vanished=True)
        self.assertEqual((stat["to_write"], stat["written"]), (1, 1))
        self.assertNotEqual(rep["metadata"]["updated_at"], "2026-10-01")

    def test_partial_response_unsets_nothing_even_with_flag(self):
        """조문·별표·부칙 덩어리가 빠졌거나 껍데기만 온 응답은 저장 칸을 지우거나 비우지 않는다."""
        stored = {"deleted_articles": [{"article_number": "35"}], "forms": [{"title": "서식"}],
                  "addenda": [{"text": "부칙"}], "revision_reason": "이유", "abbreviation": "근기법",
                  "contact_departments": [{"name": "과"}], "article_effective_dates": [{"effective": "2027-01-01"}]}
        shells = {"조문": {}, "별표": {}, "부칙": {}, "제개정이유": {}}
        for law in ({"기본정보": {}}, {"기본정보": {}, **shells},
                    {"기본정보": {"법령ID": "1"}, "별표": {"별표단위": [{}]}}):
            rep = self.db["law"].docs[2]
            rep["metadata"].update(stored)
            self.fetch = lambda target, mst, law=law: {"법령": law}
            stat = self.run_tool(apply=True, unset_vanished=True, doc_ids={"285279-20261008"})
            self.assertEqual({k: rep["metadata"].get(k) for k in stored}, stored, law)
            self.assertEqual((stat["written"], sum(stat["unset_keys"].values())), (0, 0))

    def test_response_with_no_values_still_unsets_confirmed_keys(self):
        rep = self.db["law"].docs[2]
        rep["metadata"].update(abbreviation="옛 약칭", forms=[{"title": "옛"}])
        self.fetch = lambda target, mst: {"법령": {"기본정보": {"법령명_한글": "법", "법령명약칭": ""},
                                                  "별표": {"별표단위": [form("0001", "표", kind="별표")]}}}
        lines = []
        stat = tool.run(self.db, apply=True, unset_vanished=True, doc_ids={"285279-20261008"},
                        fetch=self.fetch, sleep=lambda s: None, out=lines.append)
        self.assertEqual((stat["no_body"], stat["written"]), (0, 1))
        self.assertNotIn("forms", rep["metadata"])
        self.assertNotIn("abbreviation", rep["metadata"])
        sample = next(line for line in lines if "[표본]" in line)
        self.assertIn("새 칸: 없음 · 지울 칸: abbreviation, forms", sample)

    def test_unreadable_element_keeps_forms(self):
        rep = self.stale_rep()
        self.fetch("law", "285279")["법령"]["별표"] = {"별표단위": [form("0001", "표", kind="별표"), "깨짐"]}
        self.run_tool(apply=True, unset_vanished=True)
        self.assertIn("forms", rep["metadata"])

    def test_blank_kind_counts_as_annex_for_unset(self):
        rep = self.stale_rep()
        record = self.fetch("law", "285279")
        record["법령"]["별표"] = {"별표단위": [form("0001", "표", kind="")]}
        self.run_tool(apply=True, unset_vanished=True)
        self.assertNotIn("forms", rep["metadata"])

    def test_missing_annex_block_keeps_forms(self):
        rep = self.db["law"].docs[2]
        rep["metadata"]["forms"] = [{"title": "서식"}]
        stat = self.run_tool(apply=True, unset_vanished=True)  # RECORD 에는 별표 덩어리가 없다
        self.assertEqual(rep["metadata"]["forms"], [{"title": "서식"}])
        self.assertEqual((stat["kept_keys"]["forms"], stat["unset_keys"]["forms"]), (1, 0))

    def test_unset_lines_are_capped(self):
        from unittest.mock import patch
        self.stale_rep()
        self.db["law"].docs.append(law_row(7, "100", "1", 0, forms=[{"title": "옛"}]))
        record = self.fetch("law", "285279")
        lines = []
        with patch.object(tool, "UNSET_LINES", 1):
            stat = tool.run(self.db, fetch=lambda t, m: record, sleep=lambda s: None, out=lines.append)
        self.assertEqual(sum("지울 칸" in line for line in lines), 1)
        self.assertEqual(stat["unset_keys"]["forms"], 2)

    def test_one_broken_document_does_not_stop_the_rest(self):
        from unittest.mock import patch
        from scripts.core import law_meta
        real = law_meta.law_document_meta

        def parse(record):
            if record == "깨짐":
                raise ValueError("깨진 응답")
            return real(record)
        self.db["law"].docs.append(law_row(7, "100", "1", 0))  # 정렬상 285279 보다 앞
        self.fetch = lambda target, mst: "깨짐" if mst == "100" else RECORD if mst == "285279" else None
        with patch.object(law_meta, "law_document_meta", parse):
            stat = self.run_tool(apply=True)
        self.assertEqual((stat["meta_exception"], stat["parse_failed"], stat["written"]), (1, 0, 1))

    def test_one_failed_write_does_not_stop_the_rest(self):
        self.db["law"].docs.append(law_row(7, "100", "1", 0))
        self.fetch = lambda target, mst: RECORD if mst in ("100", "285279") else None
        self.db["law"].fail_update = lambda update, filter_: filter_.get("_id") == 7
        stat = self.run_tool(apply=True)
        self.assertEqual((stat["write_failed"], stat["written"]), (1, 1))

    def test_doc_id_filter(self):
        self.run_tool(doc_ids={"222"})
        self.assertEqual(self.calls, [("law", "222")])


class BackfillExitCodeTest(unittest.TestCase):
    def test_every_unfilled_document_makes_exit_1(self):
        from unittest.mock import patch
        for key in ("", *tool.FAILURE_KEYS):
            stat = {name: int(name == key) for name in tool.FAILURE_KEYS}
            with patch.object(tool, "run", return_value=stat), \
                 patch("scripts.core.database.mongo_client.get_mongo_db"):
                self.assertEqual(tool.main([]), int(bool(key)), key)


if __name__ == "__main__":
    unittest.main()
