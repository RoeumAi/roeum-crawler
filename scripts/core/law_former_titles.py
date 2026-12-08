"""제명이 바뀌기 전 옛 법령 이름(`metadata.former_titles`) — crawler#95.

출처는 법제처 Open API 의 법령 연혁 목록(`target=eflaw&LID=<법령ID>&nw=1,2,3`)이다. 판본마다 그때의 법령명이 온다.
AI 쪽 법령 이름 색인(chat_generation)이 옛 이름으로 물어도 지금 법을 찾는 데 쓴다.

- 값은 문자열 배열(오래된 이름부터)이고 **행의 제목(판본 이름)마다 다르다**: 그 이름보다 앞서 쓰인 이름만 넣는다.
  개정 예정 이름의 행에는 지금 이름이 들어가고, 지금 이름의 행에는 개정 예정 이름이 들어가지 않는다. 띄어쓰기·
  가운뎃점만 다른 표기는 가장 나중 표기 하나로 합친다. 옛 이름이 없으면 칸을 만들지 않는다.
- **추정하지 않는다.** 연혁이 없거나 제목이 연혁의 어느 이름과도 맞지 않으면(빈 제목 포함) "확인 못 함"이다. 저장된 값은
  두고 `metadata.former_titles_unchecked`(사유)를 남겨 다음 일일 실행이 연혁만 다시 확인한다.
- 대표 행 하나가 아니라 **그 법의 행에** 넣는다: 읽는 쪽이 (법령ID, 제목)마다 시행일이 가장 늦은 행 중 아무 하나의
  metadata 를 쓴다(계약 `legal-sources-fetch.md` D7 "on the law's rows").
"""
import logging
import time
from collections import Counter
from typing import Callable, Dict, List, Optional, Tuple

from scripts.core.lawgokr_openapi import search
from scripts.core.relations.keys import normalize_name
from scripts.core.relations.name_resolver import strip_abbreviation

logger = logging.getLogger(__name__)

META_KEY = "former_titles"
UNCHECKED_KEY = "former_titles_unchecked"  # 확인하지 못한 판본에만 있는 칸(값 = 사유)
NO_HISTORY, TITLE_MISMATCH, FETCH_FAILED, NO_LAW_ID = "no_history", "title_mismatch", "fetch_failed", "no_law_id"
RECHECK_MAX_DOCUMENTS = 50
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


def fetch_history(law_id: str, get: Optional[Callable] = None) -> List[dict]:
    """법령 하나의 연혁 목록. 요청·응답 오류는 예외이고, 목록에 아직 없는 새 법령은 빈 목록이다."""
    history = list(search("eflaw", {"LID": law_id, "nw": "1,2,3"}, row_keys=("law",), get=get,
                          pause_seconds=REQUEST_INTERVAL_SECONDS))
    return [r for r in history if str(r.get("법령ID") or "") == str(law_id)]


def fetch_former_titles(law_id: str, title: str, get: Optional[Callable] = None,
                        sleep: Callable[[float], None] = time.sleep) -> Tuple[Optional[List[str]], Optional[str]]:
    """(옛 이름, 확인 못 한 사유). 앞선 Open API 호출과 간격을 두고 부른다. 예외를 올리지 않는다."""
    sleep(REQUEST_INTERVAL_SECONDS)
    try:
        history = fetch_history(law_id, get)
    except Exception as exc:  # noqa: BLE001 - 본문 저장은 계속하고 다음 실행이 다시 확인한다
        logger.warning("법령 연혁 조회 실패: LID=%s: %s", law_id, type(exc).__name__)
        return None, FETCH_FAILED
    if not history:
        return None, NO_HISTORY
    names = former_titles(history, law_id, title)
    return (names, None) if names is not None else (None, TITLE_MISMATCH)


def clear_stale(collection, doc_id: str, names: List[str]) -> None:
    """확인이 끝난 판본의 '미확인' 표시를 지운다. 옛 이름이 없으면 남아 있던 값도 지운다."""
    for key in [UNCHECKED_KEY] + ([] if names else [META_KEY]):
        collection.update_many({"doc_id": doc_id, f"metadata.{key}": {"$exists": True}},
                               {"$unset": {f"metadata.{key}": ""}})


def recheck_unchecked(collection, fetch: Optional[Callable] = None, limit: int = RECHECK_MAX_DOCUMENTS) -> Counter:
    """'미확인' 표시가 있는 판본만 연혁을 다시 확인한다(본문은 다시 받지 않는다). → 여전히 확인 못 한 사유별 문서 수."""
    fetch = fetch or fetch_former_titles
    pending: Dict[str, tuple] = {}
    for row in collection.find({f"metadata.{UNCHECKED_KEY}": {"$exists": True}},
                               {"doc_id": 1, "title": 1, "metadata.law_id": 1}):
        pending.setdefault(str(row["doc_id"]), (str(row["metadata"].get("law_id") or ""), str(row.get("title") or "")))
    still: Counter = Counter()
    for doc_id, (law_id, title) in sorted(pending.items())[:limit]:
        if not law_id.isdigit():
            still[NO_LAW_ID] += 1
            continue
        names, reason = fetch(law_id, title)
        if names is None:
            still[reason] += 1
            continue
        if names:
            collection.update_many({"doc_id": doc_id}, {"$set": {f"metadata.{META_KEY}": names}})
        clear_stale(collection, doc_id, names)
    return still
