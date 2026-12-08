"""제명이 바뀌기 전 옛 법령 이름(`metadata.former_titles`) — crawler#95.

출처는 법제처 Open API 의 법령 연혁 목록(`target=eflaw&LID=<법령ID>&nw=1,2,3`)이다. 판본마다 그때의 법령명이 온다.
AI 쪽 법령 이름 색인(chat_generation)이 옛 이름으로 물어도 지금 법을 찾는 데 쓴다.

- 값은 문자열 배열(오래된 이름부터)이고 **행의 제목(판본 이름)마다 다르다**: 그 이름보다 앞서 쓰인 이름만 넣는다.
  개정 예정 이름의 행에는 지금 이름이 들어가고, 지금 이름의 행에는 개정 예정 이름이 들어가지 않는다. 띄어쓰기·
  가운뎃점만 다른 표기는 가장 나중 표기 하나로 합친다. 옛 이름이 없으면 칸을 만들지 않는다.
- 대표 행 하나가 아니라 **그 법의 행에** 넣는다: 읽는 쪽이 (법령ID, 제목)마다 시행일이 가장 늦은 행 중 아무 하나의
  metadata 를 쓴다(계약 `legal-sources-fetch.md` D7 "on the law's rows").
"""
import time
from typing import Callable, Dict, List, Optional

from scripts.core.lawgokr_openapi import search
from scripts.core.relations.keys import normalize_name
from scripts.core.relations.name_resolver import strip_abbreviation

META_KEY = "former_titles"
REQUEST_INTERVAL_SECONDS = 1.0  # 일일 저장의 상세 호출 바로 뒤, 그리고 연혁 목록 쪽 사이


def former_titles(history: List[dict], law_id: str, title: str) -> List[str]:
    """연혁 목록 행 → `title` 이라는 이름의 판본에서 본 옛 이름.

    그 이름이 마지막으로 쓰인 판본보다 앞선 판본들의 이름에서 자기 이름을 뺀다. 연혁에 그 이름이 없으면(목록 반영 지연,
    표기 차이) 시행 예정이 아닌 판본을 앞선 것으로 보되 연혁의 현행 이름은 옛 이름으로 넣지 않는다. 제목이 비면 빈 목록.
    """
    rows = sorted((r for r in history if str(r.get("법령ID") or "") == str(law_id) and str(r.get("법령명한글") or "").strip()),
                  key=lambda r: (str(r.get("시행일자") or ""), str(r.get("공포일자") or "")))
    own = normalize_name(strip_abbreviation(title))
    if not own:
        return []
    matched = [i for i, r in enumerate(rows) if normalize_name(r["법령명한글"]) == own]
    excluded = {own}
    if matched:
        earlier = rows[:matched[-1]]
    else:
        earlier = [r for r in rows if r.get("현행연혁코드") != "시행예정"]
        excluded |= {normalize_name(r["법령명한글"]) for r in rows if r.get("현행연혁코드") == "현행"}
    names: Dict[str, str] = {}
    for row in earlier:
        name = str(row["법령명한글"]).strip()
        if normalize_name(name) not in excluded:
            names[normalize_name(name)] = name
    return list(names.values())


def fetch_history(law_id: str, get: Optional[Callable] = None) -> List[dict]:
    """법령 하나의 연혁 목록. 요청·응답 오류는 예외이고, 목록에 아직 없는 새 법령은 빈 목록이다."""
    history = list(search("eflaw", {"LID": law_id, "nw": "1,2,3"}, row_keys=("law",), get=get,
                          pause_seconds=REQUEST_INTERVAL_SECONDS))
    return [r for r in history if str(r.get("법령ID") or "") == str(law_id)]


def fetch_former_titles(law_id: str, title: str, get: Optional[Callable] = None,
                        sleep: Callable[[float], None] = time.sleep) -> Optional[List[str]]:
    """일일 저장이 쓴다. 앞선 Open API 호출과 간격을 두고 부른다. 확인할 수 없으면(연혁 없음·빈 제목) None."""
    sleep(REQUEST_INTERVAL_SECONDS)
    history = fetch_history(law_id, get)
    if not history or not strip_abbreviation(title).strip():
        return None
    return former_titles(history, law_id, title)
