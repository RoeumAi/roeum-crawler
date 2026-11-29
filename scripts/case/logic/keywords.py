"""판례 키워드 보강 규칙 — 참조 법령(JO) 목록에 안 잡히는 노동 판결을 사건명·본문 검색으로 더 받는다(#61).

참조 법령 칸이 비었거나 법령 이름을 다르게 적은 판결이 대상이다. 규칙은 키워드로 새로 잡힌 건에만 적용하고,
참조 법령 목록으로 받은 건에는 적용하지 않는다.
"""
import re
from typing import Optional

# 법원 판결만 받는다. 근로복지공단 산재판례(2차)와 국세·지방세 법령정보시스템 자료는 받지 않는다.
COURT_PROVIDER = "대법원"

# 사건명 검색은 부분 일치라 다른 검색어를 품은 낱말(부당해고 ⊂ 해고 결과)은 넣지 않는다.
CASE_NAME_KEYWORDS = (
    "해고", "임금", "퇴직금", "퇴직급여", "부당노동행위", "근로자지위확인",
    "재심판정취소", "징계", "직위해제", "손해배상(산)", "근로기준법위반",
    "산업안전보건법위반", "노동조합", "단체협약", "쟁의", "차별시정", "요양불승인", "요양급여", "유족급여",
    "장해급여", "휴업급여", "산업재해", "업무상재해", "대기발령", "중대재해",
)
BODY_KEYWORDS = ("중앙노동위원회위원장", "지방노동위원회위원장", "근로복지공단")

SEARCH_BY_NAME = 1
SEARCH_BY_BODY = 2

NON_LABOR_CASE_NAME = re.compile(
    "요양급여비용|건강보험|의료기관|의료급여|변호사|법무사|세무사|공인회계사|사실혼|이혼|재산분할|명예훼손"
    "|국가유공|보훈|병역|조세|소득세|법인세|부가가치세|양도소득|증여|상속|관세|도로교통|교통사고|마약"
    "|강제추행|성폭력|임대차|임차|대여금|매매|공사대금|약정금|소유권|가등기|국가배상"
)


def keyword_searches() -> list:
    """(검색어, 검색 범위) 목록."""
    return ([(word, SEARCH_BY_NAME) for word in CASE_NAME_KEYWORDS]
            + [(word, SEARCH_BY_BODY) for word in BODY_KEYWORDS])


def search_label(word: str, mode: int) -> str:
    """출처 칸 `acquisition_query` 에 남기는 검색 조건."""
    return f"prec:{'query' if mode == SEARCH_BY_NAME else 'body'}={word}"


def rejection_reason(row: dict) -> Optional[str]:
    """키워드로 잡힌 목록 행을 버리는 이유('provider' | 'non_labor'). 받으면 None."""
    if str(row.get("데이터출처명") or "").strip() != COURT_PROVIDER:
        return "provider"
    if NON_LABOR_CASE_NAME.search(str(row.get("사건명") or "")):
        return "non_labor"
    return None
