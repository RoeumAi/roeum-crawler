"""fix:annex 수동 도구: 미리 보기는 쓰지 않고, 반영은 별표만 바꾸며 기존 버전·임베딩 칸을 지킨다."""
import copy
from datetime import datetime
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.core import annex_box_table as box
from scripts.core import lawgokr_annex
from scripts.core.annex_search_chunks import search_documents
from scripts.core.database.source_versioning import sha256_content
from scripts.core.run_report import start_run_report
from scripts.migrations import annex_backfill as backfill
from scripts.utils.document_blocks import blocks_markdown
from tests.fakes import FakeDB
from tests.test_annex_box_table import broken_pdf

LAYOUT = (Path(__file__).parent / "fixtures" / "annex" / "lsa_annex7_excerpt.txt").read_text(encoding="utf-8")
URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100&efYd=20260101"
KEPT = ("is_active", "is_upcoming", "version", "previous_version_id", "update_summary",
        "embedding_updated_at", "is_searchable", "created_at")


def unit(number, layout=""):
    return {"별표번호": f"{number:04d}", "별표구분": "별표", "별표제목": f"기준 {number}",
            "별표서식PDF파일링크": f"/LSW/flDownload.do?flSeq={number}", "별표PDF파일명": f"a{number}.pdf",
            "별표내용": layout}


RECORD = {"법령": {"별표": {"별표단위": [unit(7, LAYOUT), unit(8)]}}}


def stored_annex(content, blocks):
    return {"_id": 2, "chunk_id": "law:100:article:별표7", "doc_id": "100", "doc_type": "법령",
            "article_number": "별표7", "article_title": "[별표 7] 과태료의 부과기준", "title": "시험법 시행령",
            "sub_title": "대통령령", "content": content, "content_hash": "old", "source_version_id": "old",
            "embedding": [0.1], "embedding_hash": "old",
            "metadata": {"is_annex": True, "is_active": True, "is_upcoming": False, "version": 3,
                         "previous_version_id": "p", "update_summary": {"change_type": "개정"},
                         "updated_at": "2026-10-29", "created_at": "2026-02-09", "source_url": URL,
                         "embedding_updated_at": "2026-10-29", "is_searchable": True, "document_blocks": blocks,
                         "extraction_quality": {"availability": "full"}}}


@pytest.fixture
def db(monkeypatch):
    fake = FakeDB()
    content, blocks = broken_pdf()
    article = {"_id": 1, "doc_id": "100", "article_number": "1", "title": "시험법 시행령", "sub_title": "대통령령",
               "content": "조문", "metadata": {"is_active": True, "source_url": URL, "article_index": 1}}
    fake["law"].docs = [article, stored_annex(content[:1500], blocks)]
    fake["law"]._next_id = 3
    monkeypatch.setattr("scripts.notify.repo_dispatch.dispatch_legaldb_changed", lambda: True)
    start_run_report("annex-backfill")
    return fake


def run(db, **kwargs):
    lines = []
    totals = backfill.run(db, ["law"], fetch=lambda target, doc_id: RECORD, interval=0, out=lines.append, **kwargs)
    return totals, "\n".join(lines)


def canonical(db, number="별표7"):
    return next(d for d in db["law"].docs
                if d.get("article_number") == number and not d["metadata"].get("search_only"))


def test_dry_run_lists_work_per_document_and_writes_nothing(db):
    before = copy.deepcopy(db["law"].docs)
    totals, text = run(db)
    assert db["law"].docs == before and db["law"].index_calls == 0
    assert (totals["missing"], totals["restore"], totals["filled"], totals["restored"]) == (1, 1, 0, 0)
    assert "[law] 100 시험법 시행령" in text and "넣을 별표 1개: 별표8(pdf)" in text and "표 복원 별표7" in text


def test_apply_restores_in_place_and_keeps_version_and_embedding(db, tmp_path):
    before = copy.deepcopy(canonical(db))
    article = copy.deepcopy(db["law"].docs[0])
    totals, _ = run(db, only="tables", apply=True, backup=str(tmp_path / "backup.jsonl"))
    after = canonical(db)
    assert totals["restored"] == 1 and totals["failed"] == 0
    assert db["law"].docs[0] == article
    assert "| 1) 보고 또는 출석을 하지 않은 경우 |  | 50 | 100 | 200 |" in after["content"]
    assert (after["_id"], after["embedding"], after["embedding_hash"]) == (2, [0.1], "old")
    assert after["content_hash"] == sha256_content(after["content"]) != before["content_hash"]  # 야간 임베딩 조건
    assert datetime.fromisoformat(after["metadata"]["updated_at"]) > datetime.fromisoformat("2026-10-29")
    for key in KEPT:
        if key == "is_searchable" and after["metadata"].get("search_parent"):
            continue
        assert after["metadata"][key] == before["metadata"][key], key
    assert after["metadata"]["extraction_quality"] == {"availability": "full", "table_source": "lawgokr_box_text"}
    assert "old" in (tmp_path / "backup.jsonl").read_text(encoding="utf-8")


def test_dry_run_and_rows_not_restored_keep_their_time(db, tmp_path):
    db["law"].docs[0]["metadata"]["updated_at"] = "2026-10-29"
    run(db)
    assert {row["metadata"]["updated_at"] for row in db["law"].docs} == {"2026-10-29"}
    run(db, only="tables", apply=True, backup=str(tmp_path / "a.jsonl"))
    assert db["law"].docs[0]["metadata"]["updated_at"] == "2026-10-29"


def test_second_run_finds_nothing_to_restore(db, tmp_path):
    run(db, only="tables", apply=True, backup=str(tmp_path / "a.jsonl"))
    totals, _ = run(db, only="tables")
    assert totals["restore"] == 0


def test_long_annex_search_parts_are_rebuilt(db, tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 900)
    parent = db["law"].docs[1]
    old_rows = search_documents(copy.deepcopy(parent))
    db["law"].docs = [db["law"].docs[0], dict(old_rows[0], _id=2)]
    for index, child in enumerate(old_rows[1:], 10):
        child = dict(child, _id=index, embedding=[0.2], embedding_hash="old")
        child["metadata"] = dict(child["metadata"], version=1)
        db["law"].docs.append(child)
    totals, _ = run(db, only="tables", apply=True, backup=str(tmp_path / "a.jsonl"))
    assert totals["restored"] == 1
    head = canonical(db)
    active = [d for d in db["law"].docs if d["metadata"].get("search_only") and d["metadata"].get("is_active")]
    assert len(active) == head["metadata"]["search_part_count"] > 1
    assert head["metadata"]["is_searchable"] is False
    for child in active:
        assert child["metadata"]["is_searchable"] is True
        body = child["content"].split("\n", 2)[-1]  # 이어지는 조각은 표 머리글 두 줄을 반복한다
        assert body.strip() in head["content"]
        assert child["metadata"]["updated_at"] > "2026-10-30", child["chunk_id"]
        if child["_id"] < 100 and child.get("embedding"):
            assert child["metadata"]["version"] == 1 and child["content_hash"] != child["embedding_hash"]
        else:
            assert "embedding" not in child and "update_summary" not in child["metadata"]
    retired = [d for d in db["law"].docs if d["metadata"].get("search_only") and not d["metadata"].get("is_active")]
    assert all(d["metadata"]["is_searchable"] is False for d in retired)


def test_only_search_parts_whose_text_changes_get_a_new_time(db, tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 900)
    parent = db["law"].docs[1]
    result = box.restore_broken_table(parent["content"], parent["metadata"]["document_blocks"], LAYOUT)
    _, first, second, *_ = backfill.restored_rows(parent, result, "law")
    same = {**first, "_id": 10, "content_hash": "stored-hash", "source_version_id": "stored-version",
            "metadata": {**first["metadata"], "updated_at": "2026-10-29"}}
    changed = {**second, "_id": 11, "content": "옛 조각", "content_hash": "old",
               "metadata": {**second["metadata"], "updated_at": "2026-10-29"}}
    db["law"].docs += [same, changed]
    db["law"]._next_id = 20
    totals, _ = run(db, only="tables", apply=True, backup=str(tmp_path / "a.jsonl"))
    assert totals["restored"] == 1
    assert (same["metadata"]["updated_at"], same["content_hash"], same["source_version_id"]) == (
        "2026-10-29", "stored-hash", "stored-version")
    assert changed["metadata"]["updated_at"] > "2026-10-30"
    assert changed["content_hash"] == sha256_content(changed["content"])


def test_annex_that_stops_being_split_loses_the_old_part_count(db, tmp_path, monkeypatch):
    monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 100)
    old_rows = search_documents(copy.deepcopy(db["law"].docs[1]))
    parts = [dict(child, _id=index) for index, child in enumerate(old_rows[1:], 10)]
    db["law"].docs = [db["law"].docs[0], dict(old_rows[0], _id=2), *parts]
    assert canonical(db)["metadata"]["search_part_count"] == len(parts) > 0
    # 복원한 본문은 나눌 길이가 아니다
    monkeypatch.setattr("scripts.core.annex_search_chunks.MAX_PASSAGE_CHARS", 100_000)
    totals, _ = run(db, only="tables", apply=True, backup=str(tmp_path / "a.jsonl"))
    head = canonical(db)
    assert totals["restored"] == 1 and head["metadata"]["search_parent"] is False
    assert "search_part_count" not in head["metadata"] and head["metadata"]["is_searchable"] is True
    assert not [d for d in db["law"].docs if d["metadata"].get("search_only") and d["metadata"]["is_active"]]


def test_plan_uses_the_same_missing_rule_as_the_repair(db):
    """순번이 다른 별표에 붙어 저장돼도 개수가 맞으면 빠진 것이 아니고, 모자라면 모자란 만큼만 넣는다."""
    from scripts.core.annex_audit import absent_annexes
    annexes = lawgokr_annex.annexes_from_units([unit(0), unit(0)])
    assert absent_annexes(annexes, {"별표", "별표-2"}) == []
    assert [a.article_number for a in absent_annexes(annexes, {"별표-2"})] == ["별표"]
    assert [a.article_number for a in absent_annexes(annexes, {"별표"})] == ["별표-2"]


def test_apply_fills_missing_annex(db, tmp_path, monkeypatch):
    text = "새 별표"
    monkeypatch.setattr(lawgokr_annex, "call_extract_text", lambda content, name: {
        "is_success": True, "extraction_status": "complete", "full_text": text, "structured_text": text})
    with patch.object(lawgokr_annex.requests, "get", return_value=Mock(content=b"%PDF", raise_for_status=Mock())):
        totals, _ = run(db, only="missing", apply=True)
    assert totals["filled"] == 1 and canonical(db, "별표8")["content"] == "새 별표"
    assert canonical(db)["content_hash"] == "old"


def test_cli_requires_backup_for_table_apply():
    with pytest.raises(SystemExit):
        backfill.main(["--apply"])


def test_restore_output_is_markdown_of_blocks():
    content, blocks = broken_pdf()
    result = box.restore_broken_table(content[:1500], blocks, LAYOUT)
    assert result.content == blocks_markdown(result.blocks)


def test_preview_exits_1_when_a_response_cannot_be_read(monkeypatch):
    totals = dict.fromkeys(("documents", "missing_documents", "missing", "restore", "held", "errors", "warnings"), 0)
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: None)
    monkeypatch.setattr(backfill, "run", lambda *a, **k: totals)
    assert backfill.main([]) == 0
    totals["errors"] = 1
    assert backfill.main([]) == 1


@pytest.mark.parametrize("only", ["tables", "missing", "all"])
def test_nothing_is_written_when_annex_numbers_can_shift(db, tmp_path, only):
    broken = {"법령": {"별표": {"별표단위": ["깨짐", unit(7, LAYOUT), unit(8)]}}}
    before = copy.deepcopy(db["law"].docs)
    totals = backfill.run(db, ["law"], only=only, apply=True, backup=str(tmp_path / "b.jsonl"),
                          fetch=lambda target, doc_id: broken, interval=0, out=lambda line: None)
    assert db["law"].docs == before
    # 같은 실패를 두 번 세지 않는다
    assert (totals["errors"], totals["failed"], totals["restore"], totals["missing"]) == (1, 0, 0, 0)
