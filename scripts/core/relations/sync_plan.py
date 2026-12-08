"""관계 문서를 다시 계산할지, 새 문서를 쓸지 판정(설계 5-5). 순수 함수만 둔다."""
from typing import Dict, Optional

from scripts.core.relations.doc import PARSER_VERSION

HOLD_RATIO = 0.5  # 새 간선 수가 옛 간선 수의 이 비율 미만이면 바꾸지 않는다


def needs_rebuild(existing: Optional[dict], mst: str, depends_on: Dict[str, str], owner_doc_id: Optional[str] = None
                  ) -> bool:
    """문서가 없거나, 주인 판본(MST·시행일 doc_id)·하위 법령 판본·파서 판이 달라졌으면 다시 계산한다.

    같은 MST 가 시행일을 나눠 가지면(조항별 분할 시행) MST 는 같고 doc_id 만 달라진다.
    """
    if not existing:
        return True
    source = existing.get("source") or {}
    if owner_doc_id is not None and (existing.get("owner") or {}).get("doc_id") != owner_doc_id:
        return True
    return (source.get("mst") != mst or (source.get("depends_on") or {}) != depends_on
            or existing.get("parser_version") != PARSER_VERSION)


def same_version(existing: Optional[dict], new_doc: dict) -> bool:
    """저장 문서와 새 문서의 계산 기준(주인 판본·MST·하위 법령 판본·파서 판)이 같은가."""
    if not existing:
        return False
    source = existing.get("source") or {}
    return (existing.get("parser_version") == new_doc["parser_version"]
            and (existing.get("owner") or {}).get("doc_id") == (new_doc.get("owner") or {}).get("doc_id")
            and source.get("mst") == new_doc["source"].get("mst")
            and (source.get("depends_on") or {}) == (new_doc["source"].get("depends_on") or {}))


def edge_count(document: Optional[dict]) -> int:
    return int(((document or {}).get("counts") or {}).get("edges") or 0)


def decide_write(existing: Optional[dict], new_doc: dict, *, force: bool = False) -> str:
    """"write" | "unchanged" | "held". 해시가 같으면 쓰지 않아 updated_at 이 바뀌지 않는다.

    "held": 간선 급감(`HOLD_RATIO` 미만), 또는 판본이 그대로인데 간선이 줄어듦(법제처 연결 자료가 덜 채워진 때로 본다).
    늘거나 수가 같고 내용만 다르면 쓴다. 정말 줄어든 것이면 `relation:sync --force` 로 반영한다."""
    if not existing:
        return "write"
    same = same_version(existing, new_doc)
    if same and existing.get("edges_hash") == new_doc["edges_hash"]:
        return "unchanged"
    minimum = edge_count(existing) if same else edge_count(existing) * HOLD_RATIO
    if not force and edge_count(new_doc) < minimum:
        return "held"
    return "write"
