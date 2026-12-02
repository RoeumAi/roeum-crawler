"""신구 대비의 별표 비교: 표 서식만 다른 판본(깨진 PDF 표 ↔ 선 그림 복원)은 변경 없음, 글자가 바뀐 별표만 개정.

일일 실행은 저장된 다른 판본의 행을 고치지 않는다(저장된 깨진 표는 수동 fix:annex 만 고친다).
"""
import asyncio
import copy
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.adrule.logic import scraper as adrule_scraper
from scripts.core import annex_audit, lawgokr_annex
from scripts.core.annex_box_table import (
    NOT_BROKEN, RESTORED, TableRestore, layout_blocks, restore_broken_table,
)
from scripts.core.annex_compare import same_annex_text
from scripts.core.database.change_detector import ArticleDiffBuilder
from scripts.core.database.upcoming_diff_sync import sync_collection_upcoming_diffs
from scripts.core.flows.refresh_current_status_flow import refresh_collection
from scripts.core.run_report import start_run_report
from scripts.law.logic import scraper as law_scraper
from tests.fakes import FakeDB
from scripts.utils.document_blocks import blocks_markdown
from tests.test_annex_box_table import paragraph

LAYOUT = (Path(__file__).parent / "fixtures" / "annex" / "lsa_annex7_excerpt.txt").read_text(encoding="utf-8")
CURRENT_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20260101"
UPCOMING_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=200&efYd=20991231"
CURRENT, UPCOMING = "100", "200-20991231"


def record(*numbers, layout=LAYOUT):
    units = [{"별표번호": f"{n:04d}", "별표가지번호": "00", "별표구분": "별표", "별표제목": f"기준 {n}",
              "별표서식PDF파일링크": f"/LSW/flDownload.do?flSeq={n}", "별표PDF파일명": f"a{n}.pdf",
              "별표내용": layout} for n in numbers]
    return {"법령": {"기본정보": {"법령ID": "000100"}, "별표": {"별표단위": units}}}


def pdf_with_mixed_cells():
    """실제 깨진 PDF 표의 모양: 글자는 원문 그대로인데 머리글만 표이고, 본문 칸은 순서가 섞인 문단이다."""
    layout = layout_blocks(LAYOUT)
    blocks = []
    for block in layout:
        if block["kind"] != "table":
            blocks.append(copy.deepcopy(block))
            continue
        head = {"kind": "table", "cells": [c for c in block["cells"] if c["row"] < 2], "source_pages": []}
        body = sorted((c for c in block["cells"] if c["row"] >= 2), key=lambda c: (c["column"], c["row"]))
        first, second, third = (" ".join(c["text"] for c in body[start::3]) for start in range(3))
        blocks += [head, paragraph(first), paragraph(second), paragraph(third)]
    return blocks_markdown(blocks), blocks


def extracted():
    content, blocks = pdf_with_mixed_cells()
    return {"is_success": True, "extraction_status": "complete", "structured_text": content, "full_text": content,
            "document_blocks": blocks, "extraction_metadata": {"paragraph_projection": {"status": "complete"}}}


@pytest.fixture(autouse=True)
def downloads():
    with patch.object(lawgokr_annex.requests, "get", return_value=Mock(content=b"%PDF", raise_for_status=Mock())):
        yield


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: fake)
    monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: extracted())
    return fake


def save(monkeypatch, doc_id, url, effective, upcoming, annexes=(7,)):
    monkeypatch.setattr(law_scraper, "fetch_record", lambda target, seq: record(*annexes))
    assert law_scraper.save_to_mongodb({
        "doc_id": doc_id, "doc_type": "법령", "title": "시험법 시행령", "sub_title": "대통령령",
        "content": "[제1조(목적)]\n목적", "dept_name": "고용노동부", "is_upcoming": upcoming,
        "metadata": {"source_url": url, "source_type": "web", "effective": effective,
                     "created_at": "2026-02-09", "is_active": True},
    }, "1492000")


def save_before_restore_rule(monkeypatch, *args, **kwargs):
    """표 복원이 없던 때 저장한 판본(깨진 PDF 표 그대로)."""
    with monkeypatch.context() as patched:
        patched.setattr(lawgokr_annex, "restore_broken_table", lambda *a: TableRestore(NOT_BROKEN))
        save(patched, *args, **kwargs)


def old_current_and_new_upcoming(monkeypatch):
    start_run_report("law")
    save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
    report = start_run_report("law")
    save(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True)
    return report


def annex(db, doc_id, number="별표7"):
    return next(d for d in db["law"].docs if d["doc_id"] == doc_id and d.get("article_number") == number
                and not d["metadata"].get("search_only") and d["metadata"].get("is_active"))


def restored_pair():
    """(깨진 PDF 본문, 같은 별표를 선 그림으로 되살린 본문)."""
    content, blocks = pdf_with_mixed_cells()
    result = restore_broken_table(content, blocks, LAYOUT)
    assert result.status == RESTORED, result.reason
    return content, result.content


def annex_summaries(db):
    return {(d["doc_id"], d["article_number"]) for d in db["law"].docs
            if str(d.get("article_number")).startswith("별표") and d["metadata"].get("update_summary")}


def summaries(db):
    return {(d["doc_id"], d["article_number"]): d["metadata"]["update_summary"]["change_type"]
            for d in db["law"].docs if d["metadata"].get("update_summary")}


def change_one_amount(content):
    assert "500" in content
    return content.replace("500", "700", 1)


class TestSameAnnexText:
    def test_broken_pdf_table_and_its_restored_form_are_the_same_text(self):
        broken, restored = restored_pair()
        assert broken != restored
        assert same_annex_text(broken, restored, one_side_restored=True)
        assert same_annex_text(restored, broken, one_side_restored=True)

    def test_a_changed_amount_is_a_change(self):
        broken, restored = restored_pair()
        assert not same_annex_text(broken, change_one_amount(restored), one_side_restored=True)

    @pytest.mark.parametrize("one_side_restored", [True, False])
    def test_spaces_line_breaks_and_table_marks_do_not_count(self, one_side_restored):
        assert same_annex_text("| 구분 | 금액 |\n|---|---|\n| 가. 위반 | 500 |", "구분 금액\n가. 위<br>반 500",
                               one_side_restored=one_side_restored)

    def test_middle_dot_variants_are_the_same_letter(self):
        assert same_annex_text("시설ㆍ장비", "시설·장비", one_side_restored=False)

    def test_same_format_keeps_the_letter_order(self):
        """같은 서식끼리는 금액이 서로 바뀐 개정을 잡는다. 순서를 보지 않는 비교는 서식이 다를 때만 쓴다."""
        before, after = "| 가 | 300 |\n| 나 | 500 |", "| 가 | 500 |\n| 나 | 300 |"
        assert not same_annex_text(before, after, one_side_restored=False)

    def test_table_head_repeated_on_each_pdf_page_does_not_count(self):
        head = "| 위반행위 | 근거 법조문 | 과태료 |\n|---|---|---|\n"
        restored = head + "| 가. 위반 | 법 제1조 | 500 |"
        broken = head + "\n가. 위반 500\n\n" + head + "\n법 제1조"
        assert same_annex_text(broken, restored, one_side_restored=True)


class TestDiffBuilder:
    @staticmethod
    def row(content, number="별표7", restored=False):
        metadata = {"extraction_quality": dict(lawgokr_annex.TABLE_RESTORED_QUALITY)} if restored else {}
        return {"article_number": number, "content": content, "metadata": metadata}

    def test_format_only_difference_makes_no_diff(self):
        broken, restored = restored_pair()
        assert ArticleDiffBuilder.build([self.row(broken)], [self.row(restored, restored=True)]) == []

    def test_changed_annex_keeps_the_stored_texts(self):
        broken, restored = restored_pair()
        changed = change_one_amount(restored)
        assert ArticleDiffBuilder.build([self.row(broken)], [self.row(changed, restored=True)]) == [
            {"article_number": "별표7", "change_type": "개정", "old_content": broken, "new_content": changed}]

    @pytest.mark.parametrize("old_restored", [True, False])
    def test_two_rows_of_the_same_format_keep_the_letter_order(self, old_restored):
        diffs = ArticleDiffBuilder.build([self.row("가 300 나 500", restored=old_restored)],
                                         [self.row("가 500 나 300", restored=old_restored)])
        assert [d["change_type"] for d in diffs] == ["개정"]

    def test_articles_are_still_compared_as_stored(self):
        diffs = ArticleDiffBuilder.build([self.row("제1조 목적", "1")], [self.row("제1조  목적", "1")])
        assert [d["change_type"] for d in diffs] == ["개정"]


def old_current_and_new_upcoming(monkeypatch, **kwargs):
    start_run_report("law")
    save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False, **kwargs)
    start_run_report("law")
    save(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True, **kwargs)


def upcoming_diff(db):
    sync_collection_upcoming_diffs(db["law"], "law_id")


def promotion_diff(db):
    assert refresh_collection(db["law"], "law_id", today="2100-01-01")["promoted"] == 1


BOTH_PATHS = pytest.mark.parametrize("compare", [upcoming_diff, promotion_diff], ids=["upcoming", "promotion"])


class TestStoredVersions:
    @BOTH_PATHS
    def test_broken_current_and_restored_upcoming_show_no_change(self, db, monkeypatch, compare):
        old_current_and_new_upcoming(monkeypatch)
        assert annex(db, CURRENT)["content"] != annex(db, UPCOMING)["content"]
        compare(db)
        assert summaries(db) == {}

    def test_restored_current_and_broken_upcoming_show_no_change_and_drop_an_old_fake_one(self, db, monkeypatch):
        start_run_report("law")
        save_before_restore_rule(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True)
        annex(db, UPCOMING)["metadata"]["update_summary"] = {"article_number": "별표7", "change_type": "개정"}
        start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        upcoming_diff(db)
        assert summaries(db) == {}

    @BOTH_PATHS
    def test_only_the_annex_whose_text_changed_is_an_amendment(self, db, monkeypatch, compare):
        old_current_and_new_upcoming(monkeypatch, annexes=(7, 8))
        row = annex(db, UPCOMING, "별표8")
        row["content"] = change_one_amount(row["content"])
        compare(db)
        assert summaries(db) == {(UPCOMING, "별표8"): "개정"}

    @BOTH_PATHS
    def test_search_parts_and_inactive_rows_are_not_compared(self, db, monkeypatch, compare):
        """긴 별표의 검색 조각은 대표 행과 번호가 같고, 꺼진 옛 행도 같은 doc_id 에 남는다."""
        monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 300)
        old_current_and_new_upcoming(monkeypatch)
        parts = [d for d in db["law"].docs if d["doc_id"] == CURRENT and d["metadata"].get("search_only")]
        assert parts
        stale_part = copy.deepcopy(parts[-1])
        stale_part.update(_id=900, chunk_id=stale_part["chunk_id"] + ":old", content="옛 깨진 조각")
        stale_part["metadata"].update(is_active=False, is_searchable=False)
        retired = copy.deepcopy(annex(db, CURRENT))
        retired.update(_id=901, chunk_id=retired["chunk_id"] + ":retired", content="꺼진 옛 본문")
        retired["metadata"]["is_active"] = False
        removed = copy.deepcopy(retired)
        removed.update(_id=902, chunk_id=f"law:{CURRENT}:article:별표9", article_number="별표9")
        db["law"].docs += [stale_part, retired, removed]
        compare(db)
        assert summaries(db) == {}

    def test_promotion_reads_the_old_version_before_turning_it_off(self, db, monkeypatch):
        """승격은 옛 현행본을 끈다. 끈 뒤에 읽으면 활성 행이 없어 모든 조문이 '신설'이 된다."""
        old_current_and_new_upcoming(monkeypatch)
        article = next(d for d in db["law"].docs if d["doc_id"] == UPCOMING and d.get("article_number") == "1")
        article["content"] += " 바뀐 문장"
        promotion_diff(db)
        assert annex(db, UPCOMING)["metadata"]["is_active"]
        assert not [d for d in db["law"].docs if d["doc_id"] == CURRENT and d["metadata"]["is_active"]]
        assert summaries(db) == {(UPCOMING, "1"): "개정"}

    def test_the_summary_is_written_on_the_display_row_not_a_search_part(self, db, monkeypatch):
        monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 300)
        old_current_and_new_upcoming(monkeypatch)
        row = annex(db, UPCOMING)
        row["content"] = change_one_amount(row["content"])
        db["law"].docs.sort(key=lambda d: not d["metadata"].get("search_only"))  # 조각이 먼저 찾히게
        upcoming_diff(db)
        assert annex(db, UPCOMING)["metadata"]["update_summary"]["change_type"] == "개정"
        assert [d for d in db["law"].docs if d["metadata"].get("update_summary")] == [annex(db, UPCOMING)]


    def test_promotion_leaves_rows_that_were_turned_off(self, db, monkeypatch):
        """넣다가 거둔 별표·은퇴한 검색 조각은 승격해도 꺼진 채다. 칸이 없던 행은 켠다."""
        old_current_and_new_upcoming(monkeypatch)
        withdrawn = copy.deepcopy(annex(db, UPCOMING))
        withdrawn.update(_id=900, chunk_id=withdrawn["chunk_id"] + ":withdrawn")
        withdrawn["metadata"].update(is_active=False, is_searchable=False)
        retired = copy.deepcopy(withdrawn)
        retired.update(_id=901, chunk_id=retired["chunk_id"] + ":part:0001")
        retired["metadata"]["search_only"] = True
        unflagged = copy.deepcopy(retired)
        unflagged.update(_id=902, chunk_id=unflagged["chunk_id"] + ":old")
        del unflagged["metadata"]["is_active"]
        db["law"].docs += [withdrawn, retired, unflagged]
        stored = copy.deepcopy([withdrawn, retired])
        promotion_diff(db)
        assert [withdrawn, retired] == stored
        assert unflagged["metadata"]["is_active"] is True and unflagged["metadata"]["is_upcoming"] is False
        assert annex(db, UPCOMING)["metadata"]["is_upcoming"] is False

    @pytest.mark.parametrize("amended", [True, False], ids=["written", "not_written"])
    def test_cleanup_removes_old_summaries_from_search_parts_of_the_version(self, db, monkeypatch, amended):
        """예전에는 대표 행과 번호가 같은 검색 조각에 적힐 수 있었다."""
        monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 300)
        old_current_and_new_upcoming(monkeypatch)
        if amended:
            row = annex(db, UPCOMING)
            row["content"] = change_one_amount(row["content"])
        parts = [d for d in db["law"].docs if d["doc_id"] == UPCOMING and d["metadata"].get("search_only")]
        other = next(d for d in db["law"].docs if d["doc_id"] == CURRENT and d["metadata"].get("search_only"))
        assert parts
        for part in (parts[0], other):
            part["metadata"]["update_summary"] = {"change_type": "개정", "old_content": "옛 값"}
        upcoming_diff(db)
        assert "update_summary" not in parts[0]["metadata"]
        assert "update_summary" in other["metadata"]  # 시행 예정본의 조각만 지운다
        assert ("update_summary" in annex(db, UPCOMING)["metadata"]) is amended


class TestDailyRunKeepsTheStoredTableOfTheSameVersion:
    """같은 판을 다시 저장할 때(일부 저장 뒤 재수집 등) 저장된 깨진 표를 되살린 새 판으로 바꾸지 않는다."""

    @staticmethod
    def annex_versions(db):
        return [d for d in db["law"].docs
                if d.get("article_number") == "별표7" and not d["metadata"].get("search_only")]

    def resave(self, db, monkeypatch):
        stored = annex(db, CURRENT)
        before = (stored["content"], stored["content_hash"])
        report = start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        assert self.annex_versions(db) == [stored]
        assert (stored["content"], stored["content_hash"]) == before
        return report, stored

    def test_a_stored_broken_table_stays_as_it_is(self, db, monkeypatch):
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        report, _ = self.resave(db, monkeypatch)
        assert not report.annex_counts["table_restored"]

    def test_a_stored_restored_table_is_restored_again(self, db, monkeypatch):
        """복원해 저장한 행을 PDF 결과로 되돌리면 그것도 새 판이 된다."""
        start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        _, stored = self.resave(db, monkeypatch)
        assert stored["metadata"]["extraction_quality"]["table_source"] == "lawgokr_box_text"

    def test_an_annex_not_stored_yet_in_this_version_is_restored(self, db, monkeypatch):
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False, annexes=(7, 8))
        assert "table_source" not in annex(db, CURRENT)["metadata"]["extraction_quality"]
        assert annex(db, CURRENT, "별표8")["metadata"]["extraction_quality"]["table_source"] == "lawgokr_box_text"

    def test_adrule_resave_keeps_the_stored_broken_table_too(self, db, monkeypatch):
        units = record(7)["법령"]["별표"]
        detail = {"AdmRulService": {"행정규칙기본정보": {"행정규칙ID": "9"}, "별표": units}}

        def store():
            assert adrule_scraper.save_to_mongodb(
                [{"title": "제1조(목적)", "text": "목적"}], "시험 고시", "2100",
                "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100", "1492000",
                sub_title="고시", effective_date="2026-01-01", adrule_id="9", lawgokr_record=detail)

        with monkeypatch.context() as patched:
            patched.setattr(lawgokr_annex, "restore_broken_table", lambda *a: TableRestore(NOT_BROKEN))
            start_run_report("adrule")
            store()
        stored = copy.deepcopy([d for d in db["adrule"].docs if d.get("article_number") == "별표7"])
        start_run_report("adrule")
        store()
        rows = [d for d in db["adrule"].docs if d.get("article_number") == "별표7"]
        assert [(d["content"], d["metadata"]["is_active"]) for d in rows] == [
            (d["content"], d["metadata"]["is_active"]) for d in stored]


class TestDailyRunLeavesOtherVersionsAlone:
    def run_crawl(self, monkeypatch):
        import crawl

        async def fetch_urls(start_url, max_pages_arg):
            return [{"url": UPCOMING_URL, "effective": "20991231", "is_upcoming": True}]

        async def scrape_and_save(url, **kwargs):
            save(monkeypatch, "200", url["url"], "2099-12-31", True)
            return {"status": "success", "doc_id": "200"}

        modules = {"scripts.law.logic.list_scraper": Mock(fetch_urls=fetch_urls),
                   "scripts.law.logic.scraper": Mock(scrape_and_save=scrape_and_save)}
        monkeypatch.setenv("SAVE_JSONL", "false")
        with patch.object(crawl, "import_module", side_effect=modules.__getitem__), \
                patch.object(crawl, "get_crawled_effective_dates", return_value={}), \
                patch.object(annex_audit, "audit_skipped", return_value=[]):
            return asyncio.run(crawl.run_single_scraper("law", 1, None, "update"))

    def test_a_new_restored_version_does_not_rewrite_the_stored_one_and_makes_no_fake_amendment(
            self, db, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        stored = copy.deepcopy([d for d in db["law"].docs if d["doc_id"] == CURRENT])
        assert self.run_crawl(monkeypatch)["status"] == "success"
        assert [d for d in db["law"].docs if d["doc_id"] == CURRENT] == stored
        upcoming_diff(db)
        assert annex_summaries(db) == set()

    def test_daily_script_calculates_the_diff_after_the_crawl(self):
        script = (Path(__file__).parent.parent / "run_daily.sh").read_text(encoding="utf-8")
        assert script.index("crawl.py --mode update") < script.index("refresh_current_status_flow.py")
