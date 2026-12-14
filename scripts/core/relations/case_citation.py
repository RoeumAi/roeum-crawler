"""판례 인용 관계(설계 5-4 D): `case`·`constitutional_decc` 의 참조조문·참조판례 → `law_relation` 의 `case_citation` 문서.

주인은 판례 문서 하나다. 외부 호출은 인용된 법령의 전부개정 시행일(`eflaw nw=1`, 법령당 한 번)뿐이고, 판례 본문은 DB 만
읽는다. **일일 단계에는 붙이지 않았다** — `manual.py relation:sync --kind case_citation`(기본 미리 보기)으로만 돈다.
"""
import hashlib
import json
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from scripts.core.relations import citation_text, doc, fetch, hierarchy, keys
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync import build_resolver, load_owners

logger = logging.getLogger(__name__)

KIND = "case_citation"
CASE_COLLECTIONS = ("case", "constitutional_decc")
STATUTE, PRECEDENT = "참조조문", "참조판례"
ROW_FILTER = {"doc_type": {"$in": [STATUTE, PRECEDENT]}, "metadata.is_active": True,
              "metadata.search_only": {"$ne": True}}
PROJECTION = {"doc_id": 1, "doc_type": 1, "content": 1, "content_hash": 1, "sub_title": 1, "article_number": 1,
              "metadata.effective": 1}
_BATCH = 500


@dataclass
class CaseSummary:
    counts: Counter = field(default_factory=Counter)
    lawnames: Counter = field(default_factory=Counter)   # 법령ID 로 바꾸지 못한 이름(인용 건수)
    previews: List[dict] = field(default_factory=list)   # 쓸(쓴) 문서
    failed_targets: List[str] = field(default_factory=list)
    held_targets: List[str] = field(default_factory=list)
    bytes: int = 0

    def as_dict(self) -> dict:
        return {**dict(self.counts), "held": len(self.held_targets), "failed": len(self.failed_targets),
                "bytes": self.bytes}


def source_hash(rows: List[dict]) -> str:
    """두 섹션의 `content_hash` 를 이은 해시. 저장 순서와 무관하다."""
    parts = sorted(f"{r.get('doc_type')}:{r.get('content_hash') or r.get('content')}" for r in rows)
    return "sha256:" + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class LawHistory:
    full_revisions: List[str] = field(default_factory=list)  # 전부개정 시행일 오름차순
    enacted: Optional[str] = None                             # 이 법령ID 의 첫 시행일


def law_history(rows) -> LawHistory:
    days = sorted(str(r.get("시행일자")) for r in rows if len(str(r.get("시행일자") or "")) == 8)
    first = f"{days[0][:4]}-{days[0][4:6]}-{days[0][6:]}" if days else None
    return LawHistory(hierarchy.full_revision_dates(rows), first)


def statute_edges(text: str, resolve: Callable[[str], Optional[str]], decided_at: Optional[str],
                  history: Callable[[str], LawHistory], is_official: Callable[[str, str], bool]) -> List[dict]:
    edges = []
    for ref in citation_text.parse_statute_refs(text):
        if "unparsed" in ref:
            edges.append({"type": "unparsed", "text": ref["unparsed"][:200]})
            continue
        law_id = resolve(ref["name"])
        found = history(law_id) if law_id else LawHistory()
        # 약칭으로만 맞은 이름은 옛 법일 수 있다(폐지된 "노동조합법"과 지금 법의 약칭 "노동조합법"). "구" 표시가 있거나
        # 그 법 제정 전 선고면 조 번호가 전혀 다른 법이라 잇지 않는다.
        if law_id and not is_official(law_id, ref["name"]) and (
                ref["old_law"] or (found.enacted and decided_at and decided_at < found.enacted)):
            law_id = None
        key = keys.article_key(law_id, ref["article"]) if law_id else keys.lawname_key(ref["name"], ref["article"])
        to = {"key": key, "article": ref["article"], "paragraph": ref["paragraph"], "item": ref["item"],
              "name": ref["name"]}
        dates = found.full_revisions if law_id else []
        if law_id:
            to["law_id"] = law_id
        edge = {"type": "법령", "to": to, "old_law": ref["old_law"], "text": ref["text"],
                "pre_full_revision": bool(dates and decided_at and decided_at < dates[-1])}
        if ref["current_text"]:
            edge["current_text"] = ref["current_text"][:200]
        edges.append(edge)
    return edges


def precedent_edges(text: str, own_key: Optional[str]) -> List[dict]:
    return [{"type": "판례", "to": {"key": ref["key"]}, "text": ref["text"][:200]}
            for ref in citation_text.parse_case_refs(text) if ref["key"] != own_key]


def _unique(edges: List[dict]) -> List[dict]:
    """같은 대상(항·호까지 같은 것)은 하나로."""
    found = {}
    for edge in edges:
        to = edge.get("to") or {}
        ident = (edge["type"], to.get("key"), to.get("paragraph"), to.get("item"), edge.get("old_law"),
                 None if to else edge["text"])
        found.setdefault(ident, edge)
    return list(found.values())


def build_case_doc(collection: str, doc_id, rows: List[dict], resolve, history, is_official,
                   resolver_version: str, now: Optional[str] = None) -> Optional[dict]:
    """한 판례의 섹션 행 → 관계 문서. 간선이 없으면 None."""
    subtitle = next((r.get("sub_title") for r in rows if r.get("sub_title")), "")
    case_key, decided = citation_text.parse_subtitle(subtitle)
    effective = next(((r.get("metadata") or {}).get("effective") for r in rows), None)
    decided_at = str(effective) if effective else decided
    edges: List[dict] = []
    for row in sorted(rows, key=lambda r: (str(r.get("doc_type")), str(r.get("article_number")))):
        if row.get("doc_type") == STATUTE:
            edges += statute_edges(row.get("content") or "", resolve, decided_at, history, is_official)
        else:
            edges += precedent_edges(row.get("content") or "", case_key)
    edges = _unique(edges)
    if not edges:
        return None
    owner = {"key": f"doc:{collection}:{doc_id}", "collection": collection, "doc_id": str(doc_id),
             "case_key": case_key, "decided_at": decided_at}
    source = {"type": "parsed", "hash": source_hash(rows), "resolver_version": resolver_version}
    unresolved = sum(1 for e in edges if e["type"] == "unparsed"
                     or str((e.get("to") or {}).get("key", "")).startswith("lawname:"))
    return doc.build_doc(KIND, owner, source, edges, unresolved=unresolved, now=now)


def is_current(existing: Optional[dict], rows: List[dict], resolver_version: str) -> bool:
    if not existing:
        return False
    source = existing.get("source") or {}
    return (existing.get("parser_version") == doc.PARSER_VERSION and source.get("hash") == source_hash(rows)
            and source.get("resolver_version") == resolver_version)


def _batches(collection, doc_ids: list) -> Iterable[tuple]:
    for start in range(0, len(doc_ids), _BATCH):
        chunk = doc_ids[start:start + _BATCH]
        grouped: Dict[object, list] = {}
        for row in collection.find({**ROW_FILTER, "doc_id": {"$in": chunk}}, PROJECTION):
            grouped.setdefault(row["doc_id"], []).append(row)
        yield from grouped.items()


def run_case_sync(database, *, apply: bool, owner_ids: Optional[List[str]] = None, force: bool = False,
                  pause_seconds: float = 0.3, get: Optional[Callable] = None,
                  sleep: Callable[[float], None] = time.sleep) -> CaseSummary:
    summary = CaseSummary()
    resolver = build_resolver(load_owners(database, "all"))
    version = resolver.version()
    store = RelationStore(database)
    cache: Dict[str, Optional[LawHistory]] = {}

    def is_official(law_id: str, name: str) -> bool:
        return keys.normalize_name(resolver.name_of(law_id) or "") == keys.normalize_name(name)

    def history(law_id: str) -> LawHistory:
        if law_id not in cache:
            sleep(pause_seconds)
            try:
                cache[law_id] = law_history(fetch.fetch_history(law_id, get))
            except Exception as exc:  # noqa: BLE001 - 그 법을 인용한 판례만 건너뛴다
                logger.warning("연혁 조회 실패 법령ID %s: %s", law_id, type(exc).__name__)
                cache[law_id] = None
        if cache[law_id] is None:
            raise LookupError(law_id)  # 전부개정 여부를 모른 채 "옛 번호 아님"으로 저장하지 않는다
        return cache[law_id]

    for name in CASE_COLLECTIONS:
        collection = database[name]
        doc_ids = sorted(collection.distinct("doc_id", ROW_FILTER), key=str)
        if owner_ids:
            wanted = set(map(str, owner_ids))
            doc_ids = [d for d in doc_ids if str(d) in wanted]
        for doc_id, rows in _batches(collection, doc_ids):
            summary.counts["documents"] += 1
            existing = store.get(doc.doc_id(KIND, f"doc:{name}:{doc_id}"))
            if not force and is_current(existing, rows, version):
                summary.counts["unchanged"] += 1
                continue
            try:
                new_doc = build_case_doc(name, doc_id, rows, resolver.resolve, history, is_official, version)
                if new_doc is None:
                    summary.counts["no_edges"] += 1
                    continue
                decision = store.write(new_doc, existing, apply=apply, force=force, hold_removals=False)
            except Exception as exc:  # noqa: BLE001 - 그 판례만 건너뛰고 옛 문서를 유지한다
                logger.warning("판례 인용 계산 실패 %s %s: %s", name, doc_id, type(exc).__name__)
                summary.failed_targets.append(f"{name}:{doc_id}")
                continue
            if decision.verdict == "held":
                summary.held_targets.append(new_doc["_id"])
                continue
            if decision.verdict == "unchanged":
                summary.counts["unchanged"] += 1
                continue
            summary.counts["updated"] += 1
            summary.counts[f"docs_{name}"] += 1
            for edge in new_doc["edges"]:
                summary.counts[f"edges_{edge['type']}"] += 1
                if edge.get("pre_full_revision"):
                    summary.counts["pre_full_revision"] += 1
                key = str((edge.get("to") or {}).get("key", ""))
                if key.startswith("lawname:"):
                    summary.lawnames[edge["to"]["name"]] += 1
            summary.bytes += len(json.dumps(new_doc, ensure_ascii=False).encode("utf-8"))
            summary.previews.append(new_doc)
    return summary
