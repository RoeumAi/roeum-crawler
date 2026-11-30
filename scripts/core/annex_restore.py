"""깨진 별표 표를 저장된 행에서 제자리로 되살린다. 수동 도구 `manual.py fix:annex` 만 쓴다.

일일 실행은 저장된 별표 행의 표를 고치지 않는다. 한쪽 판본만 되살린 표가 신구 대비에서 '개정'이 되지 않게 하는 것은
비교 쪽이 맡는다(annex_box_table.same_annex_text).
"""
from datetime import datetime

from scripts.core.annex_box_table import TableRestore
from scripts.core.annex_search_chunks import search_documents
from scripts.core.database.source_versioning import enrich_source_document
from scripts.core.lawgokr_annex import TABLE_RESTORED_QUALITY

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
