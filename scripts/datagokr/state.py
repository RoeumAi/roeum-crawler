"""산재 일일 증분의 이어받기 상태. 자료별 문서 하나(`datagokr_state`)에 다음에 받을 쪽과 이번 바퀴에서 본 doc_id 를 둔다.

저장 문서(데이터 행)의 모양은 건드리지 않는다. 쪽을 저장까지 끝낸 뒤에만 커서를 올린다.
"""
import logging
from datetime import datetime, timedelta

from scripts.core.provenance import KST

logger = logging.getLogger(__name__)

COLLECTION = "datagokr_state"
STALL_DAYS = 3  # 한 바퀴가 이보다 오래 끝나지 않으면 경보
SEEN_WARN_BYTES = 4 * 1024 * 1024  # 문서 한도(16MB)의 1/4

def now() -> datetime:
    return datetime.now(KST)

def _iso(moment: datetime) -> str:
    return moment.astimezone(KST).isoformat(timespec="seconds")

def load(db, dataset: str) -> dict:
    row = db[COLLECTION].find_one({"dataset": dataset}) or {}
    return {"cursor_page": int(row.get("cursor_page") or 1), "cycle_started_at": row.get("cycle_started_at"),
            "cycle_seen": list(row.get("cycle_seen") or []), "cycle_total": row.get("cycle_total"),
            "cycle_received": int(row.get("cycle_received") or 0),
            "restart_pending": bool(row.get("restart_pending"))}

def begin_cycle(db, dataset: str, cursor: dict | None = None, total: int | None = None) -> None:
    """이번 바퀴를 1쪽에서 시작한 시각과 그때의 totalCount 를 한 번만 남긴다."""
    cursor = cursor or load(db, dataset)
    if cursor["cycle_started_at"]:
        return
    stamp = _iso(now())
    db[COLLECTION].update_one({"dataset": dataset}, {"$set": {
        "dataset": dataset, "cycle_started_at": stamp, "updated_at": stamp,
        "cursor_page": cursor["cursor_page"], "cycle_total": total, "cycle_received": 0,
        "restart_pending": False}}, upsert=True)
    cursor["cycle_started_at"], cursor["cycle_total"], cursor["cycle_received"] = stamp, total, 0

def advance(db, dataset: str, next_page: int, seen=(), received: int = 0) -> None:
    """쪽 저장을 끝낸 뒤 커서를 올리고 본 doc_id 와 받은 행 수를 덧붙인다."""
    update = {"$set": {"dataset": dataset, "cursor_page": next_page, "updated_at": _iso(now())}}
    seen = list(seen)
    if seen:
        update["$addToSet"] = {"cycle_seen": {"$each": seen}}
    if received:
        update["$inc"] = {"cycle_received": received}
    db[COLLECTION].update_one({"dataset": dataset}, update, upsert=True)

def reset(db, dataset: str, restart_pending: bool = False) -> None:
    """한 바퀴 완료(또는 받은 수 불일치로 다시 시작): 커서를 1 로, 시작 시각·본 목록을 비운다.

    restart_pending 이면 다음 실행이 totalCount 가 같아도 '변경 없음'으로 끝내지 않고 새 바퀴를 받는다."""
    db[COLLECTION].update_one({"dataset": dataset}, {"$set": {
        "dataset": dataset, "cursor_page": 1, "cycle_started_at": None, "cycle_seen": [],
        "cycle_total": None, "cycle_received": 0, "restart_pending": restart_pending,
        "updated_at": _iso(now())}}, upsert=True)

def seen_bytes(ids) -> int:
    return sum(len(str(i)) + 8 for i in ids)

def seen_too_large(ids) -> bool:
    large = seen_bytes(ids) > SEEN_WARN_BYTES
    if large:
        logger.warning("datagokr_state cycle_seen 이 약 %d바이트 — 문서 크기 한도(16MB)에 가까워집니다", seen_bytes(ids))
    return large

def stalled(cursor: dict, moment: datetime | None = None) -> bool:
    started = cursor.get("cycle_started_at")
    if not started:
        return False
    return (moment or now()) - datetime.fromisoformat(started) > timedelta(days=STALL_DAYS)
