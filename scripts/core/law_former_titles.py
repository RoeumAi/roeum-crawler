"""제명이 바뀌기 전 옛 법령 이름(`metadata.former_titles`) — crawler#95.

출처는 법제처 Open API 의 법령 연혁 목록(`target=eflaw&LID=<법령ID>&nw=1,2,3`)이다. 판본마다 그때의 법령명이 온다.
AI 쪽 법령 이름 색인(chat_generation)이 옛 이름으로 물어도 지금 법을 찾는 데 쓴다.

- 값은 문자열 배열(오래된 이름부터). 지금 이름과 시행 예정 이름은 넣지 않는다. 띄어쓰기·가운뎃점만 다른 표기는
  가장 나중 표기 하나로 합친다. 옛 이름이 없으면 칸을 만들지 않는다.
- 대표 행 하나가 아니라 **그 법의 행에** 넣는다: 읽는 쪽이 (법령ID, 제목)마다 시행일이 가장 늦은 행 중 아무 하나의
  metadata 를 쓴다(계약 `legal-sources-fetch.md` D7 "on the law's rows").
"""
from typing import Callable, Dict, List, Optional

from scripts.core.lawgokr_openapi import OpenApiError, search
from scripts.core.relations.keys import normalize_name

META_KEY = "former_titles"


def former_titles(history: List[dict], law_id: str) -> List[str]:
    """연혁 목록 행 → 옛 이름. 지금 이름 = '현행' 판본의 이름(폐지돼 현행이 없으면 시행일이 가장 늦은 판본의 이름)."""
    rows = sorted((r for r in history if str(r.get("법령ID") or "") == str(law_id) and str(r.get("법령명한글") or "").strip()),
                  key=lambda r: (str(r.get("시행일자") or ""), str(r.get("공포일자") or "")))
    if not rows:
        return []
    current = [r for r in rows if r.get("현행연혁코드") == "현행"] or rows
    excluded = {normalize_name(current[-1]["법령명한글"])}
    excluded |= {normalize_name(r["법령명한글"]) for r in rows if r.get("현행연혁코드") == "시행예정"}
    names: Dict[str, str] = {}
    for row in rows:
        name = str(row["법령명한글"]).strip()
        if normalize_name(name) not in excluded:
            names[normalize_name(name)] = name
    return list(names.values())


def fetch_former_titles(law_id: str, get: Optional[Callable] = None) -> List[str]:
    """법령 하나의 옛 이름. 연혁에서 이 법령ID 의 행을 하나도 못 받으면 OpenApiError(빈 목록으로 넘기지 않는다)."""
    history = list(search("eflaw", {"LID": law_id, "nw": "1,2,3"}, row_keys=("law",), get=get))
    if not any(str(r.get("법령ID") or "") == str(law_id) for r in history):
        raise OpenApiError(f"law.go.kr Open API 법령 연혁이 비어 있음: LID={law_id}")
    return former_titles(history, law_id)
