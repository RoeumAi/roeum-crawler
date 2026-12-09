"""법령 부제(sub_title) 정리와 공포일·개정 구분 읽기.

법제처 화면의 부제 칸에는 바로 옆 요소의 글자("현재시행법령확인"·"입법예고안")가 구분 뒤에 붙어 나오는 판본이 있다
(예: "대통령령 제1호, 2026. 1. 2., 일부개정현재시행법령확인"). 이 잡음을 떼고 저장하고, 정리한 부제가
"<번호>, YYYY. M. D., <구분>" 모양이면 공포일(`metadata.promulgation_date`, ISO)과
개정 구분(`metadata.revision_kind`)·공포번호(`metadata.promulgation_number`)를 읽는다. 읽을 수 없으면 값을 넣지 않는다(추측하지 않는다).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Dict

# 부제 끝에 붙는 수집 잡음. 구분 바로 뒤에 붙거나 공백으로 떨어져 있을 수 있고, 겹쳐 붙을 수도 있다.
_NOISE_TAIL = re.compile(r"\s*(?:현재시행법령확인|입법예고안)\s*$")
_NUMBER = re.compile(r"제\s*(\d+)\s*호\s*$")
_DATE = re.compile(r"^(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})\.?$")


def strip_subtitle_noise(sub_title: str) -> str:
    """부제 끝의 수집 잡음을 뗀다. 잡음이 없으면 그대로(앞뒤 공백만 정리)."""
    text = str(sub_title or "").strip()
    while True:
        stripped = _NOISE_TAIL.sub("", text)
        if stripped == text:
            return text
        text = stripped


def parse_subtitle_meta(sub_title: str) -> Dict[str, str]:
    """정리된 부제 '<번호>, YYYY. M. D., <구분>' 에서 공포일(ISO)과 개정 구분을 읽는다. 못 읽은 값은 넣지 않는다."""
    parts = [p.strip() for p in strip_subtitle_noise(sub_title).split(",")]
    if len(parts) != 3:
        return {}
    match = _DATE.match(parts[1])
    kind = parts[2]
    if not match or not kind or re.search(r"\d", kind):
        return {}
    year, month, day = (int(v) for v in match.groups())
    try:
        promulgated = date(year, month, day)  # 없는 날짜(2026. 2. 30. 등)는 읽지 않는다
    except ValueError:
        return {}
    meta = {"promulgation_date": promulgated.isoformat(), "revision_kind": kind}
    number = _NUMBER.search(parts[0])
    if number:  # 연혁 행과 같은 모양: 앞의 0 을 뗀 숫자 문자열(law_history)
        meta["promulgation_number"] = number.group(1).lstrip("0") or number.group(1)
    return meta
