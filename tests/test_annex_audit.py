"""별표 대조·채우기: 건너뛴 문서의 별표 목록을 저장 행과 맞춰 보고 빠진 별표만 넣는다(가짜 DB·가짜 API)."""
import asyncio
import copy
from datetime import date, datetime, timedelta
from unittest.mock import Mock, patch

import pytest

from scripts.adrule.logic import scraper as adrule_scraper
from scripts.core import annex_audit, lawgokr_annex
from scripts.core.database.source_versioning import sha256_content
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


# 시행 예정본만 볼 때 쓰는 목록(다른 문서 한 줄 — 목록이 비면 목록 실패가 된다)
OTHER_LISTED = [("999", "000100", "별표")]


def many_url(seq):
    return f"https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq={seq}&efYd=20260101"


def many(count):
    """문서 count 개의 (목록 항목, 별표 목록 API 행)."""
    seqs = [str(100 + i) for i in range(count)]
    return [item(many_url(seq)) for seq in seqs], [(seq, "000100", "별표") for seq in seqs]


def save_many_laws(db, monkeypatch, count):
    """별표 없이 저장된 법령 count 개(문서마다 조문 행 하나)."""
    save_law(monkeypatch)
    base = db["law"].docs[0]
    db["law"].docs = []
    for i in range(count):
        row = copy.deepcopy(base)
        row.update(_id=1000 + i, doc_id=str(100 + i), chunk_id=f"law:{100 + i}:article:1")
        row["metadata"]["source_url"] = many_url(100 + i)
        db["law"].docs.append(row)
    db["law"]._next_id = 2000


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
        for row, after in zip(before, db["law"].docs[:2]):
            row["metadata"]["total_articles"] = 3  # 별표를 넣은 수에 맞추는 것(과 변경일시) 말고는 조문 행이 그대로다
            row["metadata"]["updated_at"] = after["metadata"]["updated_at"]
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

        report, failed = self.audit(db, [item(UPCOMING_URL, upcoming=True)], OTHER_LISTED, fetch=fetch)
        assert failed == [] and report.annex_counts["filled"] == 1
        assert calls == [("law", "100")]  # 대조에 받은 응답을 채우기에 다시 쓴다
        assert rows_of(db, number="별표1")[0]["metadata"]["is_upcoming"] is True

    def test_extraction_failure_is_reported_and_retried_next_run(self, db, monkeypatch):
        save_law(monkeypatch)
        listed = [("100", "000100", "별표")]
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", Mock(side_effect=RuntimeError("broken pdf")))
        report, failed = self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1))
        assert failed == ["law:annex:doc:100"]
        assert report.annex_counts["failed"] == 1 and report.annex_failures["law:annex:doc:100"]["title"]
        assert report.failed_targets == [] and not report.reason_counts  # 문서 수집 실패로 세지 않는다
        assert rows_of(db, number="별표1") == []
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
        report, failed = self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1))
        assert failed == [] and report.annex_counts["filled"] == 1

    def test_listed_but_absent_in_detail_is_a_warning_not_a_failure(self, db, monkeypatch):
        save_law(monkeypatch)
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record())
        assert failed == [] and report.annex_failures == {}
        assert report.annex_counts["unmatched"] == 1
        assert not report.annex_counts["missing"] and not report.annex_counts["failed"]

    def test_number_written_differently_in_list_and_detail_is_not_a_daily_failure(self, db, monkeypatch):
        """첨부 이름에 번호가 없어 '별표'로 저장했는데 목록은 '별표3'인 행정규칙."""
        record = {"AdmRulService": {"행정규칙기본정보": {"행정규칙ID": "9", "소관부처명": "고용노동부"},
                                    "첨부파일": {"첨부파일링크": "http://www.law.go.kr/LSW/flDownload.do?flSeq=1",
                                              "첨부파일명": "별표 서식.pdf"}}}
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
        assert adrule_scraper.save_to_mongodb(
            [{"title": "제1조(목적)", "text": "목적"}], "시험 고시", "2100", ADRULE_URL, "1492000",
            sub_title="고시", effective_date="2026-01-01", adrule_id="9", lawgokr_record=record)
        before = copy.deepcopy(rows_of(db, "adrule"))
        report = start_run_report("adrule")
        failed = annex_audit.audit_skipped("adrule", [item(ADRULE_URL)], db=db, fetch=lambda t, d: record,
                                           get=list_api([("2100", "000300", "별표")]))
        assert failed == [] and report.annex_failures == {} and report.annex_counts["unmatched"] == 1
        assert rows_of(db, "adrule") == before

    def test_documents_that_were_not_compared_are_not_counted_as_checked(self, db, monkeypatch):
        save_law(monkeypatch)
        report, _ = self.audit(db, [item()], [("999", "000100", "별표")])  # 목록에 이 문서가 없다
        assert (report.annex_counts["checked"], report.annex_counts["unlisted"]) == (0, 1)
        no_seq = "https://www.law.go.kr/LSW/lsInfoP.do?lsId=1"
        for row in db["law"].docs:
            row["metadata"]["source_url"] = no_seq
        for upcoming in (False, True):
            report, failed = self.audit(db, [item(no_seq, upcoming=upcoming)], [("100", "000100", "별표")])
            assert failed == [] and (report.annex_counts["checked"], report.annex_counts["no_seq"]) == (0, 1)

    def test_filled_annexes_and_existing_rows_agree_on_totals_even_if_one_fails(self, db, monkeypatch):
        save_law(monkeypatch)
        contents = {row["article_number"]: row["content"] for row in rows_of(db)}

        def extract(content, name):
            if name == "a2.pdf":
                raise RuntimeError("broken pdf")
            return parsed()

        monkeypatch.setattr(lawgokr_annex, "call_extract_text", extract)
        listed = [("100", f"000{n}00", "별표") for n in (1, 2, 3)]
        _, failed = self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1, 2, 3))
        assert failed == ["law:annex:doc:100"]
        active = [row for row in rows_of(db) if row["metadata"]["is_active"]]
        assert sorted(row["metadata"]["article_index"] for row in active) == [1, 2, 3, 4]
        assert {row["metadata"]["total_articles"] for row in active} == {4}
        assert all(row["content"] == contents[row["article_number"]]
                   for row in active if row["article_number"] in contents)
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed())
        self.audit(db, [item()], listed, fetch=lambda t, d: law_record(1, 2, 3))
        active = [row for row in rows_of(db) if row["metadata"]["is_active"]]
        assert sorted(row["metadata"]["article_index"] for row in active) == [1, 2, 3, 4, 5]
        assert {row["metadata"]["total_articles"] for row in active} == {5}

    def test_broken_unit_is_a_failure_even_when_nothing_readable_is_missing(self, db, monkeypatch):
        save_law(monkeypatch, url=UPCOMING_URL, upcoming=True, effective="2099-12-31")
        record = {"법령": {"기본정보": {"법령ID": "000100"}, "별표": {"별표단위": ["깨짐"]}}}
        report, failed = self.audit(db, [item(UPCOMING_URL, upcoming=True)], OTHER_LISTED, fetch=lambda t, d: record)
        assert failed == ["law:annex:doc:100-20991231"]
        assert (report.annex_counts["failed"], report.annex_counts["unmatched"]) == (1, 0)

    def test_list_row_without_document_number_is_only_counted(self):
        report = start_run_report("law")
        rows = [{"별표번호": "000100", "별표종류": "별표"}] * 2
        listed = annex_audit.listed_annexes(rows + [{"별표번호": "000100", "관련법령일련번호": "100"}])
        assert list(listed) == ["100"]
        assert report.annex_counts["list_row_unreadable"] == 2 and not report.annex_failures

    def test_list_where_no_row_has_a_document_number_fails(self):
        with pytest.raises(RuntimeError, match="문서 번호가 없음"):
            annex_audit.listed_annexes([{"별표번호": "000100", "별표종류": "별표"}])

    def test_unreadable_unit_stops_filling_that_document(self, db, monkeypatch):
        save_law(monkeypatch, url=UPCOMING_URL, upcoming=True, effective="2099-12-31")
        record = law_record(1, 2)
        record["법령"]["별표"]["별표단위"].insert(0, "깨짐")
        before = len(rows_of(db))
        report, failed = self.audit(db, [item(UPCOMING_URL, upcoming=True)], OTHER_LISTED, fetch=lambda t, d: record)
        assert failed == ["law:annex:doc:100-20991231"] and len(rows_of(db)) == before
        assert not report.annex_counts["filled"]

    def test_out_of_time_upcoming_versions_are_not_fetched(self, db, monkeypatch):
        save_law(monkeypatch, url=UPCOMING_URL, upcoming=True, effective="2099-12-31")
        report, failed = self.audit(db, [item(UPCOMING_URL, upcoming=True)], OTHER_LISTED, time_limit_seconds=0)
        assert failed == [] and report.annex_counts["unchecked"] == 1 and not report.annex_counts["checked"]

    def test_audit_has_its_own_time_limit_between_documents(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 3)
        now = [0.0]

        def fetch(target, doc_id):
            now[0] += 700
            return law_record(1)

        items, listed = many(3)
        report, _ = self.audit(db, items, listed, fetch=fetch, clock=lambda: now[0], time_limit_seconds=1200)
        # 둘째 문서는 상세를 받는 동안 시간이 다 돼 별표를 시작하지 않고, 셋째는 손대지 않는다.
        assert {k: report.annex_counts[k] for k in ("filled", "deferred_documents", "deferred_annexes")} == {
            "filled": 1, "deferred_documents": 2, "deferred_annexes": 1}

    def test_always_failing_documents_do_not_block_the_rest(self, db, monkeypatch):
        """상한(2)만큼의 문서가 늘 실패해도 날이 바뀌면 뒤 문서가 채워진다."""
        save_many_laws(db, monkeypatch, 6)
        items, listed = many(6)
        start = date(2026, 12, 1)
        stuck = [g.document.doc_id for g in annex_audit.repair_order(
            [annex_audit.Gap(annex_audit.StoredDocument(str(100 + i)), 1) for i in range(6)], start)][:2]

        def fetch(target, doc_id):
            return None if doc_id in stuck else law_record(1)

        for day in range(20):
            self.audit(db, items, listed, fetch=fetch, max_documents=2, today=start + timedelta(days=day))
        filled = {row["doc_id"] for row in rows_of(db, number="별표1")}
        assert filled == {str(100 + i) for i in range(6)} - set(stuck)

    def test_repair_order_is_stable_within_a_day(self):
        gaps = [annex_audit.Gap(annex_audit.StoredDocument(str(i)), 1) for i in range(40)]
        day = date(2026, 12, 1)
        assert annex_audit.repair_order(gaps, day) == annex_audit.repair_order(gaps[::-1], day)
        assert annex_audit.repair_order(gaps, day) != annex_audit.repair_order(gaps, day + timedelta(days=1))

    def test_one_document_crashing_does_not_stop_the_others(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 2)
        items, listed = many(2)
        def fetch(target, doc_id):
            if doc_id == "100":
                return {"법령": {"별표": {"별표단위": ["깨짐"]}}}
            return law_record(1)

        report, failed = self.audit(db, items, listed, fetch=fetch)
        assert failed == ["law:annex:doc:100"] and report.annex_counts["filled"] == 1

    def test_list_api_failure_is_recorded_not_silent(self, db, monkeypatch):
        save_law(monkeypatch)
        report = start_run_report("law")
        monkeypatch.setattr("scripts.core.run_report.time.sleep", lambda s: None)
        failed = annex_audit.audit_skipped(
            "law", [item()], db=db, fetch=never_fetch,
            get=lambda url, params=None, timeout=None: Mock(
                json=Mock(return_value={"Search": "안내"}), raise_for_status=Mock()))
        assert failed == list(report.annex_failures) == ["law:annex-list"]
        assert report.annex_counts["list_page_failed"] == 0  # 목록 전체 장애는 '대조 실패' 하나로 센다
        assert report.annex_counts["check_failed"] == 1 and report.failed_targets == []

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
        assert not [d for d in rows_of(db, number="별표1")
                    if d["metadata"]["is_active"] or d["metadata"]["is_searchable"]]  # 넣은 조각은 거둔다
        db["law"].insert_one = real_insert
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert failed == [] and report.annex_counts["filled"] == 1
        canonical = [d for d in rows_of(db, number="별표1") if not d["metadata"].get("search_only")]
        parts = [d for d in rows_of(db, number="별표1")
                 if d["metadata"].get("search_only") and d["metadata"]["is_active"]]
        assert len(canonical) == 1 and len(parts) == canonical[0]["metadata"]["search_part_count"]
        assert all(part["metadata"]["is_searchable"] is True for part in parts)

    def long_annex(self, db, monkeypatch):
        save_law(monkeypatch)
        long_text = "\n".join(f"줄 {i} " + "가" * 80 for i in range(100))
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: parsed(long_text))

    def test_search_parts_are_not_searchable_before_the_parent_exists(self, db, monkeypatch):
        self.long_annex(db, monkeypatch)
        real_insert = db["law"].insert_one
        parts_when_parent_arrives = []

        def watching_insert(doc):
            if not doc["metadata"].get("search_only"):
                parts_when_parent_arrives.extend(
                    d["metadata"]["is_searchable"] for d in rows_of(db, number="별표1"))
            return real_insert(doc)

        db["law"].insert_one = watching_insert
        self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert len(parts_when_parent_arrives) > 1 and not any(parts_when_parent_arrives)

    def test_parent_save_failure_leaves_no_searchable_part(self, db, monkeypatch):
        self.long_annex(db, monkeypatch)
        real_insert = db["law"].insert_one

        def failing_insert(doc):
            if doc["article_number"] == "별표1" and not doc["metadata"].get("search_only"):
                raise RuntimeError("parent write failed")
            return real_insert(doc)

        db["law"].insert_one = failing_insert
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        parts = rows_of(db, number="별표1")
        assert failed and parts and report.annex_counts["filled"] == 0
        assert not [d for d in parts if d["metadata"]["is_active"] or d["metadata"]["is_searchable"]]

    def test_failure_to_turn_the_parts_on_withdraws_the_parent_so_the_next_run_refills(self, db, monkeypatch):
        """대표 행만 남으면 다음 대조가 '있음'으로 보아 영영 검색되지 않는다."""
        self.long_annex(db, monkeypatch)
        real_update_many = db["law"].update_many

        def failing_update_many(filter_, update):
            if update.get("$set") == {"metadata.is_searchable": True}:
                raise RuntimeError("enable failed")
            return real_update_many(filter_, update)

        db["law"].update_many = failing_update_many
        _, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert failed and rows_of(db, number="별표1")
        assert not [d for d in rows_of(db, number="별표1")
                    if d["metadata"]["is_active"] or d["metadata"]["is_searchable"]]
        db["law"].update_many = real_update_many
        report, failed = self.audit(db, [item()], [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert failed == [] and report.annex_counts["filled"] == 1


OLD = "2026-01-02T03:04:05"


def stale(rows):
    """저장 당시 변경일시를 옛 값으로 되돌린다."""
    for row in rows:
        row["metadata"]["updated_at"] = OLD


def changed_now(row):
    value = row["metadata"]["updated_at"]
    return isinstance(value, str) and datetime.fromisoformat(value) > datetime.fromisoformat(OLD)


class TestChangedRowsAreStamped:
    """고친 행은 metadata.updated_at(수집 저장 경로와 같은 ISO 문자열)을 갱신한다. 해시는 본문이 바뀐 행만 다시 계산한다."""

    def fill(self, db):
        start_run_report("law")
        annex_audit.audit_skipped("law", [item()], db=db, fetch=lambda target, doc_id: law_record(1, 2),
                                  get=list_api([("100", f"000{n}00", "별표") for n in (1, 2)]))

    def test_new_rows_get_a_time_and_the_hash_of_their_text(self, db, monkeypatch):
        save_law(monkeypatch)
        self.fill(db)
        added = [row for row in rows_of(db) if row["article_number"].startswith("별표")]
        assert len(added) == 2
        for row in added:
            assert changed_now(row), row["article_number"]
            assert row["content_hash"] == sha256_content(row["content"])
            assert row["source_version_id"] == f"law:{row['chunk_id']}:{row['content_hash']}"

    def test_rows_with_only_a_new_total_keep_their_hash_and_get_a_new_time(self, db, monkeypatch):
        """본문이 그대로인 대표 행은 저장 해시(본문 해시가 아닐 수 있다)를 지킨다. 옛 인용이 이 값으로 판본을 찾는다."""
        save_law(monkeypatch)
        stale(rows_of(db))
        first, second = rows_of(db)
        first.update(content_hash="stored-hash", source_version_id="stored-version")
        del second["content_hash"], second["source_version_id"]
        before = copy.deepcopy([first, second])
        self.fill(db)
        for row, old in zip((first, second), before):
            assert changed_now(row) and row["metadata"]["total_articles"] == 4
            old["metadata"].update(total_articles=4, updated_at=row["metadata"]["updated_at"])
            assert row == old

    def test_rows_that_were_not_changed_keep_their_time_and_hash(self, db, monkeypatch):
        save_law(monkeypatch)
        stale(rows_of(db))
        first, second = rows_of(db)
        second["metadata"].pop("total_articles")  # 칸이 없는 행에는 만들지 않는다
        second["content_hash"] = "old"
        other = copy.deepcopy(first)
        other.update(_id=900, doc_id="900", chunk_id="law:900:article:1")
        other["metadata"].update(source_url=many_url(900), total_articles=1)
        retired = copy.deepcopy(first)
        retired.update(_id=901, chunk_id="law:100:article:9")
        retired["metadata"].update(is_active=False, total_articles=1)
        db["law"].docs += [other, retired]
        untouched = copy.deepcopy([second, other, retired])
        report = start_run_report("law")
        record = law_record(1, 2)
        annex_audit.audit_skipped("law", [item()], db=db, fetch=lambda target, doc_id: record,
                                  get=list_api([("100", f"000{n}00", "별표") for n in (1, 2)]))
        assert report.annex_counts["filled"] == 2
        assert [second, other, retired] == untouched

    def test_search_part_rows_get_the_total_without_a_new_time(self, db, monkeypatch):
        save_law(monkeypatch)
        child = copy.deepcopy(rows_of(db)[0])
        child.update(_id=902, chunk_id="law:100:article:1:part:0001")
        child["metadata"].update(search_only=True, updated_at=OLD, total_articles=2)
        db["law"].docs.append(child)
        self.fill(db)
        assert (child["metadata"]["total_articles"], child["metadata"]["updated_at"]) == (4, OLD)

    def test_nothing_filled_changes_nothing(self, db, monkeypatch):
        save_law(monkeypatch)
        stale(rows_of(db))
        before = copy.deepcopy(rows_of(db))
        monkeypatch.setattr(lawgokr_annex, "call_extract_text", Mock(side_effect=RuntimeError("broken")))
        self.fill(db)
        assert rows_of(db) == before


class TestListNumberFields:
    """2026-11-30 실제 응답: 목록(licbyl·admbyl)은 6자리 `별표번호`(4+가지 2) 하나, 상세는 `별표가지번호`가 따로다."""

    @pytest.mark.parametrize("fields, expected", [
        ({"별표번호": "000102"}, "별표1의2"),
        ({"별표번호": "0001", "별표가지번호": "02"}, "별표1의2"),
        ({"별표번호": "000100", "별표가지번호": "02"}, "별표1의2"),
        ({"별표번호": "0011", "별표가지번호": "00"}, "별표11"),
        ({"별표번호": "001104", "별표가지번호": ""}, "별표11의4"),
    ])
    def test_a_separate_branch_field_wins(self, fields, expected):
        rows = [{"관련법령일련번호": "1", "별표종류": "별표", **fields}]
        assert dict(annex_audit.listed_annexes(rows)["1"]) == {expected: 1}


def save_numbered_annex(db, seqs):
    """번호만 다르게 저장된 별표('별표'로 저장, 목록은 번호 있음)를 문서마다 하나 둔다."""
    for row in [r for r in db["law"].docs if r["doc_id"] in seqs]:
        annex = copy.deepcopy(row)
        annex.update(_id=row["_id"] + 500, article_number="별표", chunk_id=f"law:{row['doc_id']}:article:별표")
        annex["metadata"]["is_annex"] = True
        db["law"].docs.append(annex)


class TestUnmatchedLimit:
    NUMBERED = {str(100 + i) for i in range(15)}   # 번호만 어긋나는 문서(저장 별표 수 = 목록 별표 수)
    REAL = {str(115 + i) for i in range(5)}        # 별표가 실제로 없는 문서

    def run_mixed(self, db, monkeypatch, **kwargs):
        save_many_laws(db, monkeypatch, 20)
        save_numbered_annex(db, self.NUMBERED)
        items, listed = many(20)
        fetched = []

        def fetch(target, doc_id):
            fetched.append(doc_id)
            return law_record(1) if doc_id in self.REAL else law_record()

        report = start_run_report("law")
        assert annex_audit.audit_skipped("law", items, db=db, fetch=fetch, get=list_api(listed), **kwargs) == []
        return report, fetched

    @pytest.mark.parametrize("day", range(8))
    def test_the_mismatch_cap_never_stops_real_repairs(self, db, monkeypatch, day):
        report, fetched = self.run_mixed(db, monkeypatch, today=date(2026, 12, 1) + timedelta(days=day))
        assert {row["doc_id"] for row in rows_of(db, number="별표1")} == self.REAL
        assert len(self.NUMBERED & set(fetched)) == annex_audit.MAX_UNMATCHED_DOCUMENTS == 10
        assert {k: report.annex_counts[k] for k in (
            "unmatched", "unmatched_capped", "missing", "missing_documents", "filled", "deferred_documents")} == {
            "unmatched": 10, "unmatched_capped": 5, "missing": 5, "missing_documents": 5, "filled": 5,
            "deferred_documents": 0}

    def test_capped_mismatch_candidates_are_not_in_the_deferred_totals(self, db, monkeypatch):
        """채우기 상한으로 남은 문서를 셀 때도, 상한에 걸린 불일치 후보는 누락·미룸에 넣지 않는다."""
        monkeypatch.setattr(annex_audit, "MAX_UNMATCHED_DOCUMENTS", 2)
        monkeypatch.setattr(annex_audit, "repair_order", lambda gaps, today: sorted(
            gaps, key=lambda gap: gap.document.doc_id))
        report, fetched = self.run_mixed(db, monkeypatch, max_documents=0)
        # 상한 0: 첫 문서부터 미룬다. 불일치가 확인되기 전이라 후보를 뺄 근거가 없다.
        assert (report.annex_counts["deferred_documents"], report.annex_counts["unmatched_capped"]) == (20, 0)
        monkeypatch.setattr(annex_audit, "repair_order", lambda gaps, today: sorted(
            gaps, key=lambda gap: (gap.document.doc_id in ("102", "103", "104"), gap.document.doc_id in self.REAL,
                                   gap.document.doc_id)))
        # 100·101 불일치 확인(상한 2) → 105~114 후보는 건너뜀 → 115 채움(채우기 상한 1) → 나머지를 미룬다.
        report, fetched = self.run_mixed_again(db, max_documents=1)
        assert fetched == ["100", "101", "115"]
        assert {k: report.annex_counts[k] for k in (
            "unmatched", "unmatched_capped", "missing", "missing_documents", "deferred_documents")} == {
            "unmatched": 2, "unmatched_capped": 13, "missing": 5, "missing_documents": 5, "deferred_documents": 4}

    def run_mixed_again(self, db, **kwargs):
        items, listed = many(20)
        fetched = []

        def fetch(target, doc_id):
            fetched.append(doc_id)
            return law_record(1) if doc_id in self.REAL else law_record()

        report = start_run_report("law")
        annex_audit.audit_skipped("law", items, db=db, fetch=fetch, get=list_api(listed), **kwargs)
        return report, fetched

    def test_documents_short_of_annex_rows_are_still_checked_after_the_cap(self, db, monkeypatch):
        """저장 별표 수가 목록보다 적으면 상세를 보기 전에는 불일치인지 알 수 없다. 상한 뒤에도 확인한다."""
        save_many_laws(db, monkeypatch, 25)
        items, listed = many(25)
        report = start_run_report("law")
        annex_audit.audit_skipped("law", items, db=db, fetch=lambda t, d: law_record(), get=list_api(listed))
        assert {k: report.annex_counts[k] for k in (
            "unmatched", "unmatched_capped", "missing", "missing_documents", "deferred_documents")} == {
            "unmatched": 25, "unmatched_capped": 0, "missing": 0, "missing_documents": 0, "deferred_documents": 0}

    def test_a_few_unmatched_documents_do_not_use_the_repair_limit(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 6)
        items, listed = many(6)
        report = start_run_report("law")
        annex_audit.audit_skipped("law", items, db=db, get=list_api(listed), max_documents=4,
                                  fetch=lambda t, d: law_record() if d in ("100", "101", "102") else law_record(1))
        assert (report.annex_counts["unmatched"], report.annex_counts["filled"]) == (3, 3)


class TestCutShortIsReported:
    def test_unreadable_upcoming_detail_is_counted_as_a_check_failure(self, db, monkeypatch):
        save_law(monkeypatch, url=UPCOMING_URL, upcoming=True, effective="2099-12-31")
        report = start_run_report("law")
        failed = annex_audit.audit_skipped("law", [item(UPCOMING_URL, upcoming=True)], db=db,
                                           fetch=lambda t, d: None, get=list_api(OTHER_LISTED))
        assert failed == ["law:annex:doc:100-20991231"] and failed[0] in report.annex_failures
        assert (report.annex_counts["upcoming_unreadable"], report.annex_counts["failed"],
                report.annex_counts["checked"]) == (1, 0, 0)


def paged_list_api(rows, broken=(), calls=None):
    """licbyl 목록 가짜: 쪽당 100행, broken 의 (부처, 쪽)은 실패한다. rows 는 1492000 소관이다."""
    def get(url, params=None, timeout=None):
        org, page = params["org"], params["page"]
        if calls is not None:
            calls.append((org, page))
        if (org, page) in broken:
            raise ConnectionError("끊김")
        mine = rows if org == "1492000" else [("999", "000100", "별표")]
        body = {"totalCnt": str(len(mine)),
                "licbyl": [{"관련법령일련번호": seq, "별표번호": number, "별표종류": kind}
                           for seq, number, kind in mine[(page - 1) * 100:page * 100]]}
        return Mock(json=Mock(return_value={"Search": body}), raise_for_status=Mock())
    return get


FILLER = [(str(5000 + i), "000100", "별표") for i in range(99)]


class TestListPageFailure:
    @pytest.fixture(autouse=True)
    def no_wait(self, monkeypatch):
        monkeypatch.setattr("scripts.core.run_report.time.sleep", lambda seconds: None)

    def audit(self, db, items, get, fetch):
        report = start_run_report("law")
        return report, annex_audit.audit_skipped("law", items, db=db, fetch=fetch, get=get)

    def test_failed_page_is_recorded_and_the_rest_is_still_audited(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 3)
        items, _ = many(3)
        # 1쪽: 100 은 별표 하나(저장에 없음), 2쪽(실패): 101, 3쪽: 없음. 102 는 어디에도 없다.
        rows = [("100", "000100", "별표"), *FILLER, ("101", "000100", "별표"), *FILLER, ("7", "000100", "별표")]
        calls = []
        report, failed = self.audit(db, items, paged_list_api(rows, broken={("1492000", 2)}, calls=calls),
                                    lambda target, doc_id: law_record(1))
        assert ("1492000", 3) in calls and ("1790365", 1) in calls
        assert failed == ["law:annex-list:1492000:list-page:2"]
        assert "2쪽" in report.annex_failures[failed[0]]["detail"] and not report.failed_targets
        assert report.annex_counts["list_page_failed"] == 1 and report.annex_counts["filled"] == 1
        # 못 받은 쪽에 있었을 수 있는 문서는 '대조함·누락 없음'도 '목록에 없음'도 아니다.
        assert (report.annex_counts["checked"], report.annex_counts["list_unknown"],
                report.annex_counts["unlisted"], report.annex_counts["check_failed"]) == (1, 2, 0, 0)

    def test_listed_document_that_looks_complete_is_not_judged_when_a_page_is_missing(self, db, monkeypatch):
        save_law(monkeypatch, annexes=(1,))
        rows = [("100", "000100", "별표"), *FILLER, ("100", "000200", "별표")]
        report, _ = self.audit(db, [item()], paged_list_api(rows, broken={("1492000", 2)}), never_fetch)
        assert (report.annex_counts["checked"], report.annex_counts["list_unknown"]) == (0, 1)

    def test_first_page_failure_of_one_org_keeps_the_other(self, db, monkeypatch):
        save_law(monkeypatch)
        report, failed = self.audit(db, [item()], paged_list_api([("100", "000100", "별표")],
                                    broken={("1790365", 1)}), lambda target, doc_id: law_record(1))
        assert failed == ["law:annex-list:1790365:list-page:1"] and report.annex_counts["filled"] == 1

    def test_every_page_failing_is_a_failed_audit(self, db, monkeypatch):
        save_law(monkeypatch)
        report, failed = self.audit(db, [item()], paged_list_api(
            [], broken={("1492000", 1), ("1790365", 1)}), never_fetch)
        assert failed == ["law:annex-list"] == list(report.annex_failures)  # 장애 하나는 한 번만 센다
        assert dict(report.annex_counts) == {"check_failed": 1}
        assert "끊김" in report.annex_failures["law:annex-list"]["detail"]


class TestNothingToCompare:
    def test_list_api_is_not_called_when_no_skipped_item_is_stored(self, db, monkeypatch):
        save_law(monkeypatch)
        calls = []
        report = start_run_report("law")
        failed = annex_audit.audit_skipped("law", [item(many_url(777))], db=db, fetch=never_fetch,
                                           get=list_api([("777", "000100", "별표")], calls))
        assert (failed, calls, dict(report.annex_counts)) == ([], [], {})


class TestTimeLimit:
    def test_nothing_is_called_when_the_time_budget_is_already_spent(self, db, monkeypatch):
        save_law(monkeypatch)
        calls = []
        report = start_run_report("law")
        report.deadline = 0.0
        failed = annex_audit.audit_skipped("law", [item()], db=db, fetch=never_fetch, get=list_api([], calls))
        assert (failed, calls) == ([], [])
        assert dict(report.annex_counts) == {"check_skipped": 1, "unchecked": 1}

    def test_nothing_is_called_after_the_daily_run_deadline(self, db, monkeypatch):
        save_law(monkeypatch)
        calls = []
        report = start_run_report("law")
        annex_audit.audit_skipped("law", [item(upcoming=True)], db=db, fetch=never_fetch,
                                  get=list_api([], calls), stop_at=1.0)
        assert calls == [] and report.annex_counts["check_skipped"] == 1

    def test_listing_stops_between_pages(self, db, monkeypatch):
        save_law(monkeypatch)
        now, calls = [0.0], []
        api = paged_list_api([("1", "000100", "별표")] * 300, calls=calls)

        def get(url, params=None, timeout=None):
            now[0] += 700
            return api(url, params=params, timeout=timeout)

        report = start_run_report("law")
        annex_audit.audit_skipped("law", [item()], db=db, fetch=never_fetch, get=get,
                                  time_limit_seconds=1200, clock=lambda: now[0])
        assert calls == [("1492000", 1), ("1492000", 2)]
        assert (report.annex_counts["unchecked"], report.annex_counts["checked"],
                report.annex_counts["unlisted"]) == (1, 0, 0)

    def test_stops_between_annexes_of_one_document_and_reports_the_rest(self, db, monkeypatch):
        save_law(monkeypatch)
        now, extracted = [0.0], []

        def slow_extract(content, name):
            extracted.append(name)
            now[0] += 800
            return parsed()

        report = start_run_report("law")
        failed = annex_audit.audit_skipped(
            "law", [item()], db=db, fetch=lambda target, doc_id: law_record(1, 2, 3, 4),
            get=list_api([("100", f"{n:04d}00", "별표") for n in (1, 2, 3, 4)]), extract=slow_extract,
            time_limit_seconds=1200, clock=lambda: now[0])
        assert extracted == ["a1.pdf", "a2.pdf"] and failed == []
        assert {k: report.annex_counts[k] for k in ("missing", "filled", "deferred_annexes", "deferred_documents",
                                                    "failed")} == {
            "missing": 4, "filled": 2, "deferred_annexes": 2, "deferred_documents": 1, "failed": 0}
        assert {row["metadata"]["total_articles"] for row in rows_of(db)} == {4}

    def test_crawl_passes_the_deadline_counted_from_the_daily_run_start(self, monkeypatch):
        import crawl
        from scripts.core.config import get_scraper_config
        monkeypatch.setenv(crawl.RUN_STARTED_AT_ENV, "1000")
        audit = Mock(return_value=[])
        monkeypatch.setattr(annex_audit, "audit_skipped", audit)
        asyncio.run(crawl.check_skipped_annexes(get_scraper_config("law"), [item()], 9999.0))
        assert audit.call_args.kwargs == {"stop_at": 1000 + 110 * 60}

    def test_manual_run_counts_the_deadline_from_the_scraper_start(self, monkeypatch):
        """일일 실행 시작 시각이 없으면 대조 시작이 아니라 수집기 시작부터 센다."""
        import crawl
        monkeypatch.delenv(crawl.RUN_STARTED_AT_ENV, raising=False)
        now = [5000.0]
        monkeypatch.setattr(crawl.time, "time", lambda: now[0])

        async def fetch_urls(start_url, max_pages_arg):
            now[0] += 3000  # 목록 수집에 걸린 시간
            return [item()]

        modules = {"scripts.law.logic.list_scraper": Mock(fetch_urls=fetch_urls),
                   "scripts.law.logic.scraper": Mock()}
        audit = Mock(return_value=[])
        with patch.object(crawl, "import_module", side_effect=modules.__getitem__), \
                patch.object(crawl, "get_crawled_effective_dates", return_value={LAW_URL: "2026-01-01"}), \
                patch.object(annex_audit, "audit_skipped", audit):
            asyncio.run(crawl.run_single_scraper("law", 1, None, "update"))
        assert audit.call_args.kwargs == {"stop_at": 5000 + 110 * 60}


class TestArticleIndex:
    @pytest.mark.parametrize("total, indexes, expected", [(10, (1, 2), 11), (2, (1, 7), 8)])
    def test_new_row_follows_the_larger_of_total_and_index_and_total_never_shrinks(
            self, db, monkeypatch, total, indexes, expected):
        """일부 행이 빠진 문서(저장 total 10, 남은 index 1·2)."""
        save_law(monkeypatch)
        for row, index in zip(rows_of(db), indexes):
            row["metadata"].update(total_articles=total, article_index=index)
        start_run_report("law")
        annex_audit.audit_skipped("law", [item()], db=db, fetch=lambda target, doc_id: law_record(1),
                                  get=list_api([("100", "000100", "별표")]))
        added = rows_of(db, number="별표1")[0]["metadata"]
        assert added["article_index"] == expected
        assert {row["metadata"]["total_articles"] for row in rows_of(db)} == {expected}


class TestTotalSyncFailure:
    """별표를 넣은 뒤 total_articles 맞추기가 실패해도 넣은 별표는 채움으로 남고, 다음 실행이 다시 맞춘다."""

    def audit(self, db, listed=(("100", "000100", "별표"), ("100", "000200", "별표")), fetch=None):
        report = start_run_report("law")
        failed = annex_audit.audit_skipped("law", [item()], db=db, get=list_api(list(listed)),
                                           fetch=fetch or (lambda t, d: law_record(1, 2)))
        return report, failed

    @staticmethod
    def totals(db):
        return sorted(row["metadata"]["total_articles"] for row in rows_of(db))

    def test_filled_annexes_are_kept_and_the_failure_is_recorded_separately(self, db, monkeypatch):
        save_law(monkeypatch)
        db["law"].fail_update = lambda update, filter_: "metadata.total_articles" in update.get("$set", {})
        report, failed = self.audit(db)
        assert (report.annex_counts["filled"], report.annex_counts["failed"],
                report.annex_counts["total_sync_failed"]) == (2, 0, 1)
        assert failed == ["law:annex:doc:100:total"] and "write failed" in report.annex_failures[failed[0]]["detail"]
        assert len(rows_of(db, number="별표1") + rows_of(db, number="별표2")) == 2
        assert self.totals(db) == [2, 2, 3, 4]

    @staticmethod
    def fail_first_total_write(db):
        failures = []

        def once(update, filter_):
            if failures or "metadata.total_articles" not in update.get("$set", {}):
                return False
            failures.append(True)
            return True
        db["law"].fail_update = once

    def test_a_failed_sync_is_retried_at_the_end_of_the_same_run(self, db, monkeypatch):
        save_law(monkeypatch)
        self.fail_first_total_write(db)
        report, failed = self.audit(db)
        assert (failed, report.annex_failures) == ([], {})
        assert (report.annex_counts["total_resynced"], report.annex_counts["total_sync_failed"]) == (1, 0)
        assert self.totals(db) == [4, 4, 4, 4]

    def test_the_retry_counts_the_stored_rows_instead_of_raising_them_to_the_largest_value(self, db, monkeypatch):
        """대표 행(조문·별표)만 센다. 검색 조각·꺼진 행은 세지 않고, 큰 옛 값으로 끌어올리지 않는다."""
        save_law(monkeypatch)
        stale = rows_of(db)[0]
        stale["metadata"]["total_articles"] = 9
        part, retired = copy.deepcopy(stale), copy.deepcopy(stale)
        part.update(_id=500, chunk_id="part")
        part["metadata"]["search_only"] = True
        retired.update(_id=501, chunk_id="retired")
        retired["metadata"]["is_active"] = False
        db["law"].docs += [part, retired]
        self.fail_first_total_write(db)
        report, failed = self.audit(db)
        assert failed == [] and report.annex_counts["total_resynced"] == 1
        assert {row["metadata"]["total_articles"] for row in rows_of(db) if row["metadata"]["is_active"]} == {4}
        assert retired["metadata"]["total_articles"] == 9

    def test_the_retry_does_not_touch_rows_that_already_have_the_value(self, db, monkeypatch):
        save_law(monkeypatch)
        calls = []

        def second_write_fails_once(update, filter_):
            if "metadata.total_articles" not in update.get("$set", {}):
                return False
            calls.append(filter_["_id"])
            return len(calls) == 2
        db["law"].fail_update = second_write_fails_once
        report, failed = self.audit(db)
        assert failed == [] and report.annex_counts["total_resynced"] == 1
        assert calls.count(calls[0]) == 1 and self.totals(db) == [4, 4, 4, 4]

    def test_without_a_failure_record_differing_totals_are_left_alone(self, db, monkeypatch):
        save_law(monkeypatch, annexes=(1,))
        rows_of(db)[0]["metadata"]["total_articles"] = 9
        stored = copy.deepcopy(db["law"].docs)
        report, failed = self.audit(db, [("100", "000100", "별표")], fetch=never_fetch)
        assert failed == [] and not report.annex_counts["total_resynced"]
        assert db["law"].docs == stored

    def test_the_next_run_does_not_resync_a_document_that_failed_before(self, db, monkeypatch):
        save_law(monkeypatch)
        db["law"].fail_update = lambda update, filter_: "metadata.total_articles" in update.get("$set", {})
        self.audit(db)
        db["law"].fail_update = None
        stored = copy.deepcopy(db["law"].docs)
        report, failed = self.audit(db, fetch=never_fetch)
        assert failed == [] and not report.annex_counts["total_resynced"]
        assert db["law"].docs == stored

    def test_resync_failure_is_reported_and_the_audit_continues(self, db, monkeypatch):
        save_law(monkeypatch)
        rows_of(db)[0]["metadata"]["total_articles"] = 9
        db["law"].fail_update = lambda update, filter_: "metadata.total_articles" in update.get("$set", {})
        report, failed = self.audit(db, [("100", "000100", "별표")], fetch=lambda t, d: law_record(1))
        assert "law:annex:doc:100:total" in failed and report.annex_counts["filled"] == 1

    def test_manual_backfill_reports_it_too(self, db, monkeypatch):
        from scripts.migrations import annex_backfill as backfill
        save_law(monkeypatch)
        db["law"].fail_update = lambda update, filter_: "metadata.total_articles" in update.get("$set", {})
        lines = []
        totals = backfill.run(db, ["law"], only="missing", apply=True, fetch=lambda t, d: law_record(1),
                              interval=0, out=lines.append)
        assert (totals["filled"], totals["failed"]) == (1, 1) and "total_articles" in "\n".join(lines)


class TestDetailCallPause:
    def test_every_detail_call_waits_the_list_interval(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 3)
        items, listed = many(3)
        items[0]["is_upcoming"] = True
        events = []
        start_run_report("law")
        annex_audit.audit_skipped("law", items, db=db, get=list_api(listed), pause_seconds=1.0,
                                  sleep=events.append,
                                  fetch=lambda t, d: events.append("call") or law_record(1))
        assert events == [1.0, "call"] * 3

    def test_real_runs_pause_by_default(self, db, monkeypatch):
        save_law(monkeypatch)
        monkeypatch.setattr(annex_audit, "fetch_listed_annexes",
                            lambda *a, **k: {"100": annex_audit.Counter({"별표1": 1})})
        waits = []
        start_run_report("law")
        annex_audit.audit_skipped("law", [item()], db=db, sleep=waits.append, fetch=lambda t, d: law_record(1))
        assert waits == [annex_audit.LIST_PAUSE_SECONDS] and annex_audit.LIST_PAUSE_SECONDS > 0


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

    def test_annex_failures_are_listed_but_not_counted_as_document_failures(self):
        from scripts.core.run_report import note_annex, note_annex_failure
        seen = []

        def audit(collection, items, **kwargs):
            seen.append((collection, items))
            note_annex("checked", 1)
            note_annex("missing", 2)
            note_annex("failed")
            return [note_annex_failure("annex:doc:100", "시험법", "기타 오류", "broken")]

        result = self.run([item()], audit)
        assert seen == [("law", [item()])]
        assert result["annex"] == {"checked": 1, "missing": 2, "failed": 1}
        assert (result["status"], result["total_failed"], result["failed_targets"]) == ("success", 0, [])
        assert result["annex_failed_targets"] == ["law:annex:doc:100"] and not result["failure_reasons"]
        assert result["failed_documents"] == [
            {"target": "law:annex:doc:100", "title": "시험법", "reason": "기타 오류", "detail": "broken"}]

    def test_audit_crash_is_reported_without_losing_the_run(self):
        result = self.run([item()], Mock(side_effect=RuntimeError("db down")))
        assert result["status"] == "success" and result["annex_failed_targets"] == ["law:annex-audit"]
        assert (result["total_urls"], result["total_failed"], result["annex"]) == (1, 0, {"check_failed": 1})


class TestReports:
    SCRAPERS = {"law": {"status": "success", "total_urls": 10, "skipped": 10, "total_failed": 0,
                        "annex": {"checked": 10, "missing": 3, "filled": 2, "failed": 1, "table_held": 1,
                                  "unmatched": 2, "unlisted": 4},
                        "annex_failed_targets": ["law:annex:doc:1"], "failed_targets": [],
                        "failed_documents": [{"target": "law:annex:doc:1", "title": "시험법",
                                              "reason": "기타 오류", "detail": "broken"}]}}

    def message(self, scrapers):
        from scripts.core.config import SCRAPERS
        from scripts.notify.daily_summary import build_message
        done = {name: {"status": "success", "total_urls": 1, "skipped": 1} for name in SCRAPERS}
        return build_message({**done, **scrapers}, duration_min=1, attempts=1, date_str="d")["embeds"][0]

    def test_daily_summary_shows_annex_numbers_without_turning_error(self):
        embed = self.message(self.SCRAPERS)
        text = embed["description"]
        assert ("📎 법령 별표: 대조 10건 · 누락 3 · 채움 2 · 채우기 실패 문서 1 · 목록·상세 번호 불일치 문서 2 "
                "· 목록에 없어 판단 안 함 4 · 표 복원 보류 1") in text
        assert "[INFO]" in embed["footer"]["text"] and "실패 원인" not in text
        assert "📎 별표 실패 1건" in text and "실패 문서 1건" not in text

    def test_attachment_includes_annex_failures(self):
        from scripts.notify.daily_summary import failed_document_rows
        assert [row["target"] for row in failed_document_rows(self.SCRAPERS)] == ["law:annex:doc:1"]

    @pytest.mark.parametrize("targets, line", [
        (["law:annex-list:1492000:list-page:2", "law:annex-list", "law:annex-audit"],
         "📎 별표 목록·대조 실패 3건의 대상·원인·상세는 첨부 파일에 있습니다."),
        (["law:annex-list:1492000:list-page:2", "law:annex:doc:1"],
         "📎 별표 실패 1건 · 별표 목록·대조 실패 1건의 대상·원인·상세는 첨부 파일에 있습니다."),
        (["law:doc:2", "law:annex:doc:1", "law:annex:doc:1:total", "law:annex-audit"],
         "📎 실패 문서 1건 · 별표 실패 2건 · 별표 목록·대조 실패 1건의 대상·원인·상세는 첨부 파일에 있습니다."),
        (["law:doc:2"], "📎 실패 문서 1건의 문서명·원인·상세는 첨부 파일에 있습니다."),
    ])
    def test_annex_failures_are_not_counted_as_failed_documents(self, targets, line):
        text = self.message({"law": {
            "status": "success", "total_urls": 1, "skipped": 1, "annex": {"list_page_failed": 1},
            "annex_failed_targets": targets,
            "failed_documents": [{"target": t, "title": "", "reason": "", "detail": ""} for t in targets]}})
        assert line in text["description"]

    def test_capped_mismatch_candidates_are_shown(self):
        text = self.message({"law": {"status": "success", "total_urls": 1, "skipped": 1,
                                     "annex": {"unmatched": 10, "unmatched_capped": 5}}})["description"]
        assert "번호 불일치 상한으로 확인 안 한 문서 5" in text

    def test_audit_that_could_not_run_is_a_warning(self):
        embed = self.message({"law": {"status": "success", "total_urls": 1, "skipped": 1,
                                      "annex": {"check_failed": 1}}})
        assert "[WARN]" in embed["footer"]["text"] and "대조 실패 1" in embed["description"]

    def test_extract_failures_are_counted_as_annexes_not_documents(self):
        report = start_run_report("law")
        record = law_record(1, 2)
        broken = Mock(side_effect=RuntimeError("추출 실패"))
        _, failures = lawgokr_annex.collect_annex_articles("law", record, Mock(), extract=broken)
        assert (failures, report.annex_counts["extract_failed"]) == (1, 2)
        text = self.message({"law": {"status": "success", "total_urls": 1, "skipped": 1,
                                     "annex": dict(report.annex_counts)}})["description"]
        assert "수집 중 추출 실패 별표 2" in text

    @pytest.mark.parametrize("key, label", [("list_page_failed", "목록 쪽 실패 1"),
                                            ("check_skipped", "시간 부족으로 대조 건너뜀 1"),
                                            ("unchecked", "시간 부족 미대조 1"),
                                            ("upcoming_unreadable", "시행 예정본 상세 실패 문서 1")])
    def test_partial_or_skipped_audit_is_a_warning(self, key, label):
        embed = self.message({"law": {"status": "success", "total_urls": 1, "skipped": 1, "annex": {key: 1}}})
        assert "[WARN]" in embed["footer"]["text"] and label in embed["description"]

    @pytest.mark.parametrize("key, label", [("unchecked", "별표 미대조 3"),
                                            ("upcoming_unreadable", "별표 시행 예정 상세 실패 3")])
    def test_batch_summary_shows_an_audit_that_was_cut_short(self, key, label):
        from scripts.report.batch_result import build_batch_result
        result, _ = build_batch_result(
            {"law": {"status": "success", "total_urls": 1, "annex": {key: 3}}}, missing_attempt=False,
            last_crawl_exit_code=0, refresh_exit_code=0, attempts=1, duration_minutes=1)
        assert label in result["summary"] and result["failed"] == 0

    @pytest.mark.parametrize("key, batch, daily", [
        ("list_unknown", "판단 못 함 3", "목록 일부 실패로 판단 못 함 문서 3"),
        ("deferred_documents", "다음 실행 문서 3", "다음 실행 문서 3"),
        ("deferred_annexes", "미룬 별표 3", "시간 부족으로 미룬 별표 3"),
        ("unmatched_capped", "상한 미확인 3", "번호 불일치 상한으로 확인 안 한 문서 3"),
        ("total_sync_failed", "개수 맞춤 실패 3", "total_articles 맞춤 실패 문서 3"),
        ("total_resynced", "개수 다시 맞춤 3", "total_articles 다시 맞춘 문서 3")])
    def test_both_summaries_show_deferred_unjudged_and_capped_counts(self, key, batch, daily):
        from scripts.report.batch_result import build_batch_result
        scrapers = {"law": {"status": "success", "total_urls": 1, "skipped": 1, "annex": {key: 3}}}
        result, _ = build_batch_result(scrapers, missing_attempt=False, last_crawl_exit_code=0,
                                       refresh_exit_code=0, attempts=1, duration_minutes=1)
        assert batch in result["summary"] and result["failed"] == 0
        assert daily in self.message(scrapers)["description"]

    def test_batch_summary_shows_annex_numbers_without_counting_them_failed(self):
        from scripts.report.batch_result import build_batch_result
        result, _ = build_batch_result(self.SCRAPERS, missing_attempt=False, last_crawl_exit_code=0,
                                       refresh_exit_code=0, attempts=1, duration_minutes=1)
        assert (result["failed"], result["failedTargets"]) == (0, [])
        assert "별표 누락 3 채움 2 실패 1 번호 불일치 2 표 복원 보류 1" in result["summary"]


def test_list_kind_filter_matches_detail_rule():
    rows = [{"관련법령일련번호": "1", "별표번호": "000100", "별표종류": " 별표 "},
            {"관련법령일련번호": "1", "별표번호": "000200", "별표종류": "서식"}]
    assert dict(annex_audit.listed_annexes(rows)["1"]) == {"별표1": 1}


class TestBodylessResponseIsAWarningNotAMismatch:
    """2차 3번: 정비 도구가 본체 없는 응답(no_body, C)을 번호 불일치로 세지 않고 경고 건수로 남긴다."""

    def test_daily_fill_counts_no_body_as_warning_not_unmatched(self, db, monkeypatch):
        save_many_laws(db, monkeypatch, 1)
        items, listed = many(1)
        report = start_run_report("law")
        failed = annex_audit.audit_skipped("law", items, db=db, get=list_api(listed),
                                           fetch=lambda t, d: {"다른": "응답"})
        assert failed == []
        assert (report.annex_counts["unmatched"], report.annex_counts["no_body"]) == (0, 1)
        assert report.annex_counts["missing_documents"] == 0 and report.annex_counts["failed"] == 0
