"""체계도(`lsStmd`) 파서와 전부개정 시행일(`eflaw nw=1`) 추출(설계 2-3·5-4 `hierarchy`). 순수 함수만 둔다.

`법령체계도.상하위법.법률`은 `{기본정보, 행정규칙{훈령·예규·고시…}, 시행령[{기본정보, 행정규칙, 시행규칙…}]}` 나무다.
한 노드가 객체일 때도 배열일 때도 있다.
"""
from collections import Counter
from typing import Dict, List, Optional, Tuple

from scripts.core.relations import keys
from scripts.core.relations.delegation import ShapeError
from scripts.core.relations.keys import as_list

_CHILD_KEYS = {"시행령": "시행령", "시행규칙": "시행규칙"}


def _content(value) -> str:
    return str(value.get("content") if isinstance(value, dict) else value or "")


def _law_node(info: dict) -> Dict:
    law_id = str(info.get("법령ID") or "")
    if not law_id:
        raise ShapeError("체계도 법령 노드에 법령ID가 없음")
    return {"law_id": law_id, "name": str(info.get("법령명") or ""), "mst": str(info.get("법령일련번호") or "")}


def _walk(node: dict, parent_key: str, level_of: Optional[str], out: List[dict], registry: Dict) -> None:
    for child_key, child in node.items():
        if child_key == "기본정보":
            continue
        if child_key == "행정규칙":
            for kind, rules in (child or {}).items():
                for rule in as_list(rules):
                    info = rule.get("기본정보") or {}
                    rule_id = str(info.get("행정규칙ID") or "")
                    if not rule_id:
                        raise ShapeError("체계도 행정규칙 노드에 행정규칙ID가 없음")
                    serial = str(info.get("행정규칙일련번호") or "")
                    registry["adrule_ids"][serial] = rule_id
                    out.append({"node": keys.adrule_key(rule_id), "level": "행정규칙", "rule_kind": kind,
                                "name": str(info.get("행정규칙명") or ""), "parent": parent_key})
            continue
        if child_key == "자치법규":  # 결정 (a): 키 없는 대상, 건수만
            registry["skipped"]["자치법규"] += len(as_list(child))
            continue
        if child_key not in _CHILD_KEYS:
            raise ShapeError(f"체계도의 알 수 없는 하위 칸: {child_key}")
        for sub in as_list(child):
            info = _law_node(sub.get("기본정보") or {})
            registry["laws"].append((info["name"], info["law_id"]))
            node_key = keys.law_key(info["law_id"])
            out.append({"node": node_key, "level": _CHILD_KEYS[child_key], "name": info["name"],
                        "parent": parent_key})
            _walk(sub, node_key, child_key, out, registry)


def parse_hierarchy(data: dict) -> Tuple[Dict, List[dict], Dict]:
    """`lsStmd` 응답 → (루트 법령 {law_id,name,mst}, 간선, 등록부{adrule_ids: 일련번호→행정규칙ID, laws: [(이름, 법령ID)]}).

    간선은 루트(주인)를 뺀 하위 노드이며 `to_keys`에 전 노드가 들어간다. 모양이 다르면 ShapeError.
    """
    if not isinstance(data, dict):
        raise ShapeError("lsStmd 응답이 객체가 아님")
    top = data.get("법령체계도") or (next(iter(data.values())) if len(data) == 1 else None)
    root = ((top or {}).get("상하위법") or {}).get("법률")
    if not isinstance(root, dict):
        raise ShapeError("lsStmd 응답에 상하위법.법률이 없음")
    root_info = _law_node(root.get("기본정보") or {})
    registry = {"adrule_ids": {}, "laws": [(root_info["name"], root_info["law_id"])], "skipped": Counter()}
    edges: List[dict] = []
    _walk(root, keys.law_key(root_info["law_id"]), None, edges, registry)
    unique = {(e["node"], e["parent"]): e for e in edges}
    return root_info, list(unique.values()), registry


def full_revision_dates(rows) -> List[str]:
    """연혁 목록(`eflaw nw=1`) 중 전부개정 시행일(YYYY-MM-DD) 오름차순."""
    dates = set()
    for row in rows:
        if str(row.get("제개정구분명") or "").strip() != "전부개정":
            continue
        ef = str(row.get("시행일자") or "")
        if len(ef) == 8 and ef.isdigit():
            dates.add(f"{ef[:4]}-{ef[4:6]}-{ef[6:]}")
    return sorted(dates)
