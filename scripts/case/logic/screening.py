"""판례 키워드 수집 뒤 거르기 규칙(roeum-work#82, 예은 님 12-05 기준).

걸러진 판례는 `case` 에 저장하지 않고 본문 없는 가벼운 제외 기록만 `case_screened_out` 에 남긴다(screened_out.py).
판정은 순수 함수이고, 기준값은 이 파일 맨 위 상수 한 곳에 둔다.

판정은 세 가지다: keep(저장) · review(저장하지 않고 '검토 대기'로 보관 — 예은 님이 직접 고른다) · exclude(제외).
규칙 판(RULES_VERSION)은 옛 기록을 `scope:review migrate` 로 다시 판정할지 가르는 기준이다. 12-10 에 2(B 의 1~2회가
exclude 에서 review 로, A 의 당사자 조건 확장), 12-14 에 3(B 노동 단어 추가·'채용'/'전직' 문맥 제외·업무상배임 검토 대기).

- A(산재 키워드): 【주문】 앞 당사자 표시 영역에 근로복지공단, 또는 옛 산재 피고(노동청·노동사무소·노동부 ○○지방사무소)가
  있으면 남긴다. 【주문】이 없으면 앞 1,000자로 판단한다.
- B(형사·민사 키워드): 본문에 노동 단어가 합계 3회 이상이면 남기고, 1~2회면 검토 대기, 0회면 제외한다. 0회라도 '업무상배임'이 있으면
  검토 대기다(죄명이라 노동 단어로 세지는 않는다).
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
# 노동 단어가 다른 뜻·다른 단어 안에 있으면 세기 전에 지운다(12-14, [B] 349건과 저장 판례의 실제 형태로 정함).
# 앞 글자만 보고 빼지 않는다('통상해고'·'피해고자'(해고된 사람)가 지워진다). 목록에 없는 형태는 받아들인 한계다.
_COMPOUNDS = (  # 낱말을 품은 다른 단어
    r"피해고(?=객|소|발)", r"침해고(?=객|소|의)", r"(?<!통)상해고(?=의)", r"남해고속", r"(?<![가-힣])동해고(?=령)",
    r"(?<![가-힣])장해고(?=정|관)", r"(?<=운)전직", r"(?<![가-힣])기전직", r"(?<=안)전직", r"이직(?=접)", r"(?<=베)이직",
)
# 증거 채택: 증거류 명사와 그 앞에 올 수 있는 한정어·부사
# '감정'·'검증'은 뒤가 조사일 때만('감정평가사'·'검증된 인력'), '갑 제'·'을 제'는 번호가 붙을 때만('갑 제약회사') 증거로 본다.
_PARTICLE_END = r"(?=(?:들)?(?:은|는|이|가|을|를|의|에|에서|와|과|로|으로|도|만)?(?![가-힣]))"
_EVIDENCE = (r"(?:증거|증인|증언|호증|[갑을]\s*제\s*\d|감정(?:\s*결과|서|인)?" + _PARTICLE_END + r"|[가-힣]*조서|사실조회|검증(?:\s*결과|조서)?"
             + _PARTICLE_END + r"|서증|[가-힣]*진술)")
_DETERMINERS = r"(?:(?:위|각|그|여러|다른|일부|판시|모든|전|제?1심|아래의|적법(?:한|하게)?|들고\s*있는|거시(?:한|의)?)\s*)*"
# '결과'는 조사 종류 뒤에 올 때만('시험 결과로 채용한 직원'은 사람 채용).
_CITED = r"(?:증거|증인|증언|진술|서증|감정|호증|조서|(?:감정|검증|사실조회)\s*결과)(?:들)?"
_ADVERBS = r"(?:\s*(?:이를|모두|선뜻|그대로|각|믿기\s*어려워|믿기\s*어렵고|믿을\s*수\s*없어))*\s*"
_NEGATIVE = r"(?=하지\s*(?:아니|않)|치\s*(?:아니|않)|할\s*수\s*없|하기\s*어)"
NON_LABOR_USES = tuple(re.compile(p) for p in _COMPOUNDS + (
    r"채용\s*(?:의\s*)?" + _DETERMINERS + r"증거",                                  # '채용 증거'
    r"채용(?:한|하는|하였던|했던|된|되는|하고\s*있는)\s+" + _DETERMINERS + _EVIDENCE,   # '채용한 갑 제1호증'
    r"(?:" + _CITED + r"(?:을|를|로|으로)|기재(?:들)?(?:을|를))" + _ADVERBS + r"채용(?=하|할|한|해|했|치|되)",  # '증거로 채용한'
    # '주장은 채용할 수 없다'처럼 은·는·도 뒤는 부정형만 뺀다('진술은 채용한 직원'은 사람 채용이다).
    r"(?:" + _CITED + r"|기재|주장|논지|견해)(?:들)?(?:은|는|도|을|를)?" + _ADVERBS + r"채용" + _NEGATIVE,
    r"(?:방식|기술|구조|공법|설계)(?:을|를|이|가)\s*(?:일부\s*)?채용",                  # 'Direct 방식을 채용'
    # 전직 금지·제한(경업·겸업과 묶인 형태 포함). 검색어가 '전직금지'라 세면 그 검색어의 거르기가 꺼진다.
    r"전직(?=(?:\([^)]*\))?\s*(?:(?:및|또는|이나|·|ㆍ|‧|・|･|,)\s*(?:경업|겸업)(?:을)?\s*)?(?:을\s*)?(?:금지|제한))",
    # 개인정보를 빼내려고 채용을 구실로 댄 것('직원채용을 가장하여', '채용과 관련하여 … 조회하는 것처럼').
    r"직원\s*채용(?=(?:을|를)?\s*가장(?:하|해|한|했|할)|과\s*관련하여[^.]{0,30}것처럼)",
    r"전직(?=원)",                                                                # '전직원'
    r"전직(?=\s*(?:대통령|국회의원|의원|장관|총리|시장|군수|구청장|도지사|검찰|경찰|검사|판사|국정원|안기부|국가안전기획부))",
))
LABOR_WORDS_MIN_TOTAL = 3
LABOR_WORDS_REVIEW_MIN = 1  # 이 횟수 이상 ~ MIN_TOTAL 미만은 검토 대기
PHRASE_MIN_COUNT = 2
# 노동 단어로 세지 않는다(죄명이라 되풀이돼 혼자 3회를 채운다). 0회일 때 제외 대신 검토 대기로 올리기만 한다(12-14 예은 님).
_BREACH_OF_TRUST = re.compile(r"업무상\s*배임")

REASON_NOT_PARTY = "not_workers_comp_party"
REASON_LABOR_WORDS = "labor_terms_below_threshold"
REASON_LABOR_WORDS_FEW = "labor_terms_few_review"
REASON_BREACH_OF_TRUST = "breach_of_trust_review"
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
        if _BREACH_OF_TRUST.search(text):
            return Verdict(REVIEW, rule, score, LABOR_WORDS_MIN_TOTAL, REASON_BREACH_OF_TRUST)
        return Verdict(EXCLUDE, rule, score, LABOR_WORDS_MIN_TOTAL, REASON_LABOR_WORDS)
    if rule == RULE_PHRASE:
        score = count_phrase(text, phrase)
        low = score < PHRASE_MIN_COUNT
        return Verdict(EXCLUDE if low else KEEP, rule + ":" + re.sub(r"\s+", "", phrase), score, PHRASE_MIN_COUNT,
                       REASON_PHRASE if low else None)
    raise ValueError(f"알 수 없는 거르기 규칙: {rule}")
