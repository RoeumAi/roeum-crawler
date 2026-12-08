"""행정규칙 옛 판본 행(`adrule`, `metadata.history=true`)의 사슬 — `version`·`current_version`·`previous_version_id`.

`move:adrule-history` 와 `import:adrule-history` 가 이 함수 하나로 계산한다. 같은 행정규칙ID 의 **저장된 연혁 행 전체**와
새 행을 한 사슬로 세우므로, 어느 도구를 몇 번 다시 돌려도 결과가 같고 중간에 끊긴 사슬은 다음 실행이 고친다.
같은 칸(조·별표·검색 조각)끼리 시행일 순으로 잇는다. 현행 행은 여기에 넣지 않는다.
"""
from collections import defaultdict

CHAIN_FIELDS = ("version", "current_version", "previous_version_id")
STORED_PROJECTION = {"doc_id": 1, "chunk_id": 1, "article_number": 1, "metadata.adrule_id": 1, "metadata.effective": 1,
                     "metadata.promulgation_date": 1, **{f"metadata.{k}": 1 for k in CHAIN_FIELDS}}


def slot_key(row: dict) -> str:
    """같은 칸을 판본 사이에서 알아보는 키: chunk_id 에서 doc_id 를 뺀 것."""
    chunk_id = str(row.get("chunk_id") or "")
    doc_id = str(row.get("doc_id") or "")
    return chunk_id.replace(doc_id, "", 1) if doc_id and doc_id in chunk_id else (chunk_id or str(row.get("article_number") or ""))


def version_sort_key(effective, promulgation_date, doc_id) -> tuple:
    """판본 순서(시행일 → 발령일 → doc_id). 발령일자가 빠지면 같은 시행일 안에서 뒤로 보낸다."""
    return (str(effective or ""), str(promulgation_date or "") or "9999", str(doc_id))


def _order(row: dict) -> tuple:
    meta = row.get("metadata") or {}
    return (str(meta.get("adrule_id") or ""),
            *version_sort_key(meta.get("effective"), meta.get("promulgation_date"), row.get("doc_id")))


def link(rows: list[dict]) -> list[dict]:
    """행의 사슬 칸을 다시 매겨 돌려준다(입력은 바꾸지 않는다)."""
    docs: dict[tuple, list[dict]] = defaultdict(list)
    for row in rows:
        docs[_order(row)].append(row)
    previous: dict[tuple, tuple] = {}
    linked = []
    for order in sorted(docs):
        for row in docs[order]:
            slot = (order[0], slot_key(row))
            before_id, number = previous.get(slot, (None, 0))
            meta = {**row["metadata"], "version": number + 1, "current_version": number + 1,
                    "previous_version_id": before_id}
            linked.append({**row, "metadata": meta})
            previous[slot] = (row["_id"], number + 1)
    return linked


def chain_of(row: dict) -> dict:
    return {k: (row.get("metadata") or {}).get(k) for k in CHAIN_FIELDS}


def plan_chain(stored: list[dict], candidates: list[dict]) -> tuple[list[dict], list[tuple[dict, dict]]]:
    """(저장된 연혁 행, 넣으려는 행) → (새로 넣을 행, [(사슬이 달라지는 저장 행, 지금 사슬 값)]).

    `_id` 가 이미 저장돼 있는 후보는 저장 행으로 본다."""
    current = {str(row["_id"]): chain_of(row) for row in stored}
    fresh = [row for row in candidates if str(row["_id"]) not in current]
    new, relink = [], []
    for row in link(list(stored) + fresh):
        before = current.get(str(row["_id"]))
        if before is None:
            new.append(row)
        elif chain_of(row) != before:
            relink.append((row, before))
    return new, relink


def relink_update(row: dict) -> dict:
    return {"$set": {f"metadata.{k}": row["metadata"][k] for k in CHAIN_FIELDS}}
