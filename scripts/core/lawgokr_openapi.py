"""국가법령정보 Open API(DRF) 공통 — 목록 검색·상세 조회·소관 법령 기준·범위 판정.

2026-11-15 law.go.kr 화면 개편으로 옛 목록 주소(lsAstSc.do·precAstScListR.do·detcAstScListR.do·
expcAstScListR.do·cgmExpcAstScListR.do)가 목록 대신 새 홈페이지를 돌려줘 5종 목록이 0건이 됐다.
목록은 화면 대신 Open API 로 받는다(행정규칙·행정심판재결례는 이미 Open API).

'고용노동부 소관 분류'는 Open API 에 없으므로 소관 법령 이름으로 범위를 정한다.
- 소관 법령: 고용노동부(1492000) 소관 현행 법령 + 지난 이름(연혁)
- 판례: 참조 법령(JO) 조건으로 법령마다 받아 합친다.
- 헌재결정례·법제처해석례: JO 조건을 받지 않아 법령 이름 검색으로 후보를 받고, 제목(또는 상세의
  심판대상조문·참조조문/질의요지)에 소관 법령 이름이 그대로 나오는 것만 남긴다. 상세를 본 판정은
  `lawgokr_scope_checks` 에 남겨 다음 날 다시 묻지 않는다(법령 목록이 바뀌면 다시 판정).
"""

import concurrent.futures as cf
import hashlib
import logging
import re
import threading
import time
from datetime import datetime, timedelta, timezone
from dataclasses import dataclass
from typing import Callable, Dict, Iterable, Iterator, List, Optional

import requests

from scripts.core.config import LAWGO_OC
from scripts.core.run_report import call_with_retry

logger = logging.getLogger(__name__)
KST = timezone(timedelta(hours=9))

SEARCH_URL = "https://www.law.go.kr/DRF/lawSearch.do"
SERVICE_URL = "https://www.law.go.kr/DRF/lawService.do"
TIMEOUT_SECONDS = 30
PAGE_SIZE = 100
MAX_WORKERS = 4

# 법령 목록은 두 부처 소관을 받지만, 판례·헌재·법제처해석례 범위는 옛 '소관부처 분류'처럼 고용노동부만 본다
# (개인정보 보호법을 넣으면 개인정보보호법위반 형사 판례가 수백 건 섞인다 — 11-15 리허설).
ORG_CODES = (("1492000", "고용노동부"), ("1790365", "개인정보보호위원회"))
SCOPE_ORG_CODES = ("1492000",)
SCOPE_CHECK_COLLECTION = "lawgokr_scope_checks"
MANUAL_IN, MANUAL_OUT = "in", "out"   # 사람이 정한 결정(manual_verdict)


class OpenApiError(RuntimeError):
    """law.go.kr Open API 가 결과 대신 오류·안내를 돌려줌(요약의 원인 분류가 'Open API' 로 잡는다)."""


def request_json(url: str, params: dict, get: Optional[Callable] = None, timeout: float = TIMEOUT_SECONDS) -> dict:
    """Open API 한 번 호출(OC·type=JSON 을 붙인다). 응답 전체 JSON 을 돌려준다.

    결과 대신 안내 문구(문자열)나 HTML 이 오면 OpenApiError — 요약의 원인 분류가 'Open API' 로 잡는다.
    """
    resp = (get or requests.get)(url, params={**params, "OC": LAWGO_OC, "type": "JSON"}, timeout=timeout)
    resp.raise_for_status()
    try:
        data = resp.json()
    except ValueError as exc:
        raise OpenApiError(f"law.go.kr Open API 응답이 JSON 이 아님({params.get('target')})") from exc
    body = next(iter(data.values()), None) if isinstance(data, dict) and data else None
    if not isinstance(body, dict):
        raise OpenApiError(f"law.go.kr Open API 오류 응답({params.get('target')}): {str(body)[:120]}")
    return data


def _get_body(url: str, params: dict, get: Optional[Callable] = None) -> dict:
    return next(iter(request_json(url, params, get).values()))


def _rows(body: dict, row_keys: Iterable[str]) -> list:
    for key in row_keys:
        rows = body.get(key)
        if rows:
            return [rows] if isinstance(rows, dict) else list(rows)
    return []


def _total(body: dict) -> Optional[int]:
    text = str(body.get("totalCnt") or "").replace(",", "").strip()
    return int(text) if text.isdigit() else None


def search(target: str, params: Optional[dict] = None, *, row_keys: Iterable[str] = (),
           max_pages: Optional[int] = None, get: Optional[Callable] = None,
           on_page_error: Optional[Callable[[int, Exception], None]] = None,
           pause_seconds: float = 0.0, should_stop: Optional[Callable[[], bool]] = None,
           attempts: int = 3) -> Iterator[dict]:
    """목록 검색 결과 행을 쪽마다 받아 차례로 내놓는다. 쪽마다 몇 번 더 시도한다.

    첫 쪽을 끝내 못 받으면 예외를 올린다. 2쪽부터는 on_page_error 가 있으면 그 쪽을 알리고 다음 쪽으로 넘어간다
    (없으면 예외). 전체 건수(totalCnt)를 못 읽으면 꽉 찬 쪽이 이어지는 동안 계속 받는다(조용히 1쪽에서 멈추지 않게).
    pause_seconds: 쪽 사이 쉬는 시간(전체 목록을 수백 쪽 도는 행정규칙·행정심판이 서버 부하를 덜려고 쓴다).
    attempts: 쪽마다 시도 횟수(1 이면 다시 시도하지 않는다).
    should_stop: 쪽을 요청하기 전마다 물어 True 면 멈춘다(실패한 쪽이 이어져도 멈춘다).
    """
    keys = tuple(row_keys) or (target, target[:1].upper() + target[1:])
    page, total = 1, None
    while True:
        if should_stop is not None and should_stop():
            return
        query = {"target": target, "display": PAGE_SIZE, "page": page, **(params or {})}
        try:
            body = call_with_retry(lambda: _get_body(SEARCH_URL, query, get), attempts=attempts)
        except Exception as exc:
            if page == 1 or on_page_error is None or total is None:
                raise
            on_page_error(page, exc)
            rows = None
        else:
            rows = _rows(body, keys)
            yield from rows
            if page == 1:
                total = _total(body)
        if max_pages and page >= max_pages:
            return
        if total is not None:
            if page * PAGE_SIZE >= total:
                return
        elif rows is None or len(rows) < PAGE_SIZE:
            return
        if rows is not None and not rows:
            return
        page += 1
        if pause_seconds:
            time.sleep(pause_seconds)


def service(target: str, get: Optional[Callable] = None, **params) -> dict:
    """상세 한 건. 없거나 오류면 OpenApiError(다시 해도 같으므로 네트워크 오류만 다시 시도한다)."""
    return call_with_retry(lambda: _get_body(SERVICE_URL, {"target": target, **params}, get),
                           retry_if=lambda exc: not isinstance(exc, OpenApiError))


# ---------------------------------------------------------------------------
# 소관 법령 기준
# ---------------------------------------------------------------------------

_laws_cache: Dict[str, Dict[str, List[str]]] = {}
_laws_lock = threading.Lock()


def jurisdiction_laws(get: Optional[Callable] = None) -> Dict[str, List[str]]:
    """{"current": 지금 이름, "all": 지금 이름 + 지난 이름}. 판례 JO 검색은 현행 이름, 대조는 모든 이름을 쓴다.

    한 실행에서 판례·헌재·법제처해석례가 함께 쓰므로 같은 날에는 한 번만 받는다(가짜 get 을 넘기면 매번 받는다).
    """
    if get is not None:
        return _fetch_jurisdiction_laws(get)
    day = datetime.now().strftime("%Y%m%d")
    with _laws_lock:
        if day not in _laws_cache:
            _laws_cache.clear()
            _laws_cache[day] = _fetch_jurisdiction_laws(get)
        return _laws_cache[day]


def _fetch_jurisdiction_laws(get: Optional[Callable]) -> Dict[str, List[str]]:
    current, history = set(), set()
    for org in SCOPE_ORG_CODES:
        current |= {r["법령명한글"] for r in search("law", {"org": org}, get=get) if r.get("법령명한글")}
        history |= {r["법령명한글"] for r in search("eflaw", {"org": org, "nw": "1"}, row_keys=("law",), get=get)
                    if r.get("법령명한글")}
    if not current:
        raise OpenApiError("law.go.kr Open API 소관 법령 목록이 비어 있음")
    return {"current": sorted(current), "all": sorted(current | history)}


def names_fingerprint(names: Iterable[str]) -> str:
    return hashlib.sha1("\n".join(sorted(names)).encode("utf-8")).hexdigest()[:16]


class LawNameMatcher:
    """글 안에 소관 법령 이름이 그대로 나오는지. 띄어쓰기 차이(옛 법령명은 붙여 씀)는 무시한다.

    앞 글자가 한글이면 다른 법령 이름의 일부로 본다(경제사회노동위원회법 ≠ 노동위원회법). '구 ○○법'은 받는다.
    """

    def __init__(self, names: Iterable[str]):
        parts = []
        for name in sorted({n for n in names if n}, key=len, reverse=True):
            chars = [re.escape(c) for c in re.sub(r"\s+", "", name)]
            parts.append(r"\s*".join(chars))
        self._pattern = re.compile(r"(?<![가-힣])(?:" + "|".join(parts) + ")") if parts else None

    def cites(self, text: str) -> bool:
        return bool(self._pattern and text and self._pattern.search(text))


# ---------------------------------------------------------------------------
# 범위 판정 기록
# ---------------------------------------------------------------------------

class ScopeCheckStore:
    """상세를 보고 내린 범위 판정을 Mongo 에 남긴다. DB 를 못 쓰면 기록 없이 매번 판정한다."""

    def __init__(self, collection_name: str, fingerprint: str, db=None):
        self.collection_name = collection_name
        self.fingerprint = fingerprint
        self._db = db

    def _coll(self):
        if self._db is None:
            from scripts.core.database.mongo_client import get_mongo_db
            self._db = get_mongo_db()
        return self._db[SCOPE_CHECK_COLLECTION]

    def load_records(self, ids: Iterable[str]) -> Dict[str, dict]:
        """문서별 {"in_scope": 저장 여부(False 면 건너뜀), "manual": 사람 결정('in'·'out'·None)}. 사람이 정한 결정(manual_verdict)은
        판 번호와 무관하게 먼저 따른다. 읽지 못하면 예외를 그대로 낸다."""
        ids = list(ids)
        found = {}
        for start in range(0, len(ids), 1000):
            for doc in self._coll().find({"collection": self.collection_name,
                                          "doc_id": {"$in": ids[start:start + 1000]},
                                          "$or": [{"fingerprint": self.fingerprint},
                                                  {"manual_verdict": {"$exists": True}}]}):
                manual = doc.get("manual_verdict")
                found[doc["doc_id"]] = {"in_scope": manual == MANUAL_IN if manual else bool(doc["in_scope"]),
                                        "manual": manual, "verdict": doc.get("verdict"),
                                        "empty_count": doc.get("empty_count"), "empty_at": doc.get("empty_at")}
        return found

    def load(self, ids: Iterable[str]) -> Dict[str, bool]:
        """문서별 저장 여부. 기록을 못 읽으면 경고하고 빈 결과(다른 수집기는 기록 없이 매번 판정해도 된다)."""
        try:
            return {doc_id: rec["in_scope"] for doc_id, rec in self.load_records(ids).items()}
        except Exception as exc:  # noqa: BLE001 - 기록을 못 읽어도 판정은 할 수 있다
            logger.warning("범위 판정 기록 읽기 실패(전부 다시 판정): %s", type(exc).__name__)
            return {}

    def record(self, doc_id: str) -> dict:
        """문서의 기록 하나(없으면 {}). 읽지 못하면 예외를 그대로 낸다 — 사람 결정을 모른 채 자동 판정으로 덮지 않게."""
        return self._coll().find_one({"collection": self.collection_name, "doc_id": doc_id}) or {}

    def manual_verdict(self, doc_id: str) -> Optional[str]:
        """사람이 정한 결정('in'·'out'), 없으면 None."""
        return self.record(doc_id).get("manual_verdict")

    def save_verdict(self, doc_id: str, verdict: str, **info) -> None:
        """자동 판정 기록(verdict: 'review' 검토 대기 · 'out' 제외). 사람 결정(manual_verdict)은 따로 있어 이 기록이 덮지 못한다(호출하는 쪽이 먼저 확인). 쓰지 못하면 예외를
        그대로 내 그 문서의 실패로 보고한다(다음 실행에서 다시 판정). info 는 검토 목록 표에 쓰는 칸."""
        self._coll().update_one(
            {"collection": self.collection_name, "doc_id": doc_id},
            {"$set": {"in_scope": False, "verdict": verdict, "fingerprint": self.fingerprint,
                      "checked_at": datetime.now(KST).isoformat(), **info},
             "$unset": {"empty_count": "", "empty_at": ""}}, upsert=True)

    def empty_state(self, doc_id: str) -> dict:
        """빈 응답 연속 기록 {"verdict","empty_count","empty_at"}(현재 판 번호 기록만, 없으면 값이 None). 읽지 못하면 예외."""
        rec = self.record(doc_id)
        if rec.get("fingerprint") != self.fingerprint:
            return {"verdict": None, "empty_count": None, "empty_at": None}
        return {"verdict": rec.get("verdict"), "empty_count": rec.get("empty_count"), "empty_at": rec.get("empty_at")}

    def save_empty(self, doc_id: str, verdict: str, count: int) -> None:
        """빈 응답 연속 횟수 기록(verdict: 'empty_pending' 아직 저장 대상 · 'empty_source' 원본 빈 문서로 건너뜀). 쓰지 못하면 예외."""
        now = datetime.now(KST).isoformat()
        self._coll().update_one(
            {"collection": self.collection_name, "doc_id": doc_id},
            {"$set": {"in_scope": verdict == "empty_pending", "verdict": verdict, "empty_count": count,
                      "empty_at": now, "fingerprint": self.fingerprint, "checked_at": now}}, upsert=True)

    def clear_empty(self, doc_id: str) -> None:
        """성공 응답이 와서 빈 응답 기록을 지운다(저장 대상으로 되돌림, 판정은 이어서 다시 기록). 쓰지 못하면 예외."""
        self._coll().update_one(
            {"collection": self.collection_name, "doc_id": doc_id},
            {"$set": {"in_scope": True, "checked_at": datetime.now(KST).isoformat()},
             "$unset": {"verdict": "", "empty_count": "", "empty_at": ""}})

    def save_manual(self, doc_id: str, manual: str, **info) -> None:
        """사람 결정('in' 저장 · 'out' 제외)을 판 번호와 무관한 manual_verdict 에 남긴다. 판 번호를 올려도 유지된다. 쓰지 못하면 예외."""
        now = datetime.now(KST).isoformat()
        self._coll().update_one(
            {"collection": self.collection_name, "doc_id": doc_id},
            {"$set": {"manual_verdict": manual, "manual_at": now, "verdict": manual, "in_scope": manual == MANUAL_IN,
                      "fingerprint": self.fingerprint, "checked_at": now, **info}}, upsert=True)

    def count_by_verdict(self, verdict: str) -> int:
        """find_by_verdict 와 같은 조건의 건수(안내 로그용)."""
        return self._coll().count_documents(self._verdict_query(verdict))

    def _verdict_query(self, verdict: str) -> dict:
        return {"collection": self.collection_name, "verdict": verdict,
                "fingerprint": self.fingerprint,
                "manual_verdict": {"$exists": False}}

    def find_by_verdict(self, verdict: str) -> list:
        """현재 판 번호로 남긴 자동 판정 기록(검토 목록용, 읽기만). 사람 결정이 있는 기록은 뺀다."""
        return list(self._coll().find(self._verdict_query(verdict)))

    def save(self, decisions: Dict[str, bool]) -> None:
        if not decisions:
            return
        try:
            from pymongo import UpdateOne
            now = datetime.now(KST).isoformat()
            self._coll().bulk_write([
                UpdateOne({"collection": self.collection_name, "doc_id": doc_id},
                          {"$set": {"in_scope": in_scope, "fingerprint": self.fingerprint, "checked_at": now}},
                          upsert=True)
                for doc_id, in_scope in decisions.items()], ordered=False)
        except Exception as exc:  # noqa: BLE001 - 기록 실패는 다음 날 다시 판정하면 된다
            logger.warning("범위 판정 기록 저장 실패: %s", type(exc).__name__)


def scoped_candidates(*, target: str, id_key: str, title_key: str, detail_fields: Iterable[str],
                      collection_name: str, laws: Dict[str, List[str]], store: Optional[ScopeCheckStore] = None,
                      get: Optional[Callable] = None, on_failure: Optional[Callable[[str, Exception], None]] = None,
                      max_workers: int = MAX_WORKERS) -> List[dict]:
    """법령 이름 검색(제목·본문)으로 후보를 모으고 소관 법령을 인용하는 것만 돌려준다(헌재결정례·법제처해석례).

    제목에 법령 이름이 있으면 바로 넣고, 없으면 상세의 detail_fields 를 본다(판정은 store 에 남김).
    """
    matcher = LawNameMatcher(laws["all"])
    candidates: Dict[str, dict] = {}

    def collect(name: str, mode: str) -> List[dict]:
        return list(search(target, {"query": name, "search": mode}, get=get))

    jobs = [(name, mode) for name in laws["current"] for mode in ("1", "2")]
    with cf.ThreadPoolExecutor(max_workers) as pool:
        futures = {pool.submit(collect, name, mode): (name, mode) for name, mode in jobs}
        for future in cf.as_completed(futures):
            name, mode = futures[future]
            try:
                for row in future.result():
                    doc_id = str(row.get(id_key) or "")
                    if doc_id:
                        candidates.setdefault(doc_id, row)
            except Exception as exc:  # noqa: BLE001 - 법령 하나 검색 실패는 기록하고 나머지를 모은다
                logger.warning("%s 검색 실패(%s, search=%s): %s", target, name, mode, exc)
                if on_failure:
                    on_failure(f"list-query:{name}", exc)

    kept = {i: r for i, r in candidates.items() if matcher.cites(str(r.get(title_key) or ""))}
    undecided = [i for i in candidates if i not in kept]
    store = store or ScopeCheckStore(collection_name, names_fingerprint(laws["all"]))
    known = store.load(undecided)
    kept.update({i: candidates[i] for i, ok in known.items() if ok})
    to_check = [i for i in undecided if i not in known]

    def judge(doc_id: str) -> Optional[bool]:
        try:
            body = service(target, get=get, ID=doc_id)
        except Exception as exc:  # noqa: BLE001 - 판정 못 한 문서는 기록하지 않고 다음 날 다시 본다
            logger.warning("%s 상세 판정 실패(%s): %s", target, doc_id, exc)
            if on_failure:
                on_failure(f"scope-check:{doc_id}", exc)
            return None
        return matcher.cites(" ".join(str(body.get(f) or "") for f in detail_fields))

    decisions: Dict[str, bool] = {}
    with cf.ThreadPoolExecutor(max_workers) as pool:
        for doc_id, verdict in zip(to_check, pool.map(judge, to_check)):
            if verdict is not None:
                decisions[doc_id] = verdict
                if verdict:
                    kept[doc_id] = candidates[doc_id]
    store.save(decisions)
    logger.info("%s 후보 %d건 → 제목 일치 %d · 기록 %d · 새 판정 %d(통과 %d) → %d건",
                target, len(candidates), len(candidates) - len(undecided), len(known), len(decisions),
                sum(decisions.values()), len(kept))
    return list(kept.values())


@dataclass(frozen=True)
class ScopedTarget:
    """법령 이름으로 범위를 정하는 자료(헌재결정례·법제처해석례)의 Open API 칸과 원문 화면 주소."""
    target: str
    collection: str
    id_key: str
    title_key: str
    detail_fields: tuple
    detail_url: str          # "{seq}" 자리에 일련번호
    name_prefix: str


def collect_scoped_items(spec: ScopedTarget, *, get: Optional[Callable] = None, laws: Optional[dict] = None,
                         store: Optional[ScopeCheckStore] = None,
                         on_failure: Optional[Callable[[str, Exception], None]] = None) -> List[dict]:
    """scoped_candidates 결과를 목록 항목({"name", "url"})으로. 상세 수집은 화면을 읽으므로 원문 주소를 쓴다."""
    laws = laws or jurisdiction_laws(get)
    rows = scoped_candidates(target=spec.target, id_key=spec.id_key, title_key=spec.title_key,
                             detail_fields=spec.detail_fields, collection_name=spec.collection,
                             laws=laws, store=store, get=get, on_failure=on_failure)
    items = []
    for row in rows:
        seq = str(row.get(spec.id_key) or "")
        if seq.isdigit():
            name = re.sub(r'[\\/*?:"<>|]', "", str(row.get(spec.title_key) or "").strip()).strip()
            items.append({"name": name or f"{spec.name_prefix}_{seq}", "url": spec.detail_url.format(seq=seq)})
    return sorted(items, key=lambda it: it["url"])
