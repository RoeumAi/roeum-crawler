"""깨진 기호·못 읽은 쪽이 남은 별표를 원본 PDF 에서 다시 추출해 제자리에서 고친다. 수동 도구 `manual.py fix:annex-reextract` 만 쓴다.

왜 글자 대응표(코드 → 글자)가 아니라 다시 추출인가: 별표 PDF 의 한글 문서 프로그램 글꼴은 글자 대응 정보(ToUnicode·cmap)가
없는 부분집합 글꼴이라 추출기가 글자 번호(GID)를 몰라 U+F000 같은 대체 코드를 준다. 같은 U+F000 이 여는 따옴표(GID 3)와
닫는 따옴표(GID 4)로 서로 다른 글자이고, GID 의 뜻도 글꼴 부분집합마다 달라서 코드만으로는 글자를 정할 수 없다(산업안전보건법
시행령 별표 8, 2026-12-03 확인). 추출 서버는 이런 쪽을 이미지 인식 단계로 보내 글자 그림을 읽으므로, 같은 서버로 다시 추출해
깨진 기호·못 읽은 쪽이 실제로 줄어든 별표만 고친다. 줄지 않거나 나빠지면 저장하지 않고 보류로 센다.

저장 경로(일일 수집)는 바꾸지 않는다. 새로 받는 별표도 추출 서버가 같은 방식으로 이미지 인식을 시도한다.
"""
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from scripts.core.annex_restore import new_child, parent_update
from scripts.core.annex_search_chunks import search_documents
from scripts.core.database.source_versioning import enrich_source_document
from scripts.core.lawgokr_annex import annex_metadata
from scripts.utils.annex_text import private_use_count

# 이 정도 길이 이하로 줄어든 결과는 글이 빠진 것으로 보고 저장하지 않는다.
MIN_LENGTH_RATIO = 0.5
# 쪽당 추정(입력 약 4천·출력 약 3천 토큰, claude-haiku-5-5 입력 $0.10·출력 $0.50 /100만 토큰)
EST_USD_PER_PAGE = 0.002


def _quality(row: dict) -> dict:
    return (row.get("metadata") or {}).get("extraction_quality") or {}


def unread_pages(row: dict) -> list:
    return list((row.get("metadata") or {}).get("unread_page_numbers") or [])


def _recovery_unreadable(quality: dict) -> list:
    return [p.get("page") for p in (quality or {}).get("page_recovery") or []
            if isinstance(p, dict) and p.get("coverage") not in {"read", "blank", None}]


def unreadable_recovery_pages(row: dict) -> list:
    return _recovery_unreadable(_quality(row))


def needs_review(row: dict) -> bool:
    return (_quality(row).get("paragraph_projection") or {}).get("status") == "needs_review"


def reasons(row: dict) -> list:
    """다시 추출할 이유(없으면 대상이 아니다)."""
    found = []
    if private_use_count(row.get("content") or ""):
        found.append("깨진 기호")
    if unread_pages(row) or unreadable_recovery_pages(row):
        found.append("못 읽은 쪽")
    return found


def estimated_pages(row: dict) -> int:
    """이미지 인식이 읽을 쪽 수 어림. 못 읽은 쪽 수, 깨진 기호만 있으면 최소 1쪽."""
    pages = len(set(unread_pages(row)) | set(unreadable_recovery_pages(row)))
    return pages or (1 if private_use_count(row.get("content") or "") else 0)


@dataclass
class Verdict:
    ok: bool
    reason: str
    old_private: int = 0
    new_private: int = 0
    old_unread: int = 0
    new_unread: int = 0
    old_review: bool = False
    new_review: bool = False
    extra: dict = field(default_factory=dict)


def judge(row: dict, article: dict) -> Verdict:
    """다시 추출한 결과를 저장해도 되는지. 깨진 기호·못 읽은 쪽이 줄고 어느 쪽도 늘지 않으며 글이 빠지지 않아야 한다."""
    new_content = article.get("content") or ""
    annex = article.get("annex") or {}
    new_quality = annex.get("extraction_quality") or {}
    verdict = Verdict(
        ok=False, reason="",
        old_private=private_use_count(row.get("content") or ""), new_private=private_use_count(new_content),
        old_unread=len(set(unread_pages(row)) | set(unreadable_recovery_pages(row))),
        new_unread=len(set(annex.get("failed_pages") or []) | set(_recovery_unreadable(new_quality))),
        old_review=needs_review(row),
        new_review=(new_quality.get("paragraph_projection") or {}).get("status") == "needs_review")
    old_len = len((row.get("content") or "").strip())
    if not new_content.strip():
        verdict.reason = "새 본문이 비어 있음"
    elif old_len and len(new_content.strip()) < old_len * MIN_LENGTH_RATIO:
        verdict.reason = f"새 본문이 절반 미만({len(new_content.strip())}자 < {old_len}자의 {MIN_LENGTH_RATIO:.0%})"
    elif verdict.new_private > verdict.old_private:
        verdict.reason = "깨진 기호가 늘어남"
    elif verdict.new_unread > verdict.old_unread:
        verdict.reason = "못 읽은 쪽이 늘어남"
    elif (verdict.new_private, verdict.new_unread, verdict.new_review) >= (
            verdict.old_private, verdict.old_unread, verdict.old_review):
        verdict.reason = "개선 없음(깨진 기호·못 읽은 쪽·재검토 표시가 그대로)"
    else:
        verdict.ok = True
        verdict.reason = "개선"
    return verdict


def reextracted_rows(parent: dict, article: dict, collection_name: str) -> list[dict]:
    """다시 추출한 본문의 대표 행과 검색 조각. 대표 행은 저장된 칸을 모두 물려받는다."""
    meta = annex_metadata(article)
    updated = {**parent, "content": article["content"],
               "metadata": {**parent["metadata"], **{k: v for k, v in meta.items() if k != "is_annex"}}}
    updated["metadata"].pop("search_part_count", None)
    if not (article.get("annex") or {}).get("document_blocks"):
        updated["metadata"].pop("document_blocks", None)
    rows = search_documents(updated)
    if bool(rows[0]["metadata"].get("search_parent")) == bool(parent["metadata"].get("search_parent")):
        if "is_searchable" in parent["metadata"]:
            rows[0]["metadata"]["is_searchable"] = parent["metadata"]["is_searchable"]
    return [enrich_source_document(row, collection_name) for row in rows]


def apply_reextract(repo, parent: dict, article: dict) -> dict:
    """검색 조각을 먼저 바꾸고 대표 행을 마지막에 바꾼다(중간에 끊기면 대표 행이 그대로라 다시 대상이 된다)."""
    new_parent, *children = reextracted_rows(parent, article, repo.collection_name)
    counts = {"updated": 0, "inserted": 0}
    for child in children:
        existing = repo.collection.find_one({"chunk_id": child["chunk_id"], "metadata.is_active": {"$ne": False}})
        if existing:
            update = {f"metadata.{k}": child["metadata"][k]
                      for k in ("document_blocks", "source_pages", "search_part_index", "search_part_count",
                                "extraction_quality", "unread_page_numbers", "pdf_extraction_status") if k in child["metadata"]}
            if existing.get("content") != child["content"]:
                update.update({key: child[key] for key in ("content", "content_hash", "source_version_id")})
                update["metadata.updated_at"] = datetime.now().isoformat()
            repo.collection.update_one({"_id": existing["_id"]}, {"$set": update})
            counts["updated"] += 1
        else:
            repo.upsert_with_change_detection(new_child(child))
            counts["inserted"] += 1
    repo.retire_annex_search_parts(new_parent["chunk_id"], [child["chunk_id"] for child in children])
    update = parent_update(new_parent)
    if parent.get("content") == new_parent["content"]:
        # 글이 그대로면 해시를 다시 쓰지 않는다(행정규칙 옛 행은 제목·부제를 합친 다른 식의 해시라 재계산하면 재임베딩·인용 확인에 영향)
        for key in ("content", "content_hash", "source_version_id"):
            update["$set"].pop(key, None)
    for key in ("unread_page_numbers", "pdf_extraction_status", "annex_source_file"):
        if key in new_parent["metadata"]:
            update["$set"][f"metadata.{key}"] = new_parent["metadata"][key]
    if not (article.get("annex") or {}).get("document_blocks"):
        update.setdefault("$unset", {})["metadata.document_blocks"] = ""
    repo.collection.update_one({"_id": parent["_id"]}, update)
    return counts


def pick_annex(annexes: list, article_number: str) -> Optional[object]:
    return next((a for a in annexes if a.article_number == article_number), None)
