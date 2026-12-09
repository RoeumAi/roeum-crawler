"""위원회 결정문 수집 — 노동위원회(nlrc)·산재보험재심사위원회(iaciac)·고용보험심사위원회(eiac) (#61).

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
from typing import Callable, List, Optional

import requests
from bs4 import BeautifulSoup

from scripts.core import provenance as prov
from scripts.core.config import LAWGO_OC
from scripts.core.database.section_chunks import save_section_chunks
from scripts.core.lawgokr_openapi import SERVICE_URL, OpenApiError, ScopeCheckStore, request_json, search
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
    """'2017.12.4.' · '2019.10.23' → 'YYYY-MM-DD'. 읽을 수 없으면 None."""
    match = re.match(r"\s*(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})", str(value or ""))
    if not match:
        return None
    year, month, day = (int(x) for x in match.groups())
    if not (1 <= month <= 12 and 1 <= day <= 31):
        return None
    return f"{year:04d}-{month:02d}-{day:02d}"


def doc_id_for(target: str, seq) -> str:
    """일련번호 체계가 위원회끼리 겹칠 수 있어 대상 이름을 앞에 붙인다."""
    return f"{target}_{seq}"


def skip_reason(target: str, body: dict) -> Optional[str]:
    """저장하지 않을 이유(비판정 자료·내용 없음). 저장하면 None."""
    if target != "nlrc":
        return None
    if clean_field(body.get("자료구분")) in NLRC_NON_DECISION_TYPES:
        return "조정사례"
    if not clean_field(body.get("판정사항")) and not clean_field(body.get("판정요지")):
        return "판정사항·판정요지 없음"
    return None


@dataclass(frozen=True)
class Decision:
    doc_id: str
    title: str
    sub_title: str
    sections: list          # [(섹션 제목, 본문)]
    metadata: dict          # 결정문 고유 칸(출처 칸 제외)
    body_excluded: bool


def parse_decision(target: str, body: dict, seq: str) -> Decision:
    """상세 응답 본문 하나를 저장 모양으로. 청구인·재해근로자 같은 당사자 칸은 담지 않는다."""
    spec = TARGETS[target]
    field = {key: clean_field(value) for key, value in body.items() if isinstance(value, str)}
    sections = []
    for name in spec.sections:
        text = field.get(name, "")
        if name == "이유":
            notes = footnote_text(body)
            if text and notes:
                text = f"{text}\n\n{notes}"
        if text:
            sections.append((name, text))

    committee = spec.committee_name or field.get("담당부서", "") or field.get("기관명", "")
    title = field.get(spec.title_key, "") or f"{committee} 결정 {seq}".strip()
    metadata = {"committee": committee, "dept_name": committee, "decision_target": target}

    if target == "nlrc":
        registered = parse_date(field.get("등록일"))
        kind, result = field.get("자료구분", ""), field.get("판정결과", "")
        # 노동위 사건번호는 일련번호가 가려져 있다. 사건번호처럼 보이게 지어내거나 부제에 넣지 않는다.
        parts = [f"{committee} {registered} 등록" if registered else committee, kind, result]
        metadata.update({"registered_at": registered, "category": kind, "result": result,
                         "masked_case_number": field.get("사건번호", "")})
        excluded = prov.is_body_too_short(text for _, text in sections)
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
    name = clean_field(row.get(TARGETS[target].title_key)) or f"{target}_{seq}"
    return {"name": name, "url": item_url(target, seq), "doc_id": doc_id_for(target, seq),
            "target": target, "seq": seq,
            # 정렬용. nlrc 목록은 등록일, 재심사 목록은 의결일자를 준다.
            "date": parse_date(row.get("의결일자") or row.get("등록일"))}


def skip_store(collection: str) -> ScopeCheckStore:
    return ScopeCheckStore(collection, SKIP_RULE_VERSION)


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
    """상세 JSON 의 본문. nlrc 는 본문이 비었는지로 저장하지 않기를 정하므로(기록이 남는다) 정상 응답인지 먼저 본다."""
    data = retry_detail_fetch(lambda: request_json(SERVICE_URL, {"target": target, "ID": seq}, get))
    if target != "nlrc":
        return next(iter(data.values()))
    root = TARGETS[target].detail_root
    body = data.get(root)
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
    return save_section_chunks(
        spec.collection, decision.doc_id, decision.title, decision.sub_title, always["source_url"], chunks,
        extra_chunk_meta={**decision.metadata, **always, **excluded},
        insert_only_meta=insert_only,
        clear_search_exclusion=not excluded,
    )


def scrape_one(item: dict, *, save_to_db: bool = True, get: Optional[Callable] = None,
               store: Optional[ScopeCheckStore] = None) -> dict:
    """목록 항목 하나를 받아 저장한다(동기). crawl.py 결과 모양으로 돌려준다."""
    get = get or paced_get
    target, seq, doc_id = item["target"], item["seq"], item["doc_id"]
    spec = TARGETS[target]
    try:
        body = fetch_detail(target, seq, get)
        reason = skip_reason(target, body)
        if reason:
            logger.info("%s 저장하지 않음: %s", doc_id, reason)
            if save_to_db:
                (store or skip_store(spec.collection)).save({doc_id: False})
            return {"doc_id": doc_id, "status": "success", "action": "no_change"}
        decision = parse_decision(target, body, seq)
        if not decision.sections:
            return {"doc_id": doc_id, "status": "failed", "error": "No sections parsed", "title": decision.title}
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
