"""data.go.kr 3종의 받기 → 비교 → 저장. 미리 보기(apply=False)는 DB 를 읽기만 한다.

날짜·변경분 조회가 없어 전체를 다시 받아 (열쇠, 해시)로 비교한다. 사라진 행은 지우지 않는다.
"""
import hashlib
import logging
import time
from collections import Counter
from datetime import datetime

from scripts.core.provenance import KST, is_body_too_short
from scripts.datagokr import client, records, store, supersede

logger = logging.getLogger(__name__)

SHRINK_TOLERANCE = 0.99
SCREENED_PAUSE_SECONDS = 1.0
RULINGS_COMPARE_RESERVE_SECONDS = 120  # 판결문만: 다 받은 뒤 비교(전체 집계·조회) 단계 몫


class SyncFailed(Exception):
    """아무것도 바꾸지 않고 실패로 보고해야 하는 상황."""


def _result(dataset: str) -> dict:
    return {"dataset": dataset, "total": 0, "received": 0, "new": 0, "update": 0, "unchanged": 0,
            "saved": 0, "failed": 0, "deferred": 0, "short": 0, "superseded": 0, "complete": False,
            "skipped": Counter()}


def check_total(total: int, previous: int) -> None:
    if total == 0:
        raise SyncFailed("totalCount 0")
    if total < previous * SHRINK_TOLERANCE:
        raise SyncFailed(f"totalCount 가 줄었습니다({previous} → {total})")


def time_short(deadline, clock, reserve: float = 0) -> bool:
    """남은 시간이 쪽 하나를 받는 최악 시간(+ 뒤 단계 몫 reserve)보다 적으면 참."""
    return deadline is not None and clock() + client.PAGE_WORST_SECONDS + reserve > deadline


def _pages(dataset: str, result: dict, previous: int, fetch, rows: int, deadline=None, clock=time.monotonic,
           reserve: float = 0):
    page = 1
    while True:
        if time_short(deadline, clock, reserve):
            # 실패가 아니다. 그날은 여기서 멈추고 다음 실행이 1쪽부터 다시 받는다.
            result["paused"] = True
            return
        total, items = fetch(dataset, page, rows)
        if page == 1:
            check_total(total, previous)
            result["total"] = total
        result["received"] += len(items)
        if items:
            yield items
        if not items or page * rows >= result["total"]:
            return
        page += 1


class _Writer:
    """저장 건수 상한·시간 예산을 지키며 저장한다."""

    def __init__(self, dataset, result, apply, limit, deadline, save, clock):
        self.dataset, self.result, self.apply = dataset, result, apply
        self.limit, self.deadline, self.save, self.clock = limit, deadline, save, clock

    def write(self, document: dict, kind: str) -> None:
        self.result[kind] += 1
        if not self.apply:
            return
        if (self.limit is not None and self.result["saved"] + self.result["failed"] >= self.limit) or (
                self.deadline is not None and self.clock() > self.deadline):
            self.result["deferred"] += 1
            return
        try:
            ok = self.save(self.dataset, document)
        except Exception as exc:  # noqa: BLE001 - 문서 하나의 실패는 세고 계속한다
            logger.error("%s 저장 실패: %s", document["doc_id"], type(exc).__name__)
            ok = False
        self.result["saved" if ok else "failed"] += 1


def _finish(collection, query: dict, result: dict, apply: bool) -> None:
    """끝까지 받고 남김없이 저장했을 때만 totalCount 를 남긴다(증분의 기준)."""
    result["complete"] = result["received"] == result["total"] and not result.get("paused")
    if result.get("paused"):
        logger.warning("%s: 시간 부족으로 %d/%d건까지 받고 멈춤(다음 실행에서 1쪽부터)", result["dataset"],
                       result["received"], result["total"])
    elif not result["complete"]:
        result["failed"] += 1
        logger.warning("%s: 받은 행 %d ≠ totalCount %d", result["dataset"], result["received"], result["total"])
    if apply and result["complete"] and not result["failed"] and not result["deferred"]:
        collection.update_many(query, {"$set": {"metadata.source_total": result["total"]}})


def sync_simple(db, dataset: str, config, *, apply: bool = False, limit=None, deadline=None,
                fetch=client.fetch_page, save=store.save_document, clock=time.monotonic) -> dict:
    """질병판정서·심사결정서. 열쇠는 accnum(고유)이라 쪽마다 바로 저장한다."""
    result = _result(dataset)
    collection = db[store.COLLECTION[dataset]]
    existing = store.existing_hashes(collection)
    writer = _Writer(dataset, result, apply, limit, deadline, save, clock)
    seen = set()
    for items in _pages(dataset, result, store.previous_total(collection), fetch, client.PAGE_ROWS,
                   deadline, clock):
        for item in items:
            number = records.clean_case_number(item.get("accnum", ""))
            if not number:
                result["skipped"]["unparsed"] += 1
            elif number in seen:
                result["skipped"]["dup_key"] += 1
            elif len(records.compact(item.get("noncontent", ""))) < config.min_body_chars:
                result["skipped"]["no_body"] += 1
            else:
                seen.add(number)
                document = store.build_document(dataset, item, config)
                old = existing.get(document["doc_id"])
                if old is None:
                    writer.write(document, "new")
                elif not old[1]:
                    result["skipped"]["disabled"] += 1
                elif old[0] != document["hash"] or old[2]:
                    writer.write(document, "update")
                else:
                    result["unchanged"] += 1
    _finish(collection, {}, result, apply)
    return result


def existing_case_keys(db) -> tuple[dict, dict]:
    """(data.go.kr 가 넣지 않은 `case` 의 {(법원, 번호): doc_id}, {번호: 법원 집합}). 꺼진 행도 '있음'으로 본다.

    `case` 는 문서 하나가 여러 행이라, 문서 단위로 묶어 부제만 받는다.
    """
    keys, courts = {}, {}
    pipeline = [{"$group": {"_id": "$doc_id", "sub_titles": {"$addToSet": "$sub_title"}}}]
    for row in db["case"].aggregate(pipeline, allowDiskUse=True):
        doc_id = row["_id"]
        if str(doc_id).startswith("comwel-"):
            continue
        for sub_title in row.get("sub_titles") or []:
            for key in records.keys_from_subtitle(sub_title or ""):
                keys.setdefault(key, doc_id)
                courts.setdefault(key[1], {})[key[0]] = doc_id
    return keys, courts


def fetch_case_subtitle(doc_id: str, get=None) -> str:
    import requests
    from bs4 import BeautifulSoup
    from scripts.core.lawgokr_markup import subtitle_text
    response = (get or requests.get)(f"https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={doc_id}",
                                     timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    return subtitle_text(BeautifulSoup(response.text, "html.parser")).strip().strip("[]")


def rejected_case_keys(db, *, persist: bool = False, deadline=None, clock=time.monotonic,
                       subtitle=fetch_case_subtitle, sleep=time.sleep) -> set:
    """사람이 '넣지 않음'으로 닫은 판례의 (법원, 번호).

    기록에 번호가 없어 처음 한 번만 법제처 부제를 읽어 `case_keys` 에 남기고(persist), 다음부터는 저장된 값만 쓴다.
    읽지 못한 건은 그 건만 건너뛰고 다음 실행에서 다시 읽는다. 실행 시한(deadline)이 지나면 더 읽지 않는다.
    """
    keys, fetched, missed = set(), 0, 0
    collection = db["case_screened_out"]
    for row in collection.find({"manual_verdict": "out"}, {"doc_id": 1, "case_keys": 1}):
        stored = row.get("case_keys")
        if stored is not None:
            keys.update((court, number) for court, number in stored)
            continue
        if deadline is not None and clock() > deadline:
            missed += 1
            continue
        if fetched:
            sleep(SCREENED_PAUSE_SECONDS)
        fetched += 1
        try:
            text = subtitle(str(row["doc_id"]))
            if not text:
                raise ValueError("부제 없음")
            found = records.keys_from_subtitle(text)
            if persist:
                collection.update_one({"doc_id": row["doc_id"]}, {"$set": {"case_keys": [list(k) for k in found]}})
        except Exception as exc:  # noqa: BLE001 - 그 건만 건너뛴다
            logger.warning("제외 판례 %s 번호 확인 실패: %s", row.get("doc_id"), type(exc).__name__)
            missed += 1
            continue
        keys.update(found)
    if missed:
        logger.warning("제외 판례 %d건은 번호를 확인하지 못해 이번 비교에서 빠졌습니다", missed)
    return keys


def _has_body(db, doc_id: str) -> bool:
    """보충 문서를 대신할 만큼 본문이 저장된 판례인지(켜진 행, 일부 저장 아님, 500자 이상)."""
    rows = list(db["case"].find({"doc_id": doc_id, "metadata.is_active": {"$ne": False}},
                                {"content": 1, "doc_type": 1, "metadata": 1}))
    if not rows or any((r.get("metadata") or {}).get("save_incomplete") for r in rows):
        return False
    return not is_body_too_short(
        r.get("content") or "" for r in rows
        if r.get("doc_type") not in records.NON_BODY_SECTIONS and not (r.get("metadata") or {}).get("is_metadata_only"))


def _same_body(db, doc_id: str, body: str) -> bool:
    """법원 표기만 다른 같은 사건인지: 저쪽 본문 가운데 토막들이 우리 본문에 그대로 있는지."""
    ours = records.compact("".join(records.mask_personal(r.get("content") or "")
                                   for r in db["case"].find({"doc_id": doc_id}, {"content": 1})))
    theirs = records.compact(body)
    if not ours or len(theirs) < 200:
        return bool(theirs) and theirs in ours
    starts = (len(theirs) // 4, len(theirs) // 2, len(theirs) * 3 // 4 - 60)
    return sum(theirs[max(s, 0):max(s, 0) + 60] in ours for s in starts) >= 2


def pick_rulings(pages, config, result) -> tuple[dict, set]:
    """저쪽 안의 중복 정리: ({doc_id: (열쇠들, 항목)}, 본 doc_id 전부). 같은 열쇠는 긴 본문, 같은 본문은 하나."""
    best, seen = {}, set()
    for items in pages:
        for item in items:
            court = records.court_base(item.get("courtname", ""))
            numbers = records.case_numbers(item.get("accnum", ""))
            if not court or not numbers:
                result["skipped"]["unparsed"] += 1
                continue
            doc_id = records.ruling_doc_id(court, records.primary_number(numbers))
            seen.add(doc_id)
            body = records.compact(item.get("noncontent", ""))
            if len(body) < config.min_body_chars:
                result["skipped"]["no_body"] += 1
                continue
            old = best.get(doc_id)
            if old:
                result["skipped"]["dup_key"] += 1
                if (len(body), body) <= (len(old[2]), old[2]):
                    continue
            best[doc_id] = ([(court, n) for n in numbers], item, body)
    return {doc_id: (keys, item) for doc_id, (keys, item, _) in best.items()}, seen


def sync_rulings(db, config, *, apply: bool = False, limit=None, deadline=None,
                 fetch=client.fetch_page, save=store.save_document, clock=time.monotonic,
                 rejected=rejected_case_keys) -> dict:
    result = _result("rulings")
    collection = db["case"]
    ours = {"metadata.source_id": store.SOURCE_ID["rulings"]}
    previous = store.previous_total(collection, ours)
    picked, seen = pick_rulings(
        _pages("rulings", result, previous, fetch, client.PAGE_ROWS, deadline, clock,
                reserve=RULINGS_COMPARE_RESERVE_SECONDS), config, result)
    if result.get("paused"):
        return result  # 일부만 받은 목록으로는 비교·저장하지 않는다
    if deadline is not None and clock() + RULINGS_COMPARE_RESERVE_SECONDS > deadline:
        result["paused"] = True  # 비교 단계가 기한을 넘길 수 있다. 저장 없이 그날은 멈춘다
        return result
    keys, courts = existing_case_keys(db)
    existing = store.existing_hashes(collection, ours)
    writer = _Writer("rulings", result, apply, limit, deadline, save, clock)

    bodies = {}
    candidates = []
    # 우리가 이미 넣은 열쇠를 먼저 봐야 본문이 같은 다른 번호가 새 문서가 되지 않는다.
    for doc_id in sorted(picked, key=lambda d: (d not in existing, d)):
        item_keys, item = picked[doc_id]
        overlap = next((keys[k] for k in item_keys if k in keys), None)
        if overlap is not None:
            # 같은 사건이 판례로 들어와 있는데 보충 문서가 켜져 있으면(저장 뒤 끄기 실패 등) 여기서 끈다.
            if existing.get(doc_id, (None, False))[1] and _has_body(db, overlap):
                result["superseded"] += 1
                if apply:
                    supersede.disable(db, [doc_id], overlap)
            result["skipped"]["in_case"] += 1
            continue
        digest = hashlib.sha1(records.compact(item.get("noncontent", "")).encode("utf-8")).hexdigest()
        if digest in bodies:
            result["skipped"]["dup_body"] += 1
            continue
        bodies[digest] = doc_id
        if doc_id not in existing and any(
                _same_body(db, other, records.mask_personal(item.get("noncontent", "")))
                for _, number in item_keys for other in courts.get(number, {}).values()):
            result["skipped"]["other_court_same_body"] += 1
            continue
        short = records.is_short_ruling(item.get("noncontent", ""), config.short_chars)
        result["short"] += short
        candidates.append((doc_id, item_keys, item, short))

    blocked = set()
    if any(c[0] not in existing for c in candidates):
        blocked = rejected(db, persist=apply, deadline=deadline, clock=clock)
    for doc_id, item_keys, item, short in candidates:
        if doc_id not in existing and any(k in blocked for k in item_keys):
            result["skipped"]["screened_out"] += 1
            continue
        document = store.build_document("rulings", item, config, short=short)
        old = existing.get(doc_id)
        if old is None:
            writer.write(document, "new")
        elif not old[1]:
            result["skipped"]["disabled"] += 1
        elif old[0] != document["hash"] or old[2]:
            writer.write(document, "update")
        else:
            result["unchanged"] += 1

    _finish(collection, ours, result, apply)
    if apply and result["complete"]:
        _mark_missing(collection, existing, seen)
    return result


def _mark_missing(collection, existing: dict, seen: set) -> None:
    """저쪽에서 사라진 문서는 지우지 않고 처음 못 본 날만 남긴다. 다시 보이면 지운다."""
    gone = [doc_id for doc_id, state in existing.items() if state[1] and doc_id not in seen]
    back = [doc_id for doc_id in existing if doc_id in seen]
    if gone:
        collection.update_many({"doc_id": {"$in": gone}, "metadata.missing_since": {"$exists": False}},
                               {"$set": {"metadata.missing_since": datetime.now(KST).isoformat(timespec="seconds")}})
    if back:
        collection.update_many({"doc_id": {"$in": back}, "metadata.missing_since": {"$exists": True}},
                               {"$unset": {"metadata.missing_since": ""}})
