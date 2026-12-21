"""관계 문서를 다시 계산할지, 새 문서를 쓸지 판정(설계 5-5). 순수 함수만 둔다."""
import json
from typing import Dict, List, NamedTuple, Optional

from scripts.core.relations.doc import PARSER_VERSION, edge_ident, with_extra_edges

HOLD_RATIO = 0.5  # 새 간선 수가 옛 간선 수의 이 비율 미만이면 바꾸지 않는다
REMOVAL_STREAK = 3  # 간선 하나가 이만큼의 검사 회차에 잇달아 빠져 있으면 실제 삭제로 보고 뺀다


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
    """저장 문서와 새 문서의 계산 기준(주인 판본·MST·하위 법령 판본·파서 판)이 같은가. 같은 판본에 전부개정 일자가 새로
    생겨도 다르다고 본다(줄거나 빈 응답은 아니다 — 그것만으로는 덮어쓰지 않는다)."""
    if not existing:
        return False
    source = existing.get("source") or {}
    owner, new_owner = existing.get("owner") or {}, new_doc.get("owner") or {}
    return (existing.get("parser_version") == new_doc["parser_version"]
            and owner.get("doc_id") == new_owner.get("doc_id")
            and set(new_owner.get("full_revision_dates") or []) <= set(owner.get("full_revision_dates") or [])
            and source.get("mst") == new_doc["source"].get("mst")
            and (source.get("depends_on") or {}) == (new_doc["source"].get("depends_on") or {}))


def _same_penalty_source(existing: dict, new_doc: dict) -> bool:
    """벌칙 문서(source 에 reviewed_hash 가 있는 것)만: 검수 목록·원문·조문 목록 해시가 다르면 간선이 같아도 새 source 를 저장한다.
    다른 관계 문서에는 이 키가 없어 영향이 없다."""
    new_source = new_doc.get("source") or {}
    if "reviewed_hash" not in new_source:
        return True
    old_source = existing.get("source") or {}
    return all(old_source.get(k) == new_source.get(k) for k in ("hash", "articles_hash", "reviewed_hash"))


def edge_count(document: Optional[dict]) -> int:
    return int(((document or {}).get("counts") or {}).get("edges") or 0)


class Decision(NamedTuple):
    verdict: str  # "write" | "unchanged" | "held"(급감) | "pending"(삭제 확인 중) | "removed"(확인 끝, 저장)
    removal_watch: Optional[List[dict]] = None  # "pending" 일 때 문서에 남길 간선별 {edge(키), count, since, last}
    merged: Optional[dict] = None  # "pending" 일 때 쓸 문서: 새 결과 + 아직 빼지 않은 옛 간선
    removed: int = 0  # 이번 회차에 확인이 끝나 뺀 간선 수


def _holds(new, old) -> bool:
    """`new` 가 `old` 의 값을 모두 담는가. 옛 값이 비어 있으면(None·"") 새로 채워진 것도 담은 것이다."""
    if isinstance(old, dict):
        return isinstance(new, dict) and all(_holds(new.get(k), v) for k, v in old.items())
    if isinstance(old, list):
        return isinstance(new, list) and all(any(_holds(n, item) for n in new) for item in old)
    return old in (None, "") or new == old


def _exact(edge: dict) -> str:
    return json.dumps(edge, ensure_ascii=False, sort_keys=True)


def _record_key(edge: dict) -> str:
    """삭제 확인 기록의 단위: 간선이 무엇을 잇는지. 알 수 없는 모양이면 간선 전체."""
    ident = edge_ident(edge)
    return _exact(edge) if ident is None else json.dumps(ident, ensure_ascii=False)


def lost_edges(existing: dict, new_doc: dict) -> list:
    """저장된 간선 중 새 결과에 없는 것. 같은 대상을 잇는 간선의 칸만 바뀐 것은 새 것으로 바꾸면 되므로 빠진 게 아니다.
    3단 비교의 조 단위 간선이 항·원문까지 채워진 것도 남은 것으로 본다."""
    new_edges = new_doc.get("edges") or []
    exact = {_exact(edge) for edge in new_edges}
    idents = {edge_ident(edge) for edge in new_edges} - {None}
    return [old for old in existing.get("edges") or []
            if _exact(old) not in exact and edge_ident(old) not in idents
            and not any(_holds(new, old) for new in new_edges)]


def decide_write(existing: Optional[dict], new_doc: dict, *, hold_removals: bool, force: bool = False) -> Decision:
    """저장 문서와 새 문서를 견줘 정한다. 해시가 같으면 쓰지 않아 updated_at 이 바뀌지 않는다.

    - 간선 급감(`HOLD_RATIO` 미만)은 "held". 반복돼도 자동 반영하지 않는다(`--force`).
    - `hold_removals`(일일 단계만 켠다): 저장된 간선이 새 결과에 없으면 **판본이 바뀌었어도** 간선마다 검사 회차를 센다.
      날짜의 연속이 아니라 **그 주인을 실제로 검사한 회차**다. 검사에서 빠져 있으면 +1(같은 날 재실행은 그대로), 있으면 그
      간선의 기록을 지운다. 검사하지 못한 날은 이 함수를 부르지 않으므로 아무것도 바뀌지 않는다. `REMOVAL_STREAK` 회차가 된
      간선은 뺀다. 아직 확인 중인 간선이 남으면 "pending"(그 간선을 남기고 추가·보충만 반영, `merged`), 뺀 것만 있으면 "removed".
    - 빠진 간선이 없거나, `hold_removals` 가 꺼진 수동 실행(사람이 확인하고 돌린다)이면 "write"."""
    if not existing:
        return Decision("write")
    if same_version(existing, new_doc) and existing.get("edges_hash") == new_doc["edges_hash"] and _same_penalty_source(existing, new_doc):
        return Decision("unchanged")
    if force:
        return Decision("write")
    if edge_count(new_doc) < edge_count(existing) * HOLD_RATIO:
        return Decision("held")
    lost = lost_edges(existing, new_doc) if hold_removals else []
    if not lost:
        return Decision("write")
    today = str(new_doc["updated_at"])[:10]
    before = {record["edge"]: record for record in existing.get("removal_watch") or []}
    records, waiting, removed = {}, [], 0
    for edge in lost:
        key = _record_key(edge)
        old = before.get(key)
        count = 1 if old is None else int(old["count"]) + (old["last"] != today)
        if count >= REMOVAL_STREAK:
            removed += 1
            continue
        records[key] = {"edge": key, "count": count, "since": old["since"] if old else today, "last": today}
        waiting.append(edge)
    if not waiting:
        return Decision("removed", removed=removed)
    # 빠진 간선을 덜 채워 다시 준 것(3단 비교의 조 단위 간선 등)은 추가가 아니다. 옛 간선만 남겨 겹치지 않게 한다.
    stored = {_exact(edge) for edge in existing["edges"]}
    base = {**new_doc, "edges": [edge for edge in new_doc["edges"]
                                 if _exact(edge) in stored or not any(_holds(old, edge) for old in waiting)]}
    return Decision("pending", list(records.values()), with_extra_edges(base, waiting), removed)
