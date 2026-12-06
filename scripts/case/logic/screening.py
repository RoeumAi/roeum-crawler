"""판례 키워드 수집 뒤 거르기 규칙(roeum-work#82, 예은 님 12-05 기준).

걸러진 판례도 지우지 않고 저장하되 `metadata.excluded=true` 로 표시한다(기준을 조정할 때 다시 쓴다).
판정은 순수 함수이고, 기준값은 이 파일 맨 위 상수 한 곳에 둔다.

- A(산재 키워드): 【주문】 앞 당사자 표시 영역에 '근로복지공단'이 있으면 남긴다. 【주문】이 없으면 앞 1,000자로 판단한다.
- B(형사·민사 키워드): 본문에 노동 단어가 합계 3회 이상 나오면 남긴다(3은 시작값 — 남은 것·빠진 것 20건쯤 확인해 조정).
- PHRASE(본문 검색 '직장 내 괴롭힘'·'직장 내 성희롱'): 공백을 모두 지운 본문에 그 낱말이 2회 이상이면 남긴다.
"""
import re
from dataclasses import dataclass
from typing import Optional

RULE_A = "A"
RULE_B = "B"
RULE_PHRASE = "phrase"

PARTY_ORG = "근로복지공단"
FALLBACK_HEAD_CHARS = 1000
LABOR_WORDS = ("근로자", "근로계약", "취업규칙", "입사", "퇴사", "퇴직", "재직", "인사팀", "인사부", "인사담당")
LABOR_WORDS_MIN_TOTAL = 3
PHRASE_MIN_COUNT = 2

# 제외 표시를 검색 대상에서도 뺄지(사용자 결정 12-06: 뺀다). True 면 제외 문서의 모든 행에 `is_searchable=false` 도
# 함께 넣는다(본문 없는 판례의 `body_missing` 과 같은 구조). 오래가는 표시는 `excluded` 이다 — 임베딩 뒤 retag 가
# `is_searchable` 을 다시 true 로 올릴 수 있어(chat_generation scripts/retag_searchable.py) AI 쪽이 `excluded` 를 봐야 한다.
EXCLUDED_ALSO_NOT_SEARCHABLE = True

REASON_NOT_PARTY = "not_workers_comp_party"
REASON_LABOR_WORDS = "labor_terms_below_threshold"
REASON_PHRASE = "harassment_phrase_below_threshold"

_TAG = re.compile(r"<[^>]*>")
_ORDER = re.compile(r"【\s*주\s*문\s*】")
_PARTY_START = re.compile(r"【\s*(전\s*문|원고|피고|청구인|신청인|상고인|항고인|재항고인|피청구인|피신청인|피고인)")


@dataclass(frozen=True)
class Verdict:
    excluded: bool
    rule: str
    score: int
    threshold: int
    reason: Optional[str] = None

    def metadata(self) -> dict:
        """저장 문서의 모든 행에 넣는 칸. 제외가 아니면 사유는 넣지 않는다."""
        meta = {"excluded": self.excluded, "screen_rule": self.rule,
                "screen_score": self.score, "screen_threshold": self.threshold}
        if self.reason:
            meta["excluded_reason"] = self.reason
        if self.excluded and EXCLUDED_ALSO_NOT_SEARCHABLE:
            meta["is_searchable"] = False
        return meta


def strip_tags(text: str) -> str:
    """HTML 태그(<br/> 등)를 지운다. <br> 은 줄바꿈으로 바꾼다."""
    text = re.sub(r"<\s*br\s*/?>", "\n", text or "", flags=re.I)
    return _TAG.sub("", text)


def party_area(text: str) -> str:
    """【주문】 앞 당사자 표시 영역. 【주문】이 없으면 앞 1,000자."""
    match = _ORDER.search(text)
    if not match:
        return text[:FALLBACK_HEAD_CHARS]
    head = text[:match.start()]
    start = _PARTY_START.search(head)  # 판시사항·판결요지 같은 앞 요약은 당사자 영역이 아니다
    return head[start.start():] if start else head


def count_labor_words(text: str) -> int:
    return sum(text.count(word) for word in LABOR_WORDS)


def count_phrase(text: str, phrase: str) -> int:
    squeezed = re.sub(r"\s+", "", text)
    return squeezed.count(re.sub(r"\s+", "", phrase))


def screen(rule: str, body: str, phrase: str = "") -> Verdict:
    """rule 에 따라 본문(HTML 이 섞여 있어도 됨)을 판정한다."""
    text = strip_tags(body)
    if rule == RULE_A:
        score = 1 if PARTY_ORG in party_area(text) else 0
        return Verdict(score < 1, rule, score, 1, REASON_NOT_PARTY if score < 1 else None)
    if rule == RULE_B:
        score = count_labor_words(text)
        low = score < LABOR_WORDS_MIN_TOTAL
        return Verdict(low, rule, score, LABOR_WORDS_MIN_TOTAL, REASON_LABOR_WORDS if low else None)
    if rule == RULE_PHRASE:
        score = count_phrase(text, phrase)
        low = score < PHRASE_MIN_COUNT
        return Verdict(low, rule + ":" + re.sub(r"\s+", "", phrase), score, PHRASE_MIN_COUNT,
                       REASON_PHRASE if low else None)
    raise ValueError(f"알 수 없는 거르기 규칙: {rule}")
