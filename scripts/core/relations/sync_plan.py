"""관계 문서를 다시 계산할지, 새 문서를 쓸지 판정(설계 5-5). 순수 함수만 둔다."""
from typing import Dict, Optional

from scripts.core.relations.doc import PARSER_VERSION

HOLD_RATIO = 0.5  # 새 간선 수가 옛 간선 수의 이 비율 미만이면 바꾸지 않는다


def needs_rebuild(existing: Optional[dict], mst: str, depends_on: Dict[str, str]) -> bool:
    """문서가 없거나, 주인 판본(MST)·하위 법령 판본·파서 판이 달라졌으면 다시 계산한다."""
    if not existing:
        return True
    source = existing.get("source") or {}
    return (source.get("mst") != mst or (source.get("depends_on") or {}) != depends_on
            or existing.get("parser_version") != PARSER_VERSION)


def decide_write(existing: Optional[dict], new_doc: dict, *, force: bool = False) -> str:
    """"write" | "unchanged" | "held"(간선 급감). 해시가 같으면 쓰지 않아 updated_at 이 바뀌지 않는다."""
    if not existing:
        return "write"
    if existing.get("edges_hash") == new_doc["edges_hash"] and existing.get("parser_version") == new_doc["parser_version"] \
            and (existing.get("source") or {}).get("mst") == new_doc["source"].get("mst") \
            and (existing.get("source") or {}).get("depends_on") == new_doc["source"].get("depends_on"):
        return "unchanged"
    old_edges = int((existing.get("counts") or {}).get("edges") or 0)
    if not force and old_edges and new_doc["counts"]["edges"] < old_edges * HOLD_RATIO:
        return "held"
    return "write"
