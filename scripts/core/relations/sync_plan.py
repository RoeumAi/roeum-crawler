"""관계 문서를 다시 계산할지, 새 문서를 쓸지 판정(설계 5-5). 순수 함수만 둔다."""
import json
from datetime import date, timedelta
from typing import Dict, NamedTuple, Optional

from scripts.core.relations.doc import PARSER_VERSION, edge_ident, edges_hash, with_extra_edges

HOLD_RATIO = 0.5  # 새 간선 수가 옛 간선 수의 이 비율 미만이면 바꾸지 않는다
REMOVAL_STREAK = 3  # 같은 판본에서 같은 간선이 이만큼 날마다 잇달아 빠져 있으면 실제 삭제로 보고 반영한다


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


class Decision(NamedTuple):
    verdict: str  # "write" | "unchanged" | "held"(급감) | "pending"(삭제 확인 중) | "removed"(확인 끝, 저장)
    held: Optional[dict] = None  # "pending" 일 때 문서에 남길 {hash(빠진 간선), count, since, last}
    merged: Optional[dict] = None  # "pending" 일 때 쓸 문서: 새 결과 + 아직 빼지 않은 옛 간선


def _holds(new, old) -> bool:
    """`new` 가 `old` 의 값을 모두 담는가. 옛 값이 비어 있으면(None·"") 새로 채워진 것도 담은 것이다."""
    if isinstance(old, dict):
        return isinstance(new, dict) and all(_holds(new.get(k), v) for k, v in old.items())
    if isinstance(old, list):
        return isinstance(new, list) and all(any(_holds(n, item) for n in new) for item in old)
    return old in (None, "") or new == old


def _exact(edge: dict) -> str:
    return json.dumps(edge, ensure_ascii=False, sort_keys=True)


def lost_edges(existing: dict, new_doc: dict) -> list:
    """저장된 간선 중 새 결과에 없는 것. 같은 대상을 잇는 간선의 칸만 바뀐 것은 새 것으로 바꾸면 되므로 빠진 게 아니다.
    3단 비교의 조 단위 간선이 항·원문까지 채워진 것도 남은 것으로 본다."""
    new_edges = new_doc.get("edges") or []
    exact = {_exact(edge) for edge in new_edges}
    idents = {edge_ident(edge) for edge in new_edges} - {None}
    return [old for old in existing.get("edges") or []
            if _exact(old) not in exact and edge_ident(old) not in idents
            and not any(_holds(new, old) for new in new_edges)]


def decide_write(existing: Optional[dict], new_doc: dict, *, force: bool = False,
                 hold_removals: bool = True) -> Decision:
    """저장 문서와 새 문서를 견줘 정한다. 해시가 같으면 쓰지 않아 updated_at 이 바뀌지 않는다.

    - 간선 급감(`HOLD_RATIO` 미만)은 "held". 반복돼도 자동 반영하지 않는다(`--force`).
    - `hold_removals`(일일 단계만 켠다): 저장된 간선 중 빠진 것이 있으면 **판본이 바뀌었어도** 덜 채워진 자료일 수 있어 "pending". 빠진 간선은 남긴 채
      추가·보충만 반영한다(`merged`). **빠진 간선 묶음**이 날마다 같게 `REMOVAL_STREAK`번 잇달아 나오면 "removed".
      빠진 묶음이 달라지거나 하루라도 거르면 처음부터 센다(계산에 실패한 날은 거른 것으로 치지 않는다, `store.keep_streak`). 같은 날 재실행은 세지 않는다.
    - 빠진 간선이 없거나, `hold_removals` 가 꺼진 수동 실행(사람이 확인하고 돌린다)이면 "write"."""
    if not existing:
        return Decision("write")
    if same_version(existing, new_doc) and existing.get("edges_hash") == new_doc["edges_hash"]:
        return Decision("unchanged")
    if force:
        return Decision("write")
    if edge_count(new_doc) < edge_count(existing) * HOLD_RATIO:
        return Decision("held")
    lost = lost_edges(existing, new_doc) if hold_removals else []
    if not lost:
        return Decision("write")
    today = str(new_doc["updated_at"])[:10]
    yesterday = (date.fromisoformat(today) - timedelta(days=1)).isoformat()
    lost_hash = edges_hash(lost)
    before = existing.get("held") or {}
    if before.get("hash") == lost_hash and before.get("last") in (today, yesterday):
        count = int(before["count"]) + (before["last"] == yesterday)
        since = before["since"]
    else:
        count, since = 1, today
    if count >= REMOVAL_STREAK:
        return Decision("removed")
    # 빠진 간선을 덜 채워 다시 준 것(3단 비교의 조 단위 간선 등)은 추가가 아니다. 옛 간선만 남겨 겹치지 않게 한다.
    stored = {_exact(edge) for edge in existing["edges"]}
    base = {**new_doc, "edges": [edge for edge in new_doc["edges"]
                                 if _exact(edge) in stored or not any(_holds(old, edge) for old in lost)]}
    return Decision("pending", {"hash": lost_hash, "count": count, "since": since, "last": today},
                    with_extra_edges(base, lost))
