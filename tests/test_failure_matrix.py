"""호출처 × 사유 코드 × 결과 행렬(docs/failure-classification.md)과 2차 리뷰 8건의 실패→통과 시험.

행렬의 각 칸을 같은 표로 덮는다: 같은 응답 모양이 어느 입구에서든 같은 사유 코드를 내는지, 호출처가 분류대로 움직이는지.
"""
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.core import annex_audit, law_history as lh
from scripts.core.annex_audit import KINDS, StoredDocument, repair_document
from scripts.core.failure_class import A, B, C, REASONS, SITES, behavior, classify, outcome
from scripts.core.law_meta import meta_findings, read_document_meta
from scripts.core.lawgokr_annex import (
    assess_record, collect_annex_articles, record_findings, stored_total_articles,
)
from scripts.core.lawgokr_document_saver import save_articles
from scripts.core.run_report import start_run_report
from scripts.migrations import annex_backfill, annex_reextract as reextract_tool, law_history_backfill as hb, law_meta_backfill as mb
from tests.fakes import FakeDB
from tests.test_law_history_backfill import FakeApi, FakeLaw, args, record, row
from tests.test_law_meta import RECORD as META_RECORD

ROOT = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 12, 17)


# ---------------------------------------------------------------------------
# 행렬 문서 = 코드
# ---------------------------------------------------------------------------

SAVE = {"all": "전부", "read": "읽은 칸·행만", "none": "안 함"}
BLOCK = {"doc_fail": "문서 실패 표시", "apply": "`--apply` 차단·종료코드 1", "exit1": "종료코드 1", "-": "-"}


def _matrix_section(heading: str) -> str:
    text = (ROOT / "docs/failure-classification.md").read_text()
    start = text.index(heading)
    nxt = text.find("\n## ", start + 1)
    return text[start:nxt if nxt != -1 else None]


def test_sites_table_in_doc_matches_code():
    rows = re.findall(r"^\| (.+) \(`(\w+)`\) \| ([ABC]) \| (.+) \| (예|아니오) \| (.+) \| (.+) \|$",
                      _matrix_section("## 호출처 × 분류"), re.M)
    doc = {(site, cls): (save, retry == "예", count, block) for _, site, cls, save, retry, count, block in rows}
    code = {}
    for site, (_, by_class) in SITES.items():
        for cls, b in by_class.items():
            code[(site, cls)] = (SAVE[b.save], b.retry, b.count, BLOCK[b.block])
    assert doc == code


def test_every_site_defines_every_class_and_the_principle_holds():
    for site, (_, by_class) in SITES.items():
        assert set(by_class) == {A, B, C}, site
        assert by_class[A].retry and by_class[A].save in ("none", "read"), site       # A: 다시 받는다·못 쓴다
        assert by_class[A].block != "-", site                                        # A: 막거나 실패로 드러낸다
        assert not by_class[B].retry and by_class[B].block == "-", site              # B: 건수만
        assert not by_class[C].retry and by_class[C].block == "-", site              # C: 읽은 것은 저장·막지 않는다
        assert by_class[C].save in ("all", "read"), site


def test_reason_x_site_table_lists_every_reason():
    section = _matrix_section("## 사유 코드 × 호출처")
    assert set(re.findall(r"^\| `(\w+)` \|", section, re.M)) == set(REASONS)


@pytest.mark.parametrize("site", sorted(SITES))
def test_behavior_follows_the_class(site):
    for reason in REASONS:
        assert behavior(site, reason) == SITES[site][1][classify(reason)]


# ---------------------------------------------------------------------------
# 같은 응답 모양 = 같은 사유 코드(입구마다)
# ---------------------------------------------------------------------------

def _a_reasons(findings):
    return {f.reason for f in findings if outcome(f.reason) == "fail"}


SHAPES = [
    ("별표단위 원소 비객체", {"법령": {"별표": {"별표단위": ["깨짐"]}}}, "unit_unreadable"),
    ("별표 칸 비객체", {"법령": {"별표": "글"}}, "annex_block_unreadable"),
    ("조문단위 원소 비객체", {"법령": {"조문": {"조문단위": ["깨짐"]}}}, "unit_unreadable"),
    ("조문 칸 비객체", {"법령": {"조문": "글"}}, "unit_unreadable"),
]


@pytest.mark.parametrize("label, rec, reason", SHAPES, ids=[s[0] for s in SHAPES])
def test_same_shape_gives_same_reason_at_every_entry_point(label, rec, reason):
    assert reason in _a_reasons(meta_findings(rec))                      # 일일 메타·fix:law-meta·연혁 메타
    assert reason in _a_reasons(read_document_meta(rec)[1])
    assert lh.version_unreadable(rec)[0]                                 # 연혁은 같은 모양을 A 로 센다
    if "별표" in label:
        assert reason in _a_reasons(record_findings("law", rec))         # 일일 별표·정비 도구
        assert assess_record("law", rec).failures


def test_attachment_field_shape_is_a_or_c_by_where_the_annexes_come_from():
    only_attachments = {"AdmRulService": {"첨부파일": "글"}}
    from_units = {"AdmRulService": {"별표": {"별표단위": [{"별표번호": "0001", "별표내용": "표"}]}, "첨부파일": "글"}}
    assert [f.reason for f in record_findings("adrule", only_attachments)] == ["attachment_annex_unreadable"]
    assert [f.reason for f in record_findings("adrule", from_units)] == ["attachment_field_shape"]
    assert classify("attachment_annex_unreadable") == A and classify("attachment_field_shape") == C
    # 별표단위가 있으나 하나도 못 읽으면 첨부로 대신하지 않으므로 A(unit_unreadable)
    broken = {"AdmRulService": {"별표": {"별표단위": ["깨짐"]}, "첨부파일": "글"}}
    assert "unit_unreadable" in {f.reason for f in record_findings("adrule", broken)}


# ---------------------------------------------------------------------------
# 2차 8건
# ---------------------------------------------------------------------------

def _version(ef="20180101"):
    return lh.Version("005247", "n", "1", ef, None, None, None)


FORM_LINK_BROKEN = {"별표번호": "0001", "별표구분": "서식", "별표제목": "신청서", "별표서식PDF파일링크": {"a": 1}}


class HistoryTest(unittest.TestCase):
    # ① 연혁 build_rows 가 서식 링크 A 를 버리던 것 → 계획 실패·--apply 차단
    def test_form_link_failure_is_kept_by_build_rows_and_blocks_apply(self):
        rec = record(annexes=[FORM_LINK_BROKEN])
        rows, stats = lh.build_rows(rec, _version(), now=NOW)
        self.assertTrue(rows)
        self.assertTrue(any("파일링크" in d for d in stats["meta_unreadable"]))
        self.assertNotIn("meta_unreadable", lh.build_rows(rec, _version(), now=NOW, doc_meta=False)[1])  # 칸을 안 만들면 검사 안 함

        class Api(FakeApi):
            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if params["target"] == "eflaw" and "MST" in params:
                    response.payload = rec
                return response
        with tempfile.TemporaryDirectory() as tmp:
            result = hb.run(args(apply=True, backup=str(Path(tmp) / "b.jsonl")), FakeLaw(), out=lambda m: None, get=Api())
        self.assertGreater(result["total"]["failed"], 0)
        self.assertTrue(result.get("aborted"))

    # ② 연혁 목록 0건 = A, '이력 없음' = 목록 행이 있고 연혁 시행본 0
    def test_empty_history_list_is_a_failure_but_no_history_rows_is_a_skip(self):
        api = FakeApi()
        api.history = []
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (1, 0))
        api.history = [row("103", "20200101", status="현행")]
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (0, 1))
        api.history = [row("101", "20100101")]  # 기준일 이전뿐이어도 기준일에 시행 중이던 판본 하나는 넣는다
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (0, 0))
        api.history = [row("101", "20100101"), row("103", "20120101", status="현행")]  # 현행이 기준일에 시행 중 = 연혁 행은 모두 빠진다
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (0, 1))
        api.history = [row("101", "20120101"), row("102", "2014")]  # 기준일 시행본일 수 있는 못 읽는 행은 실패
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual(result["total"]["failed"], 1)
        api.history = [row("101", "깨짐")]  # 목록 행을 못 읽음은 이력 없음이 아니다
        result = hb.run(args(), FakeLaw(), out=lambda m: None, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (1, 0))

    # 연혁은 본체 없는 시행본이 사슬을 끊으므로 history_version_no_body(A)로 계획 실패
    def test_history_version_without_body_is_a_plan_failure(self):
        class Api(FakeApi):
            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if params["target"] == "eflaw" and "MST" in params:
                    response.payload = {"Law": {"x": 1}}
                return response
        lines = []
        result = hb.run(args(), FakeLaw(), out=lines.append, get=Api())
        self.assertEqual((result["total"]["failed"] > 0, result["total"]["no_body"] > 0), (True, True), lines)

    # ⑧ 조문단위 비객체는 연혁에서도 메타에서도 A(unit_unreadable)
    def test_article_unit_shape_is_a_in_history_too(self):
        rec = record(articles=["깨짐"])
        rows, stats = lh.build_rows(rec, _version(), now=NOW)
        self.assertIn("unreadable", stats)


class MetaFindingsTest(unittest.TestCase):
    # ④ law_document_meta 예외가 앞서 모은 A 판정을 덮지 않는다
    def test_exception_keeps_earlier_failures_and_adds_a_warning(self):
        rec = {"법령": {"별표": {"별표단위": [FORM_LINK_BROKEN]}}}
        with patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")):
            meta, found = read_document_meta(rec)
        self.assertEqual(meta, {})
        self.assertEqual({outcome(f.reason) for f in found}, {"fail", "warn"})
        self.assertIn("annex_link_unreadable", {f.reason for f in found})

    def test_findings_exception_is_a_warning_and_meta_is_still_read(self):
        with patch("scripts.core.law_meta.meta_findings", side_effect=ValueError("boom")):
            meta, found = read_document_meta(META_RECORD)
        self.assertTrue(meta)
        self.assertEqual([f.reason for f in found], ["meta_exception"])

    def test_scraper_fails_the_document_for_a_failure_hidden_behind_an_exception(self):
        from scripts.law.logic import scraper as law_scraper
        repo = Mock()
        repo.collection.find_one.return_value = None
        repo.collection.find.return_value = []
        repo.upsert_with_change_detection.side_effect = lambda doc: (
            doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []})
        doc = {"doc_id": "law-1", "title": "t", "sub_title": "", "content": "[제1조(목적)]\n가",
               "metadata": {"source_url": "https://example.invalid"}}
        rec = {"법령": {"별표": {"별표단위": [FORM_LINK_BROKEN]}}}
        with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
             patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
             patch.object(law_scraper, "fetch_record", return_value=rec), \
             patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")), \
             patch.object(law_scraper, "collect_annex_articles", return_value=([], 0)):
            report = start_run_report("law")
            self.assertEqual(law_scraper.save_to_mongodb(doc), "")
        self.assertIn("law:doc:law-1", report.document_details)
        self.assertEqual(report.annex_counts["meta_exception"], 1)


class LawMetaBackfillTest(unittest.TestCase):
    def run_tool(self, rec, **kw):
        from tests.test_law_meta import BackfillTest
        case = BackfillTest("test_doc_id_filter")
        case.setUp()
        case.fetch = lambda target, mst: rec
        return case, case.run_tool(**kw)

    # ④ 백필도 예외가 A 를 덮지 않는다(parse_failed 로 센다)
    def test_exception_does_not_hide_a_failure(self):
        rec = {"법령": {"기본정보": {"법령명_한글": "법"}, "별표": {"별표단위": [FORM_LINK_BROKEN]}}}
        with patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")):
            _, stat = self.run_tool(rec, apply=True, doc_ids={"285279-20261008"})
        self.assertEqual((stat["parse_failed"], stat["written"]), (1, 0))

    # ⑤ C 면 읽은 칸은 쓴다
    def test_c_finding_still_writes_the_columns_that_were_read(self):
        rec = {"법령": {"기본정보": {"법령명_한글": "법", "법령명약칭": "약칭"}, "부칙": {"부칙단위": ["깨짐"]}}}
        case, stat = self.run_tool(rec, apply=True, doc_ids={"285279-20261008"})
        self.assertEqual((stat["meta_shape"], stat["parse_failed"], stat["written"]), (1, 0, 1))
        rep = case.db["law"].docs[2]
        self.assertEqual(rep["metadata"]["abbreviation"], "약칭")

    def test_exception_writes_and_unsets_nothing(self):
        rec = {"법령": {"기본정보": {"법령명_한글": "법", "법령명약칭": ""}}}
        case, _ = self.run_tool(rec)
        rep = case.db["law"].docs[2]
        rep["metadata"].update(abbreviation="옛 약칭")
        with patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")):
            stat = case.run_tool(apply=True, unset_vanished=True, doc_ids={"285279-20261008"})
        self.assertEqual((stat["meta_exception"], stat["written"], rep["metadata"]["abbreviation"]), (1, 0, "옛 약칭"))

    def test_bodyless_response_is_counted_as_no_body(self):
        _, stat = self.run_tool({"다른": "응답"}, apply=True, doc_ids={"285279-20261008"})
        self.assertEqual((stat["no_body"], stat["parse_failed"], stat["written"]), (1, 0, 0))

    # ⑧ 조문단위 비객체는 A: 읽은 값으로 저장된 칸을 덮지 않는다
    def test_article_unit_failure_is_not_written(self):
        rec = {"법령": {"기본정보": {"법령명_한글": "법", "법령명약칭": "약칭"}, "조문": {"조문단위": ["깨짐"]}}}
        _, stat = self.run_tool(rec, apply=True, doc_ids={"285279-20261008"})
        self.assertEqual((stat["parse_failed"], stat["meta_shape"], stat["written"]), (1, 0, 0))


# ③ 정비 도구가 no_body(C)를 번호 불일치·오류로 세지 않는다
BODYLESS = {"다른": "응답"}


class RepairToolsTest(unittest.TestCase):
    def test_repair_document_warns_instead_of_unmatched(self):
        for kind, rec in (("law", BODYLESS), ("adrule", BODYLESS)):
            report = start_run_report(kind)
            result = repair_document(None, KINDS[kind], StoredDocument("1", rows=[]), rec)
            self.assertEqual((result.unmatched, result.idle, result.warned, result.failures), (False, True, ["no_body"], []))
            self.assertEqual(report.annex_counts["no_body"], 1)

    def test_number_mismatch_is_still_unmatched(self):
        result = repair_document(None, KINDS["law"], StoredDocument("1", rows=[]), {"법령": {"별표": {}}})
        self.assertEqual((result.unmatched, result.warned), (True, []))

    def test_backfill_plan_counts_a_warning_not_an_error(self):
        db = FakeDB()
        db["law"].docs = [{"_id": 1, "doc_id": "100", "article_number": "1", "title": "법", "sub_title": "",
                           "content": "조문", "metadata": {"is_active": True, "article_index": 1,
                                                          "source_url": "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20260101"}}]
        start_run_report("annex-backfill")
        lines = []
        totals = annex_backfill.run(db, ["law"], fetch=lambda t, d: BODYLESS, interval=0, out=lines.append)
        self.assertEqual((totals["errors"], totals["warnings"]), (0, 1))
        self.assertTrue(any("no_body" in line for line in lines))

    def test_reextract_counts_a_warning_not_an_error(self):
        from tests.test_annex_reextract import stored_row
        db = FakeDB()
        db["law"].docs = [stored_row()]
        a = Mock(collections=["law"], doc_id=[], extract=True, apply=False, backup=None)
        a.collections = ["law"]
        totals = reextract_tool.run(db, a, fetch=lambda t, d: BODYLESS, extract=lambda d, n: {}, interval=0, out=lambda m: None)
        self.assertEqual((totals["law"]["errors"], totals["law"]["warnings"]), (0, 1))


# ⑥ 별표를 못 읽어 건너뛸 때 total_articles 를 낮추지 않는다
class TotalArticlesTest(unittest.TestCase):
    def test_stored_total_is_the_largest_active_value(self):
        coll = Mock()
        coll.find.return_value = [{"metadata": {"total_articles": 3}}, {"metadata": {"total_articles": 7}}, {"metadata": {}}]
        self.assertEqual(stored_total_articles(coll, "1"), 7)
        coll.find.side_effect = RuntimeError("down")
        self.assertEqual(stored_total_articles(coll, "1"), 0)

    def test_save_articles_never_writes_a_total_below_min_total(self):
        repo = Mock()
        repo.upsert_with_change_detection.return_value = ("d", {"action": "update_existing"})
        totals = []

        def build(idx, article, total):
            totals.append(total)
            return {"chunk_id": f"c{idx}", "doc_id": "d", "metadata": {}}
        with patch("scripts.core.annex_search_chunks.search_documents", side_effect=lambda doc: [doc]):
            save_articles(repo, [{"article_title": "a"}, {"article_title": "b"}], build_doc=build,
                          log_action=lambda *a: None, source_url="u", annex_failed=1, logger=Mock(), min_total=5)
            save_articles(repo, [{"article_title": "a"}], build_doc=build, log_action=lambda *a: None,
                          source_url="u", annex_failed=0, logger=Mock())
        self.assertEqual(totals, [5, 5, 1])

    def test_law_scraper_passes_the_stored_total_only_when_annexes_failed(self):
        from scripts.law.logic import scraper as law_scraper
        for annex_failed, expected in ((1, 9), (0, 0)):
            seen = {}
            repo = Mock()
            repo.collection.find_one.return_value = None
            repo.collection.find.return_value = []
            doc = {"doc_id": "law-1", "title": "t", "sub_title": "", "content": "[제1조(목적)]\n가",
                   "metadata": {"source_url": "https://example.invalid"}}
            with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
                 patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
                 patch.object(law_scraper, "fetch_record", return_value={"법령": {}}), \
                 patch.object(law_scraper, "stored_total_articles", return_value=9), \
                 patch.object(law_scraper, "save_articles", side_effect=lambda *a, **k: seen.update(k) or "x"), \
                 patch.object(law_scraper, "collect_annex_articles", return_value=([], annex_failed)):
                law_scraper.save_to_mongodb(doc)
            self.assertEqual(seen["min_total"], expected)


# ⑦ 행정규칙 일일 경로: 별표가 첨부로만 오는 문서의 첨부 칸 비객체는 문서 실패
def test_adrule_collect_fails_when_annexes_come_only_from_attachments():
    rec = {"AdmRulService": {"첨부파일": "글"}}
    report = start_run_report("adrule")
    rows, failed = collect_annex_articles("adrule", rec, Mock(), doc_id="9", title="고시")
    assert (rows, failed) == ([], 1) and "adrule:doc:9" in report.document_details
    rec = {"AdmRulService": {"별표": {"별표단위": [{"별표번호": "0001", "별표내용": "표"}]}, "첨부파일": "글"}}
    report = start_run_report("adrule")
    rows, failed = collect_annex_articles("adrule", rec, Mock(), doc_id="9", title="고시")
    assert failed == 0 and report.annex_counts["attachment_field_shape"] == 1
