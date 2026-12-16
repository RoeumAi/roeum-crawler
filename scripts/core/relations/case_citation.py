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

from scripts.core import law_former_titles
from scripts.core.relations import citation_text, doc, hierarchy, keys
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync import build_resolver, load_owners
from scripts.core.relations.sync_plan import HOLD_RATIO

logger = logging.getLogger(__name__)

KIND = "case_citation"
CASE_COLLECTIONS = ("case", "constitutional_decc")
STATUTE, PRECEDENT = "참조조문", "참조판례"
# 판례 저장기와 같게: is_active 칸이 없는 옛 행도 현행이다.
ROW_FILTER = {"doc_type": {"$in": [STATUTE, PRECEDENT]}, "metadata.is_active": {"$ne": False},
              "metadata.search_only": {"$ne": True}}
PROJECTION = {"doc_id": 1, "doc_type": 1, "content": 1, "content_hash": 1, "sub_title": 1, "article_number": 1,
              "metadata.effective": 1}
_BATCH = 500
_MASS_DELETE = 10  # 한 번에 이보다 많이, 저장 문서의 절반 넘게 지우게 되면 --force 를 요구한다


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


def _sha(parts) -> str:
    return "sha256:" + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _effective(row: dict) -> str:
    return str((row.get("metadata") or {}).get("effective") or "")


def source_hash(rows: List[dict]) -> str:
    """판례 쪽 입력(두 섹션 `content_hash`·부제·선고일)의 해시. 저장 순서와 무관하다."""
    return _sha(sorted(f"{r.get('doc_type')}:{r.get('content_hash') or r.get('content')}:{r.get('sub_title')}:"
                       f"{_effective(r)}" for r in rows))


@dataclass(frozen=True)
class LawHistory:
    full_revisions: List[str] = field(default_factory=list)  # 전부개정 시행일 오름차순
    enacted: Optional[str] = None                             # 이 법령ID 의 첫 시행일
    known: bool = True                                        # 연혁 목록이 비어 있지 않았는가


def law_history(rows, today: Optional[str] = None) -> LawHistory:
    days = sorted(str(r.get("시행일자")) for r in rows if len(str(r.get("시행일자") or "")) == 8)
    first = f"{days[0][:4]}-{days[0][4:6]}-{days[0][6:]}" if days else None
    # 시행 예정 전부개정은 아직 조 번호를 바꾸지 않았다.
    today = today or doc.now_iso()[:10]
    return LawHistory([d for d in hierarchy.full_revision_dates(rows) if d <= today], first)


def history_digest(law_ids: Iterable[str], history: Callable[[str], LawHistory]) -> str:
    """이 문서를 만들 때 본 법들의 전부개정 시행일·제정일. 연혁이 바뀌면 다시 계산한다."""
    found = []
    for law_id in sorted(set(law_ids)):
        one = history(law_id)
        found.append(f"{law_id}:{','.join(one.full_revisions)}:{one.enacted}:{one.known}")
    return _sha(found)


def statute_edges(text: str, resolve: Callable[[str], Optional[str]], decided_at: Optional[str],
                  history: Callable[[str], LawHistory], is_official: Callable[[str, str], bool]) -> List[dict]:
    return refs_to_edges(citation_text.parse_statute_refs(text), resolve, decided_at, history, is_official)


def refs_to_edges(refs: List[dict], resolve: Callable[[str], Optional[str]], decided_at: Optional[str],
                  history: Callable[[str], LawHistory], is_official: Callable[[str, str], bool]) -> List[dict]:
    """`parse_statute_refs` 결과 → 간선. 참조조문 칸과 본문 인용(body_citation)이 같은 규칙을 쓴다."""
    edges = []
    for ref in refs:
        if "unparsed" in ref:
            edges.append({"type": "unparsed", "text": ref["unparsed"][:200]})
            continue
        # 확실하지 않으면 현행 조문에 잇지 않는다(lawname: 키 + pre_full_revision None).
        law_id = None if ref["old_law"] else resolve(ref["name"])
        found = history(law_id) if law_id else LawHistory()
        no_history = bool(law_id) and not found.known
        if no_history:
            law_id = None  # 연혁을 확인할 수 없는 법: 그 간선만 미정
        elif law_id and decided_at and found.enacted and decided_at < found.enacted:
            law_id = None  # 그 법 제정 전 선고
        elif law_id and not decided_at and (found.full_revisions or not is_official(law_id, ref["name"])):
            law_id = None  # 언제 판결인지 몰라 옛 번호·옛 법인지 가릴 수 없다
        # 전부개정 전 선고의 조 번호는 당시 법의 것이라 "구"가 없어도 현행 조문에 잇지 않는다.
        dates = found.full_revisions if law_id else []
        pre_full_revision = bool(dates and decided_at and decided_at < dates[-1])
        if pre_full_revision:
            law_id = None
        key = keys.article_key(law_id, ref["article"]) if law_id else keys.lawname_key(ref["name"], ref["article"])
        to = {"key": key, "article": ref["article"], "paragraph": ref["paragraph"], "item": ref["item"],
              "name": ref["name"]}
        if law_id:
            to["law_id"] = law_id
        edge = {"type": "법령", "to": to, "old_law": ref["old_law"], "text": ref["text"],
                "pre_full_revision": True if pre_full_revision else (False if law_id else None)}
        if no_history:
            edge["no_history"] = True
        if ref["version_note"]:
            edge["version_note"] = ref["version_note"][:200]
        if ref["current_text"]:
            edge["current_text"] = ref["current_text"][:200]
        edges.append(edge)
    return edges


def precedent_edges(text: str, own_key: Optional[str]) -> List[dict]:
    """법원을 알 수 없는 번호는 키를 만들지 않고 unparsed 로 남긴다."""
    return [{"type": "판례", "to": {"key": ref["key"]}, "text": ref["text"][:200]} if ref["key"]
            else {"type": "unparsed", "text": ref["text"][:200]}
            for ref in citation_text.parse_case_refs(text) if ref["key"] is None or ref["key"] != own_key] \
        + [{"type": "unparsed", "text": found[:200]} for found in citation_text.unread_case_refs(text)]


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
    decided_at = next((e for e in map(_effective, rows) if e), None) or decided
    consulted: set = set()

    def seen(law_id: str) -> LawHistory:
        consulted.add(law_id)
        return history(law_id)

    edges: List[dict] = []
    for row in sorted(rows, key=lambda r: (str(r.get("doc_type")), str(r.get("article_number")))):
        if row.get("doc_type") == STATUTE:
            edges += statute_edges(row.get("content") or "", resolve, decided_at, seen, is_official)
        else:
            edges += precedent_edges(row.get("content") or "", case_key)
    edges = _unique(edges)
    if not edges:
        return None
    owner = {"key": f"doc:{collection}:{doc_id}", "collection": collection, "doc_id": str(doc_id),
             "case_key": case_key, "decided_at": decided_at}
    source = {"type": "parsed", "hash": source_hash(rows), "resolver_version": resolver_version,
              "citation_parser": citation_text.CITATION_PARSER_VERSION, "laws": sorted(consulted),
              "history_hash": history_digest(consulted, history)}
    unresolved = sum(1 for e in edges if e["type"] == "unparsed"
                     or str((e.get("to") or {}).get("key", "")).startswith("lawname:"))
    return doc.build_doc(KIND, owner, source, edges, unresolved=unresolved, now=now)


def is_current(existing: Optional[dict], rows: List[dict], resolver_version: str, history) -> bool:
    if not existing:
        return False
    source = existing.get("source") or {}
    return (existing.get("parser_version") == doc.PARSER_VERSION
            and source.get("citation_parser") == citation_text.CITATION_PARSER_VERSION
            and source.get("hash") == source_hash(rows) and source.get("resolver_version") == resolver_version
            and source.get("history_hash") == history_digest(source.get("laws") or [], history))


def stored_owners(store: RelationStore, collection: str) -> Dict[str, str]:
    """{판례 doc_id: 관계 문서 `_id`}."""
    found = store.collection.find({"kind": KIND, "owner.collection": collection}, {"owner.doc_id": 1})
    return {str((d.get("owner") or {}).get("doc_id")): d["_id"] for d in found}


def stale_case_documents(database, store: RelationStore) -> List[str]:
    """판례가 비활성·삭제되었거나 참조조문·참조판례가 없어진 관계 문서 `_id`."""
    stale = []
    for name in CASE_COLLECTIONS:
        live = {str(d) for d in database[name].distinct("doc_id", ROW_FILTER)}
        stale += [found for owner, found in sorted(stored_owners(store, name).items()) if owner not in live]
    return stale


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
                rows = law_former_titles.fetch_history(law_id, get)
                cache[law_id] = law_history(rows) if rows else LawHistory(known=False)
            except Exception as exc:  # noqa: BLE001 - 그 법을 인용한 판례만 건너뛴다
                logger.warning("연혁 조회 실패 법령ID %s: %s", law_id, type(exc).__name__)
                cache[law_id] = None
        if cache[law_id] is None:
            raise LookupError(law_id)  # 전부개정 여부를 모른 채 "옛 번호 아님"으로 저장하지 않는다
        return cache[law_id]

    for name in CASE_COLLECTIONS:
        collection = database[name]
        live = sorted(collection.distinct("doc_id", ROW_FILTER), key=str)
        stored = stored_owners(store, name)
        wanted = set(map(str, owner_ids)) if owner_ids else None
        doc_ids = [d for d in live if wanted is None or str(d) in wanted]
        live_ids = set(map(str, live))
        gone = [found for owner, found in sorted(stored.items())
                if owner not in live_ids and (wanted is None or owner in wanted)]
        for doc_id, rows in _batches(collection, doc_ids):
            summary.counts["documents"] += 1
            existing = store.get(doc.doc_id(KIND, f"doc:{name}:{doc_id}"))
            try:
                if not force and is_current(existing, rows, version, history):
                    summary.counts["unchanged"] += 1
                    continue
                new_doc = build_case_doc(name, doc_id, rows, resolver.resolve, history, is_official, version)
                if new_doc is None:
                    summary.counts["no_edges"] += 1
                    if existing:
                        gone.append(existing["_id"])
                    continue
                _save(store, new_doc, existing, name, summary, apply=apply, force=force)
            except Exception as exc:  # noqa: BLE001 - 그 판례만 건너뛰고 옛 문서를 유지한다
                logger.warning("판례 인용 계산 실패 %s %s: %s", name, doc_id, type(exc).__name__)
                summary.failed_targets.append(f"{name}:{doc_id}")
        if not force and len(gone) > max(_MASS_DELETE, len(stored) * HOLD_RATIO):
            logger.warning("%s 관계 문서 %d/%d개를 지우게 되어 보류(--force)", name, len(gone), len(stored))
            summary.held_targets += gone
        elif gone:
            summary.counts["removed"] += len(gone)
            if apply:
                store.delete(gone)
    return summary


def _save(store: RelationStore, new_doc: dict, existing: Optional[dict], name: str, summary: CaseSummary, *,
          apply: bool, force: bool) -> None:
    """간선이 같으면 `updated_at` 은 두고 source(해시·이름 집합·연혁)만 새로 남긴다. 급감은 보류."""
    same = bool(existing) and existing.get("edges_hash") == new_doc["edges_hash"] \
        and existing.get("owner") == new_doc["owner"]
    if same:
        summary.counts["refreshed"] += 1
        new_doc = {**new_doc, "updated_at": existing.get("updated_at")}
    elif existing and not force and new_doc["counts"]["edges"] < (existing.get("counts") or {}).get("edges", 0) * HOLD_RATIO:
        summary.held_targets.append(new_doc["_id"])
        return
    else:
        summary.counts["updated"] += 1
        summary.counts[f"docs_{name}"] += 1
        for edge in new_doc["edges"]:
            summary.counts[f"edges_{edge['type']}"] += 1
            if edge.get("no_history"):
                summary.counts["no_history_edges"] += 1
            if edge.get("pre_full_revision"):
                summary.counts["pre_full_revision"] += 1
            if str((edge.get("to") or {}).get("key", "")).startswith("lawname:"):
                summary.lawnames[edge["to"]["name"]] += 1
        summary.bytes += len(json.dumps(new_doc, ensure_ascii=False).encode("utf-8"))
        summary.previews.append(new_doc)
    if apply:
        store.collection.replace_one({"_id": new_doc["_id"]}, new_doc, upsert=True)
