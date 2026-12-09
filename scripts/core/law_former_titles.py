"""제명이 바뀌기 전 옛 법령 이름(`metadata.former_titles`) — crawler#95.

출처는 법제처 Open API 의 법령 연혁 목록(`target=eflaw&LID=<법령ID>&nw=1,2,3`)이다. 판본마다 그때의 법령명이 온다.
AI 쪽 법령 이름 색인(chat_generation)이 옛 이름으로 물어도 지금 법을 찾는 데 쓴다.

- 값은 문자열 배열(오래된 이름부터)이고 **행의 제목(판본 이름)마다 다르다**: 그 이름보다 앞서 쓰인 이름만 넣는다.
  개정 예정 이름의 행에는 지금 이름이 들어가고, 지금 이름의 행에는 개정 예정 이름이 들어가지 않는다. 띄어쓰기·
  가운뎃점만 다른 표기는 가장 나중 표기 하나로 합친다. 옛 이름이 없으면 칸을 만들지 않는다.
- **추정하지 않는다.** 연혁이 없거나 제목이 연혁의 어느 이름과도 맞지 않으면(빈 제목 포함) "확인 못 함"이다. 일일 수집은
  같은 법령·같은 이름 저장 행의 값을 새 행에 이어받고 사유별 건수만 남긴다. 고치는 것은 수동 `fix:former-titles` 다.
- 대표 행 하나가 아니라 **그 법의 행에** 넣는다: 읽는 쪽이 (법령ID, 제목)마다 시행일이 가장 늦은 행 중 아무 하나의
  metadata 를 쓴다(계약 `legal-sources-fetch.md` D7 "on the law's rows").
"""
import logging
import threading
import time
from typing import Callable, Dict, List, Optional, Tuple

from scripts.core.lawgokr_openapi import search
from scripts.core.relations.keys import normalize_name
from scripts.core.relations.name_resolver import strip_abbreviation

logger = logging.getLogger(__name__)
_call_gap = threading.Lock()  # 저장 스레드가 같이 쓴다: 연혁 호출은 이 잠금 안에서 쉬고 시작한다(연혁 호출끼리만 간격)

META_KEY = "former_titles"
NO_HISTORY, TITLE_MISMATCH, FETCH_FAILED, NO_LAW_ID = "no_history", "title_mismatch", "fetch_failed", "no_law_id"
REQUEST_INTERVAL_SECONDS = 1.0  # 일일 저장의 상세 호출 바로 뒤, 그리고 연혁 목록 쪽 사이


def former_titles(history: List[dict], law_id: str, title: str) -> Optional[List[str]]:
    """연혁 목록 행 → `title` 이라는 이름의 판본에서 본 옛 이름. 연혁에 그 이름이 없으면 None(추정하지 않는다).

    그 이름이 마지막으로 쓰인 판본보다 앞선 판본들의 이름에서 자기 이름을 뺀다.
    """
    rows = sorted((r for r in history if str(r.get("법령ID") or "") == str(law_id) and str(r.get("법령명한글") or "").strip()),
                  key=lambda r: (str(r.get("시행일자") or ""), str(r.get("공포일자") or "")))
    own = normalize_name(strip_abbreviation(title))
    matched = [i for i, r in enumerate(rows) if normalize_name(r["법령명한글"]) == own]
    if not own or not matched:
        return None
    names: Dict[str, str] = {}
    for row in rows[:matched[-1]]:
        name = str(row["법령명한글"]).strip()
        if normalize_name(name) != own:
            names[normalize_name(name)] = name
    return list(names.values())


def fetch_history(law_id: str, get: Optional[Callable] = None, attempts: int = 3) -> List[dict]:
    """법령 하나의 연혁 목록. 요청·응답 오류는 예외이고, 목록에 아직 없는 새 법령은 빈 목록이다."""
    history = list(search("eflaw", {"LID": law_id, "nw": "1,2,3"}, row_keys=("law",), get=get,
                          pause_seconds=REQUEST_INTERVAL_SECONDS, attempts=attempts))
    return [r for r in history if str(r.get("법령ID") or "") == str(law_id)]


def fetch_former_titles(law_id: str, title: str, get: Optional[Callable] = None,
                        sleep: Callable[[float], None] = time.sleep) -> Tuple[Optional[List[str]], Optional[str]]:
    """(옛 이름, 확인 못 한 사유). 일일 저장이 쓴다. 잠깐 쉰 뒤 **한 번만** 부른다(느린 날 일일 실행이
    길어지지 않게). 예외를 올리지 않는다."""
    with _call_gap:  # 연혁 호출끼리만 1초 간격(다른 스레드의 상세·별표 호출과는 맞추지 않는다)
        sleep(REQUEST_INTERVAL_SECONDS)
    try:
        history = fetch_history(law_id, get, attempts=1)
    except Exception as exc:  # noqa: BLE001 - 본문 저장은 계속한다
        logger.warning("법령 연혁 조회 실패: LID=%s: %s", law_id, type(exc).__name__)
        return None, FETCH_FAILED
    if not history:
        return None, NO_HISTORY
    names = former_titles(history, law_id, title)
    return (names, None) if names is not None else (None, TITLE_MISMATCH)


def stored_former_titles(collection, law_id: Optional[str], title: str) -> List[str]:
    """같은 법령의 **같은 이름(정규화)** 저장 행에 있는 옛 이름(시행일이 가장 늦은 행, 시행일 미상은 뒤로). 확인하지 못한
    판을 저장할 때 이어받는다. 값은 판본 이름마다 달라 다른 이름의 행에서는 가져오지 않는다.

    행은 법령ID 나 제목으로 찾는다(예전에 대체 law_id=법령 이름으로 저장된 행도 있다)."""
    matches = [{"title": title}] + ([{"metadata.law_id": law_id}] if law_id else [])
    rows = collection.find({"$or": matches, f"metadata.{META_KEY}": {"$exists": True}},
                           {"title": 1, "metadata.effective": 1, f"metadata.{META_KEY}": 1})
    own = normalize_name(strip_abbreviation(title))
    same = [r for r in rows if normalize_name(strip_abbreviation(str(r.get("title") or ""))) == own]
    if not same:
        return []

    def dated(row: dict) -> tuple:
        effective = str(row["metadata"].get("effective") or "")
        return (not effective.startswith("9999"), effective)

    return list(max(same, key=dated)["metadata"].get(META_KEY) or [])
