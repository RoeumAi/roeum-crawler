"""짝 판본 복원: 일일 경로가 한 판본의 별표 표를 되살리면 같은 법의 저장된 다른 활성 판본도 같은 실행에서 되살린다.

되살리지 않으면 시행 버전 재계산의 신구 대비(update_summary)가 표 모양 차이를 '개정'으로 만든다.
"""
import copy
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.core import annex_audit, annex_restore, lawgokr_annex
from scripts.core.annex_box_table import NOT_BROKEN, TableRestore
from scripts.core.database.source_versioning import sha256_content
from scripts.core.database.upcoming_diff_sync import sync_collection_upcoming_diffs
from scripts.core.flows.refresh_current_status_flow import refresh_collection
from scripts.core.run_report import start_run_report
from scripts.law.logic import scraper as law_scraper
from tests.fakes import FakeDB
from tests.test_annex_audit import list_api
from tests.test_annex_box_table import broken_pdf

LAYOUT = (Path(__file__).parent / "fixtures" / "annex" / "lsa_annex7_excerpt.txt").read_text(encoding="utf-8")
CURRENT_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20260101"
UPCOMING_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=200&efYd=20991231"
CURRENT, UPCOMING = "100", "200-20991231"


def record(*numbers, layout=LAYOUT):
    units = [{"별표번호": f"{n:04d}", "별표가지번호": "00", "별표구분": "별표", "별표제목": f"기준 {n}",
              "별표서식PDF파일링크": f"/LSW/flDownload.do?flSeq={n}", "별표PDF파일명": f"a{n}.pdf",
              "별표내용": layout} for n in numbers]
    return {"법령": {"기본정보": {"법령ID": "000100"}, "별표": {"별표단위": units}}}


def extracted(content=None):
    broken, blocks = broken_pdf()
    return {"is_success": True, "extraction_status": "complete", "structured_text": content or broken,
            "full_text": content or broken, "document_blocks": copy.deepcopy(blocks),
            "extraction_metadata": {"paragraph_projection": {"status": "complete"}}}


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


def restore_partners(db, report, **kwargs):
    kwargs.setdefault("fetch", lambda target, seq: record(7))
    kwargs.setdefault("pause_seconds", 0)
    return annex_restore.restore_partner_tables("law", report.restored_annexes, db=db, **kwargs)


def annex_summaries(db):
    return {(d["doc_id"], d["article_number"]) for d in db["law"].docs
            if str(d.get("article_number")).startswith("별표") and d["metadata"].get("update_summary")}


class TestRestoredAnnexesAreRemembered:
    def test_daily_save_remembers_the_restored_annex(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        assert report.restored_annexes == {(UPCOMING, "별표7")}

    def test_audit_fill_remembers_the_restored_annex(self, db, monkeypatch):
        start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False, annexes=())
        report = start_run_report("law")
        annex_audit.audit_skipped("law", [{"url": CURRENT_URL, "effective": "20260101"}], db=db,
                                  fetch=lambda t, s: record(7), get=list_api([("100", "000700", "별표")]))
        assert report.restored_annexes == {(CURRENT, "별표7")}


class TestPartnerRestore:
    def test_without_it_the_diff_shows_a_change_that_never_happened(self, db, monkeypatch):
        old_current_and_new_upcoming(monkeypatch)
        sync_collection_upcoming_diffs(db["law"], "law_id")
        assert annex_summaries(db) == {(UPCOMING, "별표7")}

    def test_stored_current_version_is_restored_and_the_upcoming_diff_has_no_change(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        before = copy.deepcopy(annex(db, CURRENT))
        assert restore_partners(db, report) == []
        after = annex(db, CURRENT)
        assert after["content"] == annex(db, UPCOMING)["content"] != before["content"]
        assert after["content_hash"] == sha256_content(after["content"]) != before["content_hash"]
        assert after["metadata"]["extraction_quality"]["table_source"] == "lawgokr_box_text"
        assert (after["_id"], after["metadata"]["version"]) == (before["_id"], before["metadata"]["version"])
        assert report.annex_counts["partner_restored"] == 1
        sync_collection_upcoming_diffs(db["law"], "law_id")
        assert annex_summaries(db) == set()

    def test_stored_upcoming_version_is_restored_when_the_current_one_is_restored(self, db, monkeypatch):
        start_run_report("law")
        save_before_restore_rule(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True)
        report = start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        assert restore_partners(db, report) == []
        sync_collection_upcoming_diffs(db["law"], "law_id")
        assert annex(db, UPCOMING)["content"] == annex(db, CURRENT)["content"] and annex_summaries(db) == set()

    def test_promotion_diff_has_no_change(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        restore_partners(db, report)
        assert refresh_collection(db["law"], "law_id", today="2100-01-01")["promoted"] == 1
        assert annex_summaries(db) == set()

    @pytest.mark.parametrize("compare", [
        lambda db: sync_collection_upcoming_diffs(db["law"], "law_id"),
        lambda db: refresh_collection(db["law"], "law_id", today="2100-01-01")], ids=["upcoming", "promotion"])
    def test_long_annex_diff_compares_the_whole_text_not_a_search_part(self, db, monkeypatch, compare):
        """긴 별표의 검색 조각은 대표 행과 번호가 같다. 다시 나누며 꺼진 옛 조각이 마지막에 남아도 대비에 끼지 않는다."""
        monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 300)
        report = old_current_and_new_upcoming(monkeypatch)
        restore_partners(db, report)
        parts = [d for d in db["law"].docs if d["doc_id"] == CURRENT and d["metadata"].get("search_only")]
        assert parts
        stale = copy.deepcopy(parts[-1])
        stale.update(_id=900, chunk_id=stale["chunk_id"] + ":old", content="옛 깨진 조각")
        stale["metadata"].update(is_active=False, is_searchable=False)
        db["law"].docs.append(stale)
        compare(db)
        assert annex_summaries(db) == set()

    def test_only_the_same_annex_of_another_active_version_of_the_same_law_is_touched(self, db, monkeypatch):
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False, annexes=(7, 8))
        other = copy.deepcopy(annex(db, CURRENT))
        other.update(_id=800, doc_id="900", chunk_id="law:900:article:별표7")
        other["metadata"]["law_id"] = "999999"
        retired = copy.deepcopy(annex(db, CURRENT))
        retired.update(_id=801, doc_id="50", chunk_id="law:50:article:별표7")
        retired["metadata"]["is_active"] = False
        db["law"].docs += [other, retired]
        report = start_run_report("law")
        save(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True)
        untouched = copy.deepcopy([other, retired, annex(db, CURRENT, "별표8")])
        report.restored_annexes.discard((UPCOMING, "별표8"))
        fetched = []
        restore_partners(db, report, fetch=lambda t, s: fetched.append((t, s)) or record(7, 8))
        assert fetched == [("law", "100")]
        assert [other, retired, annex(db, CURRENT, "별표8")] == untouched

    def test_partner_that_is_already_fine_costs_no_call_and_no_write(self, db, monkeypatch):
        start_run_report("law")
        save(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        report = start_run_report("law")
        save(monkeypatch, "200", UPCOMING_URL, "2099-12-31", True)
        before = copy.deepcopy(db["law"].docs)
        assert restore_partners(db, report, fetch=Mock(side_effect=AssertionError("부르지 않는다"))) == []
        assert db["law"].docs == before and not report.annex_counts["partner_restored"]

    def test_unreadable_partner_detail_is_reported_with_the_manual_command(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        failed = restore_partners(db, report, fetch=lambda t, s: None)
        assert failed == ["law:annex:doc:100:partner"] and report.annex_counts["partner_failed"] == 1
        assert "fix:annex --only tables --doc-id 100" in report.annex_failures[failed[0]]["detail"]
        assert not report.failed_targets

    def test_write_failure_is_reported_and_does_not_raise(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        db["law"].fail_update = lambda update, filter_: True
        assert restore_partners(db, report) == ["law:annex:doc:100:partner"]

    def test_partner_that_cannot_be_restored_is_counted(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        before = copy.deepcopy(db["law"].docs)
        restore_partners(db, report, fetch=lambda t, s: record(7, layout=LAYOUT.replace("│", "│ ", 1)))
        assert db["law"].docs == before and report.annex_counts["partner_held"] == 1

    def test_nothing_starts_after_the_daily_deadline(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        restore_partners(db, report, stop_at=1.0, fetch=Mock(side_effect=AssertionError("부르지 않는다")))
        assert report.annex_counts["partner_deferred"] == 1

    def test_detail_calls_are_spaced(self, db, monkeypatch):
        report = old_current_and_new_upcoming(monkeypatch)
        events = []
        restore_partners(db, report, pause_seconds=1.0, sleep=lambda s: events.append(s),
                         fetch=lambda t, s: events.append("call") or record(7))
        assert events == [1.0, "call"]


class TestCrawlRunsItBeforeTheDiff:
    def run_crawl(self, db, monkeypatch, items, effective_map):
        import asyncio

        import crawl

        async def fetch_urls(start_url, max_pages_arg):
            return items

        async def scrape_and_save(url, **kwargs):
            save(monkeypatch, "200", url["url"], "2099-12-31", True)
            return {"status": "success", "doc_id": "200"}

        modules = {"scripts.law.logic.list_scraper": Mock(fetch_urls=fetch_urls),
                   "scripts.law.logic.scraper": Mock(scrape_and_save=scrape_and_save)}
        monkeypatch.setattr(annex_restore, "fetch_record", lambda t, s: record(7))
        monkeypatch.setattr(annex_restore, "LIST_PAUSE_SECONDS", 0)
        monkeypatch.setenv("SAVE_JSONL", "false")
        with patch.object(crawl, "import_module", side_effect=modules.__getitem__), \
                patch.object(crawl, "get_crawled_effective_dates", return_value=effective_map), \
                patch.object(annex_audit, "audit_skipped", return_value=[]):
            return asyncio.run(crawl.run_single_scraper("law", 1, None, "update"))

    def test_new_version_scraped_in_the_run_restores_its_partner_in_the_same_run(self, db, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        result = self.run_crawl(db, monkeypatch, [{"url": UPCOMING_URL, "effective": "20991231",
                                                   "is_upcoming": True}], {})
        assert result["annex"]["partner_restored"] == 1
        sync_collection_upcoming_diffs(db["law"], "law_id")
        assert annex_summaries(db) == set()

    def test_daily_script_calculates_the_diff_after_the_crawl(self):
        script = (Path(__file__).parent.parent / "run_daily.sh").read_text(encoding="utf-8")
        assert script.index("crawl.py --mode update") < script.index("refresh_current_status_flow.py")

    def test_partner_restore_crash_keeps_the_run_result(self, db, monkeypatch, tmp_path):
        monkeypatch.chdir(tmp_path)
        start_run_report("law")
        save_before_restore_rule(monkeypatch, CURRENT, CURRENT_URL, "2026-01-01", False)
        monkeypatch.setattr(annex_restore, "restore_partner_tables", Mock(side_effect=RuntimeError("db down")))
        result = self.run_crawl(db, monkeypatch, [{"url": UPCOMING_URL, "effective": "20991231",
                                                   "is_upcoming": True}], {})
        assert result["status"] == "success" and result["annex_failed_targets"] == ["law:annex-audit:partner"]
        assert result["annex"]["partner_failed"] == 1
