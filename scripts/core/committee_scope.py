"""국가인권위원회(nhrck)·개인정보보호위원회(ppc) 결정문의 수집 범위 판정 (roeum-work#82).

두 위원회는 노동과 관계없는 결정이 대부분이라(인권위 인권침해·정책 권고, 개인정보위 법령 평가·과태료) 상세를 받아
본 뒤 아래 순수 함수로 판정한다. 판정은 3단이다(판례 '검토 대기'와 같은 이름 — verdict 값 keep/review/exclude):

- keep   확실 → 저장한다.
- review 애매 → 저장하지 않고 `lawgokr_scope_checks` 에 verdict='review' 로 보관한다(다시 묻지 않음, 예은 님이 목록에서 고른다).
- exclude 아님 → `lawgokr_scope_checks` 에 verdict='out' 로 남겨 다시 묻지 않는다.
판 번호(SCOPE_RULE_VERSION)를 올리면 자동 판정 기록을 다시 판정한다(사람 결정 manual_verdict 는 판 번호와 무관하게 유지).
이미 저장된 문서는 다시 판정하지 않는다(save_incomplete 재수집은 판정 없이 채우기만 한다).

- nhrck: 분류명이 고용 단계이거나 성희롱·직장 내 괴롭힘이 나오면 keep. 사건명 규칙·'교육' 조건부는 review. 칸은
  사건명·결정요지·주문요지·분류명만 본다(본문 전체에서 단어가 한 번 나오는 것까지 넣으면 유엔 보고서 의견 같은 정책 문서가 섞인다).
- ppc: 안건명(제목)에 근로자·직원 말이 있으면 keep. 결정요지·주문·본문에 근로자·직원의 개인정보를 다루는 표현만 있으면 review.
"""
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Optional

SCOPE_RULE_VERSION = "nhrck-ppc-scope-v7"

KEEP, REVIEW, EXCLUDE = "keep", "review", "exclude"
REASON_MANUAL = "검토 후 추가"   # 사람이 저장하기로 한 건(저장 칸 scope_reason)
# lawgokr_scope_checks 에 남기는 verdict 값: in(저장·검토 뒤 추가)·review(검토 대기)·out(제외). 판례 scope_review 공용 도구(#105)와 같은 이름
RECORD_REVIEW, RECORD_EXCLUDED = "review", "out"

# --- 원본이 빈 껍데기인 문서(판정 칸이 계속 빈 응답) ---------------------------------------------------
# 빈 응답이 연속 EMPTY_CONFIRM_COUNT 번째면 원본 문제로 보고 verdict='empty_source' 로 남겨 일일 수집에서 건너뛴다(실패로 세지 않음).
# 1·2번째는 점검·장애일 수 있어 기존처럼 실패로 두고, 횟수만 verdict='empty_pending'(저장 대상 유지, in_scope=True)에 센다.
# empty_source 는 마지막 확인 뒤 EMPTY_RECHECK_DAYS 일이 지나면 한 번 다시 받아 본다. 성공 응답이 오면 횟수·시각을 지운다.
RECORD_EMPTY_PENDING, RECORD_EMPTY_SOURCE = "empty_pending", "empty_source"
EMPTY_CONFIRM_COUNT = 3
EMPTY_RECHECK_DAYS = 7
# 한 실행에서 새로 empty_source 가 된 문서가 이 건수 이상이면 법제처 칸 이름 변경·파싱 깨짐을 의심해 그 실행을 경고로 올린다.
EMPTY_BURST_THRESHOLD = 5


def next_empty_count(previous, last_at: Optional[str] = None, now: Optional[datetime] = None) -> int:
    """이번 빈 응답까지 포함한 연속 횟수. 기록이 없거나 값이 없으면 1.

    '연속 3회'는 서로 다른 KST 날짜의 실행 횟수다: 마지막 빈 응답이 오늘(KST)이면 횟수를 올리지 않는다(수동 재실행 방지).
    """
    prev = int(previous) if previous else 0
    if prev and last_at and now is not None:
        try:
            last = datetime.fromisoformat(last_at)
            if last.tzinfo is None:
                last = last.replace(tzinfo=now.tzinfo)
            if last.astimezone(now.tzinfo).date() == now.date():
                return prev
        except (TypeError, ValueError):
            pass
    return prev + 1


def empty_burst(new_count: int) -> bool:
    """한 실행에서 새로 원본 빈 문서가 된 건수가 경고 기준 이상인가."""
    return new_count >= EMPTY_BURST_THRESHOLD


def empty_source_confirmed(count: int) -> bool:
    """연속 빈 응답이 확정 횟수에 이르렀는가(원본 빈 문서로 기록할 때)."""
    return count >= EMPTY_CONFIRM_COUNT


def empty_source_skipped(verdict: Optional[str], empty_at: Optional[str], now: datetime) -> bool:
    """일일 수집에서 건너뛸 원본 빈 문서인가: empty_source 이고 마지막 확인 뒤 7일이 안 지났다(시각이 없거나 읽지 못하면 다시 받는다)."""
    if verdict != RECORD_EMPTY_SOURCE:
        return False
    try:
        last = datetime.fromisoformat(empty_at)
    except (TypeError, ValueError):
        return False
    if last.tzinfo is None and now.tzinfo is not None:
        last = last.replace(tzinfo=now.tzinfo)
    return now - last < timedelta(days=EMPTY_RECHECK_DAYS)

# --- 국가인권위원회 --------------------------------------------------------

# 분류명("모집-장애")의 앞 토막. 차별 진정은 분류명이 '단계-차별 사유' 모양이다.
# 재화·용역·교통수단·교육시설 이용 차별과, 사건번호(진차·직차)·사건명 '차별'만으로 넣던 규칙은 v2 에서 뺐다(2026-12-10 결정:
# 고용 차별 + 성희롱·직장 내 괴롭힘만).
# 2026-12-10 nhrck 목록 4,092건 전부의 상세를 받아 분류명 앞 토막을 모은 결과 58가지였고, 그중 고용 단계로 실제 나온 것은
# 채용·모집·임금지급·정년·임금외 금품지급·승진·배치·해고·퇴직이다('교육'은 아래 조건부). 아래 집합에는 목록에 아직 나온 적 없는
# 이름(교육훈련·전보·복리후생·징계·휴직·근로조건·고용)도 표기 변형 대비로 함께 넣었다. 합쳐 쓴 표기('모집·채용')는 '·'·','·'/' 로 나눠 하나라도 맞으면 받고,
# 띄어쓰기 차이('임금외 금품지급')는 무시한다. 나머지는 인권침해(언어적 폭력·입원절차위반 …)·정책·재화/용역 이용 분류다.
# 재화·용역·교통수단·교육시설 이용 분류는 사건명에 '차별' 이 있어도 저장하지 않는다(제외).
NHRCK_SERVICE_STAGES = frozenset({
    "재화의공급이용", "용역의공급이용", "교통수단의공급이용", "상업시설의공급이용", "주거시설의공급이용",
    "토지의공급이용", "교육시설의이용", "직업훈련기관의이용",
})
NHRCK_EMPLOYMENT_STAGES = frozenset({
    "모집", "채용", "임금지급", "임금외금품지급", "임금외금품", "교육훈련", "배치", "전보", "승진",
    "해고", "퇴직", "정년", "복리후생", "징계", "휴직", "근로조건", "고용",
})
# '교육-…' 분류는 직원 교육(공무원 교육훈련 선발 나이 제한 등)과 학생 대상(입시 전형·학교 교육)이 섞여 있어(2026-12-10 8건 확인),
# 제목·요지에 근로자·직원·공무원 같은 고용 쪽 말이 있을 때만 고용 단계로 본다.
NHRCK_CONDITIONAL_STAGES = frozenset({"교육"})
# '고용' 은 기관 이름·제도(고용노동부·고용보험·고용센터)에 걸리지 않게 뺀다.
NHRCK_WORKER_WORDS = re.compile(r"근로자|직원|교직원|공무원|종사자|교원|비정규직|고용(?!노동부|보험|센터)")
# '괴롭힘' 만으로는 학교·수용시설·군 내 괴롭힘까지 들어오므로 직장 내 괴롭힘만 본다(고용 단계 분류가 붙은 건은 위 단계로 들어온다).
NHRCK_BULLYING = re.compile(r"직장\s*내\s*괴롭힘")
NHRCK_HARASSMENT = re.compile(r"성희롱")
# 성희롱은 학교·군·수용시설·서비스 이용 중에도 있어서 고용 맥락(분류명 고용 단계, 또는 제목·요지·주문요지에 직장·근로자·직원 같은 직장 말 — 교원·공무원·교직원만 있으면 아님)이 있을 때만
# 저장하고 나머지는 검토 대기로 둔다.
NHRCK_WORKPLACE = re.compile(r"근로자|(?<!교)직원|종사자|비정규직|고용(?!노동부|보험|센터)|직장|사업장|사업주")   # '사용자' 는 서비스 이용자 뜻도 있어 뺀다
# 분류명이 고용 단계도 이용 분류도 아니면('기타-성별' 처럼 단계 없이 붙은 건, 그 밖의 인권침해 분류 포함) 사건명이 고용 차별이라고
# 밝힌 건을 검토 대기로 올린다. 이용 분류(재화·용역 …)는 이 규칙을 보지 않고 제외하며, 정책·의견표명 문서는 뺀다.
# (표본 확인: '공동생활가정 종사자에 대한 임금차별'·'공무직 …에 대한 차별'처럼 분류가 기타로 붙은 고용 차별 11건)
NHRCK_EMPLOYMENT_TITLE = re.compile(r"고용\s*차별|(?:임금|채용|승진|해고|근로자|공무직|종사자|(?<!교)직원)[^,.]{0,20}차별")


def _stage_tokens(category: str) -> list:
    front = re.split(r"[-–]", category or "", maxsplit=1)[0]
    return [re.sub(r"\s+", "", token) for token in re.split(r"[·ㆍ,/]", front) if token.strip()]


def stage_kind(category: str, text: str = "") -> str:
    """분류명 앞 토막의 종류: 'employment'(고용 단계) · 'conditional'(교육 — 직원 말이 있을 때) · 'service'(이용 분류) · ''.
    text 는 제목·요지. 조건부 단계('교육')는 text 에 근로자·직원 말이 있으면 'conditional', 없으면 ''."""
    tokens = _stage_tokens(category)
    if any(token in NHRCK_EMPLOYMENT_STAGES for token in tokens):
        return "employment"
    if any(token in NHRCK_CONDITIONAL_STAGES for token in tokens):
        return "conditional" if NHRCK_WORKER_WORDS.search(text or "") else ""
    if any(token in NHRCK_SERVICE_STAGES for token in tokens):
        return "service"
    return ""


@dataclass(frozen=True)
class Verdict:
    verdict: str        # KEEP | REVIEW | EXCLUDE
    reason: str         # 이유 이름(저장 칸 scope_reason·검토 목록에 보인다). EXCLUDE 는 ''


OUT = Verdict(EXCLUDE, "")


def nhrck_verdict(case_number: str, category: str, title: str, summary: str, order: str) -> Verdict:
    """case_number 는 '정책'(의견표명·권고 문서) 건을 사건명 규칙에서 빼는 데만 쓴다."""
    focus = " ".join((title or "", summary or "", order or "", category or ""))
    kind = stage_kind(category, f"{title} {summary}")
    if NHRCK_BULLYING.search(focus):
        return Verdict(KEEP, "성희롱·직장내괴롭힘")
    if NHRCK_HARASSMENT.search(focus):
        if kind == "service":      # 재화·용역·시설 이용 중의 성희롱은 직장 말이 있어도 고용 건으로 단정하지 않는다
            return Verdict(REVIEW, "성희롱(이용 분류)")
        if kind == "employment" or NHRCK_WORKPLACE.search(" ".join((title or "", summary or "", order or ""))):
            return Verdict(KEEP, "성희롱·직장내괴롭힘")
        return Verdict(REVIEW, "성희롱(고용 맥락 미확인)")
    if kind == "employment":
        return Verdict(KEEP, "고용차별")
    if kind == "service":
        return OUT
    if kind == "conditional":
        return Verdict(REVIEW, "교육 분류(직원 교육 추정)")
    if NHRCK_EMPLOYMENT_TITLE.search(title or "") and "정책" not in (case_number or ""):   # 법안 의견표명 제외
        return Verdict(REVIEW, "사건명이 고용 차별")
    return OUT


def nhrck_judging_empty(title: str, category: str, summary: str, order: str) -> bool:
    """판정에 쓰는 칸이 모두 비면 점검·장애 응답일 수 있어 범위 밖으로 기록하지 않고 실패로 본다."""
    return not any((v or "").strip() for v in (title, category, summary, order))


# 진정인·피해자 명단('<별지 1>○ 진정인 명단 1. 박○○ … 피해자 명단 …')은 명단 제목과 번호 붙은 이름 항목('1. 박○○')만 지운다.
# 항목이 끝나거나 빈 줄이 나오면 멈춰, 명단 뒤의 관련 규정 같은 내용은 남긴다.
_PARTY_LIST = re.compile(
    r"○?[ \t]*(?:진정인|피해자|피진정인|피조사자|신청인|피신청인)[^<〈\[\n]{0,10}?명단"
    r"(?:[ \t]*\n?[ \t]*\d+\s*[.)]\s*[^\s<〈\[\d][^\s<〈\[]{0,7}(?:[ \t]*외[ \t]*\d+명)?)*")


def strip_party_lists(text: str) -> str:
    return _PARTY_LIST.sub("", text or "").strip()


# --- 개인정보보호위원회 ----------------------------------------------------

# '사용자'(이용자)와 '교직원'(학생 정보 유출 건에 섞여 나온다)은 뺀다. 근로자는 '외국인근로자' 처럼 앞에 말이 붙어도 받는다.
# '계약직원'·'소속직원' 처럼 띄어 쓰지 않은 직원은 받고 '교직원' 만 뺀다.
PPC_WORKER_TERMS = "근로자|노동자|종업원|임직원|피용자|(?<!교)직원"
# 제목: 근로자·직원 말이 나오면 받는다. 결정요지·주문에서는 '전 직원 교육 실시'·'소속 직원을 통해 점검' 처럼 조치를 맡는
# 주체로 나오는 직원이 많아(2026-12-10 표본 520건 중 오판 3건) 단어만으로는 받지 않는다.
PPC_FOCUS = re.compile(rf"(?:{PPC_WORKER_TERMS})|근로계약|인사(?:관리|정보|업무|기록)")
PPC_HIRING = re.compile(r"채용")   # 제목에 '채용' 만 있으면 공무원·공공기관 채용 말고 다른 뜻('채용 정보 활용' 등)도 있어 검토 대기
# 근로자·직원 '의 개인정보' 처럼 정보 대상이 근로자·직원임을 말하는 표현(결정요지·주문·이유·별지). '개인정보 보호 교육·조치',
# '개인정보 취급자·처리시스템·처리자' 꼴은 근로자 정보가 아니라 개인정보를 다루는 사람·체계 이야기라 뺀다.
PPC_WORKER_INFO = re.compile(
    rf"(?:{PPC_WORKER_TERMS})(?:들)?(?:의|에\s*관한|에\s*대한)?\s*"
    r"(?:개인정보(?!\s*보호|\s*(?:교육|조치|점검|담당|취급|처리\s*시스템|처리자|처리\s*방침))|주민등록번호|고유식별정보|민감정보|영상정보|지문|생체|위치정보|인사정보|건강정보|성명|생년월일|연락처|급여)"
    rf"|(?:{PPC_WORKER_TERMS})[^.。]{{0,12}}(?:감시|근태)"
    r"|인사기록|근로계약서|인사업무\s*수행|사업자로서\s*근로자")
# 법령 개정안 침해요인 평가는 법령 이름에 근로자·채용이 들어간 것만으로 넣지 않고 본문의 근로자 정보 판정으로만 본다.
PPC_ASSESSMENT = re.compile(r"침해요인\s*평가")


def ppc_verdict(title: str, summary: str, order: str, body: str) -> Verdict:
    """title 은 안건명, summary 는 결정요지(머리말 처리 뒤), order 는 주문, body 는 이유·별지.
    단순 단어 판정은 제목에만 쓴다(결정요지는 주문을 되풀이해 '전 직원 교육 실시' 같은 조치 문장이 들어온다)."""
    if not PPC_ASSESSMENT.search(title or "") and PPC_FOCUS.search(title or ""):
        return Verdict(KEEP, "제목에 근로자·직원")
    if not PPC_ASSESSMENT.search(title or "") and PPC_HIRING.search(title or ""):
        return Verdict(REVIEW, "제목에 채용")
    if PPC_WORKER_INFO.search(" ".join((summary or "", order or "", body or ""))):
        return Verdict(REVIEW, "요지·주문·본문에 근로자·직원 개인정보")
    return OUT


def ppc_judging_empty(title: str, summary: str, order: str, body: str) -> bool:
    return not any((v or "").strip() for v in (title, summary, order, body))


# 결정요지는 '안건번호 : … 안건명 : … 신청인 : … (사업자등록번호 : … 대표자 : …) 의결연월일 : 2016. 3. 14.' 머리말로 시작한다.
# 신청인·대표자는 저장하지 않으므로 정규식을 늘려 가며 부분만 지우지 않는다. 머리말이 처음부터 끝까지(날짜까지) 모양에 맞으면 그
# 앞부분만 자르고, 맞지 않으면 결정요지 섹션 전체를 저장·판정·길이 계산에서 뺀다(이유·주문·별지로 판정). 자른 뒤 남은 글에
# 신청인·대표자 같은 키가 다시 나와도 뺀다.
_PPC_DATE = r"\d{4}\s*(?:\.|년|-)\s*\d{1,2}\s*(?:\.|월|-)\s*\d{1,2}\s*(?:일|\.)?"
_PPC_HEADER = re.compile(
    rf"\s*안건번호\s*:.*?안건명\s*:.*?(?:신청인\s*:.*?)?(?:사업자등록번호\s*:.*?)?(?:대표자\s*:.*?)?의결연월일\s*:\s*{_PPC_DATE}",
    re.DOTALL)
_PPC_ANY_KEY = re.compile(r"(?:안건번호|안건명|신청인|사업자등록번호|대표자|의결연월일)\s*:")
_PPC_PARTY_KEY = re.compile(r"(?:신청인|사업자등록번호|대표자)\s*:")
# 이유가 '별지와 같다.이상과 같은 이유로 주문과 같이 의결한다.' 한 줄뿐인 결정(내용은 별지에 있다)
PPC_REASON_STUB = re.compile(r"별지\s*와?\s*같(?:다|음)\.?\s*(?:이상과 같은 이유로 주문과 같이 의결한다\.?)?")


def clean_ppc_summary(text: str):
    """(저장·판정에 쓸 결정요지, 통째로 뺐는가). 머리말이 꼴에 딱 맞으면 앞부분만 자르고, 키가 남거나 꼴이 어긋나면 전체를 뺀다."""
    text = (text or "").strip()
    match = _PPC_HEADER.match(text)
    rest = text[match.end():] if match else text
    if _PPC_PARTY_KEY.search(rest) or (not match and _PPC_ANY_KEY.search(rest)):
        return "", True
    return rest.strip(), False


def clean_null(value) -> str:
    """개인정보보호위원회 응답은 값이 없을 때 문자열 'null' 을 준다."""
    text = str(value or "").strip()
    return "" if text.lower() == "null" else text
