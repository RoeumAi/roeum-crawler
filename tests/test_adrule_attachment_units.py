"""행정규칙의 `붙임`·`별첨` 별표 단위를 별표처럼 저장한다. fixture 는 law.go.kr 상세 응답의 2문서 4단위(별표내용은 앞 3줄)."""
import json
import unittest
from collections import Counter
from dataclasses import replace
from pathlib import Path
from unittest import mock

from scripts.adrule.logic.attachment_body import notice_files
from scripts.core.annex_audit import (
    KINDS,
    StoredDocument,
    absent_annexes,
    missing_count,
    repair_document,
)
from scripts.core.annex_units import (
    is_form_annex_number,
    is_unlisted_annex_number,
    stored_body,
)
from scripts.core.database.change_detector import ArticleDiffBuilder
from scripts.core.lawgokr_annex import adrule_annexes, annex_articles, law_annexes
from scripts.utils.document_extraction import EmptyDocumentText

RECORDS = json.loads((Path(__file__).parent / "fixtures" / "adrule_attachment_units.json").read_text(encoding="utf-8"))
SUBCONTRACT, ZEB = "2100000231384", "2100000229118"


def parsed(data, name):
    # 작성 빈칸 말이 섞여도 붙임·별첨은 빈 서식 판정을 하지 않는다
    return {"structured_text": "가이드라인 본문\n작성 예시: (서명 또는 인)", "extraction_status": "complete",
            "is_success": True}


class AttachmentUnitTest(unittest.TestCase):
    def test_observed_four_units(self):
        annexes = adrule_annexes(RECORDS[SUBCONTRACT], "") + adrule_annexes(RECORDS[ZEB], "")
        self.assertEqual([(a.article_number, a.title) for a in annexes], [
            ("별표-붙임1", "[붙임 1] 공공부문 비정규직 근로자 정규직 전환 가이드라인"),
            ("별표-붙임2", "[붙임 2] 공공부문 비정규직 특별실태조사 결과 및 연차별 전환계획"),
            ("별표-붙임3", "[붙임 3] 공공부문 비정규직 근로자 정규직 전환 관련 민간위탁 정책추진방향"),
            ("별표-별첨", "[별첨] 제로에너지건축물 인증기관(기존 및 신규)"),
        ])
        self.assertTrue(all(a.url.startswith("https://www.law.go.kr/") for a in annexes))
        self.assertTrue(all(is_unlisted_annex_number(a.article_number) for a in annexes))
        self.assertFalse(any(is_form_annex_number(a.article_number) for a in annexes))

    def test_rows_are_built_like_annex(self):
        with mock.patch("scripts.core.lawgokr_annex.download_and_extract",
                                 lambda url, name, extract: extract(b"", name)):
            rows = annex_articles(adrule_annexes(RECORDS[SUBCONTRACT], ""), extract=parsed)
        self.assertEqual(len(rows), 3)
        self.assertTrue(all("서명 또는 인" in row["content"] for row in rows))
        self.assertEqual(stored_body(rows), "")  # 별지 참조 판단에 쓰는 본문에는 넣지 않는다

    def test_deleted_attachment_and_law_are_not_added(self):
        unit = {"별표구분": "붙임", "별표번호": "0001", "별표제목": "삭제 <2024.1.1>", "별표내용": "삭제"}
        self.assertEqual(adrule_annexes({"AdmRulService": {"별표": {"별표단위": [unit]}}}, ""), [])
        live = {**unit, "별표제목": "참고 자료", "별표내용": "자료"}
        self.assertEqual(law_annexes({"법령": {"별표": {"별표단위": [live]}}}), [])

    def test_not_counted_against_annex_list(self):
        annexes = adrule_annexes(RECORDS[SUBCONTRACT], "")
        # 저장된 붙임 행은 목록(knd=1)의 별표 1개를 채운 것으로 세지 않는다
        self.assertEqual(missing_count(Counter({"별표1": 1}), {"별표-붙임1"}), 1)
        self.assertEqual([a.article_number for a in absent_annexes(annexes, {"별표-붙임1"})],
                         ["별표-붙임2", "별표-붙임3"])
        self.assertEqual(absent_annexes(annexes, {a.article_number for a in annexes}), [])

    def test_version_diff_ignores_attachments_missing_on_one_side(self):
        article = {"article_number": "1", "content": "가"}
        attachment = {"article_number": "별표-붙임1", "content": "나"}
        build = ArticleDiffBuilder().build
        self.assertEqual(build([article], [article, attachment]), [])
        changed = build([article, attachment], [article, {**attachment, "content": "다"}])
        self.assertEqual([d["article_number"] for d in changed], ["별표-붙임1"])

    def test_daily_audit_without_body_ignores_attachments(self):
        record = RECORDS[SUBCONTRACT]
        self.assertEqual(KINDS["adrule"].annexes(record, "", attachments=False), [])
        # 일일 대조의 채우기(repair_document 기본값)는 붙임을 받지 않고, fix:annex(attachments=True)만 받는다
        document = StoredDocument("1", rows=[])
        fetched = []

        def extract(data, name):
            fetched.append(name)
            raise RuntimeError("stop")

        self.assertTrue(repair_document(None, KINDS["adrule"], document, record, extract=extract).unmatched)
        with mock.patch("scripts.core.lawgokr_annex.download_and_extract", lambda url, name, extract: extract(b"", name)):
            result = repair_document(None, KINDS["adrule"], document, record, extract=extract, attachments=True)
        self.assertEqual((len(fetched), len(result.failures)), (3, 3))

    def test_empty_attachment_file_falls_back_to_api_text_or_is_skipped(self):
        def empty(url, name, extract):
            raise EmptyDocumentText("failed")

        annex = adrule_annexes(RECORDS[ZEB], "")[0]
        with mock.patch("scripts.core.lawgokr_annex.download_and_extract", empty):
            (row,) = annex_articles([annex], extract=parsed)
            self.assertIn("인증기관명", row["content"])
            self.assertEqual(row["annex"]["pdf_extraction_status"], "api_text")
            self.assertEqual(annex_articles([replace(annex, layout="")], extract=parsed), [])
            with self.assertRaises(EmptyDocumentText):  # 별표는 지금처럼 문서 실패
                annex_articles([replace(annex, article_number="별표1")], extract=parsed)

    def test_attachment_unit_files_are_not_read_as_notice_body(self):
        def files(*names):
            return {"첨부파일링크": [f"l{i}" for i in range(len(names))], "첨부파일명": list(names)}

        unit = {"별표구분": "붙임", "별표번호": "0001", "별표제목": "정규직 전환 가이드라인"}
        record = {"AdmRulService": {"첨부파일": files("고용 기준 고시.hwp", "[붙임 1] 정규직 전환 가이드라인.hwp", "붙임2.hwp"),
                                    "별표": {"별표단위": [unit]}}}
        self.assertEqual([name for _, name in notice_files(record)], ["고용 기준 고시.hwp"])
        # 고시 전문을 "붙임" 이름으로 올린 문서는 그대로 읽는다(단위가 있든 없든)
        record["AdmRulService"]["첨부파일"] = files("붙임3_위원회 운영 규정 전문.hwpx")
        self.assertEqual(len(notice_files(record)), 1)
        del record["AdmRulService"]["별표"]
        record["AdmRulService"]["첨부파일"] = files("(붙임)2030 자문단 규정.hwp")
        self.assertEqual(len(notice_files(record)), 1)


if __name__ == "__main__":
    unittest.main()
