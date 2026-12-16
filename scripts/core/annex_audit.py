"""법령·행정규칙 별표가 빠지지 않았는지 대조하고, 빠진 별표만 채운다.

update 모드는 시행일이 같은 문서를 다시 받지 않는다. 그래서 별표 수집(2026-10-28) 전에 저장된 문서는
별표가 영영 0개로 남았다. 일일 실행은 건너뛴 문서의 별표 목록을 저장된 행과 대조한다.

대조 기준(법제처 호출을 늘리지 않기 위해 문서마다 묻지 않는다)
- 현행: 별표 목록 API(`licbyl`·`admbyl`, 별표만)를 100건씩 받는다. 하루 약 11번. 2026-11-30 활성 문서
  전수 대조에서 상세 응답과 번호가 어긋난 현행 문서는 없었다. 목록에 없는 문서는 판단하지 않고 따로 센다.
- 시행 예정본: 목록 API 에 없어 상세를 한 번씩 받는다(약 40건).

채우기는 조문 행의 본문을 건드리지 않는다. 상세 응답에서 빠진 별표만 받아 별표 행(과 검색 조각)을 새로 넣고,
공통 칸은 같은 문서의 저장된 행에서 그대로 가져온다. 넣은 뒤 그 문서의 `total_articles` 만 함께 맞춘다.
맞추기가 실패하면 넣은 별표는 채움으로 두고, 같은 실행의 끝에서 그 문서만 저장된 대표 행(조문·별표) 수로 한 번 더 맞춘다.
그래도 실패하면 따로 기록한다. 실패 기록은 실행을 넘어 남지 않으므로 다음 실행은 개수를 다시 맞추지 않는다.
상세 호출 앞에는 목록 쪽 사이와 같은 간격(LIST_PAUSE_SECONDS)을 둔다.
값을 바꾼 대표 행은 `metadata.updated_at` 도 갱신한다(공개 페이지·사이트맵 lastmod·서버 내보내기가 보는 칸).
해시는 본문이 바뀐 행(새 별표 행)에만 새로 생긴다.

목록의 일부 쪽을 못 받으면 받은 행으로 대조하되, 빠진 것이 확인되지 않은 문서는 '누락 없음'이 아니라
'판단 못 함'으로 센다(그 문서의 별표 행이 못 받은 쪽에 있을 수 있다).

시간은 목록을 부르기 전, 문서 사이, 별표 사이에서 확인한다. 대조 몫(수집기당 20분), 수집 시간 예산, 일일 실행
시작부터의 마감(ANNEX_RUN_DEADLINE_SECONDS) 가운데 하나라도 넘기면 새 일을 시작하지 않는다.

빠진 별표의 기준은 absent_annexes 하나다(번호별 개수). 목록 API 는 후보를 고르는 데만 쓰고, 상세 응답에 빠진 것이
없으면 실패가 아니라 '번호 불일치' 경고로 세고 채우기 상한에 넣지 않는다. 불일치가 MAX_UNMATCHED_DOCUMENTS 건 확인되면
그 뒤의 '불일치 후보'(저장 별표 수가 목록 별표 수 이상인 현행 문서)는 상세를 부르지 않고 건너뛰며 누락·미룸 합계에서
뺀다. 저장 별표 수가 모자란 문서는 상세를 보기 전에는 불일치인지 알 수 없어 계속 확인한다(상한이 실제 채우기를 멈추지
않는다. 이 확인은 시간 제한이 묶는다).

실패는 별표 건수(annex_counts)와 별표 실패 목록(annex_failures)에만 남긴다. 문서 수집 실패로 세지 않는다.
"""
import hashlib
import re
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import partial
from typing import Callable, Optional
from urllib.parse import parse_qs, urlparse

from scripts.core.annex_search_chunks import search_documents
from scripts.core.identifiers import article_chunk_id
from scripts.core.annex_units import annex_number, is_annex_kind, is_unlisted_annex_number, stored_body
from scripts.core.lawgokr_annex import (
    adrule_annexes, annex_articles, annex_metadata, law_annexes, record_reference_text, assess_record, note_warnings,
)
from scripts.core.lawgokr_openapi import ORG_CODES, PAGE_SIZE, search
from scripts.core.lawgokr_stable_id import fetch_record
from scripts.core.run_report import (
    EXTRACT_SERVER_DOWN, LAWGOKR_API_ERROR, classify_failure, note_annex, note_annex_failure, time_budget_exhausted,
)
from scripts.utils.document_extraction import ExtractServerUnavailable
from scripts.utils.logger_config import get_logger

logger = get_logger(__name__, scraper_type='annex_audit')

# 한 번 실행에서 별표를 채우는 문서 수. 남은 문서는 다음 실행이 채운다(ECS 일일 상한 보호).
MAX_REPAIR_DOCUMENTS = 30
# 한 번 실행에서 '번호 불일치'(상세를 받았는데 빠진 별표가 없음)를 확인하는 문서 수. 결과를 DB 에 기억하지 않아
# 상한이 없으면 그런 문서를 매일 전부 다시 받는다. 여기에 닿으면 남은 문서는 다음 실행이다(순서는 날마다 섞인다).
MAX_UNMATCHED_DOCUMENTS = 10
# 수집기 하나의 별표 대조·채우기에 쓰는 시간. 법령·행정규칙은 수집 시간 예산이 없어 대조 몫을 따로 둔다
# (ECS 일일 상한 170분 보호). 시작한 별표 하나는 끝까지 처리하고, 다음 별표부터 멈춘다.
ANNEX_TIME_LIMIT_SECONDS = 20 * 60
# 일일 실행 시작 뒤 이 시각을 넘기면 대조·채우기를 새로 시작하지 않는다. 법령·행정규칙에는 수집 시간 예산이
# 없어 위 몫만으로는 일일 실행 상한(170분)을 지키지 못한다. 위원회 수집기의 예산(110분)과 같다.
ANNEX_RUN_DEADLINE_SECONDS = 110 * 60
LIST_PAUSE_SECONDS = 1.0

# 같은 문서의 저장된 행에서 별표 행으로 그대로 가져오는 metadata 칸. 버전·임베딩·신구대조 칸은 가져오지 않는다.
SHARED_METADATA = (
    "source_url", "source_type", "effective", "effective_to", "dept_code", "dept_name", "law_id", "adrule_id",
    "is_upcoming", "promulgation_date", "promulgation_number", "revision_kind", "rule_kind", "source_file_keys",
    "former_titles",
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


LIST_SEQ_FIELDS = ("관련법령일련번호", "관련행정규칙일련번호")


def listed_annexes(rows) -> dict[str, Counter]:
    """별표 목록 API 행 → {문서 번호: 번호별 개수}. 서식·별지는 빼고, 번호는 저장 행과 같은 모양으로 바꾼다."""
    result: dict[str, Counter] = {}
    bare = 0
    for row in rows:
        if not is_annex_kind(row.get("별표종류")):
            continue
        seqs = [seq for seq_field in LIST_SEQ_FIELDS if (seq := str(row.get(seq_field) or ""))]
        if not seqs:  # 어느 문서인지 알 수 없어 다시 시도할 대상이 없다. 세고 진행한다
            bare += 1
            logger.warning(f"별표 목록 행에 문서 번호가 없음: {row.get('별표명') or ''}")
        for seq in seqs:
            result.setdefault(seq, Counter())[f"별표{list_row_number(row)}"] += 1
    if bare and not result:  # 모든 행이 그러면 응답 모양이 바뀐 것이다. 목록 실패로 올린다
        raise RuntimeError(f"별표 목록 {bare}행 모두 문서 번호가 없음")  # 목록 실패 하나로 남기므로 행 건수는 세지 않는다
    for _ in range(bare):
        note_annex("list_row_unreadable")
    return result


def list_row_number(row: dict) -> str:
    """목록 행의 별표 번호를 저장 행과 같은 모양으로. 2026-11-30 실제 응답(licbyl·admbyl)은 `별표번호` 6자리
    (번호 4 + 가지번호 2) 하나다. 상세 응답처럼 `별표가지번호` 칸이 따로 오면 그 값을 먼저 쓴다."""
    number = str(row.get("별표번호") or "")
    main, tail = (number[:4], number[4:]) if len(number) == 6 else (number, "")
    return annex_number(main, str(row.get("별표가지번호") or "").strip() or tail)


def fetch_listed_annexes(kind: Kind, get=None, pause_seconds: float = LIST_PAUSE_SECONDS,
                         on_page_error: Optional[Callable[[str, int, Exception], None]] = None,
                         should_stop: Optional[Callable[[], bool]] = None) -> dict[str, Counter]:
    """소관 부처별 별표 목록을 모은다. on_page_error(부처 코드, 쪽, 예외) 가 있으면 못 받은 쪽을 알리고 계속한다
    (첫 쪽을 못 받은 부처는 건너뛴다). 한 행도 못 받으면 예외다."""
    rows: list = []
    errors: list = []

    def report(org: str, page: int, error: Exception) -> None:
        errors.append(error)
        on_page_error(org, page, error)

    for org in kind.org_codes:
        received = 0
        try:
            for row in search(kind.list_target, {"org": org, "knd": "1"},
                              row_keys=("licbyl", "admrulbyl", "admbyl"), get=get, pause_seconds=pause_seconds,
                              on_page_error=partial(report, org) if on_page_error else None,
                              should_stop=should_stop):
                rows.append(row)
                received += 1
        except Exception as e:  # noqa: BLE001 - 첫 쪽·전체 건수를 모르는 쪽의 실패는 그 부처를 거기서 멈춘다
            if on_page_error is None:
                raise
            report(org, received // PAGE_SIZE + 1, e)
    if not rows and not (should_stop and should_stop()):
        cause = f": {type(errors[0]).__name__}: {errors[0]}" if errors else ""
        raise RuntimeError(f"law.go.kr Open API 별표 목록이 비어 있음({kind.list_target}){cause}")
    return listed_annexes(rows)


def missing_count(expected: Counter, stored_numbers: set) -> int:
    """목록에는 있는데 저장 행에 없는 별표 수. 저장에만 있는 별표는 세지 않는다(지우지 않으므로 매일 다시 잡힌다)."""
    return sum((expected - Counter(base_number(n) for n in stored_numbers if not is_unlisted_annex_number(n))).values())


def absent_annexes(annexes: list, stored_numbers: set) -> list:
    """상세 응답의 별표 중 저장에 빠진 것. 누락 판정과 채우기가 함께 쓰는 기준이다.

    번호(순번 `-2` 를 뗀)별로 저장 행이 응답보다 적은 만큼만 고른다. 순번이 어느 별표에 붙었는지가 달라도
    개수가 맞으면 빠진 것이 아니다. 목록에 없는 행(자료 별지·붙임·별첨)은 개수에서 빼고 그 번호가 저장에 없는지만 본다."""
    short = (Counter(base_number(a.article_number) for a in annexes if not is_unlisted_annex_number(a.article_number))
             - Counter(base_number(n) for n in stored_numbers if not is_unlisted_annex_number(n)))
    picked = []
    for annex in annexes:
        number = base_number(annex.article_number)
        if is_unlisted_annex_number(annex.article_number):
            if annex.article_number not in stored_numbers:
                picked.append(annex)
        elif short[number] and annex.article_number not in stored_numbers:
            picked.append(annex)
            short[number] -= 1
    return picked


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
              **{f"metadata.{key}": 1 for key in (*SHARED_METADATA, "article_index", "total_articles", "is_annex",
                                                  "search_only")}}


def stored_documents(collection, query: dict) -> list[StoredDocument]:
    documents: dict[str, StoredDocument] = {}
    for row in collection.find({"metadata.is_active": True, "metadata.search_only": {"$ne": True}, **query},
                               PROJECTION):
        key = str(row["doc_id"])
        documents.setdefault(key, StoredDocument(row["doc_id"])).rows.append(row)
    return list(documents.values())


def document_body(collection, kind: Kind, doc_id) -> str:
    """자료 별지 판정에 쓰는 저장 본문. 수동 도구가 문서마다 필요할 때 읽는다(일일 대조는 별지를 다루지 않는다)."""
    if kind.collection != "adrule":
        return ""
    return stored_body(collection.find({"doc_id": doc_id, "metadata.is_active": True,
                                        "metadata.search_only": {"$ne": True}},
                                       {"_id": 0, "article_number": 1, "content": 1}))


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
    """새 별표 하나를 넣는다. 검색 조각은 비검색으로 먼저 넣고, 대표 행을 넣은 뒤에 켠다(부모 없는 조각이 검색되지
    않게). 어디서든 실패하면 넣은 것을 거둬 다음 대조가 다시 채운다."""
    parent, *children = search_documents(row)
    parent_id = parent["chunk_id"]
    child_ids = [child["chunk_id"] for child in children]
    try:
        for child in children:
            child["metadata"]["is_searchable"] = False
            repo.upsert_with_change_detection(child)
        repo.retire_annex_search_parts(parent_id, child_ids)
        repo.upsert_with_change_detection(parent)
        if children:
            repo.collection.update_many({"chunk_id": {"$in": child_ids}, "metadata.is_active": {"$ne": False}},
                                        {"$set": {"metadata.is_searchable": True}})
    except Exception:
        withdraw_annex_row(repo, parent_id)
        raise


def withdraw_annex_row(repo, parent_id: str) -> None:
    """넣다가 실패한 새 별표를 끈다. 대표 행을 먼저 끈다 — 대표 행만 남으면 다음 대조가 '있음'으로 본다.
    끄기까지 실패해도 원래 오류를 올린다(대표 행을 넣기 전이면 남은 조각은 비검색이다)."""
    try:
        repo.collection.update_many({"chunk_id": parent_id, "metadata.is_active": {"$ne": False}},
                                    {"$set": {"metadata.is_active": False, "metadata.is_searchable": False}})
        repo.retire_annex_search_parts(parent_id, [])
    except Exception as e:  # noqa: BLE001
        logger.error(f"넣다가 실패한 별표를 끄지 못함: {parent_id}: {type(e).__name__}: {e}")


@dataclass
class RepairResult:
    filled: list = field(default_factory=list)     # 채운 별표 번호
    failures: list = field(default_factory=list)   # (원인, 상세)
    unmatched: bool = False                        # 상세 응답에는 빠진 별표가 없다(경고, 실패 아님)
    idle: bool = False                             # 채울 별표가 없었다(번호 불일치인지는 unmatched 가 가른다)
    warned: list = field(default_factory=list)     # 응답 모양 경고(C)의 사유 코드(번호 불일치와 다르다: 건수는 사유 코드 이름)
    deferred: list = field(default_factory=list)   # 시간이 없어 시작하지 않은 별표 번호
    rejected: list = field(default_factory=list)   # 파일 글로 보니 자료가 아니라 넣지 않은 별지 번호
    sync_error: str = ""                           # 넣은 뒤 total_articles 맞추기 실패(넣은 별표는 남는다)


def last_article_index(rows: list) -> int:
    """새 별표의 article_index 가 이어질 자리. 일부 행이 빠진 문서에서 total_articles 가 줄지 않게
    저장된 total_articles 와 가장 큰 article_index 중 큰 값이다."""
    return max((int((row.get("metadata") or {}).get(key) or 0)
                for row in rows for key in ("article_index", "total_articles")), default=0)


def repair_document(repo, kind: Kind, document: StoredDocument, record: Optional[dict],
                    extract: Optional[Callable] = None,
                    should_stop: Callable[[], bool] = lambda: False, body: str = "",
                    attachments: bool = False) -> RepairResult:
    """상세 응답에 있고 저장 행에 없는 별표만 받아 넣는다. 조문 행·기존 별표 행의 본문은 건드리지 않는다.
    should_stop 은 별표마다 시작 전에 묻고, True 면 남은 별표를 deferred 로 돌려준다.
    body(저장 본문)를 주면 자료 별지도 채운다. 일일 대조는 주지 않는다 — 새 고시는 저장 경로가 넣고, 받아 보고서야
    서식으로 드러나는 별지를 날마다 다시 받지 않는다. 이미 저장된 고시는 수동 fix:annex 가 채운다.
    attachments(붙임·별첨)도 같은 이유로 일일 대조는 주지 않고 fix:annex 만 켠다."""
    result = RepairResult()
    if record is None:
        result.failures.append((LAWGOKR_API_ERROR, "별표 목록 조회 실패(상세 API)"))
        return result
    assessment = assess_record(kind.collection, record, body=body, attachments=attachments)
    if assessment.failures:  # 단위가 하나라도 빠지면 같은 번호의 순번(-2, -3)이 밀려 다른 별표를 넣을 수 있다
        result.failures.extend((LAWGOKR_API_ERROR, detail) for detail in assessment.failures)
        return result
    note_warnings(assessment, logger, document.doc_id)
    result.warned = [finding.reason for finding in assessment.warnings]
    absent = absent_annexes(kind.annexes(record, body, attachments=attachments), document.annex_numbers)
    if not absent:
        # 본체가 없는 응답처럼 읽을 별표가 없는 것은 번호가 어긋난 것이 아니다(경고로 이미 셌다)
        result.idle = True
        result.unmatched = "no_body" not in result.warned
        return result
    reference = record_reference_text(record)
    last_index = last_article_index(document.rows)
    for position, annex in enumerate(absent):
        if should_stop():
            result.deferred = [a.article_number for a in absent[position:]]
            break
        # 번호는 실제로 넣은 것만 이어 붙인다(실패한 별표가 번호를 비우지 않게).
        index = last_index + 1
        try:
            articles = annex_articles([annex], extract=extract, reference_text=reference)
            if not articles:  # 파일 글로 보니 자료가 아닌 별지
                result.rejected.append(annex.article_number)
                continue
            article = articles[0]
            save_annex_row(repo, annex_row(kind, document, article, index, index, record))
        except Exception as e:  # noqa: BLE001 - 별표 하나의 실패가 나머지를 막지 않게
            reason = (EXTRACT_SERVER_DOWN if isinstance(e, ExtractServerUnavailable)
                      else classify_failure(f"{type(e).__name__}: {e}"))
            result.failures.append((reason, f"{annex.article_number}: {type(e).__name__}: {e}"))
            logger.error(f"별표 채우기 실패: {document.doc_id} {annex.article_number}: {type(e).__name__}: {e}")
            continue
        last_index = index
        result.filled.append(annex.article_number)
        if article["annex"]["pdf_extraction_status"] in {"partial", "failed"}:
            note_annex("partial")
    if result.filled:
        try:
            sync_total_articles(repo, document.doc_id, last_index)
        except Exception as e:  # noqa: BLE001 - 넣은 별표의 결과를 버리지 않게
            result.sync_error = f"{type(e).__name__}: {e}"
            logger.error(f"total_articles 맞추기 실패: {document.doc_id}: {result.sync_error}")
    return result


def sync_total_articles(repo, doc_id, total: int) -> None:
    """같은 문서의 활성 행(조문·별표·검색 조각)이 같은 total_articles 를 갖게 한다. 칸이 없는 행에는 만들지 않고,
    값이 이미 같은 행은 건드리지 않는다. 값을 바꾼 대표 행은 변경일시도 갱신한다. 본문은 그대로라 해시 칸은
    다시 계산하지 않는다(서버 인용 확인이 저장 당시 contentHash 로 판본을 찾고, 다시 임베딩할 까닭도 없다)."""
    rows = repo.collection.find(
        {"doc_id": doc_id, "metadata.is_active": True,
         "metadata.total_articles": {"$exists": True, "$ne": total}},
        {"_id": 1, "metadata.search_only": 1})
    now = datetime.now().isoformat()
    for row in rows:
        update = {"metadata.total_articles": total}
        if not (row.get("metadata") or {}).get("search_only"):
            update["metadata.updated_at"] = now
        repo.collection.update_one({"_id": row["_id"]}, {"$set": update})


def stored_total(collection, doc_id) -> int:
    """저장된 대표 행(활성 조문·별표) 수. 검색 조각은 세지 않는다."""
    return collection.count_documents({"doc_id": doc_id, "metadata.is_active": True,
                                       "metadata.search_only": {"$ne": True}})


def _sync_failed(doc_id, title: str, error: str) -> str:
    note_annex("total_sync_failed")
    return note_annex_failure(f"annex:doc:{doc_id}:total", title, classify_failure(error),
                              f"total_articles 맞추기 실패(별표는 저장됨, 다음 실행은 다시 맞추지 않음): {error}")


def resync_totals(repo, unsynced: list) -> list[str]:
    """이번 실행에서 별표를 넣었으나 개수 맞추기에 실패한 문서 [(doc_id, 문서명)] 만 한 번 더 맞춘다.
    그래도 실패한 대상을 돌려준다."""
    failed = []
    for doc_id, title in unsynced:
        try:
            sync_total_articles(repo, doc_id, stored_total(repo.collection, doc_id))
        except Exception as e:  # noqa: BLE001 - 넣은 별표의 결과를 버리지 않게
            logger.error(f"total_articles 다시 맞추기 실패: {doc_id}: {type(e).__name__}: {e}")
            failed.append(_sync_failed(doc_id, title, f"{type(e).__name__}: {e}"))
            continue
        note_annex("total_resynced")
        logger.info(f"📎 total_articles 다시 맞춤: {doc_id}")
    return failed


def paced(fetch: Callable, pause_seconds: float, sleep: Callable[[float], None]) -> Callable:
    """상세 호출 앞에 간격을 둔다(간격 없이 이어 부르면 law.go.kr 이 연결을 끊는다)."""
    def call(target: str, seq: str):
        if pause_seconds:
            sleep(pause_seconds)
        return fetch(target, seq)
    return call


@dataclass(frozen=True)
class Gap:
    document: StoredDocument
    missing: int
    record: Optional[dict] = None   # 대조하며 이미 받은 상세(시행 예정본)
    numbering_only: bool = False    # 저장 별표 수는 목록 이상이고 번호만 다르다('번호 불일치' 후보)


def find_gaps(kind: Kind, documents: list, upcoming_ids: set, listed: Optional[dict],
              fetch: Callable[[str, str], Optional[dict]],
              should_stop: Callable[[], bool] = lambda: False,
              incomplete: str = "") -> tuple[list[Gap], int, list]:
    """저장 문서마다 빠진 별표 수를 센다 → (빈 곳, 대조한 문서 수, 상세를 못 받은 시행 예정본 doc_id).

    실제로 견준 문서만 대조로 센다. 문서 번호가 없는 URL(no_seq)·목록에 없는 문서(unlisted)·시간이 없어
    상세를 못 본 시행 예정본(unchecked)은 따로 센다.
    incomplete: 목록을 다 받지 못했으면 그 건수 이름. 빠진 것이 확인되지 않은 문서(목록에 없거나 받은 행만으로는
    모자라지 않은 문서)는 대조·목록에 없음이 아니라 이 이름으로 센다.
    """
    gaps, checked, unreadable = [], 0, []
    for document in documents:
        url = (document.template.get("metadata") or {}).get("source_url") or ""
        seq = document_seq(url, kind)
        if not seq:
            logger.warning(f"별표 대조 못 함(URL 에 문서 번호 없음): {document.doc_id} {url}")
            note_annex("no_seq")
            continue
        if str(document.doc_id) in upcoming_ids:
            if should_stop():
                note_annex("unchecked")
                continue
            record = fetch(kind.record_target, seq)
            if record is None:
                unreadable.append(document.doc_id)
                continue
            count = len(absent_annexes(kind.annexes(record, "", attachments=False), document.annex_numbers))
        else:
            record = None
            if listed is None:
                continue  # 목록 실패는 호출한 쪽이 따로 남긴다
            count = missing_count(listed[seq], document.annex_numbers) if seq in listed else 0
            if incomplete and not count:
                note_annex(incomplete)
                continue
            if seq not in listed:
                note_annex("unlisted")
                continue
        checked += 1
        # 이미 받은 상세에 읽지 못한 부분이 있으면 빠진 것이 안 보여도 채우기 단계로 넘겨 실패로 남긴다
        assessment = assess_record(kind.collection, record, body="", attachments=False) if record is not None else None
        if count or (assessment and assessment.failures):
            numbering_only = record is None and sum(not is_unlisted_annex_number(n) for n in document.annex_numbers) >= sum(listed[seq].values())
            gaps.append(Gap(document, count, record, numbering_only))
        elif assessment:
            note_warnings(assessment, logger, document.doc_id)  # 채우기 단계가 없는 문서의 경고(C)는 여기서 센다
    return gaps, checked, unreadable


def _fail(doc_id, title: str, reason: str, detail: str) -> str:
    note_annex("failed")
    return note_annex_failure(f"annex:doc:{doc_id}", title, reason, detail)


def repair_order(gaps: list, today: date) -> list:
    """채울 순서. 날마다 섞어, 계속 실패하는 문서가 앞자리를 차지해 뒤 문서가 영영 밀리지 않게 한다.

    실패 이력을 DB 에 남기지 않고 (날짜, doc_id) 의 해시로 정한다. 같은 날의 재실행은 같은 순서다."""
    return sorted(gaps, key=lambda gap: hashlib.sha256(
        f"{today.isoformat()}:{gap.document.doc_id}".encode()).hexdigest())


@dataclass
class ListOutcome:
    """별표 목록 조회 단계의 결과."""
    listed: Optional[dict]                          # 목록 전체가 실패하면 None
    failed: list = field(default_factory=list)      # 남긴 실패 기록 키
    cut_short: bool = False                         # 시간 제한으로 목록을 다 받지 못했다
    has_page_errors: bool = False                   # 일부 쪽을 못 받았다

    @property
    def incomplete(self) -> str:
        """목록을 다 받지 못했을 때 '판단 못 함' 문서를 세는 건수 이름."""
        return "unchecked" if self.cut_short else "list_unknown" if self.has_page_errors else ""


@dataclass
class FillOutcome:
    """채우기 단계의 결과(건수 집계와 실패 목록)."""
    failed: list = field(default_factory=list)
    unsynced: list = field(default_factory=list)   # (doc_id, 문서명) — total_articles 맞추기가 실패한 문서
    attempted: int = 0
    unmatched: int = 0
    capped: int = 0
    missing: int = 0
    missing_documents: int = 0
    deferred: int = 0
    partly_deferred: int = 0


def make_out_of_time(clock: Callable[[], float], ends_at: float, stop_at: Optional[float]) -> Callable[[], bool]:
    def out_of_time() -> bool:
        """수집 시간 예산(있으면)·대조 몫·일일 실행 마감 가운데 하나를 넘겼는가."""
        return time_budget_exhausted() or clock() >= ends_at or (stop_at is not None and time.time() >= stop_at)
    return out_of_time


def list_phase(kind: Kind, get, pause_seconds: float, out_of_time: Callable[[], bool]) -> ListOutcome:
    """별표 목록을 받는다. 목록을 못 받아도 예외를 올리지 않고 실패를 기록해 돌려준다(시행 예정본은 대조한다)."""
    outcome = ListOutcome(listed=None)
    page_errors: list = []   # (부처, 쪽, 상세)

    def page_failed(org: str, page: int, error: Exception) -> None:
        detail = f"law.go.kr Open API 별표 목록 {page}쪽 조회 실패(org={org}): {type(error).__name__}: {error}"
        logger.error(detail)
        page_errors.append((org, page, detail))

    def stop_listing() -> bool:
        if out_of_time():
            outcome.cut_short = True
        return outcome.cut_short

    try:
        outcome.listed = fetch_listed_annexes(kind, get=get, pause_seconds=pause_seconds,
                                              on_page_error=page_failed, should_stop=stop_listing)
        # 목록 전체가 실패하면 쪽 실패는 세지 않는다(장애 하나를 한 번만 — 아래 'annex-list' 에 원인이 담긴다).
        for org, page, detail in page_errors:
            note_annex("list_page_failed")
            outcome.failed.append(
                note_annex_failure(f"annex-list:{org}:list-page:{page}", "", LAWGOKR_API_ERROR, detail))
    except Exception as e:  # noqa: BLE001 - 목록을 못 받아도 시행 예정본은 대조한다
        logger.error(f"별표 목록 조회 실패: {type(e).__name__}: {e}")
        note_annex("check_failed")
        outcome.failed.append(note_annex_failure(
            "annex-list", "", LAWGOKR_API_ERROR,
            f"law.go.kr Open API 별표 목록 조회 실패: {type(e).__name__}: {e}"))
        outcome.listed = None
    outcome.has_page_errors = bool(page_errors)
    return outcome


def note_unreadable(unreadable: list, titles: dict) -> list[str]:
    """상세를 못 받은 시행 예정본. 채우기 실패가 아니라 대조를 못 한 것이다(일일 요약 WARN)."""
    failed = []
    for doc_id in unreadable:
        note_annex("upcoming_unreadable")
        failed.append(note_annex_failure(f"annex:doc:{doc_id}", titles.get(str(doc_id), ""), LAWGOKR_API_ERROR,
                                         "별표 대조용 상세 조회 실패(시행 예정본)"))
    return failed


def fill_phase(repo, kind: Kind, gaps: list, titles: dict, fetch: Callable, extract: Optional[Callable],
               max_documents: int, today: date, out_of_time: Callable[[], bool]) -> FillOutcome:
    """빠진 별표가 있는 문서를 날마다 섞인 순서로 채운다. 상한·시간 제한에 닿으면 남은 문서는 다음 실행이다."""
    ordered = repair_order(gaps, today)
    out = FillOutcome()

    def skip_as_mismatch(gap: Gap) -> bool:
        return out.unmatched >= MAX_UNMATCHED_DOCUMENTS and gap.numbering_only

    for position, gap in enumerate(ordered):
        if skip_as_mismatch(gap):
            out.capped += 1
            continue
        if out.attempted >= max_documents or out_of_time():
            rest = [g for g in ordered[position:] if not skip_as_mismatch(g)]
            out.capped += len(ordered) - position - len(rest)
            out.deferred = len(rest)
            out.missing_documents += out.deferred
            out.missing += sum(g.missing for g in rest)
            break
        document = gap.document
        title = titles.get(str(document.doc_id), "")
        count = gap.missing
        try:
            url = (document.template.get("metadata") or {}).get("source_url") or ""
            record = gap.record or fetch(kind.record_target, document_seq(url, kind))
            if record is not None:
                count = len(absent_annexes(kind.annexes(record, "", attachments=False), document.annex_numbers))
            result = repair_document(repo, kind, document, record, extract=extract, should_stop=out_of_time)
        except Exception as e:  # noqa: BLE001 - 문서 하나의 실패가 나머지 대조를 막지 않게
            logger.error(f"별표 채우기 오류: {document.doc_id}: {type(e).__name__}: {e}")
            result = RepairResult(failures=[(classify_failure(f"{type(e).__name__}: {e}"),
                                             f"{type(e).__name__}: {e}")])
        if result.unmatched:
            # 추출하지 않았으므로 채우기 상한은 쓰지 않고, 번호 불일치 상한으로 따로 센다.
            out.unmatched += 1
            note_annex("unmatched")
            logger.warning(f"별표 번호 불일치: {document.doc_id} — 목록에는 있으나 상세 응답에는 빠진 별표가 없음")
            continue
        if result.idle:  # 읽을 별표가 없는 응답(경고로 셌다): 채우기를 시도한 문서도 번호 불일치도 아니다
            continue
        out.attempted += 1
        out.missing_documents += 1
        out.missing += count
        note_annex("filled", len(result.filled))
        if result.deferred:
            out.partly_deferred += 1
            note_annex("deferred_annexes", len(result.deferred))
            logger.warning(f"별표 {len(result.deferred)}개는 다음 실행(시간 제한): {document.doc_id} "
                           f"{', '.join(result.deferred)}")
        if result.filled:
            logger.info(f"📎 {document.doc_id} 별표 채움: {', '.join(result.filled)}")
        if result.failures:
            out.failed.append(_fail(document.doc_id, title, result.failures[0][0],
                                    "; ".join(detail for _, detail in result.failures)))
        if result.sync_error:
            out.unsynced.append((document.doc_id, title))
    return out


def note_fill_totals(out: FillOutcome, max_documents: int) -> None:
    """채우기 단계의 합계를 실행 보고에 남긴다."""
    note_annex("missing_documents", out.missing_documents)
    note_annex("missing", out.missing)
    note_annex("deferred_documents", out.deferred + out.partly_deferred)
    note_annex("unmatched_capped", out.capped)
    if out.capped:
        logger.warning(f"번호 불일치 상한 {MAX_UNMATCHED_DOCUMENTS}건: 불일치 후보 {out.capped}건은 확인하지 않음")
    if out.deferred:
        logger.warning(f"별표 채우기 {out.deferred}건은 다음 실행(한 번 실행 상한 {max_documents}건·시간 제한)")


def audit_skipped(collection_name: str, items: list, *, db=None, fetch: Optional[Callable] = None,
                  get=None, extract: Optional[Callable] = None,
                  max_documents: int = MAX_REPAIR_DOCUMENTS, today: Optional[date] = None,
                  time_limit_seconds: float = ANNEX_TIME_LIMIT_SECONDS,
                  clock: Callable[[], float] = time.monotonic,
                  stop_at: Optional[float] = None, pause_seconds: Optional[float] = None,
                  sleep: Callable[[float], None] = time.sleep) -> list[str]:
    """update 모드가 건너뛴 목록 항목의 별표를 대조하고 빠진 것을 채운다. 채우지 못한 대상을 돌려준다.

    단계: 목록 조회(list_phase) → 대조(find_gaps) → 채우기(fill_phase) → 개수 다시 맞추기(resync_totals).
    stop_at: 이 시각(epoch 초)부터는 새 일을 시작하지 않는다(일일 실행 상한 보호).
    건수는 실행 보고의 annex_counts 에, 실패는 annex_failures 에 남긴다. 예외를 밖으로 올리지 않는 것은
    호출하는 쪽(crawl.py)이 맡는다.
    """
    kind = KINDS[collection_name]
    if pause_seconds is None:
        pause_seconds = 0 if get else LIST_PAUSE_SECONDS   # get 은 시험용 가짜 목록 API
    fetch = paced(fetch or fetch_record, pause_seconds, sleep)
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    by_url = {item["url"]: item for item in items if isinstance(item, dict) and item.get("url")}
    if not by_url:
        return []
    out_of_time = make_out_of_time(clock, clock() + time_limit_seconds, stop_at)

    collection = db[kind.collection]
    documents = stored_documents(collection, {"metadata.source_url": {"$in": list(by_url)}})
    if not documents:
        return []
    upcoming = {str(d.doc_id) for d in documents
                if by_url.get((d.template.get("metadata") or {}).get("source_url"), {}).get("is_upcoming")}
    if out_of_time():
        note_annex("check_skipped")
        note_annex("unchecked", len(documents))
        logger.warning(f"별표 대조 건너뜀(시간 부족): 문서 {len(documents)}건은 다음 실행")
        return []

    listing = list_phase(kind, get, pause_seconds, out_of_time)
    failed = list(listing.failed)
    gaps, checked, unreadable = find_gaps(kind, documents, upcoming, listing.listed, fetch,
                                          should_stop=out_of_time, incomplete=listing.incomplete)
    note_annex("checked", checked)
    logger.info(f"📎 별표 대조 {checked}건: 빠진 것으로 보이는 문서 {len(gaps)}건 · "
                f"별표 {sum(g.missing for g in gaps)}개")

    titles = {str(d.doc_id): d.template.get("title", "") for d in documents}
    failed += note_unreadable(unreadable, titles)
    if not gaps:
        return failed

    from scripts.core.database.unified_repository import UnifiedDocumentRepository
    repo = UnifiedDocumentRepository(db, collection_name=kind.collection)
    filled = fill_phase(repo, kind, gaps, titles, fetch, extract, max_documents, today or date.today(),
                        out_of_time)
    failed += filled.failed
    failed += resync_totals(repo, filled.unsynced)
    note_fill_totals(filled, max_documents)
    return failed
