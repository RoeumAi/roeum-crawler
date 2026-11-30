"""별표 대조·채우기: 건너뛴 문서의 별표 목록을 저장 행과 맞춰 보고 빠진 별표만 넣는다(가짜 DB·가짜 API)."""
import asyncio
import copy
from unittest.mock import Mock, patch

import pytest

from scripts.adrule.logic import scraper as adrule_scraper
from scripts.core import annex_audit, lawgokr_annex
from scripts.core.run_report import start_run_report
from scripts.law.logic import scraper as law_scraper
from tests.fakes import FakeDB

LAW_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20260101"
UPCOMING_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20991231"
ADRULE_URL = "https://www.law.go.kr/admRulInfoP.do?admRulSeq=2100"


def unit(number, kind="별표"):
    return {"별표번호": f"{number:04d}", "별표가지번호": "00", "별표구분": kind, "별표제목": f"기준 {number}",
            "별표서식PDF파일링크": f"/LSW/flDownload.do?flSeq={number}", "별표PDF파일명": f"a{number}.pdf"}


def law_record(*numbers):
    return {"법령": {"기본정보": {"법령ID": "000100"},
                    "별표": {"별표단위": [unit(n) for n in numbers]}}}


def parsed(text="| 위반 | 과태료 |\n|---|---|\n| 가 | 100 |"):
    return {"is_success": True, "extraction_status": "complete", "structured_text": text, "full_text": text,
            "document_blocks": [{"kind": "text", "text": text}],
            "extraction_metadata": {"paragraph_projection": {"status": "complete"}}}


def list_api(rows, calls=None):
    """licbyl·admbyl 목록 API 가짜 get. rows: [(문서 번호, 별표번호 6자리, 종류)]."""
    def get(url, params=None, timeout=None):
        if calls is not None:
            calls.append(params["target"])
        mine = rows if params.get("org") != "1790365" else []
        seq_field = "관련법령일련번호" if params["target"] == "licbyl" else "관련행정규칙일련번호"
        body = {"totalCnt": str(len(mine)),
                "licbyl" if params["target"] == "licbyl" else "admrulbyl":
                    [{seq_field: seq, "별표번호": number, "별표종류": kind} for seq, number, kind in mine]}
        return Mock(json=Mock(return_value={"Search": body}), raise_for_status=Mock())
    return get


@pytest.fixture(autouse=True)
def downloads():
    with patch.object(lawgokr_annex.requests, "get", return_value=Mock(content=b"%PDF", raise_for_status=Mock())):
        yield


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: fake)
    return fake


def save_law(monkeypatch, url=LAW_URL, annexes=(), upcoming=False, effective="2026-01-01"):
    """일일 수집 경로로 법령을 저장한다(조문 2개 + annexes)."""
    monkeypatch.setattr(law_scraper, "fetch_record", lambda target, doc_id: law_record(*annexes))
    monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
    assert law_scraper.save_to_mongodb({
        "doc_id": "100", "doc_type": "법령", "title": "시험법 시행령", "sub_title": "대통령령",
        "content": "[제1조(목적)]\n목적\n\n[제2조(과태료)]\n별표 1과 같다.",
        "dept_name": "고용노동부", "is_upcoming": upcoming,
        "metadata": {"source_url": url, "source_type": "web", "effective": effective,
                     "created_at": "2026-02-09", "is_active": True},
    }, "1492000")


def item(url=LAW_URL, upcoming=False):
    return {"url": url, "effective": "20260101", "is_upcoming": upcoming}


def rows_of(db, collection="law", number=None):
    return [d for d in db[collection].docs if number is None or d.get("article_number") == number]


def never_fetch(target, doc_id):
    raise AssertionError("현행 문서는 빠진 것이 없으면 상세를 부르지 않는다")


class TestListedAnnexes:
    def test_numbers_match_stored_article_numbers_and_forms_are_ignored(self):
        rows = [{"관련법령일련번호": "1", "별표번호": "000100", "별표종류": "별표"},
                {"관련법령일련번호": "1", "별표번호": "000102", "별표종류": "별표"},
                {"관련법령일련번호": "1", "별표번호": "000000", "별표종류": "서식"},
                {"관련행정규칙일련번호": "2", "별표번호": "000000", "별표종류": "별표"},
                {"관련행정규칙일련번호": "2", "별표번호": "000000", "별표종류": "별표"}]
        got = annex_audit.listed_annexes(rows)
        assert dict(got["1"]) == {"별표1": 1, "별표1의2": 1}
        assert dict(got["2"]) == {"별표": 2}

    def test_suffixed_numbers_count_and_extra_stored_rows_are_not_missing(self):
        expected = annex_audit.Counter({"별표": 2})
        assert annex_audit.missing_count(expected, {"별표", "별표-2"}) == 0
        assert annex_audit.missing_count(expected, {"별표"}) == 1
        assert annex_audit.missing_count(expected, {"별표", "별표-2", "별표9"}) == 0


class TestAudit:
    def audit(self, db, items, listed=(), fetch=never_fetch, **kwargs):
        report = start_run_report("law")
        failed = annex_audit.audit_skipped("law", items, db=db, fetch=fetch, get=list_api(list(listed)), **kwargs)
        return report, failed

    def test_document_saved_without_annex_gets_it_and_articles_stay_untouched(self, db, monkeypatch):
        save_law(monkeypatch)
        before = copy.deepcopy(rows_of(db))
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")],
                                    fetch=lambda target, doc_id: law_record(1))
        assert failed == []
        assert db["law"].docs[:2] == before
        added = rows_of(db, number="별표1")
        assert len(added) == 1 and added[0]["metadata"]["is_active"] is True
        assert (added[0]["metadata"]["law_id"], added[0]["metadata"]["dept_name"],
                added[0]["metadata"]["effective"], added[0]["metadata"]["version"]) == (
            "000100", "고용노동부", "2026-01-01", 1)
        assert added[0]["metadata"]["is_searchable"] is True and added[0]["content_hash"]
        assert "embedding_hash" not in added[0]  # 야간 임베딩 작업이 새 행으로 임베딩한다
        assert {k: report.annex_counts[k] for k in ("checked", "missing_documents", "missing", "filled")} == {
            "checked": 1, "missing_documents": 1, "missing": 1, "filled": 1}

    def test_row_has_the_same_shape_as_the_daily_save(self, db, monkeypatch):
        save_law(monkeypatch, annexes=(1,))
        expected = copy.deepcopy(rows_of(db, number="별표1")[0])
        db["law"].docs = [d for d in db["law"].docs if d.get("article_number") != "별표1"]
        self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda target, doc_id: law_record(1))
        actual = rows_of(db, number="별표1")[0]
        assert set(actual) == set(expected)
        assert set(actual["metadata"]) == set(expected["metadata"])
        for key in ("chunk_id", "doc_id", "doc_type", "title", "sub_title", "content", "content_hash",
                    "article_title", "article_number_numeric"):
            assert actual[key] == expected[key], key

    def test_adrule_row_has_the_same_shape_as_the_daily_save(self, db, monkeypatch):
        record = {"AdmRulService": {"행정규칙기본정보": {"행정규칙ID": "9", "소관부처명": "고용노동부"},
                                    "별표": {"별표단위": [unit(1)]}}}
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
        assert adrule_scraper.save_to_mongodb(
            [{"title": "제1조(목적)", "text": "목적"}], "시험 고시", "2100", ADRULE_URL, "1492000",
            sub_title="고시", effective_date="2026-01-01", adrule_id="9", lawgokr_record=record)
        expected = copy.deepcopy(rows_of(db, "adrule", "별표1")[0])
        db["adrule"].docs = [d for d in db["adrule"].docs if d.get("article_number") != "별표1"]
        start_run_report("adrule")
        assert annex_audit.audit_skipped(
            "adrule", [item(ADRULE_URL)], db=db, fetch=lambda target, doc_id: record,
            get=list_api([("2100", "000100", "별표")])) == []
        actual = rows_of(db, "adrule", "별표1")[0]
        assert set(actual) == set(expected)
        assert set(actual["metadata"]) == set(expected["metadata"])
        assert (actual["chunk_id"], actual["content_hash"]) == (expected["chunk_id"], expected["content_hash"])

    def test_complete_document_costs_only_the_list_calls(self, db, monkeypatch):
        save_law(monkeypatch, annexes=(1,))
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")])
        assert failed == [] and report.annex_counts["checked"] == 1 and not report.annex_counts["missing"]

    def test_upcoming_version_is_compared_with_its_detail_record(self, db, monkeypatch):
        save_law(monkeypatch, url=UPCOMING_URL, upcoming=True, effective="2099-12-31")
        calls = []

        def fetch(target, doc_id):
            calls.append((target, doc_id))
            return law_record(1)

        report, failed = self.audit(db, [item(UPCOMING_URL, upcoming=True)], fetch=fetch)
        assert failed == [] and report.annex_counts["filled"] == 1
        assert calls == [("law", "100")]  # 대조에 받은 응답을 채우기에 다시 쓴다
        assert rows_of(db, number="별표1")[0]["metadata"]["is_upcoming"] is True

    def test_extraction_failure_is_reported_and_retried_next_run(self, db, monkeypatch):
        save_law(monkeypatch)
        listed = [("100", "000100", "별표")]
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", Mock(side_effect=RuntimeError("broken pdf")))
        report, failed = self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1))
        assert failed == ["law:annex:doc:100"]
        assert report.annex_counts["failed"] == 1 and report.document_details["law:annex:doc:100"]["title"]
        assert rows_of(db, number="별표1") == []
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
        report, failed = self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1))
        assert failed == [] and report.annex_counts["filled"] == 1

    def test_listed_but_absent_in_detail_is_visible(self, db, monkeypatch):
        save_law(monkeypatch)
        _, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record())
        assert failed == ["law:annex:doc:100"]

    def test_list_api_failure_is_recorded_not_silent(self, db, monkeypatch):
        save_law(monkeypatch)
        report = start_run_report("law")
        monkeypatch.setattr("scripts.core.run_report.time.sleep", lambda s: None)
        failed = annex_audit.audit_skipped(
            "law", [item()], db=db, fetch=never_fetch,
            get=lambda url, params=None, timeout=None: Mock(
                json=Mock(return_value={"Search": "안내"}), raise_for_status=Mock()))
        assert failed == [] and report.failed_targets == ["law:annex-list"]

    def test_repair_cap_defers_the_rest(self, db, monkeypatch):
        save_law(monkeypatch)
        report, _ = self.audit(db, [item()], [("100", "000100", "별표")], max_documents=0)
        assert report.annex_counts["deferred_documents"] == 1 and rows_of(db, number="별표1") == []

    def test_long_annex_parent_is_written_only_after_its_search_parts(self, db, monkeypatch):
        save_law(monkeypatch)
        long_text = "\n".join(f"줄 {i} " + "가" * 80 for i in range(100))
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed(long_text))
        real_insert = db["law"].insert_one

        def failing_insert(doc):
            if doc["metadata"].get("search_only") and doc["chunk_id"].endswith("0002"):
                raise RuntimeError("write failed")
            return real_insert(doc)

        db["law"].insert_one = failing_insert
        _, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert failed and rows_of(db, number="별표1") and all(
            d["metadata"].get("search_only") for d in rows_of(db, number="별표1"))
        db["law"].insert_one = real_insert
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert failed == [] and report.annex_counts["filled"] == 1
        canonical = [d for d in rows_of(db, number="별표1") if not d["metadata"].get("search_only")]
        parts = [d for d in rows_of(db, number="별표1")
                 if d["metadata"].get("search_only") and d["metadata"]["is_active"]]
        assert len(canonical) == 1 and len(parts) == canonical[0]["metadata"]["search_part_count"]


class TestCrawlWiring:
    def run(self, items, audit):
        import crawl

        async def fetch_urls(start_url, max_pages_arg):
            return items

        modules = {"scripts.law.logic.list_scraper": Mock(fetch_urls=fetch_urls),
                   "scripts.law.logic.scraper": Mock()}
        with patch.object(crawl, "import_module", side_effect=modules.__getitem__), \
                patch.object(crawl, "get_crawled_effective_dates", return_value={LAW_URL: "2026-01-01"}), \
                patch.object(annex_audit, "audit_skipped", side_effect=audit):
            return asyncio.run(crawl.run_single_scraper("law", 1, None, "update"))

    def test_skipped_items_are_audited_and_counts_reach_the_result(self):
        from scripts.core.run_report import note_annex
        seen = []

        def audit(collection, items):
            seen.append((collection, items))
            note_annex("checked", 1)
            note_annex("missing", 2)
            return ["law:annex:doc:100"]

        result = self.run([item()], audit)
        assert seen == [("law", [item()])]
        assert result["annex"] == {"checked": 1, "missing": 2}
        assert (result["status"], result["total_failed"], result["failed_targets"]) == (
            "success", 1, ["law:annex:doc:100"])
        assert result["failed_documents"][0]["target"] == "law:annex:doc:100"

    def test_audit_crash_is_reported_without_losing_the_run(self):
        result = self.run([item()], Mock(side_effect=RuntimeError("db down")))
        assert result["status"] == "success" and result["failed_targets"] == ["law:annex-audit"]
        assert result["total_urls"] == 1


class TestReports:
    SCRAPERS = {"law": {"status": "success", "total_urls": 10, "skipped": 10, "total_failed": 1,
                        "annex": {"checked": 10, "missing": 3, "filled": 2, "failed": 1, "table_held": 1},
                        "failed_targets": ["law:annex:doc:1"]}}

    def test_daily_summary_shows_annex_numbers(self):
        from scripts.notify.daily_summary import build_message
        text = build_message(self.SCRAPERS, duration_min=1, attempts=1, date_str="d")["embeds"][0]["description"]
        assert "📎 법령 별표: 대조 10건 · 누락 3 · 채움 2 · 채우기 실패 문서 1 · 표 복원 보류 1" in text

    def test_batch_summary_shows_annex_numbers(self):
        from scripts.report.batch_result import build_batch_result
        result, _ = build_batch_result(self.SCRAPERS, missing_attempt=False, last_crawl_exit_code=0,
                                       refresh_exit_code=0, attempts=1, duration_minutes=1)
        assert "별표 누락 3 채움 2 실패 1 표 복원 보류 1" in result["summary"]
