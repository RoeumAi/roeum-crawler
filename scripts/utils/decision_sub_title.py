"""행정심판 재결·헌재 결정·법제처 해석례 `sub_title` 에서 사건번호·날짜·결과를 읽는다.

부제는 쉼표로 나뉜 칸이다(서버 `LegalDbExportFields` 가 읽는 모양과 같다).
- admin_decc          "국민권익위원회 2000-01715, 2000. 9. 13., 기각"  (기관 번호, 날짜[, 결과])
- constitutional_decc "전원재판부 2019헌바454, 2022. 10. 27.[, 각하]"  (재판부 사건번호, 날짜[, 결과])
- legislation_expc    "법제처 24-0605, 2024. 9. 13., 민원인"          (기관 번호, 날짜, 질의기관 — 결과 아님)

읽는 값(못 읽은 값은 키를 넣지 않는다. 추측하지 않는다):
- case_number: 번호만 담은 문자열("2000-01715", "2019헌바454", "24-0605"). 전각 하이픈은 '-' 로.
- effective: 사건 날짜(재결일·결정일·회신일). `YYYY-MM-DD` 0패딩 — AI 시기 거르기가 사전식으로 비교한다.
- result: 날짜 뒤 칸의 결과 낱말. admin_decc 는 재결 결과 낱말(인용·기각 …)일 때만, 헌재는 숫자 없는 짧은 낱말이면 읽는다.
  법제처 해석례는 결과 칸이 없어 읽지 않는다.
"""
from __future__ import annotations

import re
import unicodedata
from datetime import date

COLLECTIONS = ("admin_decc", "constitutional_decc", "legislation_expc")
FIELDS = ("case_number", "effective", "result")

_HYPHEN_LIKE = "‐‑‒–—―−﹣－"
_HYPHEN_SPACES = re.compile(rf"\s*([{_HYPHEN_LIKE}-])\s*")
_DATE = re.compile(r"^(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?$")
_CONSTITUTIONAL_CASE = re.compile(r"(\d{2,4}헌[가-힣]{1,2}\d+)\s*$")
# 행정심판 재결 결과 — 닫힌 낱말만 받는다("민원인" 같은 당사자 칸을 결과로 오인하지 않게).
_ADMIN_RESULT = re.compile(
    r"^(?:일부\s*)?(?:인용|기각|각하|취하|취소|변경|이행|확인|심판절차종료|조정|화해)(?:\s*(?:재결|결정))?$")
_MAX_RESULT_LEN = 30

def _cells(sub_title: str) -> list[str]:
    text = unicodedata.normalize("NFC", sub_title or "")
    return [part.strip() for part in text.split(",")] if text.strip() else []

def parse_date_cell(cell: str) -> str:
    """'2022. 10. 27.' → '2022-10-27'. 없는 날짜·깨진 값('2022 . . .')은 빈 문자열."""
    match = _DATE.match((cell or "").strip())
    if not match:
        return ""
    year, month, day = (int(v) for v in match.groups())
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return ""

def _head_number(head: str) -> str:
    """첫 칸 '기관 번호' 에서 숫자가 든 마지막 낱말(하이픈은 '-' 로, 하이픈 주변 공백은 없앤다)."""
    joined = _HYPHEN_SPACES.sub("-", re.sub(f"[{_HYPHEN_LIKE}]", "-", head.strip()))
    for token in reversed([t for t in re.split(r"\s+", joined) if t]):
        if re.search(r"\d", token):
            return token
    return ""

def parse_decision_meta(collection: str, sub_title: str) -> dict:
    """{'case_number', 'effective', 'result'} 중 읽은 것만."""
    if collection not in COLLECTIONS:
        return {}
    cells = _cells(sub_title)
    if not cells or not cells[0]:
        return {}
    meta: dict = {}
    if collection == "constitutional_decc":
        match = _CONSTITUTIONAL_CASE.search(cells[0])
        number = match.group(1) if match else ""
    else:
        number = _head_number(cells[0])
    if number:
        meta["case_number"] = number
    idx = next((i for i in range(1, len(cells)) if parse_date_cell(cells[i])), -1)
    if idx > 0:
        meta["effective"] = parse_date_cell(cells[idx])
        tail = [c for c in cells[idx + 1:] if c]
        result = tail[0] if len(tail) == 1 else ""
        if result and len(result) <= _MAX_RESULT_LEN and not re.search(r"\d", result):
            if collection == "constitutional_decc" or (
                    collection == "admin_decc" and _ADMIN_RESULT.match(result)):
                meta["result"] = result
    return meta
