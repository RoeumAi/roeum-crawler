"""판례 키워드 보강 규칙 — 참조 법령(JO) 목록에 안 잡히는 노동 판결을 사건명·본문 검색으로 더 받는다(#61).

참조 법령 칸이 비었거나 법령 이름을 다르게 적은 판결이 대상이다. 규칙은 키워드로 새로 잡힌 건에만 적용하고,
참조 법령 목록으로 받은 건에는 적용하지 않는다.
"""
import re
from typing import Optional

from scripts.case.logic import screening

# 법원 판결만 받는다. 근로복지공단 산재판례(2차)와 국세·지방세 법령정보시스템 자료는 받지 않는다.
COURT_PROVIDER = "대법원"

# 사건명 검색은 부분 일치라 다른 검색어를 품은 낱말(임금 ⊃ 최저임금법위반, 퇴직급여 ⊃ 근로자퇴직급여보장법위반,
# 해고 ⊃ 부당해고, 중대재해 ⊃ 중대재해처벌, 전보 ⊃ 산업안전보건법위반)은 넣지 않는다. 순서는 예은 님 기준 1·2·3순위(roeum-work#82).
CASE_NAME_KEYWORDS = (
    # 1순위 노동 핵심
    "해고", "재심판정", "징계", "전보", "대기발령", "직위해제", "근로자지위확인", "근로기준법위반",
    "노동조합", "단체협약", "단체교섭", "임금", "퇴직금", "퇴직급여", "부당노동행위", "쟁의", "차별시정",
    "손해배상(산)", "중대재해", "산업재해", "업무상재해",
    # 2순위 인접 노동
    "남녀고용평등", "파견근로자보호", "요양", "유족급여", "장해", "휴업급여", "구직급여", "육아휴직급여",
    "대지급금", "체당금", "업무상위력등에의한추행", "전직금지", "경업금지", "영업비밀",
    # 직무발명(보상금 소송은 근로자와 회사의 분쟁이라 거르지 않는다 — SCREEN_RULES 에 넣지 않는다, 12-10 예은 님)
    "직무발명",
    # 3순위 개인정보·감시
    "개인정보", "통신비밀보호", "정보통신망침해", "비밀침해", "전자기록등내용탐지", "위치정보",
)
# 거르기 없이 받는 검색어. 다른 검색어로 이미 제외·검토 대기 기록이 남은 판례도 다시 받는다(사람이 '넣지 않음'으로 닫은 건 제외).
NO_SCREEN_OVERRIDE_KEYWORDS = ("직무발명",)
PHRASE_KEYWORDS = ("직장 내 괴롭힘", "직장 내 성희롱")
BODY_KEYWORDS = ("중앙노동위원회위원장", "지방노동위원회위원장", "근로복지공단") + PHRASE_KEYWORDS

# 수집 뒤 거르기 규칙이 붙는 키워드(scripts/case/logic/screening.py). 나머지는 거르지 않는다.
SCREEN_RULES = {
    **{(word, 1): screening.RULE_A for word in ("요양", "유족급여", "장해", "휴업급여")},
    **{(word, 1): screening.RULE_B for word in (
        "전직금지", "경업금지", "영업비밀", "개인정보", "통신비밀보호", "정보통신망침해",
        "비밀침해", "전자기록등내용탐지", "위치정보")},
    **{(word, 2): screening.RULE_PHRASE for word in PHRASE_KEYWORDS},
}

# 목록 API 의 데이터출처명 조건 — 근로복지공단 산재판례(2차)·국세 자료가 건수 대부분인 키워드의 호출을 줄인다.
LIST_PARAMS = {"datSrcNm": COURT_PROVIDER}

SEARCH_BY_NAME = 1
SEARCH_BY_BODY = 2

NON_LABOR_CASE_NAME = re.compile(
    "요양급여비용|건강보험|의료기관|의료급여|변호사|법무사|세무사|공인회계사|사실혼|이혼|재산분할|명예훼손"
    "|국가유공|보훈|병역|조세|소득세|법인세|부가가치세|양도소득|증여|상속|관세|도로교통|교통사고|마약"
    "|강제추행|성폭력|임대차|임차|대여금|매매|공사대금|약정금|소유권|가등기|국가배상"
)


# 공무원·교원 징계(파면·해임·견책·감봉·소청)는 이번 수집에서 제외한다.
# 사기업의 '감봉징계무효확인'·'해임무효확인'은 받아야 하므로 낱말만으로 거르지 않는다. 공무원·교원 징계는 행정소송이라
# 사건명이 '○○처분취소'이거나 소청·공무원징계·교원징계가 들어간다.
PUBLIC_DISCIPLINE_CASE_NAME = re.compile(r"(파면|해임|견책|감봉)\S*처분\S*취소|소청|공무원징계|교원징계")


WORKPLACE_ABUSE_CASE_NAME = "업무상위력등에의한추행"


def keyword_searches() -> list:
    """(검색어, 검색 범위) 목록."""
    return ([(word, SEARCH_BY_NAME) for word in CASE_NAME_KEYWORDS]
            + [(word, SEARCH_BY_BODY) for word in BODY_KEYWORDS])


def screen_rule(word: str, mode: int) -> Optional[str]:
    return SCREEN_RULES.get((word, mode))


def search_label(word: str, mode: int) -> str:
    """출처 칸 `acquisition_query` 에 남기는 검색 조건."""
    return f"prec:{'query' if mode == SEARCH_BY_NAME else 'body'}={word}"


def rejection_reason(row: dict) -> Optional[str]:
    """키워드로 잡힌 목록 행을 버리는 이유('provider' | 'public_discipline' | 'non_labor'). 받으면 None."""
    if str(row.get("데이터출처명") or "").strip() != COURT_PROVIDER:
        return "provider"
    if PUBLIC_DISCIPLINE_CASE_NAME.search(str(row.get("사건명") or "")):
        return "public_discipline"
    name = str(row.get("사건명") or "")
    if WORKPLACE_ABUSE_CASE_NAME in name:  # 업무상위력등에의한추행은 성폭력범죄 사건명이어도 받는다(검색어로 지정한 범주)
        return None
    if NON_LABOR_CASE_NAME.search(name):
        return "non_labor"
    return None
