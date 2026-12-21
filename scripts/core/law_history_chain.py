"""법령 옛 판본 행(`law`, `metadata.history=true`)의 사슬 — `version`·`current_version`·`previous_version_id`.

`import:law-history` 가 이 함수 하나로 계산한다. 같은 법령ID 의 **저장된 연혁 행 전체**와 새 행을 한 사슬로 다시 세우므로,
새 판본이 저장된 판본 앞에 붙어도(앞 붙이기) 몇 번을 다시 돌려도 결과가 같고, 중간에 끊긴 사슬은 다음 실행이 고친다.
같은 칸(법령ID, 조번호·별표)끼리 시행일 순으로 잇는다. 현행·보관 행(`history` 없음)은 여기에 넣지 않는다.
행정규칙 연혁 모듈(`adrule_history_chain.py`)과 모양을 맞췄지만 순서 키·칸 키가 달라 따로 둔다.
설계: meeting/wiki/설계/법령 연혁 사슬 앞 붙이기.md
"""
import json
from collections import defaultdict

CHAIN_FIELDS = ("version", "current_version", "previous_version_id")
STORED_PROJECTION = {"doc_id": 1, "chunk_id": 1, "article_number": 1, "metadata.law_id": 1, "metadata.effective": 1,
                     "metadata.history": 1, "metadata.superseded_by": 1, **{f"metadata.{k}": 1 for k in CHAIN_FIELDS}}


def _meta(row: dict) -> dict:
    return row.get("metadata") or {}


def _order(row: dict) -> tuple:
    return (str(_meta(row).get("law_id") or ""), str(_meta(row).get("effective") or ""), str(row.get("doc_id")))


def _slot(row: dict) -> tuple:
    return (str(_meta(row).get("law_id") or ""), str(row.get("article_number") or ""))


def link(rows: list[dict]) -> list[dict]:
    """행의 사슬 칸을 다시 매겨 시행일 순으로 돌려준다(입력은 바꾸지 않는다)."""
    previous: dict[tuple, tuple] = {}
    linked = []
    for row in sorted(rows, key=_order):
        before_id, number = previous.get(_slot(row), (None, 0))
        meta = {**row["metadata"], "version": number + 1, "current_version": number + 1, "previous_version_id": before_id}
        linked.append({**row, "metadata": meta})
        previous[_slot(row)] = (row["_id"], number + 1)
    return linked


def chain_of(row: dict) -> dict:
    return {k: _meta(row).get(k) for k in CHAIN_FIELDS}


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


def check(rows: list[dict], new_ids=frozenset()) -> list[str]:
    """사슬 검사 I1~I5, I7. 위반 설명 목록(없으면 빈 목록). rows 는 사슬을 다시 세운 결과(저장 연혁 행 + 새 행)."""
    out: list[str] = []
    new_ids = {str(i) for i in new_ids}
    law_ids = {str(_meta(r).get("law_id")) for r in rows}
    if len(law_ids) > 1:
        out.append(f"I3 법령ID가 둘 이상 섞임: {sorted(law_ids)}")
    for r in rows:
        if _meta(r).get("history") is not True:
            out.append(f"I3 history 표시가 없는 행: {r.get('chunk_id')}")
    seen: set = set()
    for r in rows:
        key = (r.get("doc_id"), r.get("article_number"))
        if key in seen:
            out.append(f"I4 한 시행본 안에 같은 조번호 행이 둘 이상: {key}")
        seen.add(key)
    last: dict[tuple, tuple] = {}
    for r in sorted(rows, key=_order):
        slot = _slot(r)
        before_id, number = last.get(slot, (None, 0))
        meta = _meta(r)
        if meta.get("version") != number + 1 or meta.get("current_version") != number + 1:
            out.append(f"I1 version 이 빈틈없이 이어지지 않음: {r.get('doc_id')} {slot[1]} version={meta.get('version')} 기대 {number + 1}")
        if meta.get("previous_version_id") != before_id:
            out.append(f"I2 previous_version_id 가 앞 행이 아님: {r.get('doc_id')} {slot[1]}")
        last[slot] = (r["_id"], number + 1)
    effective = {r.get("doc_id"): str(_meta(r).get("effective") or "") for r in rows}
    stored_docs = {r.get("doc_id") for r in rows if str(r["_id"]) not in new_ids}
    for doc in {r.get("doc_id") for r in rows} - stored_docs:
        if any(effective[s] < effective[doc] for s in stored_docs) and any(effective[s] > effective[doc] for s in stored_docs):
            out.append(f"I5 저장된 판본 사이에 끼우는 새 판본: {doc}")
    # I7: 새 시행본 바로 앞이 저장된 연혁 시행본 P 이면 P 의 다음 판본(superseded_by)이 그 새 시행본이어야 한다.
    # 마지막 연혁 판본과 현행 사이에 끼는 경우도 잡는다(I5 는 연혁 행끼리만 본다). 행을 고치는 기능은 없다 — 차단만 한다.
    docs = sorted({r.get("doc_id") for r in rows}, key=lambda d: (effective[d], str(d)))
    for before, doc in zip(docs, docs[1:]):
        if doc in stored_docs or before not in stored_docs:
            continue
        for found in sorted({str(_meta(r).get("superseded_by")) for r in rows if r.get("doc_id") == before} - {str(doc)}):
            out.append(f"I7 저장된 판본 {before} 다음에 새 판본 {doc}가 끼어듦 — {before}의 종료일·다음 판본({found})을 고쳐야 한다")
    return out


def relink_update(row: dict) -> dict:
    return {"$set": {f"metadata.{k}": row["metadata"][k] for k in CHAIN_FIELDS}}


def relink_filter(row_id, law_id, chain: dict) -> dict:
    """이전 값 조건부 갱신 필터(그사이 다른 실행이 바꿨으면 맞는 행이 없다)."""
    return {"_id": row_id, "metadata.history": True, "metadata.law_id": law_id,
            **{f"metadata.{k}": chain[k] for k in CHAIN_FIELDS}}


def dumps_chain(chain: dict) -> dict:
    from bson import json_util
    return json.loads(json_util.dumps(chain))


def loads_chain(chain: dict) -> dict:
    from bson import json_util
    return json_util.loads(json.dumps(chain))


def undo_ops(backup_lines: list[dict]) -> dict:
    """백업 줄 → {"run_id", "relinks"(되돌릴 순서), "inserted_ids"}. 첫 줄은 머리 줄(run_id)."""
    header, rest = backup_lines[0], backup_lines[1:]
    relinks = [{**line, "before": loads_chain(line["before"]), "after": loads_chain(line["after"])}
               for line in rest if line.get("relink")]
    return {"run_id": header.get("run_id"), "relinks": list(reversed(relinks)),
            "inserted_ids": [line["_id"] for line in rest if not line.get("relink")]}
