"""사람이 검수한 벌칙·과태료 글 목록(G 규칙, 2026-12-22 벌칙 파서 규칙 "설계 점검"). 목록에 있는 글만 연결한다.

단위: 조문은 **항**(머리글+호, 그 항을 덮는 시행일 줄 포함), 별표는 **행**(묶음 글+행 글+금액 칸)과 **시행일 글**(별표마다 하나).
목록은 `penalty_reviewed.json`(법령 ID별 단위 줄, 한 줄에 단위 하나라 사람이 읽고 PR 로 검토한다)이고, 해시는 공백을 하나로 줄인 글로 만든다.
글이 바뀌면 그 단위만 해시가 달라져 빠진다. 이 모듈은 파일만 읽고 쓴다(DB 쓰기 없음)."""
import datetime
import hashlib
import json
import os
import re
from typing import Dict, List, Optional

PATH = os.path.join(os.path.dirname(__file__), "penalty_reviewed.json")


def text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(" ".join(str(text or "").split()).encode("utf-8")).hexdigest()


def article_unit(number: str, paragraph: int) -> str:
    return f"article:{number}:{paragraph}"


def annex_row_unit(annex: str, row: int) -> str:
    return f"annex:{annex}:row:{row}"


def annex_of(unit: str) -> Optional[str]:
    """별표 행 단위(`annex:<별표>:row:<번호>`)면 별표 이름, 아니면 None. 행은 번호가 아니라 글(해시)로 맞춘다."""
    if unit.startswith("annex:") and ":row:" in unit:
        return unit[len("annex:"):unit.index(":row:")]
    return None


def entry_key(entry: dict) -> str:
    """검수 줄 하나의 열쇠. 별표 행은 (별표, 해시) — 개정으로 행 번호가 밀려도 같은 글이면 같은 줄이다(번호는 표시용)."""
    annex = annex_of(entry.get("unit", ""))
    return f"annex:{annex}:{entry.get('hash')}" if annex is not None else entry.get("unit", "")


def annex_effective_unit(annex: str) -> str:
    return f"annex:{annex}:effective"


def valid_date(value) -> bool:
    """H3·H4: 시행일은 `YYYY-MM-DD`(달력에 있는 날)만."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        return False
    try:
        datetime.date.fromisoformat(value)
    except ValueError:
        return False
    return True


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
        annex = annex_of(unit)
        for entry in (self.laws.get(law_id) or {}).get("units") or []:
            if entry.get("hash") != digest:
                continue
            if entry.get("unit") == unit or (annex is not None and annex_of(entry.get("unit", "")) == annex):
                if entry.get("effective") is not None and not valid_date(entry["effective"]):
                    return None      # 모양이 틀린 시행일은 검수로 치지 않는다
                return entry
        return None

    def invalid(self, law_id: str) -> List[str]:
        """그 법 검수 줄 가운데 모양이 틀린 것(손으로 고친 파일 대비, H4)."""
        bad = []
        for entry in (self.laws.get(law_id) or {}).get("units") or []:
            if not entry.get("unit") or not str(entry.get("hash", "")).startswith("sha256:"):
                bad.append(f"{entry.get('unit')}: 단위·해시")
            elif entry.get("effective") is not None and not valid_date(entry["effective"]):
                bad.append(f"{entry.get('unit')}: effective {entry.get('effective')!r}")
            elif entry.get("condition") is not None and not isinstance(entry["condition"], str):
                bad.append(f"{entry.get('unit')}: condition")
        return bad

    def signature(self, law_id: str) -> str:
        """그 법령의 검수 줄 전체의 해시. 목록이 바뀌면 저장 문서를 다시 계산하게 한다."""
        if self.accept_all:
            return "accept_all"
        units = sorted((entry_key(e), e.get("effective") or "", e.get("condition") or "") for e in (self.laws.get(law_id) or {}).get("units") or [])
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


def merge(laws: Dict[str, dict], law_id: str, name: str, units: List[dict], remove_ids: Optional[List[str]] = None) -> Dict[str, dict]:
    """같은 열쇠(`entry_key`)는 새 줄로 바꾸고, 같은 단위 이름인데 글(해시)이 달라진 옛 줄은 없앤다(한 단위에 줄 하나). 넣은 순서를 지킨다.
    `remove_ids` 는 목록에만 남은 줄을 이름으로 지운다."""
    law = laws.setdefault(law_id, {"name": name, "units": []})
    law["name"] = name
    new_ids = {u["unit"] for u in units} | set(remove_ids or [])
    merged: Dict[str, dict] = {}
    for entry in law["units"]:
        if entry.get("unit") in new_ids and entry_key(entry) not in {entry_key(u) for u in units}:
            continue
        merged[entry_key(entry)] = entry
    for unit in units:
        merged[entry_key(unit)] = unit
    law["units"] = list(merged.values())
    return laws
