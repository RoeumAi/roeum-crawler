"""사람이 검수한 벌칙·과태료 글 목록(G 규칙, 2026-12-22 벌칙 파서 규칙 "설계 점검"). 목록에 있는 글만 연결한다.

단위: 조문은 **항**(머리글+호, 그 항을 덮는 시행일 줄 포함), 별표는 **행**(묶음 글+행 글+금액 칸)과 **시행일 글**(별표마다 하나).
목록은 `penalty_reviewed.json`(법령 ID별 단위 줄, 한 줄에 단위 하나라 사람이 읽고 PR 로 검토한다)이고, 해시는 공백을 하나로 줄인 글로 만든다.
글이 바뀌면 그 단위만 해시가 달라져 빠진다. 이 모듈은 파일만 읽고 쓴다(DB 쓰기 없음)."""
import hashlib
import json
import os
from typing import Dict, List, Optional

PATH = os.path.join(os.path.dirname(__file__), "penalty_reviewed.json")


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(" ".join(str(text or "").split()).encode("utf-8")).hexdigest()


def article_unit(number: str, paragraph: int) -> str:
    return f"article:{number}:{paragraph}"


def annex_row_unit(annex: str, row: int) -> str:
    return f"annex:{annex}:row:{row}"


def annex_effective_unit(annex: str) -> str:
    return f"annex:{annex}:effective"


class Reviewed:
    """검수 목록. `accept_all` 은 시험용(모든 글을 검수한 것으로 본다)."""

    def __init__(self, laws: Optional[Dict[str, dict]] = None, accept_all: bool = False):
        self.laws = laws or {}
        self.accept_all = accept_all

    def check(self, law_id: str, unit: str, text: str) -> Optional[dict]:
        """검수한 글이면 그 줄(`effective` 등)을, 아니면 None. 글이 달라졌으면 None."""
        if self.accept_all:
            return {}
        digest = text_hash(text)
        for entry in (self.laws.get(law_id) or {}).get("units") or []:
            if entry.get("unit") == unit and entry.get("hash") == digest:
                return entry
        return None

    def signature(self, law_id: str) -> str:
        """그 법령의 검수 줄 전체의 해시. 목록이 바뀌면 저장 문서를 다시 계산하게 한다."""
        if self.accept_all:
            return "accept_all"
        units = sorted((e.get("unit", ""), e.get("hash", ""), e.get("effective") or "") for e in (self.laws.get(law_id) or {}).get("units") or [])
        return text_hash(json.dumps(units, ensure_ascii=False))


ACCEPT_ALL = Reviewed(accept_all=True)


def load(path: str = PATH) -> Reviewed:
    if not os.path.exists(path):
        return Reviewed({})
    with open(path, encoding="utf-8") as handle:
        return Reviewed(json.load(handle).get("laws") or {})


def load_raw(path: str = PATH) -> Dict[str, dict]:
    if not os.path.exists(path):
        return {}
    with open(path, encoding="utf-8") as handle:
        return json.load(handle).get("laws") or {}


def dump(laws: Dict[str, dict], path: str = PATH) -> None:
    """한 줄에 단위 하나로 쓴다(법령 ID 순, 단위는 넣은 순서 그대로)."""
    lines = ['{"version": 1, "laws": {']
    law_ids = sorted(laws)
    for index, law_id in enumerate(law_ids):
        law = laws[law_id]
        lines.append(f'{json.dumps(law_id)}: {{"name": {json.dumps(law.get("name", ""), ensure_ascii=False)}, "units": [')
        units = law.get("units") or []
        for position, unit in enumerate(units):
            lines.append("  " + json.dumps(unit, ensure_ascii=False) + ("," if position < len(units) - 1 else ""))
        lines.append("]}" + ("," if index < len(law_ids) - 1 else ""))
    lines.append("}}")
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def merge(laws: Dict[str, dict], law_id: str, name: str, units: List[dict]) -> Dict[str, dict]:
    """같은 단위는 새 해시·`effective` 로 바꾸고 없는 단위는 더한다."""
    law = laws.setdefault(law_id, {"name": name, "units": []})
    law["name"] = name
    existing = {entry["unit"]: entry for entry in law["units"]}
    for unit in units:
        existing[unit["unit"]] = unit
    order = [entry["unit"] for entry in law["units"]] + [u["unit"] for u in units if u["unit"] not in [e["unit"] for e in law["units"]]]
    law["units"] = [existing[key] for key in dict.fromkeys(order)]
    return laws
