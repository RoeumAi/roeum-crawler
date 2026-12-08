"""옛 법령 이름(metadata.former_titles) — 연혁 해석, 일일 저장 경로, 백필(crawler#95)."""
import io
import json
from unittest.mock import Mock, patch

import pytest

from scripts.core.law_former_titles import fetch_former_titles, former_titles
from scripts.core.lawgokr_openapi import OpenApiError
from scripts.law.logic import scraper as law_scraper
from scripts.migrations import law_former_titles_backfill as backfill


def row(name, effective, code="연혁", law_id="000130"):
    return {"법령명한글": name, "법령ID": law_id, "시행일자": effective, "공포일자": effective, "현행연혁코드": code}


HISTORY = [
    row("남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률", "20250223", "현행"),
    row("남녀고용평등법", "20070411"),
    row("남녀고용평등과 일·가정 양립 지원에 관한 법률", "20080622"),  # 가운뎃점 모양만 다름
    row("남녀고용평등법", "19880401"),
]


def test_current_name_and_dot_variants_are_not_former():
    assert former_titles(HISTORY, "000130") == ["남녀고용평등법"]


def test_spacing_variants_merge_to_latest_spelling_in_age_order():
    history = [row("옛법", "19900101"), row("근로자의날제정에관한법률", "19940309"),
               row("근로자의 날 제정에 관한 법률", "20160127"), row("노동절 제정에 관한 법률", "20261106", "현행")]
    assert former_titles(history, "000130") == ["옛법", "근로자의 날 제정에 관한 법률"]


def test_upcoming_rename_is_not_former():
    history = [row("지금 법", "20200101", "현행"), row("새 법", "20300101", "시행예정")]
    assert former_titles(history, "000130") == []


def test_repealed_law_uses_latest_name_as_current():
    history = [row("처음 규정", "19900101"), row("마지막 규정", "20200101")]
    assert former_titles(history, "000130") == ["처음 규정"]


def test_other_law_rows_are_ignored():
    assert former_titles(HISTORY + [row("딴 법", "19800101", law_id="999999")], "000130") == ["남녀고용평등법"]


def test_empty_history_is_an_error_not_an_empty_list():
    response = Mock()
    response.json.return_value = {"LawSearch": {"totalCnt": "0"}}
    with pytest.raises(OpenApiError):
        fetch_former_titles("000130", get=lambda *a, **k: response)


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


def save(fetch):
    repo = Repo()
    doc = {"doc_id": "1", "title": "새 법", "sub_title": "부제",
           "content": "[제1조(목적)]\n목적.\n[제2조(정의)]\n뜻.",
           "metadata": {"source_url": "https://example.invalid/1", "effective": "2026-01-05", "is_active": True}}
    with patch("scripts.core.database.mongo_client.get_mongo_db", return_value=Mock()), \
         patch.object(law_scraper, "UnifiedDocumentRepository", return_value=repo), \
         patch.object(law_scraper, "read_stable_law_id", return_value="000130"), \
         patch.object(law_scraper, "collect_annex_articles", return_value=([], 0)), \
         patch.object(law_scraper, "fetch_former_titles", side_effect=fetch):
        result = law_scraper.save_to_mongodb(doc)
    return result, repo


def test_daily_save_puts_former_titles_on_every_row():
    result, repo = save(lambda law_id: ["옛 법"])
    assert result == "new_version"
    assert [r["metadata"]["former_titles"] for r in repo.saved] == [["옛 법"], ["옛 법"]]


def test_daily_save_without_former_names_adds_no_field():
    _, repo = save(lambda law_id: [])
    assert all("former_titles" not in r["metadata"] for r in repo.saved)


def test_daily_save_history_failure_keeps_body_and_marks_incomplete():
    def boom(law_id):
        raise OpenApiError("down")
    result, repo = save(boom)
    assert result == "" and len(repo.saved) == 2 and repo.marks == [False]


class Laws:
    def __init__(self, rows):
        self.rows, self.updates = rows, []

    def find(self, query, projection):
        return self.rows

    def update_many(self, query, update):
        self.updates.append((query, update))
        return Mock(modified_count=len(query["_id"]["$in"]))


def laws():
    return Laws([{"_id": 1, "title": "새 법", "metadata": {"law_id": "000130"}},
                 {"_id": 2, "title": "새 법", "metadata": {"law_id": "000130", "former_titles": ["옛 법"]}},
                 {"_id": 3, "title": "딴 법", "metadata": {"law_id": "000999"}}])


def fetch(law_id):
    return ["옛 법"] if law_id == "000130" else []


def test_backfill_preview_counts_without_writing():
    collection = laws()
    stat = backfill.run({"law": collection}, fetch=fetch, sleep=lambda s: None, out=lambda *a: None)
    assert (stat["laws"], stat["laws_with_former_titles"], stat["rows_to_write"], stat["rows_written"]) == (2, 1, 1, 0)
    assert collection.updates == []


def test_backfill_apply_sets_only_the_field_and_backs_up():
    collection, saved = laws(), io.StringIO()
    stat = backfill.run({"law": collection}, apply=True, backup=saved, fetch=fetch, sleep=lambda s: None,
                        out=lambda *a: None)
    assert stat["rows_written"] == 1
    assert collection.updates == [({"_id": {"$in": [1]}}, {"$set": {"metadata.former_titles": ["옛 법"]}})]
    assert json.loads(saved.getvalue()) == {"_id": 1, "law_id": "000130", "before": None}


def test_backfill_apply_requires_backup():
    with pytest.raises(SystemExit):
        backfill.main(["--apply"])
