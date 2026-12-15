"""data.go.kr 3종의 받기 → 비교 → 저장. 미리 보기(apply=False)는 DB 를 읽기만 한다.

날짜·변경분 조회가 없어 전체를 다시 받아 (열쇠, 해시)로 비교한다. 사라진 행은 지우지 않는다.
"""
import hashlib
import logging
import time
from collections import Counter
from datetime import datetime

from scripts.core.provenance import KST
from scripts.datagokr import client, records, store

logger = logging.getLogger(__name__)

SHRINK_TOLERANCE = 0.99
SCREENED_PAUSE_SECONDS = 1.0


class SyncFailed(Exception):
    """아무것도 바꾸지 않고 실패로 보고해야 하는 상황."""


def _result(dataset: str) -> dict:
    return {"dataset": dataset, "total": 0, "received": 0, "new": 0, "update": 0, "unchanged": 0,
            "saved": 0, "failed": 0, "deferred": 0, "complete": False, "skipped": Counter()}


def check_total(total: int, previous: int) -> None:
    if total == 0:
        raise SyncFailed("totalCount 0")
    if total < previous * SHRINK_TOLERANCE:
        raise SyncFailed(f"totalCount 가 줄었습니다({previous} → {total})")


def _pages(dataset: str, result: dict, previous: int, fetch, rows: int):
    page = 1
    while True:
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
    result["complete"] = result["received"] == result["total"]
    if not result["complete"]:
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
    for items in _pages(dataset, result, store.previous_total(collection), fetch, client.PAGE_ROWS):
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
    """(data.go.kr 가 넣지 않은 `case` 의 {(법원, 번호): doc_id}, {번호: 법원 집합}). 꺼진 행도 '있음'으로 본다."""
    keys, courts = {}, {}
    for row in db["case"].find({}, {"doc_id": 1, "sub_title": 1}):
        if str(row.get("doc_id", "")).startswith("comwel-"):
            continue
        for key in records.keys_from_subtitle(row.get("sub_title") or ""):
            keys.setdefault(key, row["doc_id"])
            courts.setdefault(key[1], {})[key[0]] = row["doc_id"]
    return keys, courts


def fetch_case_subtitle(doc_id: str, get=None) -> str:
    import requests
    from bs4 import BeautifulSoup
    from scripts.core.lawgokr_markup import subtitle_text
    response = (get or requests.get)(f"https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={doc_id}",
                                     timeout=30, headers={"User-Agent": "Mozilla/5.0"})
    response.raise_for_status()
    return subtitle_text(BeautifulSoup(response.text, "html.parser")).strip().strip("[]")


def rejected_case_keys(db, subtitle=fetch_case_subtitle, sleep=time.sleep) -> set:
    """사람이 '넣지 않음'으로 닫은 판례의 (법원, 번호). 기록에 번호가 없어 법제처 부제를 읽는다."""
    keys = set()
    for row in db["case_screened_out"].find({"manual_verdict": "out"}, {"doc_id": 1}):
        try:
            found = records.keys_from_subtitle(subtitle(str(row["doc_id"])))
        except Exception as exc:  # noqa: BLE001
            raise SyncFailed(f"제외 판례 {row['doc_id']} 번호 확인 실패: {type(exc).__name__}") from None
        keys.update(found)
        sleep(SCREENED_PAUSE_SECONDS)
    return keys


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
            doc_id = records.ruling_doc_id(court, numbers[0])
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


def sync_rulings(db, config, *, apply: bool = False, limit=None, deadline=None, include_short=None,
                 fetch=client.fetch_page, save=store.save_document, clock=time.monotonic,
                 rejected=rejected_case_keys) -> dict:
    result = _result("rulings")
    include_short = config.include_short if include_short is None else include_short
    collection = db["case"]
    ours = {"metadata.source_id": store.SOURCE_ID["rulings"]}
    previous = store.previous_total(collection, ours)
    picked, seen = pick_rulings(_pages("rulings", result, previous, fetch, client.PAGE_ROWS), config, result)
    keys, courts = existing_case_keys(db)
    existing = store.existing_hashes(collection, ours)
    writer = _Writer("rulings", result, apply, limit, deadline, save, clock)

    bodies = {}
    candidates = []
    # 우리가 이미 넣은 열쇠를 먼저 봐야 본문이 같은 다른 번호가 새 문서가 되지 않는다.
    for doc_id in sorted(picked, key=lambda d: (d not in existing, d)):
        item_keys, item = picked[doc_id]
        if any(k in keys for k in item_keys):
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
        body = item.get("noncontent", "")
        boilerplate = records.is_boilerplate_dismissal(body)
        short = boilerplate or len(records.compact(body)) < config.short_chars
        if short and not include_short and doc_id not in existing:
            result["skipped"]["boilerplate" if boilerplate else "short"] += 1
            continue
        candidates.append((doc_id, item_keys, item, short))

    blocked = rejected(db) if any(c[0] not in existing for c in candidates) else set()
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
