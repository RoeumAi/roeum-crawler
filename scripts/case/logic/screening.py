"""판례 키워드 수집 뒤 거르기 규칙(roeum-work#82, 예은 님 12-05 기준).

걸러진 판례는 `case` 에 저장하지 않고 본문 없는 가벼운 제외 기록만 `case_screened_out` 에 남긴다(screened_out.py).
판정은 순수 함수이고, 기준값은 이 파일 맨 위 상수 한 곳에 둔다.

판정은 세 가지다: keep(저장) · review(저장하지 않고 '검토 대기'로 보관 — 예은 님이 직접 고른다) · exclude(제외).
규칙 판(RULES_VERSION)은 옛 기록을 `scope:review migrate` 로 다시 판정할지 가르는 기준이다. 12-10 에 2(B 의 1~2회가
exclude 에서 review 로, A 의 당사자 조건 확장), 12-14 에 3(B 노동 단어 추가·'채용'/'전직' 문맥 제외).

- A(산재 키워드): 【주문】 앞 당사자 표시 영역에 근로복지공단, 또는 옛 산재 피고(노동청·노동사무소·노동부 ○○지방사무소)가
  있으면 남긴다. 【주문】이 없으면 앞 1,000자로 판단한다.
- B(형사·민사 키워드): 본문에 노동 단어가 합계 3회 이상이면 남기고, 1~2회면 검토 대기, 0회면 제외한다.
- PHRASE(본문 검색 '직장 내 괴롭힘'·'직장 내 성희롱'): 공백을 모두 지운 본문에 그 낱말이 2회 이상이면 남긴다.
"""
import re
from dataclasses import dataclass
from typing import Optional

RULE_A = "A"
RULE_B = "B"
RULE_PHRASE = "phrase"

RULES_VERSION = 3
A_RULES_VERSION = 2  # 이 판보다 낮은 기록은 A 조건이 옛 것이다
B_RULES_VERSION = 3  # 이 판보다 낮은 기록은 B 노동 단어가 옛 것이다

PARTY_ORGS = ("근로복지공단", "노동사무소")
# 1980년대 산재 사건의 피고는 '노동부 태백지방사무소장'처럼 적혀 있다(노동청·노동사무소 글자가 없다).
# 노동청은 옛 노동청만 — 지방고용노동청(현행)은 근로복지공단 소송 당사자가 아니다.
PARTY_ORG_PATTERN = re.compile(r"(?<!고용)노동청|노동부\s*\S{0,6}지방\s*사무소")
FALLBACK_HEAD_CHARS = 1000
# '직원·근무'는 무관한 판결에도 많아 넣지 않는다(12-10 예은 님).
LABOR_WORDS = ("근로자", "근로계약", "취업규칙", "입사", "퇴사", "퇴직", "재직", "인사팀", "인사부", "인사담당",
               "이직", "전직", "해고", "징계", "채용")
# 근로관계가 아닌 뜻으로 쓰인 '채용'·'전직'은 세기 전에 지운다(12-14, [B] 349건 본문의 문맥으로 정함).
NON_LABOR_USES = (
    # 증거 채택: '채용 증거'·'채용한 증거들'
    re.compile(r"채용(?:한|하는|된|되는|의)?\s*(?:각\s*)?(?:증거|증인|증언|서증)"),
    # 증거 채택: '증거로 채용할'·'증언은 믿기 어려워 채용하지'. 동사형만 뺀다('진술은 채용 당시'·'증인 채용담당자'는 센다).
    # '믿기'·'믿지' 뒤 활용어는 문장부호를 넘지 않는다.
    re.compile(r"(?:증거|증인|증언|진술|기재|서증|감정결과|믿기\s*어[렵려][^\s.,。]*|믿지\s*(?:아니|않)[^\s.,。]*)(?:들)?(?:은|는|을|를|도|로|으로)?"
               r"(?:\s*(?:이를|모두|선뜻|그대로|각|믿기\s*어려워|믿을\s*수\s*없어))*\s*채용(?=하|할|한|해|했|치|되지|될\s*수)"),
    # 기술 도입: 'Direct 방식을 채용'·'제조 기술을 일부 채용'
    re.compile(r"(?:방식|기술|구조|공법|설계)(?:을|를|이|가)\s*(?:일부\s*)?채용"),
    # [B] 검색어 '전직금지' 안의 '전직': 세면 사건명만 되풀이해도 3회를 넘어 그 검색어의 거르기가 꺼진다(12-14).
    re.compile(r"전직(?=\s*(?:(?:및|·|ㆍ|‧|・|･|,)\s*경업\s*)?금지)"),
    # 전(前) 직원 전체·전직 공직자: '전직원', '전직 대통령'.
    re.compile(r"전직(?=원)|전직(?=\s*(?:대통령|국회의원|의원|장관|총리|시장|군수|구청장|도지사|검찰|경찰|검사|판사|국정원|안기부|국가안전기획부))"),
)
LABOR_WORDS_MIN_TOTAL = 3
LABOR_WORDS_REVIEW_MIN = 1  # 이 횟수 이상 ~ MIN_TOTAL 미만은 검토 대기
PHRASE_MIN_COUNT = 2

REASON_NOT_PARTY = "not_workers_comp_party"
REASON_LABOR_WORDS = "labor_terms_below_threshold"
REASON_LABOR_WORDS_FEW = "labor_terms_few_review"
REASON_PHRASE = "harassment_phrase_below_threshold"

_TAG = re.compile(r"<[^>]*>")
_ORDER = re.compile(r"【\s*주\s*문\s*】")
_PARTY_START = re.compile(r"【\s*(전\s*문|원고|피고|청구인|신청인|상고인|항고인|재항고인|피청구인|피신청인|피고인)")


KEEP = "keep"
REVIEW = "review"
EXCLUDE = "exclude"


@dataclass(frozen=True)
class Verdict:
    status: str
    rule: str
    score: int
    threshold: int
    reason: Optional[str] = None

    @property
    def excluded(self) -> bool:
        """저장하지 않는 판정(제외 + 검토 대기)."""
        return self.status != KEEP

    @property
    def review(self) -> bool:
        return self.status == REVIEW

    def record(self) -> dict:
        """제외·검토 대기 기록(case_screened_out)에 남기는 판정 칸. verdict 는 'out' | 'review'."""
        return {"rule": self.rule, "score": self.score, "threshold": self.threshold, "reason": self.reason,
                "verdict": "review" if self.review else "out", "rules_version": RULES_VERSION}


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


def is_workers_comp_party(area: str) -> bool:
    return any(org in area for org in PARTY_ORGS) or bool(PARTY_ORG_PATTERN.search(area))


def count_labor_words(text: str) -> int:
    for pattern in NON_LABOR_USES:
        text = pattern.sub(" ", text)
    return sum(text.count(word) for word in LABOR_WORDS)


def count_phrase(text: str, phrase: str) -> int:
    squeezed = re.sub(r"\s+", "", text)
    return squeezed.count(re.sub(r"\s+", "", phrase))


def screen(rule: str, body: str, phrase: str = "") -> Verdict:
    """rule 에 따라 본문(HTML 이 섞여 있어도 됨)을 판정한다."""
    text = strip_tags(body)
    if rule == RULE_A:
        score = 1 if is_workers_comp_party(party_area(text)) else 0
        return Verdict(KEEP if score else EXCLUDE, rule, score, 1, None if score else REASON_NOT_PARTY)
    if rule == RULE_B:
        score = count_labor_words(text)
        if score >= LABOR_WORDS_MIN_TOTAL:
            return Verdict(KEEP, rule, score, LABOR_WORDS_MIN_TOTAL)
        if score >= LABOR_WORDS_REVIEW_MIN:
            return Verdict(REVIEW, rule, score, LABOR_WORDS_MIN_TOTAL, REASON_LABOR_WORDS_FEW)
        return Verdict(EXCLUDE, rule, score, LABOR_WORDS_MIN_TOTAL, REASON_LABOR_WORDS)
    if rule == RULE_PHRASE:
        score = count_phrase(text, phrase)
        low = score < PHRASE_MIN_COUNT
        return Verdict(EXCLUDE if low else KEEP, rule + ":" + re.sub(r"\s+", "", phrase), score, PHRASE_MIN_COUNT,
                       REASON_PHRASE if low else None)
    raise ValueError(f"알 수 없는 거르기 규칙: {rule}")
