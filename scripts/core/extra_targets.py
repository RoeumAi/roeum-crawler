"""고용노동부 소관이 아니지만 노동 실무에 필요해 일일 수집에 더하는 법령·행정규칙(이름 목록).

범위 기준(`SCOPE_ORG_CODES`, 판례·헌재·법제처해석례 범위)에는 넣지 않는다 — 넣으면 판례 수집이 크게 늘어난다
(11-15 개인정보 보호법 사례). 여기 이름은 법령·행정규칙 본문 수집에만 쓴다.

이름은 법제처 목록의 법령명·행정규칙명을 `keys.normalize_name` 규칙으로 맞춰 **정확히 같은 것만** 받는다
(`민법` 이 `민법 시행령` 따위를 끌어오지 않게). 목록에서 못 찾으면 실패로 보고한다(`list-extra:<이름>`).
저장은 고용노동부 소관 법령과 같은 경로·같은 문서 모양이다. AI 검색 대상에 넣는 일은 이 저장소 밖(AI 영역)이다.
"""
from scripts.core.relations.keys import normalize_name

# 법령(eflaw 현행·시행예정). 3단(법률·시행령·시행규칙)이 있는 것은 이름마다 따로 적는다.
EXTRA_LAW_NAMES = (
    "관공서의 공휴일에 관한 규정",   # 유급휴일·대체공휴일 판단
    "민법",                           # 기간 계산·사용자책임·채권(전체 조문)
    "행정소송법",                     # 부당해고 재심판정 취소소송
    "행정심판법",
    "행정심판법 시행령",
    # HR 매거진 공민권 행사 칼럼의 근거 조문(제6조의2 같은 가지번호 포함). 칼럼 인용은 법률 조문뿐이라 시행령은 더하지 않는다.
    "공직선거법",                     # 선거일 투표 시간 보장(제6조 제3항·제6조의2·제148조·제155조·제261조)
    "예비군법",                       # 예비군 훈련 시간 보장(제10조·제15조 제8항)
    "민방위기본법",                   # 민방위 교육훈련 시간 보장(제27조)
    # 외국인 근로자 채용·퇴직 신고와 사회보험 적용 답변의 근거 조문(roeum-work#206). 별표는 함께 받고 서식은 받지 않는다.
    "국민연금법",                     # 외국인 적용(제126조)
    "국민연금법 시행령",
    "국민연금법 시행규칙",
    "국민건강보험법",                 # 외국인 특례(제109조)
    "국민건강보험법 시행령",
    "국민건강보험법 시행규칙",
    "출입국관리법",                   # 외국인 고용 제한·고용주 신고 의무(제18조·제19조), 벌칙·과태료(제94조·제100조)
    "출입국관리법 시행령",            # 체류자격 표(별표 1~1의3)
    "출입국관리법 시행규칙",          # 체류기간 상한·신청 첨부서류·범칙금 기준(별표)
    "재외동포의 출입국과 법적 지위에 관한 법률",  # 재외동포 체류자격의 취업 범위(제10조 제5항)
)

# 행정규칙(admrul). 소관부처가 고용노동부가 아니라서 이름으로 더한다.
EXTRA_ADRULE_NAMES = (
    "퇴직연금감독규정",              # 금융위원회 고시 — 퇴직급여법 위임
    "퇴직연금감독규정시행세칙",       # 금융감독원 세칙
)


# 목록 행마다 부르므로 기본 목록의 비교 값은 한 번만 만든다
_EXTRA_LAW_KEYS = frozenset(map(normalize_name, EXTRA_LAW_NAMES))
_EXTRA_ADRULE_KEYS = frozenset(map(normalize_name, EXTRA_ADRULE_NAMES))


def is_extra_law(name: str, names=EXTRA_LAW_NAMES) -> bool:
    keys = _EXTRA_LAW_KEYS if names is EXTRA_LAW_NAMES else frozenset(map(normalize_name, names))
    return normalize_name(name) in keys


def is_extra_adrule(name: str, names=EXTRA_ADRULE_NAMES) -> bool:
    keys = _EXTRA_ADRULE_KEYS if names is EXTRA_ADRULE_NAMES else frozenset(map(normalize_name, names))
    return normalize_name(name) in keys
