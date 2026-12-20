"""data.go.kr 3종의 받기 → 비교 → 저장. 미리 보기(apply=False)는 DB 를 읽기만 한다.

날짜·변경분 조회가 없어 전체를 다시 받아 (열쇠, 해시)로 비교한다. 사라진 행은 지우지 않는다.
"""
import hashlib
import logging
import time
from collections import Counter
from datetime import datetime

from scripts.core.provenance import KST, is_body_too_short
from scripts.datagokr import client, records, state, store, supersede

logger = logging.getLogger(__name__)

SHRINK_TOLERANCE = 0.99
SCREENED_PAUSE_SECONDS = 1.0
PROCESS_MARGIN_SECONDS = 120  # 쪽 받기 뒤 처리(집계·비교·마무리)에 남겨 둘 시간
PAGE_PROCESS_SECONDS = 60  # 판결문 쪽 하나를 받은 뒤 비교·저장하는 데 잡는 추정 시간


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


def time_short(deadline, clock) -> bool:
    """남은 시간이 쪽 하나를 받는 최악 시간보다 적으면 참."""
    return deadline is not None and clock() + client.PAGE_WORST_SECONDS > deadline


def bounded(fetch, deadline, clock=time.monotonic):
    """실제 호출(client.fetch_page)이면 재시도 직전에 남은 시간을 보게 한다. 가짜 호출은 그대로 쓴다."""
    if deadline is None or fetch is not client.fetch_page:
        return fetch
    return lambda dataset, page, rows: client.fetch_page(dataset, page, rows, give_up_at=deadline, clock=clock,
                                                         retry_margin=PROCESS_MARGIN_SECONDS)

def batch_pages(deadline, clock=time.monotonic) -> int | None:
    """판결문 한 번에 받을 쪽 수: 남은 시간 / (쪽 최악 시간 + 쪽당 처리 추정). 최소 1쪽."""
    if deadline is None:
        return None
    return max(1, int((deadline - clock()) // (client.PAGE_WORST_SECONDS + PAGE_PROCESS_SECONDS)))

def _pages(dataset: str, result: dict, previous: int, fetch, rows: int, deadline=None, clock=time.monotonic,
           start_page: int = 1, margin: float = 0, max_pages: int | None = None):
    """start_page 부터 받는다. 받기 기한은 단계 기한 − margin(받은 뒤 처리 여유)."""
    page = start_page
    fetch_deadline = None if deadline is None else deadline - margin
    fetch = bounded(fetch, deadline, clock)
    while True:
        if time_short(fetch_deadline, clock) or (max_pages is not None and page - start_page >= max_pages):
            result["paused"] = True
            return
        try:
            total, items = fetch(dataset, page, rows)
        except client.OutOfTime:
            result["paused"] = True  # 재시도할 시간이 없다: 다음 실행에서 이어서
            return
        check_total(total, previous)
        result["total"] = total
        result["received"] += len(items)
        result["last_page"] = page
        result["reached_end"] = page * rows >= total
        if items:
            yield items
        if not items or result["reached_end"]:
            return
        page += 1

class _Writer:
    """저장 건수 상한·시간 예산을 지키며 저장한다."""

    def __init__(self, dataset, result, apply, limit, deadline, save, clock):
        self.dataset, self.result, self.apply = dataset, result, apply
        self.limit, self.deadline, self.save, self.clock = limit, deadline, save, clock
        self.dirty = set()  # 저장하지 못했거나 미룬 doc_id

    def write(self, document: dict, kind: str) -> None:
        self.result[kind] += 1
        if not self.apply:
            return
        if (self.limit is not None and self.result["saved"] + self.result["failed"] >= self.limit) or (
                self.deadline is not None and self.clock() > self.deadline):
            self.result["deferred"] += 1
            self.dirty.add(document["doc_id"])
            return
        try:
            ok = self.save(self.dataset, document)
        except Exception as exc:  # noqa: BLE001 - 문서 하나의 실패는 세고 계속한다
            logger.error("%s 저장 실패: %s", document["doc_id"], type(exc).__name__)
            ok = False
        self.result["saved" if ok else "failed"] += 1
        if not ok:
            self.dirty.add(document["doc_id"])


def _finish(collection, query: dict, result: dict, apply: bool, cycle_done: bool | None = None) -> None:
    """끝까지 받고 남김없이 저장했을 때만 totalCount 를 남긴다(증분의 기준).

    cycle_done 이 주어지면(이어받기) 1쪽부터 시작한 한 바퀴가 끝났는지로 판단한다.
    """
    if cycle_done is None:
        result["complete"] = result["received"] == result["total"] and not result.get("paused")
    else:
        result["complete"] = cycle_done
    if result.get("paused"):
        logger.info("%s: 시간 부족으로 %d/%d건까지 받고 멈춤(다음 실행에서 이어서)", result["dataset"],
                    result["received"], result["total"])
    elif not result["complete"] and cycle_done is None:
        result["failed"] += 1
        logger.warning("%s: 받은 행 %d ≠ totalCount %d", result["dataset"], result["received"], result["total"])
    if apply and result["complete"] and not result["failed"] and not result["deferred"]:
        collection.update_many(query, {"$set": {"metadata.source_total": result["total"]}})

def _short_end(result: dict) -> None:
    """목록이 totalCount 에 못 미치는데 빈 쪽이 왔다: 실패."""
    result["failed"] += 1
    logger.warning("%s: %d쪽이 비었는데 받은 행이 totalCount %d 에 못 미칩니다", result["dataset"],
                   result.get("last_page", 0), result["total"])

def sync_simple(db, dataset: str, config, *, apply: bool = False, limit=None, deadline=None,
                fetch=client.fetch_page, save=store.save_document, clock=time.monotonic,
                resume: bool = False, margin: float = 0) -> dict:
    """질병판정서·심사결정서. 열쇠는 accnum(고유)이라 쪽마다 바로 저장한다.

    resume(일일 증분)이면 상태 문서의 커서 쪽부터 받고, 쪽을 저장까지 끝낸 뒤에만 커서를 올린다.
    한 바퀴(1쪽~마지막 쪽)가 끝났을 때만 source_total 을 남긴다.
    """
    result = _result(dataset)
    collection = db[store.COLLECTION[dataset]]
    existing = store.existing_hashes(collection)
    writer = _Writer(dataset, result, apply, limit, deadline, save, clock)
    cursor = state.load(db, dataset) if resume else None
    start = cursor["cursor_page"] if resume else 1
    cycle_done = None
    seen = set()
    for items in _pages(dataset, result, store.previous_total(collection), fetch, client.PAGE_ROWS,
                        deadline, clock, start_page=start, margin=margin):
        if resume and apply and start == 1:
            state.begin_cycle(db, dataset, cursor, result["total"])
        before = (result["failed"], result["deferred"])
        if resume:
            seen = set()  # 같은 원본 안 중복 정리는 이어받기에서만 받은 쪽 안으로 한정한다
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
        if resume:
            if (result["failed"], result["deferred"]) != before:
                cycle_done = False
                break  # 이 쪽은 다음 실행에서 다시(저장한 건 해시로 건너뛴다)
            if result["reached_end"]:
                cycle_done = True
            elif apply:
                state.advance(db, dataset, result["last_page"] + 1, received=len(items))
    if resume and cycle_done is None and not result.get("paused"):
        if result.get("reached_end") and not result["failed"] and not result["deferred"]:
            cycle_done = True  # 커서 쪽이 새 마지막 쪽 뒤라 빈 쪽이 왔다
        elif not result.get("reached_end"):
            _short_end(result)  # 빈 쪽이 와서 멈춤
    if resume and cycle_done and not _cycle_verified(db, dataset, cursor, result, apply):
        cycle_done = False
    _finish(collection, {}, result, apply, bool(cycle_done) if resume else None)
    if resume and apply and result["complete"] and not result["failed"] and not result["deferred"]:
        state.reset(db, dataset)
    return result


def _cycle_verified(db, dataset: str, cursor: dict, result: dict, apply: bool) -> bool:
    """한 바퀴에서 받은 행 수 누계가 끝 totalCount 와 같아야 완료다. 다르면 처음부터 다시 한다."""
    received = cursor["cycle_received"] + result["received"]
    if received == result["total"]:
        return True
    result["cycle_mismatch"] = True
    logger.warning("%s: 한 바퀴에서 받은 행 %d ≠ totalCount %d — 완료로 보지 않고 처음부터 다시 받습니다",
                   dataset, received, result["total"])
    if apply:
        state.reset(db, dataset, restart_pending=True)  # 다음 실행이 totalCount 가 같아도 '변경 없음'으로 끝내지 않게
    return False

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


def ruling_key(item: dict):
    """항목의 doc_id. 법원·번호를 못 읽으면 None."""
    court = records.court_base(item.get("courtname", ""))
    numbers = records.case_numbers(item.get("accnum", ""))
    return records.ruling_doc_id(court, records.primary_number(numbers)) if court and numbers else None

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
                 rejected=rejected_case_keys, resume: bool = False, margin: float = 0) -> dict:
    """판결문. resume(일일 증분)이면 커서 쪽부터 받은 묶음(남은 시간으로 쪽 수 제한)만 비교·저장하고, 깨끗이 저장된 쪽까지 커서를 올린다.

    사라진 행 표시는 1쪽부터 시작한 바퀴가 끝났을 때, 바퀴 동안 쌓은 본 doc_id 로만 한다.
    """
    result = _result("rulings")
    collection = db["case"]
    ours = {"metadata.source_id": store.SOURCE_ID["rulings"]}
    previous = store.previous_total(collection, ours)
    cursor = state.load(db, "rulings") if resume else None
    start = cursor["cursor_page"] if resume else 1
    batch, fetch_error = [], None
    try:
        for items in _pages("rulings", result, previous, fetch, client.PAGE_ROWS, deadline, clock, start_page=start,
                            margin=margin, max_pages=batch_pages(deadline, clock) if resume else None):
            batch.append(items)
    except (client.DataGoKrError, SyncFailed) as exc:
        if not resume or not batch:
            raise
        fetch_error = exc  # 이미 받은 쪽은 처리·저장·커서 이동을 마친 뒤 실패를 알린다
        logger.warning("rulings: %d쪽 받다 실패 — 받은 %d쪽은 처리합니다", start + len(batch), len(batch))
    picked, seen = pick_rulings(batch, config, result)
    if result.get("paused") and not result["received"]:
        return result
    if resume and apply and start == 1:
        state.begin_cycle(db, "rulings", cursor, result["total"])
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

    if not resume:
        _finish(collection, ours, result, apply)
        if apply and result["complete"]:
            _mark_missing(collection, existing, seen)
        return result

    clean = not writer.dirty and not result["failed"] and not result["deferred"]
    done = clean and result.get("reached_end", False) and fetch_error is None
    if clean and fetch_error is None and not result.get("reached_end") and not result.get("paused"):
        _short_end(result)  # 빈 쪽이 와서 멈춤
    elif apply and not done:
        # 쪽 단위 커서: 저장하지 못한 문서가 처음 나온 쪽 앞까지(깨끗한 쪽)만 올린다.
        pages_of = {}
        for offset, items in enumerate(batch):
            for item in items:
                key = ruling_key(item)
                if key:
                    pages_of.setdefault(key, []).append(start + offset)
        dirty_pages = [min(pages_of[k]) for k in writer.dirty if k in pages_of]
        clean_count = (min(dirty_pages) - start) if dirty_pages else len(batch)
        if clean_count > 0:
            good = batch[:clean_count]
            good_seen = {ruling_key(item) for items in good for item in items} - {None}
            state.advance(db, "rulings", start + clean_count, good_seen, received=sum(len(items) for items in good))
            if state.seen_too_large(cursor["cycle_seen"] + list(good_seen)):
                result["seen_large"] = True
    if done and not _cycle_verified(db, "rulings", cursor, result, apply):
        done = False
    _finish(collection, ours, result, apply, done)
    if apply and result["complete"]:
        all_seen = set(cursor["cycle_seen"]) | seen
        if state.seen_too_large(all_seen):
            result["seen_large"] = True
        if cursor.get("cycle_total") == result["total"]:
            _mark_missing(collection, existing, all_seen)
        else:
            logger.info("rulings: 바퀴 중 totalCount 가 %s → %s 로 바뀌어 이번 바퀴는 사라짐 표시를 하지 않음(다음 바퀴에서 판정)",
                        cursor.get("cycle_total"), result["total"])
        state.reset(db, "rulings")
    if fetch_error is not None:
        fetch_error.partial = result
        raise fetch_error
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
