"""깨진 별표 표를 저장된 행에서 제자리로 되살린다(`fix:annex` 와 일일 실행의 짝 판본 복원이 함께 쓴다).

짝 판본 복원: 일일 경로는 새로 받는 별표의 표를 법령 API 선 그림으로 되살린다. 같은 법의 저장된 다른 활성 판본
(현행·시행 예정)이 옛 PDF 표로 남으면 시행 버전 재계산의 신구 대비(`update_summary`)가 표 모양 차이를 '개정'으로
만든다. 그래서 되살린 별표를 기억해 두고, 같은 실행에서(재계산 전에) 짝 판본의 같은 번호 별표도 같은 규칙으로 되살린다.
바꾸는 칸은 `fix:annex` 와 같다. 되살리지 못한 짝(보류·실패·시간 부족)은 다음 실행이 다시 시도하지 않으므로
별표 건수와 실패 목록에 남긴다.
"""
import time
from datetime import datetime
from typing import Callable, Optional

from scripts.core.annex_audit import KINDS, LIST_PAUSE_SECONDS, document_seq, paced
from scripts.core.annex_box_table import HELD, RESTORED, TableRestore, headeronly_tables, restore_broken_table
from scripts.core.annex_search_chunks import search_documents
from scripts.core.database.source_versioning import enrich_source_document
from scripts.core.database.upcoming_diff_sync import UPCOMING_DIFF_ID_FIELDS
from scripts.core.lawgokr_annex import TABLE_RESTORED_QUALITY, record_reference_text
from scripts.core.lawgokr_stable_id import fetch_record
from scripts.core.run_report import (
    LAWGOKR_API_ERROR, classify_failure, note_annex, note_annex_failure, time_budget_exhausted,
)
from scripts.utils.logger_config import get_logger

logger = get_logger(__name__, scraper_type='annex_restore')

# 새 검색 조각에 부모의 값을 물려주지 않는 칸
PARENT_ONLY_METADATA = ("update_summary", "version", "current_version", "previous_version_id", "change_summary",
                        "updated_at", "last_check_at", "embedding_updated_at", "embedding_run_started_at",
                        "embed_recipe")
PARENT_ONLY_FIELDS = ("_id", "embedding", "embedding_hash")
# 기존 검색 조각에서 새 값으로 바꾸는 metadata 칸. 그 밖의 칸(버전·임베딩 시각·is_searchable 등)은 그대로 둔다.
CHILD_METADATA = ("document_blocks", "source_pages", "search_part_index", "search_part_count", "extraction_quality")


def restored_rows(parent: dict, result: TableRestore, collection_name: str) -> list[dict]:
    """복원한 본문의 대표 행과 검색 조각. 대표 행은 저장된 칸을 모두 물려받는다."""
    updated = {**parent, "content": result.content,
               "metadata": {**parent["metadata"], "document_blocks": result.blocks,
                            "extraction_quality": {**(parent["metadata"].get("extraction_quality") or {}),
                                                   **TABLE_RESTORED_QUALITY}}}
    # 조각 수는 나눌 때만 다시 적힌다. 짧아져 검색 대표가 아니게 된 행에 옛 값이 남지 않게 먼저 뺀다.
    updated["metadata"].pop("search_part_count", None)
    rows = search_documents(updated)
    if bool(rows[0]["metadata"].get("search_parent")) == bool(parent["metadata"].get("search_parent")):
        # 검색 대표 여부가 그대로면 저장된 값을 지킨다(임베딩 작업이 바꿨을 수 있다).
        if "is_searchable" in parent["metadata"]:
            rows[0]["metadata"]["is_searchable"] = parent["metadata"]["is_searchable"]
    return [enrich_source_document(row, collection_name) for row in rows]


def parent_update(row: dict) -> dict:
    """대표 행에 적용할 update_one 의 갱신 문서."""
    update = {key: row[key] for key in ("content", "content_hash", "source_version_id")}
    update["metadata.updated_at"] = datetime.now().isoformat()
    for key in ("document_blocks", "extraction_quality", "search_parent", "search_recipe", "search_part_count",
                "is_searchable"):
        if key in row["metadata"]:
            update[f"metadata.{key}"] = row["metadata"][key]
    if "search_part_count" not in row["metadata"]:
        return {"$set": update, "$unset": {"metadata.search_part_count": ""}}
    return {"$set": update}


def new_child(row: dict) -> dict:
    child = {key: value for key, value in row.items() if key not in PARENT_ONLY_FIELDS}
    child["metadata"] = {k: v for k, v in row["metadata"].items() if k not in PARENT_ONLY_METADATA}
    return child


def apply_restore(repo, parent: dict, result: TableRestore) -> dict:
    """검색 조각을 먼저 바꾸고 대표 행을 마지막에 바꾼다(중간에 끊기면 대표 행이 깨진 채라 다시 대상이 된다)."""
    new_parent, *children = restored_rows(parent, result, repo.collection_name)
    counts = {"updated": 0, "inserted": 0}
    for child in children:
        existing = repo.collection.find_one({"chunk_id": child["chunk_id"], "metadata.is_active": {"$ne": False}})
        if existing:
            update = {f"metadata.{k}": child["metadata"][k] for k in CHILD_METADATA if k in child["metadata"]}
            if existing.get("content") != child["content"]:
                # 본문이 같은 조각은 저장된 해시·변경일시를 지킨다.
                update.update({key: child[key] for key in ("content", "content_hash", "source_version_id")})
                update["metadata.updated_at"] = datetime.now().isoformat()
            repo.collection.update_one({"_id": existing["_id"]}, {"$set": update})
            counts["updated"] += 1
        else:
            repo.upsert_with_change_detection(new_child(child))
            counts["inserted"] += 1
    repo.retire_annex_search_parts(new_parent["chunk_id"], [child["chunk_id"] for child in children])
    repo.collection.update_one({"_id": parent["_id"]}, parent_update(new_parent))
    return counts


def partner_rows(collection, id_field: str, doc_id: str, article_number: str) -> list[dict]:
    """같은 법(law_id·adrule_id)의 다른 활성 판본에 저장된 같은 번호의 별표 대표 행."""
    source = collection.find_one({"doc_id": doc_id, "metadata.is_active": True,
                                  f"metadata.{id_field}": {"$exists": True}})
    group = ((source or {}).get("metadata") or {}).get(id_field)
    if not group:
        return []
    rows = collection.find({f"metadata.{id_field}": group, "metadata.is_active": True, "metadata.is_annex": True,
                            "metadata.search_only": {"$ne": True}, "article_number": article_number,
                            "doc_id": {"$ne": doc_id}})
    return sorted(rows, key=lambda row: str(row["doc_id"]))


def restore_partner_tables(collection_name: str, restored: set, *, db=None, fetch: Optional[Callable] = None,
                           stop_at: Optional[float] = None, pause_seconds: Optional[float] = None,
                           sleep: Callable[[float], None] = time.sleep) -> list[str]:
    """restored: 이번 실행에서 표를 되살려 받은 {(doc_id, 별표 번호)}. 되살리지 못한 짝 판본의 실패 대상을 돌려준다.

    추출은 하지 않고, 표가 깨진 모양인 짝 판본만 상세를 한 번 부른다. 결과에 맞춰 건수를 남긴다.
    """
    kind = KINDS[collection_name]
    if not restored:
        return []
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    fetch = paced(fetch or fetch_record, LIST_PAUSE_SECONDS if pause_seconds is None else pause_seconds, sleep)
    collection = db[kind.collection]
    id_field = UPCOMING_DIFF_ID_FIELDS[kind.collection]
    targets: dict = {}
    for doc_id, number in sorted((str(d), n) for d, n in restored):
        for row in partner_rows(collection, id_field, doc_id, number):
            if headeronly_tables(row["metadata"].get("document_blocks") or []):
                targets.setdefault((str(row["doc_id"]), number), row)
    failed: list = []
    records: dict = {}
    repo = None

    def fail(row: dict, reason: str, detail: str) -> None:
        doc_id = row["doc_id"]
        note_annex("partner_failed")
        logger.error(f"짝 판본 표 복원 실패: {doc_id} {row.get('article_number')}: {detail}")
        failed.append(note_annex_failure(
            f"annex:doc:{doc_id}:partner", row.get("title", ""), reason,
            f"{row.get('article_number')} 짝 판본 표 복원 실패: {detail}. 신구 대비에 가짜 '개정'이 생길 수 있어 "
            f"`manual.py fix:annex --only tables --doc-id {doc_id}` 로 맞춘다"))

    for (doc_id, number), row in targets.items():
        if time_budget_exhausted() or (stop_at is not None and time.time() >= stop_at):
            note_annex("partner_deferred")
            logger.warning(f"짝 판본 표 복원 미룸(시간 부족): {doc_id} {number} — fix:annex --only tables 가 필요")
            continue
        try:
            if doc_id not in records:
                url = row["metadata"].get("source_url") or ""
                records[doc_id] = fetch(kind.record_target, document_seq(url, kind) or doc_id.split("-")[0])
            record = records[doc_id]
            if record is None:
                fail(row, LAWGOKR_API_ERROR, "상세 API 조회 실패")
                continue
            layouts = {annex.article_number: annex.layout for annex in kind.annexes(record)}
            result = restore_broken_table(row.get("content", ""), row["metadata"].get("document_blocks") or [],
                                          layouts.get(number, ""), record_reference_text(record))
            if result.status == HELD:
                note_annex("partner_held")
                logger.warning(f"짝 판본 표 복원 보류: {doc_id} {number}: {result.reason} — 신구 대비를 확인")
            elif result.status == RESTORED:
                if repo is None:
                    from scripts.core.database.unified_repository import UnifiedDocumentRepository
                    repo = UnifiedDocumentRepository(db, collection_name=kind.collection)
                apply_restore(repo, row, result)
                note_annex("partner_restored")
                logger.info(f"📎 짝 판본 표 복원: {doc_id} {number}")
        except Exception as e:  # noqa: BLE001 - 한 행의 실패가 나머지를 막지 않게
            fail(row, classify_failure(f"{type(e).__name__}: {e}"), f"{type(e).__name__}: {e}")
    return failed
