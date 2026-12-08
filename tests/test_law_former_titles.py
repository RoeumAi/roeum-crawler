"""옛 법령 이름(metadata.former_titles) — 연혁 해석, 일일 저장 경로, 백필(crawler#95)."""
import io
import json
from unittest.mock import Mock, patch

import pytest

from scripts.core.law_former_titles import fetch_former_titles, former_titles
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


def test_title_missing_from_history_takes_past_names_but_not_the_current_one():
    assert former_titles(RENAME_PENDING, "000130", "목록에 아직 없는 법") == ["처음 법"]


def test_repealed_law_uses_its_own_title():
    history = [row("처음 규정", "19900101"), row("마지막 규정", "20200101")]
    assert former_titles(history, "000130", "마지막 규정") == ["처음 규정"]


def test_other_law_rows_are_ignored():
    assert former_titles(HISTORY + [row("딴 법", "19800101", law_id="999999")], "000130", CURRENT) == ["남녀고용평등법"]


def api(*rows):
    response = Mock()
    response.json.return_value = {"LawSearch": {"totalCnt": str(len(rows)), "law": list(rows)}}
    return lambda *a, **k: response


def test_law_not_yet_in_history_is_unknown_not_an_error():
    assert fetch_former_titles("000130", "법", get=api(), sleep=lambda s: None) is None


def test_request_error_is_still_raised():
    def down(*a, **k):
        raise OpenApiError("down")
    with patch("scripts.core.law_former_titles.search", side_effect=down), pytest.raises(OpenApiError):
        fetch_former_titles("000130", "법", sleep=lambda s: None)


def test_unmatched_title_never_lists_the_current_name():
    history = [row("처음 법", "19900101"), {**row("지금 법", "20200101"), "현행연혁코드": "현행"}]
    assert former_titles(history, "000130", "표기가 다른 지금 법") == ["처음 법"]
    assert former_titles(history, "000130", "") == []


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

    def mark_save_complete(self, source_url, complete):
        self.marks.append(complete)


def save(fetch, stable="000130", record=None, annex=([], 0)):
    repo = Repo()
    doc = {"doc_id": "1", "title": "새 법", "sub_title": "부제",
           "content": "[제1조(목적)]\n목적.\n[제2조(정의)]\n뜻.",
           "metadata": {"source_url": "https://example.invalid/1", "effective": "2026-01-05", "is_active": True}}
    with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
         patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
         patch.object(law_scraper, "read_stable_law_id", return_value=stable), \
         patch.object(law_scraper, "fetch_record", return_value={} if record is None else record), \
         patch.object(law_scraper, "collect_annex_articles", return_value=annex), \
         patch.object(law_scraper, "fetch_former_titles", side_effect=fetch):
        result = law_scraper.save_to_mongodb(doc)
    return result, repo


def test_daily_save_puts_former_titles_on_every_row():
    result, repo = save(lambda law_id, title: ["옛 법"])
    assert result == "new_version"
    assert [r["metadata"]["former_titles"] for r in repo.saved] == [["옛 법"], ["옛 법"]]


def test_daily_save_without_former_names_adds_no_field():
    _, repo = save(lambda law_id, title: [])
    assert all("former_titles" not in r["metadata"] for r in repo.saved)


def test_daily_save_history_failure_keeps_body_and_marks_incomplete():
    def boom(law_id, title):
        raise OpenApiError("down")
    result, repo = save(boom)
    assert result == "" and len(repo.saved) == 2 and repo.marks == [False]


@pytest.mark.parametrize("stable, found", [(None, []), ("000130", None)])
def test_daily_save_that_cannot_check_is_counted_not_failed(stable, found):
    with patch.object(law_scraper, "note_former_unknown") as noted:
        result, repo = save(lambda *a: found, stable=stable, record={"법령": {}})
    assert result == "new_version" and repo.marks == [True]
    noted.assert_called_once_with()
    repo.collection.update_many.assert_not_called()


def test_daily_save_with_no_former_names_clears_a_stored_value():
    _, repo = save(lambda law_id, title: [])
    repo.collection.update_many.assert_called_once_with(
        {"doc_id": "1", "metadata.former_titles": {"$exists": True}}, {"$unset": {"metadata.former_titles": ""}})


def test_daily_save_keeps_the_stored_value_when_history_fails_or_has_names():
    def boom(law_id, title):
        raise OpenApiError("down")
    for fetch in (boom, lambda law_id, title: ["옛 법"]):
        _, repo = save(fetch)
        repo.collection.update_many.assert_not_called()


def test_daily_lookup_waits_before_calling_the_api():
    waits = []
    response = Mock()
    response.json.return_value = {"LawSearch": {"totalCnt": "1", "law": [row("지금 법", "20200101")]}}
    assert fetch_former_titles("000130", "지금 법", get=lambda *a, **k: response, sleep=waits.append) == []
    assert waits == [1.0]


def test_unknown_former_names_are_counted_apart_from_annexes():
    scrapers = {"law": {"former_unknown": 2}}
    assert daily_summary.former_title_lines(scrapers) == ["🏷 법령 옛 이름 확인 못 함 2건(법령ID·연혁 없음)"]
    assert daily_summary.annex_lines(scrapers) == [] and batch_result.annex_totals(scrapers) == {}
    result, _ = batch_result.build_batch_result(scrapers, missing_attempt=False, last_crawl_exit_code=0,
                                                refresh_exit_code=0, attempts=1, duration_minutes=1)
    assert "옛 이름 미확인 2" in result["summary"]
    report = run_report.start_run_report("law")
    run_report.note_former_unknown()
    assert crawl.annex_result(report) == {"former_unknown": 1}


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
