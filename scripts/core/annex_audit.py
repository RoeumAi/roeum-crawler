"""법령·행정규칙 별표가 빠지지 않았는지 대조하고, 빠진 별표만 채운다.

update 모드는 시행일이 같은 문서를 다시 받지 않는다. 그래서 별표 수집(2026-10-28) 전에 저장된 문서는
별표가 영영 0개로 남았다. 일일 실행은 건너뛴 문서의 별표 목록을 저장된 행과 대조한다.

대조 기준(법제처 호출을 늘리지 않기 위해 문서마다 묻지 않는다)
- 현행: 별표 목록 API(`licbyl`·`admbyl`, 별표만)를 100건씩 받는다. 하루 약 11번. 2026-11-30 활성 문서
  전수 대조에서 상세 응답과 번호가 어긋난 현행 문서는 없었다. 목록에 없는 문서는 판단하지 않는다.
- 시행 예정본: 목록 API 에 없어 상세를 한 번씩 받는다(약 40건).

채우기는 조문 행을 건드리지 않는다. 상세 응답에서 빠진 번호의 별표만 받아 별표 행(과 검색 조각)을 새로 넣는다.
공통 칸은 같은 문서의 저장된 행에서 그대로 가져온다.
"""
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from scripts.core.annex_search_chunks import search_documents
from scripts.core.identifiers import article_chunk_id
from scripts.core.lawgokr_annex import (
    _annex_number, adrule_annexes, annex_articles, annex_metadata, law_annexes, record_reference_text,
)
from scripts.core.lawgokr_openapi import ORG_CODES, search
from scripts.core.lawgokr_stable_id import fetch_record
from scripts.core.run_report import (
    EXTRACT_SERVER_DOWN, LAWGOKR_API_ERROR, classify_failure, note_annex, note_failed_document, note_reason,
    record_failure,
)
from scripts.utils.document_extraction import ExtractServerUnavailable
from scripts.utils.logger_config import get_logger

logger = get_logger(__name__, scraper_type='annex_audit')

# 한 번 실행에서 별표를 채우는 문서 수. 남은 문서는 다음 실행이 채운다(ECS 일일 상한 보호).
MAX_REPAIR_DOCUMENTS = 30
LIST_PAUSE_SECONDS = 1.0

# 같은 문서의 저장된 행에서 별표 행으로 그대로 가져오는 metadata 칸. 버전·임베딩·신구대조 칸은 가져오지 않는다.
SHARED_METADATA = (
    "source_url", "source_type", "effective", "effective_to", "dept_code", "dept_name", "law_id", "adrule_id",
    "is_upcoming", "promulgation_date", "promulgation_number", "revision_kind", "rule_kind", "source_file_keys",
)


@dataclass(frozen=True)
class Kind:
    collection: str
    record_target: str      # fetch_record 의 target
    list_target: str        # 별표 목록 API
    org_codes: tuple
    seq_field: str          # 목록 행의 문서 번호 칸
    url_param: str          # 상세 URL 의 문서 번호 파라미터
    annexes: Callable
    doc_type: str


KINDS = {
    "law": Kind("law", "law", "licbyl", tuple(code for code, _ in ORG_CODES), "관련법령일련번호", "lsiSeq",
                law_annexes, "법령"),
    # 행정규칙 별표 목록의 소관은 고용노동부 하나로 노동위원회 규칙까지 나온다.
    "adrule": Kind("adrule", "admrul", "admbyl", ("1492000",), "관련행정규칙일련번호", "admRulSeq",
                   adrule_annexes, "행정규칙"),
}


def base_number(article_number: str) -> str:
    """'별표-2' → '별표', '별표1의2' → '별표1의2'(같은 번호가 여럿일 때 붙인 순번을 뗀다)."""
    return re.sub(r"-\d+$", "", str(article_number))


def listed_annexes(rows) -> dict[str, Counter]:
    """별표 목록 API 행 → {문서 번호: 번호별 개수}. 서식·별지는 빼고, 번호는 저장 행과 같은 모양으로 바꾼다."""
    result: dict[str, Counter] = {}
    for seq_field in ("관련법령일련번호", "관련행정규칙일련번호"):
        for row in rows:
            seq = str(row.get(seq_field) or "")
            if not seq or (row.get("별표종류") or "별표") != "별표":
                continue
            number = str(row.get("별표번호") or "")
            result.setdefault(seq, Counter())[f"별표{_annex_number(number[:4], number[4:])}"] += 1
    return result


def fetch_listed_annexes(kind: Kind, get=None, pause_seconds: float = LIST_PAUSE_SECONDS) -> dict[str, Counter]:
    rows = []
    for org in kind.org_codes:
        rows += list(search(kind.list_target, {"org": org, "knd": "1"},
                            row_keys=("licbyl", "admrulbyl", "admbyl"), get=get, pause_seconds=pause_seconds))
    if not rows:
        raise RuntimeError(f"law.go.kr Open API 별표 목록이 비어 있음({kind.list_target})")
    return listed_annexes(rows)


def missing_count(expected: Counter, stored_numbers: set) -> int:
    """목록에는 있는데 저장 행에 없는 별표 수. 저장에만 있는 별표는 세지 않는다(지우지 않으므로 매일 다시 잡힌다)."""
    return sum((expected - Counter(base_number(number) for number in stored_numbers)).values())


def document_seq(url: str, kind: Kind) -> str:
    return (parse_qs(urlparse(url).query).get(kind.url_param) or [""])[0]


@dataclass
class StoredDocument:
    doc_id: str
    rows: list = field(default_factory=list)   # 활성·검색 조각이 아닌 행

    @property
    def annex_numbers(self) -> set:
        return {str(r["article_number"]) for r in self.rows if str(r.get("article_number") or "").startswith("별표")}

    @property
    def template(self) -> dict:
        """공통 칸을 가져올 행. 조문 행을 먼저 고른다(별표 행은 파일마다 다른 칸이 있다)."""
        articles = [r for r in self.rows if not (r.get("metadata") or {}).get("is_annex")]
        return (articles or self.rows)[0]


PROJECTION = {"_id": 0, "doc_id": 1, "article_number": 1, "title": 1, "sub_title": 1,
              **{f"metadata.{key}": 1 for key in (*SHARED_METADATA, "article_index", "is_annex", "search_only")}}


def stored_documents(collection, query: dict) -> list[StoredDocument]:
    documents: dict[str, StoredDocument] = {}
    for row in collection.find({"metadata.is_active": True, "metadata.search_only": {"$ne": True}, **query},
                               PROJECTION):
        key = str(row["doc_id"])
        documents.setdefault(key, StoredDocument(row["doc_id"])).rows.append(row)
    return list(documents.values())


def annex_row(kind: Kind, document: StoredDocument, article: dict, index: int, total: int, record: dict) -> dict:
    """수집기가 만드는 별표 행과 같은 모양. 문서 공통 칸은 저장된 행에서 가져온다."""
    template = document.template
    shared = template.get("metadata") or {}
    metadata = {key: shared[key] for key in SHARED_METADATA if key in shared}
    metadata.update(created_at=datetime.now().strftime('%Y-%m-%d'), article_index=index, total_articles=total)
    if kind.collection == "law":
        metadata["is_active"] = True
    metadata.update(annex_metadata(article))
    row = {
        "chunk_id": article_chunk_id(kind.collection, document.doc_id, article["article_number"]),
        "doc_id": document.doc_id,
        "doc_type": kind.doc_type,
        "article_number": article["article_number"],
        "article_title": article["article_title"],
        "title": template.get("title", ""),
        "sub_title": template.get("sub_title", ""),
        "content": article["content"],
        "metadata": metadata,
    }
    if kind.collection == "law":
        row["article_number_numeric"] = None
    return row


def save_annex_row(repo, row: dict) -> None:
    """검색 조각을 먼저, 대표 행을 마지막에 넣는다. 중간에 실패하면 대표 행이 없어 다음 대조가 다시 채운다."""
    parent, *children = search_documents(row)
    for child in children:
        repo.upsert_with_change_detection(child)
    repo.retire_annex_search_parts(parent["chunk_id"], [child["chunk_id"] for child in children])
    repo.upsert_with_change_detection(parent)


@dataclass
class RepairResult:
    filled: list = field(default_factory=list)     # 채운 별표 번호
    failures: list = field(default_factory=list)   # (원인, 상세)


def repair_document(repo, kind: Kind, document: StoredDocument, record: Optional[dict],
                    extract: Optional[Callable] = None) -> RepairResult:
    """상세 응답에 있고 저장 행에 없는 별표만 받아 넣는다. 조문 행·기존 별표 행은 건드리지 않는다."""
    result = RepairResult()
    if record is None:
        result.failures.append((LAWGOKR_API_ERROR, "별표 목록 조회 실패(상세 API)"))
        return result
    stored = document.annex_numbers
    absent = [annex for annex in kind.annexes(record) if annex.article_number not in stored]
    if not absent:
        result.failures.append((LAWGOKR_API_ERROR, "별표 목록에는 있으나 상세 응답에 없음"))
        return result
    reference = record_reference_text(record)
    last_index = max((int((r.get("metadata") or {}).get("article_index") or 0) for r in document.rows), default=0)
    total = last_index + len(absent)
    for offset, annex in enumerate(absent, 1):
        try:
            article = annex_articles([annex], extract=extract, reference_text=reference)[0]
            save_annex_row(repo, annex_row(kind, document, article, last_index + offset, total, record))
        except Exception as e:  # noqa: BLE001 - 별표 하나의 실패가 나머지를 막지 않게
            reason = (EXTRACT_SERVER_DOWN if isinstance(e, ExtractServerUnavailable)
                      else classify_failure(f"{type(e).__name__}: {e}"))
            result.failures.append((reason, f"{annex.article_number}: {type(e).__name__}: {e}"))
            logger.error(f"별표 채우기 실패: {document.doc_id} {annex.article_number}: {type(e).__name__}: {e}")
            continue
        result.filled.append(annex.article_number)
        if article["annex"]["pdf_extraction_status"] in {"partial", "failed"}:
            note_annex("partial")
    return result


@dataclass(frozen=True)
class Gap:
    document: StoredDocument
    missing: int
    record: Optional[dict] = None   # 대조하며 이미 받은 상세(시행 예정본)


def find_gaps(kind: Kind, documents: list, upcoming_ids: set, listed: Optional[dict],
              fetch: Callable[[str, str], Optional[dict]]) -> tuple[list[Gap], int, list]:
    """저장 문서마다 빠진 별표 수를 센다 → (빈 곳, 대조한 문서 수, 상세를 못 받은 문서 doc_id)."""
    gaps, checked, unreadable = [], 0, []
    for document in documents:
        url = (document.template.get("metadata") or {}).get("source_url") or ""
        seq = document_seq(url, kind)
        if str(document.doc_id) in upcoming_ids:
            record = fetch(kind.record_target, seq)
            if record is None:
                unreadable.append(document.doc_id)
                continue
            expected = Counter(base_number(a.article_number) for a in kind.annexes(record))
        else:
            record = None
            if listed is None or seq not in listed:
                checked += listed is not None
                continue
            expected = listed[seq]
        checked += 1
        count = missing_count(expected, document.annex_numbers)
        if count:
            gaps.append(Gap(document, count, record))
    return gaps, checked, unreadable


def _fail(scraper_type: str, doc_id, title: str, reason: str, detail: str) -> str:
    target = f"annex:doc:{doc_id}"
    note_failed_document(target, title, reason, detail)
    note_reason(reason)
    note_annex("failed")
    return f"{scraper_type}:{target}"


def audit_skipped(collection_name: str, items: list, *, db=None, fetch: Optional[Callable] = None,
                  get=None, extract: Optional[Callable] = None,
                  max_documents: int = MAX_REPAIR_DOCUMENTS) -> list[str]:
    """update 모드가 건너뛴 목록 항목의 별표를 대조하고 빠진 것을 채운다.

    건수는 실행 보고(annex_counts)에, 채우지 못한 문서는 반환값(실패 대상)에 남긴다. 목록 API 실패는
    record_failure 로 남긴다. 예외를 밖으로 올리지 않는 것은 호출하는 쪽(crawl.py)이 맡는다.
    """
    kind = KINDS[collection_name]
    fetch = fetch or fetch_record
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    by_url = {item["url"]: item for item in items if isinstance(item, dict) and item.get("url")}
    if not by_url:
        return []
    collection = db[kind.collection]
    documents = stored_documents(collection, {"metadata.source_url": {"$in": list(by_url)}})
    upcoming = {str(d.doc_id) for d in documents
                if by_url.get((d.template.get("metadata") or {}).get("source_url"), {}).get("is_upcoming")}
    try:
        listed = fetch_listed_annexes(kind, get=get, pause_seconds=0 if get else LIST_PAUSE_SECONDS)
    except Exception as e:  # noqa: BLE001 - 목록을 못 받아도 시행 예정본은 대조한다
        logger.error(f"별표 목록 조회 실패: {type(e).__name__}: {e}")
        record_failure("annex-list", f"law.go.kr Open API 별표 목록 조회 실패: {type(e).__name__}: {e}")
        listed = None

    gaps, checked, unreadable = find_gaps(kind, documents, upcoming, listed, fetch)
    note_annex("checked", checked)
    note_annex("missing_documents", len(gaps))
    note_annex("missing", sum(gap.missing for gap in gaps))
    logger.info(f"📎 별표 대조 {checked}건: 빠진 문서 {len(gaps)}건 · 별표 {sum(g.missing for g in gaps)}개")

    titles = {str(d.doc_id): d.template.get("title", "") for d in documents}
    failed = [_fail(collection_name, doc_id, titles.get(str(doc_id), ""), LAWGOKR_API_ERROR, "별표 대조용 상세 조회 실패")
              for doc_id in unreadable]
    if len(gaps) > max_documents:
        note_annex("deferred_documents", len(gaps) - max_documents)
        logger.warning(f"별표 채우기 한 번 실행 상한 {max_documents}건 — {len(gaps) - max_documents}건은 다음 실행")
    if not gaps:
        return failed

    from scripts.core.database.unified_repository import UnifiedDocumentRepository
    repo = UnifiedDocumentRepository(db, collection_name=kind.collection)
    for gap in gaps[:max_documents]:
        document = gap.document
        url = (document.template.get("metadata") or {}).get("source_url") or ""
        record = gap.record or fetch(kind.record_target, document_seq(url, kind))
        result = repair_document(repo, kind, document, record, extract=extract)
        note_annex("filled", len(result.filled))
        if result.filled:
            logger.info(f"📎 {document.doc_id} 별표 채움: {', '.join(result.filled)}")
        if result.failures:
            failed.append(_fail(collection_name, document.doc_id, titles.get(str(document.doc_id), ""),
                                result.failures[0][0], "; ".join(detail for _, detail in result.failures)))
    return failed
