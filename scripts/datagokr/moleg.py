"""법제처에 올라 있는 산재판례(데이터출처명=근로복지공단산재판례) 중 `case` 에 없는 것을 기존 판례 수집기로 받는다.

data.go.kr 보충보다 먼저 한다(설계 5절): 법제처 쪽은 판례일련번호와 건별 원문 주소가 있다. 목록의 사건번호·법원명은 비어 있다.
"""
import asyncio
import logging
import time

from scripts.core.lawgokr_openapi import search
from scripts.datagokr import records

logger = logging.getLogger(__name__)

PROVIDER = records.COMWEL_PROVIDER
DETAIL_URL = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={seq}"
PAUSE_SECONDS = 2.5
ACQUISITION_SOURCE = "moleg_comwel"


def list_missing(db, searcher=search) -> tuple[list[str], int]:
    """(받을 판례일련번호, 법제처 목록 건수). 저장이 끝난 것과 사람이 '넣지 않음'으로 닫은 것은 제외."""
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
    return [seq for seq in dict.fromkeys(listed) if seq not in stored and seq not in skip], len(listed)


def _scrape(url: str) -> dict:
    from scripts.case.logic import scraper
    # 출처를 함께 넘겨야 판례 수집기가 생년월일을 가리고 짧은 판결에 숨김 표시를 남긴다.
    return asyncio.run(scraper.scrape_and_save({"url": url, "data_provider": PROVIDER}, "", "datagokr_moleg",
                                               process_chunks=False, save_jsonl=False))


def sync_moleg(db, config, *, apply: bool = False, limit=None, searcher=search, scrape=_scrape,
               sleep=time.sleep) -> dict:
    missing, listed = list_missing(db, searcher)
    result = {"dataset": "moleg", "total": listed, "new": len(missing), "saved": 0, "failed": 0, "deferred": 0,
              "short": 0}
    if not apply:
        return result
    targets = missing if limit is None else missing[:limit]
    result["deferred"] = len(missing) - len(targets)
    for index, seq in enumerate(targets):
        if index:
            sleep(PAUSE_SECONDS)
        outcome = scrape(DETAIL_URL.format(seq=seq))
        if outcome.get("status") != "success":
            result["failed"] += 1
        else:
            result["saved"] += 1
            tag = {"metadata.acquisition_source": ACQUISITION_SOURCE}   # 되돌릴 때 이 표시로 찾는다
            db["case"].update_many({"doc_id": seq}, {"$set": tag})
            result["short"] += bool(db["case"].find_one({"doc_id": seq, "metadata.public_hidden": True}, {"_id": 1}))
        if (index + 1) % 100 == 0:
            logger.info("법제처 산재판례 %d/%d (실패 %d)", index + 1, len(targets), result["failed"])
    return result
