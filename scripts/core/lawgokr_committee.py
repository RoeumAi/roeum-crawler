"""위원회 결정문 수집 — 노동위원회(nlrc)·산재보험재심사위원회(iaciac)·고용보험심사위원회(eiac) (#61),
국가인권위원회(nhrck)·개인정보보호위원회(ppc) (roeum-work#82).

국가법령정보 Open API 만 쓴다. 목록·상세 JSON 은 Open API 로, 저장하는 원문 주소(공개 화면)는 상세 HTML
응답이 담고 있는 law.go.kr 화면 주소를 쓴다(DRF 주소는 인증값이 없으면 열리지 않는다). nlrc 는 화면 번호가
결정문일련번호와 같아 추가 요청이 없고, iaciac·eiac 는 화면 번호가 달라 문서마다 한 번 더 받는다.

요청은 위원회 수집기 전체가 하나의 간격 조절기(2.5초)를 같이 쓴다.
"""
import asyncio
import html
import logging
import re
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, List, Optional

import requests
from bs4 import BeautifulSoup

from scripts.core import committee_scope as scope
from scripts.core import provenance as prov
from scripts.core.config import LAWGO_OC
from scripts.core.database.section_chunks import save_section_chunks
from scripts.core.lawgokr_openapi import KST, MANUAL_IN, MANUAL_OUT, SERVICE_URL, OpenApiError, ScopeCheckStore, request_json, search
from scripts.core.run_report import note_queue_wait, record_failure, retry_detail_fetch, strip_oc

logger = logging.getLogger(__name__)

REQUEST_INTERVAL_SECONDS = 2.5
PUBLIC_BASE = "https://www.law.go.kr/LSW/"
# 목록 단계에서 건너뛸 '저장하지 않기로 한 문서' 기록의 판 번호. 거르는 규칙을 바꾸면 올려서 다시 본다.
SKIP_RULE_VERSION = "committee-skip-v1"
# 산재재심사에서 이유 본문이 이보다 짧으면(이미지로만 제공) 본문이 없는 것으로 본다.
MIN_REASON_CHARS = 200
NLRC_NON_DECISION_TYPES = {"조정사례"}


@dataclass(frozen=True)
class CommitteeTarget:
    target: str
    collection: str
    detail_root: str
    title_key: str
    sections: tuple
    source_name: str
    committee_name: str = ""            # 비어 있으면 상세의 담당부서를 쓴다(nlrc)
    public_page: str = ""               # {seq} 가 결정문일련번호인 공개 화면. 비어 있으면 상세 HTML 에서 찾는다
    inner_root: str = ""                # 상세 본문이 한 겹 더 들어 있는 대상(ppc 의 '의결서')
    scoped: bool = False                # 상세를 보고 범위(committee_scope)를 판정하는 대상. 범위 밖은 저장하지 않는다


TARGETS = {
    "nlrc": CommitteeTarget(
        target="nlrc", collection="nlrc_decision", detail_root="NlrcService", title_key="제목",
        sections=("판정사항", "판정요지"),   # 판정결과(한두 낱말)는 부제·metadata.result 에만 둔다
        source_name="국가법령정보센터 Open API (노동위원회 결정문)",
        public_page=PUBLIC_BASE + "nlrcInfoP.do?nlrcSeq={seq}&mode=6"),
    "iaciac": CommitteeTarget(
        target="iaciac", collection="committee_decision", detail_root="IaciacService", title_key="사건",
        sections=("쟁점", "청구취지", "주문", "이유"),
        source_name="국가법령정보센터 Open API (산업재해보상보험재심사위원회 결정문)",
        committee_name="산업재해보상보험재심사위원회"),
    "eiac": CommitteeTarget(
        target="eiac", collection="committee_decision", detail_root="EiacService", title_key="사건명",
        sections=("개요", "청구취지", "주문", "이유"),
        source_name="국가법령정보센터 Open API (고용보험심사위원회 결정문)",
        committee_name="고용보험심사위원회"),
    "nhrck": CommitteeTarget(
        target="nhrck", collection="nhrck_decision", detail_root="NhrckService", title_key="사건명",
        sections=("결정요지", "판단요지", "주문", "이유", "별지"),
        source_name="국가법령정보센터 Open API (국가인권위원회 결정문)",
        committee_name="국가인권위원회", public_page=PUBLIC_BASE + "nhrckInfoP.do?nhrckSeq={seq}&mode=3", scoped=True),
    "ppc": CommitteeTarget(
        target="ppc", collection="ppc_decision", detail_root="PpcService", title_key="안건명",
        sections=("결정요지", "배경", "주요내용", "주문", "이유", "별지"),
        source_name="국가법령정보센터 Open API (개인정보보호위원회 결정문)",
        committee_name="개인정보보호위원회", public_page=PUBLIC_BASE + "ppcInfoP.do?ppcSeq={seq}&mode=8",
        inner_root="의결서", scoped=True),
}


class Pacer:
    """요청 시작 사이를 최소 간격만큼 띄운다. 여러 스레드가 같이 쓰면 **온 순서대로** 한 번에 하나씩 지나간다
    (잠금만 두면 순서가 보장되지 않아 스레드가 적은 수집기가 계속 밀릴 수 있다)."""

    def __init__(self, interval: float, clock: Callable[[], float] = time.monotonic,
                 sleep: Callable[[float], None] = time.sleep):
        self.interval = interval
        self._clock = clock
        self._sleep = sleep
        self._next = 0.0
        self._turn = threading.Condition()
        self._issued = 0   # 나눠 준 번호표
        self._serving = 0  # 지금 지나갈 번호
        self._left: set = set()  # 끝났거나 버린 번호(차례 전에 예외로 빠져나간 것 포함)

    def wait(self) -> float:
        """차례와 간격을 기다리고, 기다린 시간(초)을 돌려준다."""
        started = self._clock()
        ticket = None
        try:
            with self._turn:
                ticket = self._issued
                self._issued += 1
                self._turn.wait_for(lambda: self._serving == ticket)
            delay = self._next - self._clock()
            if delay > 0:
                self._sleep(delay)
            self._next = self._clock() + self.interval
        finally:
            if ticket is not None:
                self._leave(ticket)
        return self._clock() - started

    def _leave(self, ticket: int) -> None:
        with self._turn:
            self._left.add(ticket)
            while self._serving in self._left:
                self._left.remove(self._serving)
                self._serving += 1
            self._turn.notify_all()


_pacer = Pacer(REQUEST_INTERVAL_SECONDS)


def paced_get(*args, **kwargs):
    note_queue_wait(_pacer.wait())
    return requests.get(*args, **kwargs)


# ---------------------------------------------------------------------------
# 순수 파싱
# ---------------------------------------------------------------------------

_HIDDEN_STYLE = re.compile(r"display\s*:\s*none", re.IGNORECASE)
# HTML 태그·주석의 시작이 아닌 '<'. 본문의 '<근로계약서 발췌>'·'</별지>' 를 파서가 태그나 주석으로 읽지 않게 한다.
_TEXT_ANGLE = re.compile(r"<(?!/?[A-Za-z]|!)")
_BR = re.compile(r"<br\s*/?>|</p>", re.IGNORECASE)
# 영문으로 시작하는 것만 태그로 본다. 본문의 '<근로계약서 발췌>' 같은 한글 꺾쇠는 남긴다.
_TAG = re.compile(r"</?[A-Za-z][^<>]*>")
_FOOTNOTE_MARK = re.compile(r"<각주>\s*(\d+)\s*</각주>")


def remove_hidden(text: str) -> str:
    """display:none 요소를 안쪽 요소까지 지운다. 숨긴 요소가 없으면 그대로 돌려준다."""
    if not _HIDDEN_STYLE.search(text):
        return text
    soup = BeautifulSoup(_TEXT_ANGLE.sub("&lt;", text), "html.parser")
    for tag in soup.find_all(style=_HIDDEN_STYLE):
        if not tag.decomposed:
            tag.decompose()
    return soup.decode(formatter="minimal")


def clean_field(value) -> str:
    """상세 칸의 HTML 흔적을 지운다(숨긴 요소는 내용까지)."""
    text = _FOOTNOTE_MARK.sub(r"[주\1]", str(value or ""))
    text = remove_hidden(text)
    text = _BR.sub("\n", text)
    text = html.unescape(_TAG.sub("", text)).replace("\xa0", " ")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def footnote_text(body: dict) -> str:
    """고용보험심사의 각주목록을 '[주1] 내용' 줄로."""
    notes = body.get("각주목록")
    if not isinstance(notes, dict):
        return ""

    def as_list(value):
        return value if isinstance(value, list) else [value] if value else []

    pairs = zip(as_list(notes.get("각주번호")), as_list(notes.get("각주내용")))
    return "\n".join(f"[주{number}] {clean_field(content)}" for number, content in pairs if clean_field(content))


def parse_date(value) -> Optional[str]:
    """'2017.12.4.' · '2019.10.23' · '20080519' → 'YYYY-MM-DD'. 읽을 수 없으면 None."""
    text = str(value or "")
    match = re.match(r"\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})", text) or re.fullmatch(r"\s*(\d{4})(\d{2})(\d{2})\s*", text)
    if not match:
        return None
    year, month, day = (int(x) for x in match.groups())
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def doc_id_for(target: str, seq) -> str:
    """일련번호 체계가 위원회끼리 겹칠 수 있어 대상 이름을 앞에 붙인다."""
    return f"{target}_{seq}"


class EmptyJudgingFields(OpenApiError):
    """범위 판정에 쓰는 칸이 모두 빈 상세 응답(점검·장애이거나 원래 빈 결정). 그 문서의 실패로 보고하고 다음 날 다시 받는다
    1·2회째 연속 빈 응답은 이 예외로 실패 보고하고, 3회째부터는 verdict='empty_source' 로 기록해 건너뛴다(committee_scope 의 EMPTY_* 규칙)."""


def skip_reason(target: str, body: dict) -> Optional[str]:
    """저장하지 않을 이유(노동위 비판정 자료·내용 없음). 저장하면 None. 인권위·개인정보위는 scope_verdict 가 정한다."""
    if target != "nlrc":
        return None
    if clean_field(body.get("자료구분")) in NLRC_NON_DECISION_TYPES:
        return "조정사례"
    if not clean_field(body.get("판정사항")) and not clean_field(body.get("판정요지")):
        return "판정사항·판정요지 없음"
    return None


SUMMARY_DROPPED_KEY = "_summary_dropped"


# 담당부서 칸에 사건번호가 들어왔는지 보는 꼴: (지역) + 연도 4자리 + 사건 부호(한글, 옛 자료는 로마자 `2024BUHAOOO`)
_NLRC_CASE_NUMBER = re.compile(r"(?:[가-힣]{1,4}\s*)?(?:19|20)\d{2}\s*[가-힣A-Z]+")


def nlrc_committee_and_number(department: str, number: str, organization: str = "") -> tuple:
    """노동위원회 (위원회 이름, 가려진 사건번호). 원본이 담당부서와 사건번호를 바꿔 주는 결정이 있어, 칸 이름이 아니라
    값을 보고 고른다. 위원회 이름은 담당부서→사건번호→기관명 순서의 첫 '…노동위원회'('노동위원회'뿐인 값은 어느 위원회인지
    알 수 없어 뺀다). 사건번호는 사건번호 칸이 위원회 이름이 아니면 꼴을 따지지 않고 그대로다. 다만 담당부서만 사건번호
    꼴이거나 사건번호 칸이 위원회 이름이면 담당부서의 사건번호 꼴 값이다. 없으면 빈 문자열이다. 수집기와 정비 도구가 같이 쓴다."""
    committee = next((v for v in (department, number, organization)
                      if v.endswith("노동위원회") and v != "노동위원회"), "")
    kept = "" if number.endswith("위원회") else number
    swapped = _NLRC_CASE_NUMBER.match(department) and not _NLRC_CASE_NUMBER.match(kept)
    masked = department if swapped else kept
    return committee, masked


def nlrc_agency(committee: str, organization: str) -> str:
    """dept_name·부제 앞머리의 기관(서버 내보내기가 dept_name 을 읽는다). 위원회 이름을 모르면 기관명('…위원회')이다."""
    return committee or (organization if organization.endswith("위원회") else "")


def nlrc_sub_title(committee: str, registered: Optional[str], kind: str, result: str) -> str:
    head = f"{committee} {registered} 등록".strip() if registered else committee
    return " · ".join(p for p in (head, kind, result) if p)


def fallback_title(committee: str, seq: str) -> str:
    """제목 칸이 빈 결정의 제목."""
    return f"{committee} 결정 {seq}".strip()


def scoped_fields(target: str, body: dict) -> dict:
    """범위 판정·저장에 쓰는 칸(HTML 흔적·'null' 정리). 저장하지 않는 당사자 조각은 여기서 지운다."""
    field = {key: scope.clean_null(clean_field(value)) for key, value in body.items() if isinstance(value, str)}
    if target == "ppc":
        # 신청인·대표자 머리말: 딱 맞으면 앞부분만 자르고, 아니면 결정요지 전체를 뺀다(뺀 건 SUMMARY_DROPPED_KEY 로 알린다).
        field["결정요지"], dropped = scope.clean_ppc_summary(field.get("결정요지", ""))
        if dropped:
            field[SUMMARY_DROPPED_KEY] = "1"
    elif target == "nhrck":
        field["별지"] = scope.strip_party_lists(field.get("별지", ""))          # 진정인·피해자 명단
    return field


def judging_fields_empty(target: str, field: dict) -> bool:
    if target == "nhrck":
        return scope.nhrck_judging_empty(field.get("사건명", ""), field.get("분류명", ""),
                                         field.get("결정요지", "") or field.get("판단요지", ""),
                                         field.get("주문요지", "") or field.get("주문", ""))
    return scope.ppc_judging_empty(field.get("안건명", ""), field.get("결정요지", ""), field.get("주문", ""),
                                   f"{field.get('이유', '')} {field.get('별지', '')}")


def scope_verdict(target: str, field: dict) -> scope.Verdict:
    """scoped_fields 를 거친 칸으로 3단 판정(keep·review·exclude). 기준은 committee_scope 에 있다."""
    if target == "nhrck":
        return scope.nhrck_verdict(field.get("사건번호", ""), field.get("분류명", ""), field.get("사건명", ""),
                                   field.get("결정요지", "") or field.get("판단요지", ""),
                                   field.get("주문요지", "") or field.get("주문", ""))
    return scope.ppc_verdict(field.get("안건명", ""), field.get("결정요지", ""), field.get("주문", ""),
                             f"{field.get('이유', '')} {field.get('별지', '')}")


def review_info(target: str, field: dict, seq: str) -> dict:
    """검토 대기 기록에 함께 남기는, 검토 목록 표에 쓰는 칸(당사자 이름 칸은 없다)."""
    spec = TARGETS[target]
    return {"title": field.get(spec.title_key, ""), "case_number": field.get("사건번호") or field.get("안건번호", ""),
            "decided_at": parse_date(field.get("의결일자") or field.get("의결연월일")) or "",
            "source_url": spec.public_page.format(seq=seq)}


@dataclass(frozen=True)
class Decision:
    doc_id: str
    title: str
    sub_title: str
    sections: list          # [(섹션 제목, 본문)]
    metadata: dict          # 결정문 고유 칸(출처 칸 제외)
    body_excluded: bool


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def drop_repeated_summaries(sections: list) -> list:
    """결정요지·판단요지가 같은 말을 되풀이하면 짧은 쪽(같으면 판단요지)을 뺀다. 주문은 빼지 않는다."""
    names = [n for n, _ in sections]
    if "결정요지" not in names or "판단요지" not in names:
        return sections
    texts = dict(sections)
    a, b = _squash(texts["결정요지"]), _squash(texts["판단요지"])
    drop = "판단요지" if b in a else "결정요지" if a in b else ""
    return [(n, t) for n, t in sections if n != drop]


def parse_decision(target: str, body: dict, seq: str, field: Optional[dict] = None,
                   reason: Optional[str] = None) -> Decision:
    """상세 응답 본문 하나를 저장 모양으로. 청구인·재해근로자 같은 당사자 칸은 담지 않는다.
    field 는 scoped_fields 결과(이미 계산했으면 다시 계산하지 않는다), reason 은 저장 칸 scope_reason(없으면 판정에서 얻는다)."""
    spec = TARGETS[target]
    if field is None:
        field = scoped_fields(target, body) if spec.scoped else \
            {key: clean_field(value) for key, value in body.items() if isinstance(value, str)}
    sections = []
    for name in spec.sections:
        text = field.get(name, "")
        if name == "이유":
            notes = footnote_text(body)
            if text and notes:
                text = f"{text}\n\n{notes}"
        if text:
            sections.append((name, text))

    committee, masked_number = spec.committee_name, ""
    agency = committee
    if target == "nlrc":
        committee, masked_number = nlrc_committee_and_number(
            field.get("담당부서", ""), field.get("사건번호", ""), field.get("기관명", ""))
        agency = nlrc_agency(committee, field.get("기관명", ""))
    title = field.get(spec.title_key, "") or fallback_title(committee, seq)
    if spec.scoped and not field.get(spec.title_key):
        # 개인정보보호위원회는 안건명이 비어 있는 결정이 있다. 날짜까지 넣어 목록에서 구분되게 한다.
        decided_text = parse_date(field.get("의결일자") or field.get("의결연월일"))
        title = f"{committee} 결정 {seq}" + (f" ({decided_text} 의결)" if decided_text else "")
    metadata = {"committee": committee, "dept_name": agency, "decision_target": target}

    if target == "nlrc":
        registered = parse_date(field.get("등록일"))
        kind, result = field.get("자료구분", ""), field.get("판정결과", "")
        # 노동위 사건번호는 일련번호가 가려져 있다. 사건번호처럼 보이게 지어내거나 부제에 넣지 않는다.
        parts = [nlrc_sub_title(agency, registered, kind, result)]
        metadata.update({"registered_at": registered, "category": kind, "result": result,
                         "masked_case_number": masked_number})
        excluded = prov.is_body_too_short(text for _, text in sections)
    elif spec.scoped:
        sections = drop_repeated_summaries(sections)    # 본문 길이 판정 전에: 되풀이 요약이 길이를 부풀리지 않게
        # 신청인·피해자·피진정인 같은 당사자 칸과 위원 이름·서명 칸은 담지 않는다.
        decided = parse_date(field.get("의결일자") or field.get("의결연월일"))
        number = field.get("사건번호") or field.get("안건번호", "")
        kind = re.sub(r"\s+", "", field.get("결정유형") or field.get("결정", ""))
        category = field.get("분류명", "")
        # 인권위는 소위원회 이름(위원회명)을, 개인정보위는 회의 종류를 같은 칸에 둔다. 기관 이름(committee)은 하나로 고정한다.
        meeting = re.sub(r"\s+", "", field.get("회의종류", "") or field.get("위원회명", "").replace(committee, ""))
        parts = [f"{committee} {number}".strip() + (f", {decided} 의결" if decided else ""), meeting]
        metadata.update({"decided_at": decided, "effective": decided, "case_number": number, "category": category,
                         "decision_type": kind, "meeting_type": meeting,
                         "scope_reason": reason if reason is not None else scope_verdict(target, field).reason})
        # 이유가 거의 없으면(이미지·별지로만 제공) 요약 칸이 길어도 본문이 없는 것으로 본다. 개인정보위는 이유가
        # '별지와 같다.' 한 줄이고 내용이 별지에 있는 결정이 많아 별지까지 센다. 인권위 별지는 관련 법령 목록이라 세지 않는다.
        reason_text = field.get("이유", "")
        if target == "ppc":
            reason_text = f"{scope.PPC_REASON_STUB.sub('', reason_text)} {field.get('별지', '')}"
        excluded = prov.body_length([reason_text]) < MIN_REASON_CHARS or \
            prov.is_body_too_short(text for _, text in sections)
    else:
        decided = parse_date(field.get("의결일자"))
        number = field.get("사건번호", "")
        parts = [f"{committee} {number}".strip() + (f", {decided} 의결" if decided else "")]
        if target == "iaciac":
            category = " > ".join(x for x in (field.get(k, "") for k in ("사건대분류", "사건중분류", "사건소분류")) if x)
        else:
            category = field.get("사건의분류", "")
        metadata.update({"decided_at": decided, "effective": decided, "case_number": number,
                         "category": category, "result": field.get("주문", "")[:200]})
        # 이유가 거의 없으면(이미지로만 제공하는 결정) 다른 칸이 길어도 본문이 없는 것으로 본다.
        excluded = prov.body_length([field.get("이유", "")]) < MIN_REASON_CHARS or \
            prov.is_body_too_short(text for _, text in sections)

    metadata = {k: v for k, v in metadata.items() if v}
    return Decision(doc_id=doc_id_for(target, seq), title=title,
                    sub_title=" · ".join(p for p in parts if p),
                    sections=sections, metadata=metadata, body_excluded=excluded)


_PUBLIC_PAGE_LINK = {
    "iaciac": re.compile(r"iaciacInfoP\.do\?decsnDocDatSeq=\d+(?:&(?:amp;)?\w+=\w+)*"),
    "eiac": re.compile(r"eiacInfoP\.do\?decsnDocDatSeq=\d+(?:&(?:amp;)?\w+=\w+)*"),
}


def parse_public_page(target: str, detail_html: str) -> Optional[str]:
    """상세 HTML 응답 안의 공개 화면 주소. 없으면 None."""
    match = _PUBLIC_PAGE_LINK[target].search(detail_html or "")
    return PUBLIC_BASE + match.group(0).replace("&amp;", "&") if match else None


# ---------------------------------------------------------------------------
# 목록
# ---------------------------------------------------------------------------

def item_url(target: str, seq: str) -> str:
    """목록 항목의 식별 주소(인증값 없음). 저장하는 원문 주소는 공개 화면 주소다."""
    return f"{SERVICE_URL}?target={target}&ID={seq}&type=HTML"


def parse_list_row(target: str, row: dict) -> Optional[dict]:
    seq = str(row.get("결정문일련번호") or "").strip()
    if not seq.isdigit():
        return None
    name = scope.clean_null(clean_field(row.get(TARGETS[target].title_key))) or f"{target}_{seq}"
    return {"name": name, "url": item_url(target, seq), "doc_id": doc_id_for(target, seq),
            "target": target, "seq": seq,
            # 정렬용. nlrc 목록은 등록일, 재심사 목록은 의결일자를 준다.
            "date": parse_date(row.get("의결일자") or row.get("의결일") or row.get("등록일"))}


def skip_store(collection: str) -> ScopeCheckStore:
    scoped = any(spec.scoped and spec.collection == collection for spec in TARGETS.values())
    return ScopeCheckStore(collection, scope.SCOPE_RULE_VERSION if scoped else SKIP_RULE_VERSION)


def collect_items(targets: tuple, *, max_pages: Optional[int] = None, get: Optional[Callable] = None,
                  store: Optional[ScopeCheckStore] = None) -> List[dict]:
    """대상들의 목록을 합쳐 날짜(의결일·등록일) 최신순으로 돌려준다. 날짜가 없으면 뒤로, 같으면 번호가 큰 것부터.

    저장하지 않기로 한 문서는 뺀다.
    """
    get = get or paced_get
    items: dict = {}
    errors = []
    for target in targets:
        def page_error(page, exc, target=target):
            logger.warning("%s 목록 %d쪽 실패: %s", target, page, type(exc).__name__)
            record_failure(f"list-page:{target}:{page}", exc)

        try:
            for row in search(target, row_keys=(target,), max_pages=max_pages, get=get, on_page_error=page_error):
                item = parse_list_row(target, row)
                if item:
                    items.setdefault(item["doc_id"], item)
        except Exception as exc:  # noqa: BLE001 - 대상 하나가 통째로 실패해도 나머지는 모은다
            logger.warning("%s 목록 실패: %s", target, type(exc).__name__)
            record_failure(f"list:{target}", exc)
            errors.append(exc)
    if errors and not items:
        raise errors[0]

    if items:
        store = store or skip_store(TARGETS[targets[0]].collection)
        if TARGETS[targets[0]].scoped:
            # 판정 기록을 못 읽으면 사람 결정(제외)을 모른 채 받게 되므로 이번 실행의 상세 수집을 건너뛰고 실패 1건으로 보고한다.
            try:
                records = store.load_records(items)
            except Exception as exc:  # noqa: BLE001
                logger.error("%s 범위 판정 기록 읽기 실패 — 이번 실행은 상세 수집을 건너뜀: %s", targets, type(exc).__name__)
                record_failure(f"scope-load:{targets[0]}", exc)
                return []
            now = datetime.now(KST)
            skipped = {doc_id for doc_id, rec in records.items() if not rec["in_scope"]}
            # 원본 빈 문서는 마지막 확인 뒤 7일이 지나야 다시 받는다(건너뛰는 동안은 실패로 세지 않음).
            due = {doc_id for doc_id in skipped
                   if records[doc_id]["verdict"] == scope.RECORD_EMPTY_SOURCE and not records[doc_id]["manual"]
                   and not scope.empty_source_skipped(records[doc_id]["verdict"], records[doc_id]["empty_at"], now)}
            empty_skipped = sum(1 for d in skipped - due if records[d]["verdict"] == scope.RECORD_EMPTY_SOURCE)
            if empty_skipped:
                logger.info("%s 원본 빈 문서 %d건(건너뜀, 7일마다 다시 확인)", targets, empty_skipped)
            skipped -= due
            for doc_id, rec in records.items():
                items[doc_id]["manual"] = rec["manual"]
                items[doc_id]["empty"] = {"verdict": rec["verdict"], "empty_count": rec["empty_count"],
                                          "empty_at": rec["empty_at"]}
            for doc_id in items:
                items[doc_id].setdefault("manual", None)
                items[doc_id].setdefault("empty", {"verdict": None, "empty_count": None, "empty_at": None})
            try:
                waiting = store.count_by_verdict(scope.RECORD_REVIEW)
                logger.info("%s 검토 대기 %d건(검토 목록은 주 1회 `committee_review --list` 로 확인)", targets, waiting)
            except Exception as exc:  # noqa: BLE001 - 안내 로그일 뿐이다
                logger.warning("검토 대기 건수 읽기 실패: %s", type(exc).__name__)
        else:
            skipped = {doc_id for doc_id, in_scope in store.load(items).items() if not in_scope}
        if skipped:
            logger.info("저장하지 않기로 한 문서 %d건 건너뜀", len(skipped))
        items = {k: v for k, v in items.items() if k not in skipped}
    return sorted(items.values(), key=lambda it: (it["date"] or "", int(it["seq"])), reverse=True)


# ---------------------------------------------------------------------------
# 상세 · 저장
# ---------------------------------------------------------------------------

_indexed: set = set()
_index_lock = threading.Lock()


def ensure_indexes(collection_name: str) -> None:
    """새 컬렉션은 인덱스가 없어 저장 때마다 전체를 훑는다. 컬렉션마다 한 번만 만든다."""
    from scripts.core.database.mongo_client import get_mongo_db
    with _index_lock:
        if collection_name in _indexed:
            return
        try:
            get_mongo_db()[collection_name].create_index([("doc_id", 1), ("doc_type", 1), ("chunk_seq", 1)])
            _indexed.add(collection_name)
        except Exception as exc:  # noqa: BLE001 - 인덱스가 없어도 저장은 된다(느릴 뿐)
            logger.warning("%s 인덱스 생성 실패: %s", collection_name, type(exc).__name__)


def fetch_public_url(target: str, seq: str, get: Callable) -> str:
    spec = TARGETS[target]
    if spec.public_page:
        return spec.public_page.format(seq=seq)

    def fetch():
        response = get(SERVICE_URL, params={"OC": LAWGO_OC, "target": target, "ID": seq, "type": "HTML"},
                       timeout=30)
        response.raise_for_status()
        return response.text

    url = parse_public_page(target, retry_detail_fetch(fetch))
    if not url:
        raise OpenApiError(f"law.go.kr Open API 상세에 공개 화면 주소가 없음({target})")
    return url


def fetch_detail(target: str, seq: str, get: Callable) -> dict:
    """상세 JSON 의 본문. nlrc·nhrck·ppc 는 본문·범위로 저장하지 않기를 정하므로(기록이 남는다) 정상 응답인지 먼저 본다."""
    data = retry_detail_fetch(lambda: request_json(SERVICE_URL, {"target": target, "ID": seq}, get))
    spec = TARGETS[target]
    if target != "nlrc" and not spec.scoped:
        return next(iter(data.values()))
    root = spec.detail_root
    body = data.get(root)
    if spec.inner_root and isinstance(body, dict):
        body = body.get(spec.inner_root)
        root = f"{root}.{spec.inner_root}"
    if not isinstance(body, dict) or not body:
        raise OpenApiError(f"law.go.kr Open API 상세에 {root} 가 없거나 비어 있음({target})")
    return body


def save_decision(decision: Decision, source_url: str, target: str, now=None) -> bool:
    spec = TARGETS[target]
    ensure_indexes(spec.collection)
    source = prov.provenance(source_id=f"lawgokr-{target}", source_name=spec.source_name,
                             source_url=source_url, method=prov.OPENAPI,
                             query=f"{target}:list", now=now)
    always, insert_only = prov.split_insert_only(source)
    excluded = prov.search_exclusion_meta(decision.body_excluded)
    chunks = [{"title": name, "text": text, "metadata": {"chapter": decision.title}}
              for name, text in decision.sections]
    empty = [k for k in ("committee", "dept_name", "masked_case_number") if k not in decision.metadata]
    if target == "nlrc" and empty:
        # 저장은 $set 만 하므로, 이번에 비게 된 칸에 옛 값(뒤바뀐 값)이 남지 않게 먼저 지운다.
        from scripts.core.database.mongo_client import get_mongo_db
        get_mongo_db()[spec.collection].update_many(
            {"doc_id": decision.doc_id}, {"$unset": {f"metadata.{k}": "" for k in empty}})
    return save_section_chunks(
        spec.collection, decision.doc_id, decision.title, decision.sub_title, always["source_url"], chunks,
        extra_chunk_meta={**decision.metadata, **always, **excluded},
        insert_only_meta=insert_only,
        clear_search_exclusion=not excluded,
    )


def stored_scope_reason(collection: str, doc_id: str) -> Optional[str]:
    """저장한 문서의 metadata.scope_reason(없으면 ''), 저장한 문서가 아니면 None. 읽기만 한다 — 조회 실패는 예외."""
    from scripts.core.database.mongo_client import get_mongo_db
    row = get_mongo_db()[collection].find_one({"doc_id": doc_id}, {"metadata.scope_reason": 1})
    return None if row is None else str((row.get("metadata") or {}).get("scope_reason") or "")


def is_stored(collection: str, doc_id: str) -> bool:
    return stored_scope_reason(collection, doc_id) is not None


def _scoped_outcome(target: str, seq: str, doc_id: str, body: dict, skips, save_to_db: bool, manual=None, empty=None):
    """인권위·개인정보위 상세 하나의 판정 처리. 판정 칸이 빈 응답은 EmptyJudgingFields 로 실패시킨다. 저장할 문서면 (칸, 판정)을, 끝난 결과가 있으면 결과 dict 를 돌려준다."""
    field = scoped_fields(target, body)
    if manual == MANUAL_IN:
        return field, scope.Verdict(scope.KEEP, scope.REASON_MANUAL)
    kept_reason = stored_scope_reason(TARGETS[target].collection, doc_id) if save_to_db else None
    if kept_reason is not None:
        # 이미 저장된 문서의 재수집(save_incomplete)은 판정 없이 채우기만 한다 — 저장된 문서는 다시 판정하지 않고, 기존 scope_reason 도 유지한다.
        return field, scope.Verdict(scope.KEEP, kept_reason)
    empty = empty or {}
    if judging_fields_empty(target, field):
        # 연속 3회째면 원본 빈 문서로 기록해 건너뛴다(재확인에서 여전히 비면 시각만 갱신). 1·2회째는 기존처럼 실패로 둔다.
        count = scope.next_empty_count(empty.get("empty_count"), empty.get("empty_at"), datetime.now(KST))
        confirmed = scope.empty_source_confirmed(count)
        if save_to_db:
            try:
                skips.save_empty(doc_id, scope.RECORD_EMPTY_SOURCE if confirmed else scope.RECORD_EMPTY_PENDING, count)
            except Exception as exc:  # noqa: BLE001 - 횟수를 못 남기면 이번엔 실패로 두고 다음 실행에서 다시 센다
                logger.warning("%s 빈 응답 기록 실패: %s", doc_id, type(exc).__name__)
                confirmed = False
        if confirmed:
            logger.info("%s 원본 빈 문서(연속 %d회 빈 응답) — 건너뜀", doc_id, count)
            return {"doc_id": doc_id, "status": "success", "action": "no_change", "empty_source": True,
                    "empty_new": empty.get("verdict") != scope.RECORD_EMPTY_SOURCE}
        raise EmptyJudgingFields(f"law.go.kr Open API 상세에 범위 판정에 쓰는 칸이 모두 비어 있음({target}, 연속 {count}회)")
    if save_to_db and empty.get("verdict") in (scope.RECORD_EMPTY_PENDING, scope.RECORD_EMPTY_SOURCE):
        skips.clear_empty(doc_id)   # 채워진 응답 — 연속 횟수 초기화
    verdict = scope_verdict(target, field)
    if verdict.verdict == scope.EXCLUDE:
        logger.info("%s 저장하지 않음: 범위 밖", doc_id)
        if save_to_db:
            skips.save_verdict(doc_id, scope.RECORD_EXCLUDED)
        return {"doc_id": doc_id, "status": "success", "action": "no_change"}
    if verdict.verdict == scope.REVIEW:
        logger.info("%s 저장하지 않음: 검토 대기(%s)", doc_id, verdict.reason)
        if save_to_db:
            skips.save_verdict(doc_id, scope.RECORD_REVIEW, reason=verdict.reason, **review_info(target, field, seq))
        return {"doc_id": doc_id, "status": "success", "action": "no_change", "review": True}
    return field, verdict


def scrape_one(item: dict, *, save_to_db: bool = True, get: Optional[Callable] = None,
               store: Optional[ScopeCheckStore] = None) -> dict:
    """목록 항목 하나를 받아 저장한다(동기). crawl.py 결과 모양으로 돌려준다."""
    get = get or paced_get
    target, seq, doc_id = item["target"], item["seq"], item["doc_id"]
    spec = TARGETS[target]
    try:
        skips = store or skip_store(spec.collection)
        # 사람이 정한 결정(검토 도구의 add·reject)은 판 번호와 무관하게 자동 판정보다 앞선다: out 은 상세도 받지 않고 건너뛰고,
        # in 은 판정 없이 저장한다(save_incomplete 재수집이 사람 결정을 덮지 않게).
        # collect_items 가 목록을 거를 때 읽어 둔 사람 결정을 item 에 실어 보낸다(직접 호출이면 여기서 한 번 읽는다).
        manual = (item["manual"] if "manual" in item else skips.manual_verdict(doc_id)) if spec.scoped else None
        if manual == MANUAL_OUT:
            return {"doc_id": doc_id, "status": "success", "action": "no_change"}
        body = fetch_detail(target, seq, get)
        field = verdict = None
        if spec.scoped:
            empty = item["empty"] if "empty" in item else (skips.empty_state(doc_id) if save_to_db else None)
            outcome = _scoped_outcome(target, seq, doc_id, body, skips, save_to_db, manual=manual, empty=empty)
            if isinstance(outcome, dict):
                return outcome
            field, verdict = outcome
        else:
            reason = skip_reason(target, body)
            if reason:
                logger.info("%s 저장하지 않음: %s", doc_id, reason)
                if save_to_db:
                    skips.save({doc_id: False})
                return {"doc_id": doc_id, "status": "success", "action": "no_change"}
        decision = parse_decision(target, body, seq, field=field, reason=verdict.reason if verdict else None)
        if not decision.sections:
            return {"doc_id": doc_id, "status": "failed", "error": "No sections parsed", "title": decision.title}
        if field and field.get(SUMMARY_DROPPED_KEY):
            logger.info("%s 결정요지 머리말이 꼴에 맞지 않아 결정요지 섹션을 뺌", doc_id)
        if save_to_db:
            source_url = fetch_public_url(target, seq, get)
            if not save_decision(decision, source_url, target):
                return {"doc_id": doc_id, "status": "failed", "error": "MongoDB save failed",
                        "title": decision.title}
        return {"doc_id": doc_id, "status": "success", "action": "insert"}
    except Exception as exc:  # noqa: BLE001 - 문서 하나의 실패는 결과로 돌려준다
        logger.error("%s 수집 실패: %s", doc_id, type(exc).__name__)
        error = strip_oc(f"{type(exc).__name__}: {exc}")
        if LAWGO_OC:  # 빈 값을 치환하면 글자 사이마다 *** 가 끼어든다
            error = error.replace(LAWGO_OC, "***")
        return {"doc_id": doc_id, "status": "failed", "error": error}


async def scrape_and_save(url, save_to_db: bool = True, **_ignored) -> dict:
    if not isinstance(url, dict):
        return {"doc_id": None, "status": "failed", "error": "committee scraper needs a list item"}
    return await asyncio.to_thread(scrape_one, url, save_to_db=save_to_db)
