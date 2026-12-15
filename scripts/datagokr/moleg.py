"""법제처에 올라 있는 산재판례(데이터출처명=근로복지공단산재판례) 중 `case` 에 없는 것을 기존 판례 수집기로 받는다.

data.go.kr 보충보다 먼저 한다(설계 5절): 법제처 쪽은 판례일련번호와 건별 원문 주소가 있다. 목록의 사건번호·법원명은 비어 있다.
"""
import asyncio
import logging
import time
from datetime import datetime

from scripts.core.lawgokr_openapi import search
from scripts.core.provenance import KST
from scripts.datagokr import records

logger = logging.getLogger(__name__)

PROVIDER = "근로복지공단산재판례"
DETAIL_URL = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={seq}"
PAUSE_SECONDS = 2.5
ACQUISITION_SOURCE = "moleg_comwel"
SHORT_RULE = "moleg_short"   # case_screened_out 의 rule. 짧은 판결을 받기로 바꾸면 이 기록은 무시하고 다시 받는다


def list_missing(db, searcher=search, include_short: bool = False) -> tuple[list[str], int]:
    """(받을 판례일련번호, 법제처 목록 건수). 저장이 끝난 것, 사람이 '넣지 않음'으로 닫은 것, 짧아서 뺀 것은 제외."""
    listed = []
    for row in searcher("prec", {"datSrcNm": PROVIDER}, pause_seconds=0.3):
        seq = str(row.get("판례일련번호") or "")
        if seq.isdigit() and row.get("데이터출처명") == PROVIDER:
            listed.append(seq)
    stored, incomplete = set(), set()
    for row in db["case"].find({"metadata.is_active": {"$ne": False}}, {"doc_id": 1, "metadata.save_incomplete": 1}):
        target = incomplete if (row.get("metadata") or {}).get("save_incomplete") else stored
        target.add(str(row["doc_id"]))
    stored -= incomplete
    skip = {str(r["doc_id"]) for r in db["case_screened_out"].find({"manual_verdict": "out"}, {"doc_id": 1})}
    if not include_short:
        skip |= {str(r["doc_id"]) for r in db["case_screened_out"].find({"rule": SHORT_RULE}, {"doc_id": 1})}
    return [seq for seq in dict.fromkeys(listed) if seq not in stored and seq not in skip], len(listed)


def is_short_ruling(chunks: list, short_chars: int) -> bool:
    from scripts.case.logic.scraper import NON_BODY_SECTIONS
    body = "\n".join(c.get("text", "") for c in chunks if c.get("title") not in NON_BODY_SECTIONS)
    return records.is_boilerplate_dismissal(body) or len(records.compact(body)) < short_chars


def _scrape(url: str, accept) -> dict:
    from scripts.case.logic import scraper
    return asyncio.run(scraper.scrape_and_save(url, "", "datagokr_moleg", process_chunks=False, save_jsonl=False,
                                               accept=accept))


def sync_moleg(db, config, *, apply: bool = False, limit=None, include_short=None, searcher=search,
               scrape=_scrape, sleep=time.sleep) -> dict:
    include_short = config.include_short if include_short is None else include_short
    missing, listed = list_missing(db, searcher, include_short)
    result = {"dataset": "moleg", "total": listed, "new": len(missing), "saved": 0, "failed": 0, "deferred": 0,
              "short_skipped": 0}
    if not apply:
        return result
    targets = missing if limit is None else missing[:limit]
    result["deferred"] = len(missing) - len(targets)
    for index, seq in enumerate(targets):
        if index:
            sleep(PAUSE_SECONDS)
        url, short = DETAIL_URL.format(seq=seq), []

        def accept(chunks, short=short):
            short.append(is_short_ruling(chunks, config.short_chars))
            return include_short or not short[-1]

        outcome = scrape(url, accept)
        if outcome.get("status") != "success":
            result["failed"] += 1
        elif outcome.get("action") == "rejected":
            db["case_screened_out"].update_one(
                {"doc_id": seq}, {"$set": {"doc_id": seq, "source_url": url, "rule": SHORT_RULE, "verdict": "out",
                                           "reason": "산재 짧은 판결·정형 기각문",
                                           "screened_at": datetime.now(KST).isoformat(timespec="seconds")}},
                upsert=True)
            result["short_skipped"] += 1
        else:
            result["saved"] += 1
            tag = {"metadata.acquisition_source": ACQUISITION_SOURCE}   # 되돌릴 때 이 표시로 찾는다
            if short and short[-1]:
                tag["metadata.public_hidden"] = True
            db["case"].update_many({"doc_id": seq}, {"$set": tag})
        if (index + 1) % 100 == 0:
            logger.info("법제처 산재판례 %d/%d (실패 %d)", index + 1, len(targets), result["failed"])
    return result
