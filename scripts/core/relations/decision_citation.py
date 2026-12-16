"""행정해석·노동위 판정·재결이 인용한 판례 → `law_relation` 의 `case_citation` 문서(crawler#125, 설계 5-4 D 확장).

판례 인용(`case_citation.py`)과 **같은 종류·같은 문서·간선 모양**이다. 다른 점은 주인뿐이다: 주인이 판례가 아니라
`interpretation`·`nlrc_decision`·`committee_decision`·`admin_decc` 문서(`owner.collection` 으로 구분)이고, 간선은 `type:"판례"`
(`to.key` = `casenum:법원|사건번호`) 뿐이다. 판례 쪽 `참조판례` 섹션과 달리 이런 본문은 자유 문장이라
"30만 1"·"2024년 4" 같은 숫자가 사건번호 꼴로 읽히므로, **법원이 사건번호 바로 앞에 확실히 적힌 것만** 잇는다
(법원 없는 번호·알 수 없는 사건부호는 간선으로 만들지 않고 건수로만 센다). 외부 호출 없이 DB 만 읽는다.
**일일 단계에는 붙이지 않았다** — `manual.py relation:sync --kind decision_citation`(기본 미리 보기)으로만 돈다.
"""
import logging
import re
from collections import Counter
from typing import Dict, Iterable, List, Optional

from scripts.core.relations import citation_text as ct
from scripts.core.relations import doc
from scripts.core.relations.case_citation import CaseSummary, KIND, _save, source_hash, stored_owners
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync_plan import HOLD_RATIO

logger = logging.getLogger(__name__)

DECISION_COLLECTIONS = ("interpretation", "nlrc_decision", "committee_decision", "admin_decc")
DECISION_PARSER_VERSION = 1
ROW_FILTER = {"metadata.is_active": {"$ne": False}, "metadata.search_only": {"$ne": True}}
PROJECTION = {"doc_id": 1, "doc_type": 1, "content": 1, "content_hash": 1, "sub_title": 1, "article_number": 1,
              "metadata.effective": 1}
_BATCH = 500
_MASS_DELETE = 10

# 법원 이름이 이 모양일 때만 믿는다("청탁금지방법원" 같은 글자 이어붙임을 거른다).
_REGIONS = ("서울", "서울중앙", "서울동부", "서울서부", "서울남부", "서울북부", "부산", "대구", "인천", "광주", "대전", "울산",
            "수원", "춘천", "청주", "전주", "제주", "창원", "의정부", "마산", "대구서부", "부산동부", "서울가정")
_VALID_COURT = re.compile(r"^(?:대법원|헌법재판소|특허법원|(?:" + "|".join(_REGIONS) +
                          r")(?:고등법원|지방법원|행정법원|가정법원)(?:[가-힣]{1,4}지원)?)$")
# 사건부호(대법원 재판사무 규칙의 사건별 부호문자: 민사·형사·행정·가사·특허·신청·재심·헌재). 이 저장소에는 `parse_case_refs` 쪽 목록이 없어
# 여기가 유일한 출처다. 노동위 사건부호(부해 등)나 숫자+글자 우연 일치는 제외한다.
_BASE = "가 나 다 라 마 바 사 아 자 차 카 타 파 하 구 누 두 도 로 모 오 초 노 고 후 허 느 드 르 므 브 스 으 즈 추 그 너 더 러 머 버 서 어 저 처 커 터 퍼 허".split()
_COMPOUND = "가합 가단 가소 나합 고합 고단 고정 고약 고약전 구합 구단 구함 카합 카단 카기 카확 카담 카조 카불 카경 카공 카임 카열 카명 다카 느합 느단 드합 드단 라합 머합 비합".split()
_CASE_CODES = frozenset(_BASE + _COMPOUND + ["재" + c for c in _BASE + _COMPOUND] +
                        ["헌가", "헌나", "헌다", "헌라", "헌마", "헌바", "헌사", "헌아", "헌자", "헌타"])
# 법원 이름 끝과 사건번호 사이에 올 수 있는 글(선고일·"선고"·판결 종류·앞서 적힌 같은 목록의 번호).
_GAP = re.compile(r"^[\s\d.,ㆍ·\-~()（）\[\]년월일선고자판결결정전원합의체및또는각]*$")
_SAME_DAY = re.compile(r"같은\s*날")  # '같은 날 선고' 는 낱말로만 간격에 허용(글자 하나씩 받으면 '판결은' 의 '은' 이 통과)
_MAX_GAP = 60
_SUPREME_ABBR = re.compile(r"(?<![가-힣])대[판결](?![가-힣])")


def strict_case_refs(text: str) -> List[dict]:
    """자유 문장 → [{key, court, number, text}]. 법원이 확실한 사건번호만. 읽지 못한 번호는 `skipped` 건수용으로 따로 센다."""
    refs, _ = scan_case_refs(text)
    return refs


def scan_case_refs(text: str):
    """(확실한 인용 목록, 버린 후보 수)."""
    plain = " ".join(str(text or "").split())
    courts = [(m.start(), m.end(), ct.canonical_court(m.group(0))) for m in ct._COURT.finditer(plain)]
    courts += [(m.start(), m.end(), "대법원") for m in _SUPREME_ABBR.finditer(plain)]  # 대판(대법원 판결)·대결(대법원 결정)
    courts.sort()
    found: Dict[str, dict] = {}
    skipped = 0
    prev_end, prev_court = -1, ""  # 직전에 받아들인 사건번호의 끝과 그 법원: 나열에서는 여기서부터 간격을 잰다
    for match in ct._DOCKET.finditer(plain):
        year, code, serial = match.groups()
        if code not in _CASE_CODES:
            skipped += 1
            continue
        if code.startswith("헌"):
            court = "헌법재판소"
        else:
            before = [c for c in courts if c[1] <= match.start()]
            court = ""
            named_since = before and before[-1][1] > prev_end  # 직전 번호 뒤에 새 법원이 적혔나
            if prev_court and prev_court != "헌법재판소" and not named_since:
                gap = ct._DOCKET.sub(" ", plain[prev_end:match.start()])
                if len(gap) <= _MAX_GAP and _GAP.match(_SAME_DAY.sub("", gap)):
                    court = prev_court
            if not court and before:
                start, end, name = before[-1]
                gap = ct._DOCKET.sub(" ", plain[end:match.start()])
                if name == "헌법재판소":
                    name = ""  # 헌재 사건이 아닌 번호에 헌재를 잇지 않는다(`parse_case_refs` 와 같다)
                if _VALID_COURT.match(name) and len(gap) <= _MAX_GAP and _GAP.match(_SAME_DAY.sub("", gap)):
                    court = name
            if not court:
                skipped += 1
                continue
        serials, position = [serial], match.end()
        while more := ct._MORE_SERIAL.match(plain, position):
            serials.append(more.group(1))
            position = more.end()
        prev_end, prev_court = position, court
        for one in serials:
            number = ct.docket(year, code, one)
            key = ct.case_key(court, number)
            found.setdefault(key, {"key": key, "court": court, "number": number,
                                   "text": plain[max(0, match.start() - 24):position][:200]})
    return list(found.values()), skipped


def decision_edges(text: str) -> List[dict]:
    return [{"type": "판례", "to": {"key": ref["key"]}, "text": ref["text"]} for ref in strict_case_refs(text)]


def decision_source_hash(rows: List[dict]) -> str:
    return source_hash(rows)


def decided_at_of(rows: List[dict]) -> Optional[str]:
    """문서의 결정일. 지금은 `metadata.effective` 뿐이고 없으면 None(#130 머지 뒤 `parse_decision_meta` 로 대체할 자리)."""
    return next((e for e in (str((r.get("metadata") or {}).get("effective") or "") for r in rows) if e), None)

def build_decision_doc(collection: str, doc_id, rows: List[dict], now: Optional[str] = None) -> Optional[dict]:
    """한 문서의 모든 섹션 행 → 관계 문서. 인용이 없으면 None."""
    seen: Dict[str, dict] = {}
    for row in sorted(rows, key=lambda r: (str(r.get("doc_type")), str(r.get("article_number")))):
        for edge in decision_edges(row.get("content") or ""):
            seen.setdefault(edge["to"]["key"], edge)
    edges = list(seen.values())
    if not edges:
        return None
    decided = decided_at_of(rows)
    owner = {"key": f"doc:{collection}:{doc_id}", "collection": collection, "doc_id": str(doc_id),
             "case_key": None, "decided_at": decided}
    source = {"type": "parsed", "hash": source_hash(rows), "citation_parser": ct.CITATION_PARSER_VERSION,
              "decision_parser": DECISION_PARSER_VERSION}
    return doc.build_doc(KIND, owner, source, edges, unresolved=0, now=now)


def is_current(existing: Optional[dict], rows: List[dict]) -> bool:
    if not existing:
        return False
    source = existing.get("source") or {}
    return (existing.get("parser_version") == doc.PARSER_VERSION
            and source.get("decision_parser") == DECISION_PARSER_VERSION
            and source.get("citation_parser") == ct.CITATION_PARSER_VERSION
            and source.get("hash") == source_hash(rows))


def stale_decision_documents(database, store: RelationStore) -> List[str]:
    """원문이 비활성·삭제된 관계 문서 `_id`."""
    stale = []
    for name in DECISION_COLLECTIONS:
        live = {str(d) for d in database[name].distinct("doc_id", ROW_FILTER)}
        stale += [found for owner, found in sorted(stored_owners(store, name).items()) if owner not in live]
    return stale


def _batches(collection, doc_ids: list) -> Iterable[tuple]:
    for start in range(0, len(doc_ids), _BATCH):
        grouped: Dict[object, list] = {}
        for row in collection.find({**ROW_FILTER, "doc_id": {"$in": doc_ids[start:start + _BATCH]}}, PROJECTION):
            grouped.setdefault(row["doc_id"], []).append(row)
        yield from grouped.items()


def run_decision_sync(database, *, apply: bool, collections: Optional[Iterable[str]] = None,
                      owner_ids: Optional[List[str]] = None, force: bool = False) -> CaseSummary:
    """미리 보기(`apply=False`)는 아무것도 쓰지 않는다. 판례 인용과 같은 요약·급감 보류·삭제 보류 규칙."""
    names = list(collections or DECISION_COLLECTIONS)
    bad = [n for n in names if n not in DECISION_COLLECTIONS]
    if bad:  # 앞 컬렉션을 쓰기 전에, DB 에 닿기 전에 전부 검사한다
        raise ValueError(f"지원하지 않는 컬렉션: {bad}")
    summary = CaseSummary()
    store = RelationStore(database)
    wanted = set(map(str, owner_ids)) if owner_ids else None
    for name in names:
        collection = database[name]
        live = sorted(collection.distinct("doc_id", ROW_FILTER), key=str)
        stored = stored_owners(store, name)
        doc_ids = [d for d in live if wanted is None or str(d) in wanted]
        live_ids = set(map(str, live))
        gone = [found for owner, found in sorted(stored.items())
                if owner not in live_ids and (wanted is None or owner in wanted)]
        for doc_id, rows in _batches(collection, doc_ids):
            summary.counts["documents"] += 1
            existing = store.get(doc.doc_id(KIND, f"doc:{name}:{doc_id}"))
            try:
                if not force and is_current(existing, rows):
                    summary.counts["unchanged"] += 1
                    continue
                new_doc = build_decision_doc(name, doc_id, rows)
                if new_doc is None:
                    summary.counts["no_edges"] += 1
                    if existing:
                        gone.append(existing["_id"])
                    continue
                _save(store, new_doc, existing, name, summary, apply=apply, force=force)
            except Exception as exc:  # noqa: BLE001 - 그 문서만 건너뛰고 옛 문서를 유지한다
                logger.warning("판정·해석 인용 계산 실패 %s %s: %s", name, doc_id, type(exc).__name__)
                summary.failed_targets.append(f"{name}:{doc_id}")
        if not force and len(gone) > max(_MASS_DELETE, len(stored) * HOLD_RATIO):
            logger.warning("%s 관계 문서 %d/%d개를 지우게 되어 보류(--force)", name, len(gone), len(stored))
            summary.held_targets += gone
        elif gone:
            summary.counts["removed"] += len(gone)
            if apply:
                store.delete(gone)
    return summary
