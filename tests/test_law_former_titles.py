"""옛 법령 이름(metadata.former_titles) — 연혁 해석, 일일 저장 경로, 백필(crawler#95)."""
import io
import json
from unittest.mock import Mock, patch

import pytest

from scripts.core import law_former_titles
from scripts.core.law_former_titles import fetch_former_titles, former_titles, stored_former_titles
from scripts.core.lawgokr_openapi import OpenApiError
from scripts.law.logic import scraper as law_scraper
from scripts.migrations import law_former_titles_backfill as backfill
from scripts.notify import daily_summary
from scripts.report import batch_result
from scripts.core import run_report
import crawl


def row(name, effective, code="연혁", law_id="000130"):
    return {"법령명한글": name, "법령ID": law_id, "시행일자": effective, "공포일자": effective, "현행연혁코드": code}


HISTORY = [
    row("남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률", "20250223", "현행"),
    row("남녀고용평등법", "20070411"),
    row("남녀고용평등과 일·가정 양립 지원에 관한 법률", "20080622"),  # 가운뎃점 모양만 다름
    row("남녀고용평등법", "19880401"),
]


CURRENT = "남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률"


def test_current_name_and_dot_variants_are_not_former():
    assert former_titles(HISTORY, "000130", CURRENT) == ["남녀고용평등법"]


def test_title_with_abbreviation_is_matched():
    assert former_titles(HISTORY, "000130", CURRENT + "( 약칭: 남녀고용평등법 )") == ["남녀고용평등법"]


def test_spacing_variants_merge_to_latest_spelling_in_age_order():
    history = [row("옛법", "19900101"), row("근로자의날제정에관한법률", "19940309"),
               row("근로자의 날 제정에 관한 법률", "20160127"), row("노동절 제정에 관한 법률", "20261106", "현행")]
    assert former_titles(history, "000130", "노동절 제정에 관한 법률") == ["옛법", "근로자의 날 제정에 관한 법률"]


RENAME_PENDING = [row("처음 법", "19900101"), row("지금 법", "20200101", "현행"), row("새 법", "20300101", "시행예정")]


def test_upcoming_version_knows_the_current_name():
    assert former_titles(RENAME_PENDING, "000130", "새 법") == ["처음 법", "지금 법"]


def test_current_and_old_versions_do_not_see_later_names():
    assert former_titles(RENAME_PENDING, "000130", "지금 법") == ["처음 법"]
    assert former_titles(RENAME_PENDING, "000130", "처음 법") == []


@pytest.mark.parametrize("title", ["목록에 아직 없는 법", ""])
def test_title_missing_from_history_is_not_guessed(title):
    assert former_titles(RENAME_PENDING, "000130", title) is None


def test_repealed_law_uses_its_own_title():
    history = [row("처음 규정", "19900101"), row("마지막 규정", "20200101")]
    assert former_titles(history, "000130", "마지막 규정") == ["처음 규정"]


def test_other_law_rows_are_ignored():
    assert former_titles(HISTORY + [row("딴 법", "19800101", law_id="999999")], "000130", CURRENT) == ["남녀고용평등법"]


def api(*rows):
    response = Mock()
    response.json.return_value = {"LawSearch": {"totalCnt": str(len(rows)), "law": list(rows)}}
    return lambda *a, **k: response


@pytest.mark.parametrize("rows, reason", [((), "no_history"), (("딴 이름",), "title_mismatch")])
def test_unchecked_reasons(rows, reason):
    get = api(*[row(name, "20200101") for name in rows])
    assert fetch_former_titles("000130", "법", get=get, sleep=lambda s: None) == (None, reason)


def test_request_error_is_a_reason_not_an_exception():
    with patch("scripts.core.law_former_titles.search", side_effect=OpenApiError("down")):
        assert fetch_former_titles("000130", "법", sleep=lambda s: None) == (None, "fetch_failed")


class Repo:
    def __init__(self):
        self.saved, self.marks, self.collection = [], [], Mock()
        self.collection.find.return_value = []
        self.collection.find_one.return_value = None

    def upsert_with_change_detection(self, doc):
        self.saved.append(doc)
        return doc["doc_id"], {"action": "insert", "version": 1, "changed_fields": []}

    def retire_annex_search_parts(self, parent, keep):
        pass

    def retire_whole_rows(self, doc_id):
        return 0

    def mark_save_complete(self, source_url, complete):
        self.marks.append(complete)


def save(fetch, stable="000130", record={}, annex=([], 0)):
    repo = Repo()
    doc = {"doc_id": "1", "title": "새 법", "sub_title": "부제",
           "content": "[제1조(목적)]\n목적.\n\n[제2조(정의)]\n뜻.",
           "metadata": {"source_url": "https://example.invalid/1", "effective": "2026-01-05", "is_active": True}}
    with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
         patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
         patch.object(law_scraper, "read_stable_law_id", return_value=stable), \
         patch.object(law_scraper, "fetch_record", return_value=record), \
         patch.object(law_scraper, "collect_annex_articles", return_value=annex), \
         patch.object(law_scraper, "fetch_former_titles", side_effect=fetch):
        result = law_scraper.save_to_mongodb(doc)
    return result, repo


def found(names):
    return lambda law_id, title: (names, None)


def test_daily_save_puts_former_titles_on_every_row():
    result, repo = save(found(["옛 법"]))
    assert result == "new_version"
    assert [r["metadata"]["former_titles"] for r in repo.saved] == [["옛 법"], ["옛 법"]]
    repo.collection.update_many.assert_not_called()


def test_daily_save_without_former_names_clears_stored_value():
    _, repo = save(found([]))
    assert all("former_titles" not in r["metadata"] for r in repo.saved)
    assert [call.args[1] for call in repo.collection.update_many.call_args_list] == [
        {"$unset": {"metadata.former_titles": ""}}]
    query = repo.collection.update_many.call_args.args[0]
    assert (query["metadata.law_id"], query["title"]) == ("000130", "새 법") and "doc_id" not in query


@pytest.mark.parametrize("stable, record, answer, reason", [
    ("000130", {"법령": {}}, (None, "fetch_failed"), "fetch_failed"),
    ("000130", {"법령": {}}, (None, "title_mismatch"), "title_mismatch"),
    (None, {"법령": {}}, ([], None), "no_law_id"),
    (None, None, ([], None), "fetch_failed"),
])
def test_daily_save_that_cannot_check_inherits_stored_names(stable, record, answer, reason):
    with patch.object(law_scraper, "note_former_unknown") as noted, \
         patch.object(law_scraper, "stored_former_titles", return_value=["이어받은 법"]) as inherited:
        result, repo = save(lambda *a: answer, stable=stable, record=record)
    assert result == "new_version" and repo.marks == [True]
    noted.assert_called_once_with(reason)
    assert inherited.call_args.args[1] == stable
    assert all(r["metadata"]["former_titles"] == ["이어받은 법"] for r in repo.saved)
    repo.collection.update_many.assert_not_called()


def test_daily_save_that_fails_leaves_stored_values():
    def boom(self, doc):
        raise RuntimeError("write")
    with patch.object(Repo, "upsert_with_change_detection", boom):
        result, repo = save(found([]))
    assert result == "" and repo.collection.update_many.call_args_list == []


@pytest.mark.parametrize("law_id", ["000130", None])
def test_stored_names_come_only_from_rows_of_the_same_name(law_id):
    asked = {}

    class Rows:
        def find(self, query, projection):
            asked.update(query)
            return [{"title": "지금 법", "metadata": {"effective": "2024-01-01", "former_titles": ["옛 값"]}},
                    {"title": "지금 법(약칭: 지금)", "metadata": {"effective": "2025-01-01", "former_titles": ["처음 법"]}},
                    {"title": "지금 법", "metadata": {"effective": "99991231", "former_titles": ["미상 값"]}},
                    {"title": "나중 법", "metadata": {"effective": "2026-01-01", "former_titles": ["처음 법", "지금 법"]}}]

    assert stored_former_titles(Rows(), law_id, "지금 법") == ["처음 법"]
    assert asked["$or"] == [{"title": "지금 법"}] + ([{"metadata.law_id": law_id}] if law_id else [])
    assert stored_former_titles(Rows(), law_id, "아직 없는 법") == []


def test_failed_inherit_lookup_saves_without_the_field():
    with patch.object(law_scraper, "note_former_unknown") as noted, \
         patch.object(law_scraper, "stored_former_titles", side_effect=RuntimeError("read")):
        result, repo = save(lambda *a: (None, "title_mismatch"))
    assert result == "new_version" and all("former_titles" not in r["metadata"] for r in repo.saved)
    noted.assert_called_once_with("title_mismatch")


def test_history_calls_wait_their_gap_under_a_shared_lock():
    held = []
    fetch_former_titles("000130", "법", get=api(), sleep=lambda s: held.append((s, law_former_titles._call_gap.locked())))
    assert held == [(1.0, True)] and not law_former_titles._call_gap.locked()


def test_daily_history_request_is_not_retried():
    calls = []

    def down(url, params=None, timeout=None):
        calls.append(url)
        raise ConnectionError("down")

    assert fetch_former_titles("000130", "법", get=down, sleep=lambda s: None) == (None, "fetch_failed")
    assert len(calls) == 1


class Laws:
    def __init__(self, rows):
        self.rows, self.updates = rows, []

    def find(self, query, projection):
        return self.rows

    def update_many(self, query, update):
        self.updates.append((query, update))
        return Mock(modified_count=len(query["_id"]["$in"]))


def laws():
    return Laws([{"_id": 1, "title": "지금 법", "metadata": {"law_id": "000130"}},
                 {"_id": 2, "title": "지금 법", "metadata": {"law_id": "000130", "former_titles": ["처음 법"]}},
                 {"_id": 3, "title": "새 법", "metadata": {"law_id": "000130"}},
                 {"_id": 4, "title": "처음 법", "metadata": {"law_id": "000130", "former_titles": ["낡은 값"]}}])


def run_backfill(collection, **kwargs):
    return backfill.run({"law": collection}, fetch=lambda law_id: RENAME_PENDING, sleep=lambda s: None,
                        out=lambda *a: None, **kwargs)


def test_backfill_preview_counts_without_writing():
    collection = laws()
    stat = run_backfill(collection)
    assert (stat["laws"], stat["laws_with_former_titles"], stat["rows_to_write"], stat["rows_written"]) == (1, 1, 2, 0)
    assert stat["kept_without_history"] == 1 and collection.updates == []


def test_backfill_apply_sets_value_per_title_and_backs_up():
    collection, saved = laws(), io.StringIO()
    stat = run_backfill(collection, apply=True, backup=saved)
    assert stat["rows_written"] == 2
    assert collection.updates == [
        ({"_id": {"$in": [3]}}, {"$set": {"metadata.former_titles": ["처음 법", "지금 법"]}}),
        ({"_id": {"$in": [1]}}, {"$set": {"metadata.former_titles": ["처음 법"]}})]
    assert [json.loads(line) for line in saved.getvalue().splitlines()] == [
        {"_id": 3, "law_id": "000130", "before": None}, {"_id": 1, "law_id": "000130", "before": None}]


def test_backfill_clear_unsets_only_rows_without_former_names():
    collection, saved = laws(), io.StringIO()
    stat = run_backfill(collection, apply=True, backup=saved, clear=True)
    assert (stat["rows_to_clear"], stat["rows_cleared"], stat["kept_without_history"]) == (1, 1, 0)
    assert ({"_id": {"$in": [4]}}, {"$unset": {"metadata.former_titles": ""}}) in collection.updates
    assert json.loads(saved.getvalue().splitlines()[-1])["before"] == ["낡은 값"]


def test_backfill_apply_requires_backup():
    with pytest.raises(SystemExit):
        backfill.main(["--apply"])


def test_unknown_former_names_are_counted_apart_from_annexes():
    scrapers = {"law": {"former_unknown": {"no_history": 1, "fetch_failed": 2}}}
    assert daily_summary.former_title_lines(scrapers) == ["🏷 법령 옛 이름 확인 못 함 3건(조회 실패 2 · 연혁 없음 1)"]
    assert daily_summary.annex_lines(scrapers) == [] and batch_result.annex_totals(scrapers) == {}
    result, _ = batch_result.build_batch_result(scrapers, missing_attempt=False, last_crawl_exit_code=0,
                                                refresh_exit_code=0, attempts=1, duration_minutes=1)
    assert "옛 이름 미확인 3" in result["summary"]
    report = run_report.start_run_report("law")
    run_report.note_former_unknown("no_history")
    assert crawl.annex_result(report) == {"former_unknown": {"no_history": 1}}


def test_backfill_skips_titles_that_match_no_name():
    collection = Laws([{"_id": 9, "title": "다른 표기", "metadata": {"law_id": "000130", "former_titles": ["둔다"]}}])
    stat = run_backfill(collection, apply=True, backup=io.StringIO(), clear=True)
    assert (stat["rows_title_mismatch"], collection.updates) == (1, [])


def test_backfill_pads_law_id_and_fails_when_nothing_is_found():
    with patch.object(backfill, "run", return_value={"fetch_failed": 0, "law_ids_not_found": 1}) as run, \
         patch("scripts.core.database.mongo_client.get_mongo_db", return_value=None):
        assert backfill.main(["--law-id", "130"]) == 1
    assert run.call_args.kwargs["law_ids"] == {"000130"}


def test_backfill_law_without_history_is_not_a_failure():
    collection = laws()
    stat = backfill.run({"law": collection}, fetch=lambda law_id: [], sleep=lambda s: None, out=lambda *a: None,
                        apply=True, backup=io.StringIO(), clear=True)
    assert (stat["no_history"], stat["fetch_failed"], collection.updates) == (1, 0, [])


def test_backfill_counts_rows_whose_law_id_is_not_a_number():
    collection = Laws([{"_id": 9, "title": "어떤 법", "metadata": {"law_id": "어떤 법"}}])
    asked = []
    stat = backfill.run({"law": collection}, fetch=asked.append, sleep=lambda s: None, out=lambda *a: None)
    assert (stat["laws"], stat["rows_not_law_id"], stat["fetch_failed"], asked) == (0, 1, 0, [])
