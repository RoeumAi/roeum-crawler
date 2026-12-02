"""Shared immutable provenance fields for legal source chunks."""

from __future__ import annotations

import copy
import hashlib
from typing import Any

from scripts.utils.text_cleanup import clean_text


def sha256_content(content: Any) -> str:
    """크롤러가 쓰는 content_hash = sha256(content). 행정규칙(adrule)에는 다른 식도 섞여 있다(crawler#70):
    2026-07-21 맥미니 임베딩(remote_embedding embed_perrow --mode all)이 쓴 5,405행은
    sha256(norm(title + "\n" + sub_title + "\n" + content))이고 source_version_id가 없다.
    손상이 아니며 2026-12-03 결정으로 그대로 둔다. 이 행들의 content_hash를 이 식으로 다시 쓰면
    embedding_hash와 어긋나 대량 재임베딩되고, 서버 인용 확인이 옛 답변 인용을 '내용 바뀜'으로 본다.
    """
    normalized = str(content or "")
    if not normalized.strip():
        return ""
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()


def build_source_version_id(collection: str, chunk_id: str, content_hash: str) -> str:
    parts = [str(value or "").strip() for value in (collection, chunk_id, content_hash)]
    return f"{parts[0]}:{parts[1]}:{parts[2]}" if all(parts) else ""


def enrich_source_document(document: dict, collection: str) -> dict:
    enriched = copy.deepcopy(document)
    if isinstance(enriched.get("content"), str):
        enriched["content"] = clean_text(enriched["content"], collection)  # 수집 저장 경로 공용 정리(멱등)
    content_hash = sha256_content(enriched.get("content"))
    chunk_id = str(enriched.get("chunk_id") or enriched.get("doc_id") or "").strip()
    metadata = dict(enriched.get("metadata") or {})
    metadata.setdefault("is_active", True)

    source_version_id = build_source_version_id(
        collection,
        chunk_id,
        content_hash,
    )
    if source_version_id:
        enriched["content_hash"] = content_hash
        enriched["source_version_id"] = source_version_id
    else:
        enriched.pop("content_hash", None)
        enriched.pop("source_version_id", None)
    enriched["metadata"] = metadata
    return enriched


def build_mongo_set_fields(document: dict, metadata: dict | None = None) -> dict:
    """Build a conflict-free MongoDB $set document using dotted metadata paths."""
    set_fields = copy.deepcopy(document)
    embedded_metadata = dict(set_fields.pop("metadata", {}) or {})
    embedded_metadata.update(metadata or {})
    set_fields.update(
        {f"metadata.{key}": value for key, value in embedded_metadata.items()}
    )
    return set_fields


def is_complete_chunk_save(
    *,
    saved: int,
    unchanged: int = 0,
    failed: int,
) -> bool:
    """Return True only when at least one chunk was handled and none failed."""
    return saved + unchanged > 0 and failed == 0
