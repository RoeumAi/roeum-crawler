"""관계 문서 모양(설계 5-3)과 간선 해시. 순수 함수만 둔다."""
import hashlib
import json
from datetime import datetime
from typing import Dict, Iterable, List, Optional
from zoneinfo import ZoneInfo

COLLECTION = "law_relation"
INDEX_NAME = "idx_kind_to_keys_decided"
INDEX_KEYS = [("kind", 1), ("to_keys", 1), ("owner.decided_at", -1)]

KINDS = ("delegation", "hierarchy", "penalty", "case_citation", "case_body_citation")
PARSER_VERSION = 2  # 2: 법령 이름 비교 규칙(lawname 키·이름 해석) 변경


def doc_id(kind: str, owner_key: str) -> str:
    return f"{kind}:{owner_key}"


def _key_of(value) -> Optional[str]:
    return value.get("key") if isinstance(value, dict) else None


def collect_to_keys(edges: Iterable[dict]) -> List[str]:
    """간선 대상 키를 중복 없이 정렬해 모은다(`to`와 체계도 `node`)."""
    keys = set()
    for edge in edges:
        for key in (_key_of(edge.get("to")), edge.get("node")):
            if key:
                keys.add(key)
    return sorted(keys)


def edge_ident(edge: Dict) -> Optional[tuple]:
    """간선이 무엇을 잇는지. 같으면 원문·`via` 같은 칸만 달라진 같은 간선이다. 알 수 없는 모양이면 None."""
    if edge.get("node"):
        return ("node", edge["node"], edge.get("parent"))
    source, to = edge.get("from"), edge.get("to")
    if not isinstance(source, dict) or not isinstance(to, dict):
        return None
    return (edge.get("type"), source.get("article"), source.get("paragraph"), source.get("item"),
            to.get("key") or to.get("serial") or to.get("name"), to.get("serial"))


def edges_hash(edges: Iterable[dict]) -> str:
    """정렬한 간선의 해시. 간선 순서와 무관하다."""
    lines = sorted(json.dumps(edge, ensure_ascii=False, sort_keys=True, separators=(",", ":")) for edge in edges)
    return "sha256:" + hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def now_iso() -> str:
    """한국 시각 ISO 글(`+09:00` 표시). 삭제 확인의 '같은 날'을 이 날짜로 판단한다."""
    return datetime.now(ZoneInfo("Asia/Seoul")).isoformat()


def with_extra_edges(document: Dict, extra: List[dict]) -> Dict:
    """문서에 간선을 더한 사본. 간선에서 나오는 칸(`edges`·`to_keys`·`counts.edges`·`edges_hash`)만 다시 만든다."""
    edges = sorted([*document["edges"], *extra], key=lambda e: json.dumps(e, ensure_ascii=False, sort_keys=True))
    return {**document, "edges": edges, "to_keys": collect_to_keys(edges),
            "counts": {**document["counts"], "edges": len(edges)}, "edges_hash": edges_hash(edges)}


def build_doc(kind: str, owner: Dict, source: Dict, edges: List[dict], *, unresolved: int = 0,
              now: Optional[str] = None, parser_version: int = PARSER_VERSION) -> Dict:
    """관계 문서 한 개. `_id` = `{kind}:{owner.key}`."""
    if kind not in KINDS:
        raise ValueError(f"알 수 없는 관계 종류: {kind}")
    stamp = now or now_iso()
    ordered = sorted(edges, key=lambda e: json.dumps(e, ensure_ascii=False, sort_keys=True))
    return {
        "_id": doc_id(kind, owner["key"]),
        "kind": kind,
        "owner": owner,
        "source": {**source, "fetched_at": stamp},
        "parser_version": parser_version,
        "edges": ordered,
        "to_keys": collect_to_keys(ordered),
        "counts": {"edges": len(ordered), "unresolved": unresolved},
        "edges_hash": edges_hash(ordered),
        "updated_at": stamp,
    }
