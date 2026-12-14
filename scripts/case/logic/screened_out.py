"""거르기에서 제외된 판례의 가벼운 기록(`case_screened_out`) — 본문은 저장하지 않는다(roeum-work#82).

걸러진 판례를 `case` 에 두지 않으므로, 기록이 없으면 매일 같은 판례를 '새 건'으로 다시 받아 하루 300건 한도를 쓴다.
목록 단계에서 이 기록의 doc_id 를 건너뛴다. 기준(3회 등)을 바꿀 때는 README '거르기 기준 바꾸기'를 따른다.
"""
from datetime import datetime, timedelta, timezone

from scripts.utils.logger_config import get_logger

logger = get_logger(__name__, scraper_type='case')

COLLECTION = "case_screened_out"
KST = timezone(timedelta(hours=9))


def _coll(db=None):
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    return db[COLLECTION]


def load_ids(db=None) -> set:
    """기록된 판례일련번호 집합. 읽지 못하면 빈 집합(그날 한도를 더 쓸 뿐 수집은 계속된다)."""
    try:
        # 사람이 넣은(in) 기록은 case 상태로 판단하므로 건너뛰기 집합에서 뺀다(save_incomplete 재수집이 막히지 않게).
        ids = {str(d["doc_id"]) for d in _coll(db).find({}, {"doc_id": 1, "verdict": 1, "manual_verdict": 1})
               if "in" not in (d.get("verdict"), d.get("manual_verdict"))}
        # case 에 이미 활성 행이 있는 판례는 건너뛰기에서 뺀다 — 기록이 남아 있어도 저장된 판례의 재수집(채우기)을 막지 않는다.
        stored = set()
        if db is None:
            from scripts.core.database.mongo_client import get_mongo_db
            db = get_mongo_db()
        case_coll = db["case"]
        listed = sorted(ids)
        for start in range(0, len(listed), 1000):
            stored |= {str(d["doc_id"]) for d in case_coll.find(
                {"doc_id": {"$in": listed[start:start + 1000]}, "metadata.is_active": {"$ne": False}}, {"doc_id": 1})}
        return ids - stored
    except Exception as exc:  # noqa: BLE001
        logger.warning("거르기 제외 기록 읽기 실패(건너뛰기 없이 진행): %s", type(exc).__name__)
        return set()


def load_rejected_ids(db=None) -> set:
    """사람이 '넣지 않음'(manual_verdict='out')으로 닫은 판례일련번호. 읽지 못하면 빈 집합(수집 단계가 사람 결정을 다시 확인한다)."""
    try:
        return {str(d["doc_id"]) for d in _coll(db).find({"manual_verdict": "out"}, {"doc_id": 1, "manual_verdict": 1})
                if d.get("manual_verdict") == "out"}
    except Exception as exc:  # noqa: BLE001
        logger.warning("사람 결정(out) 기록 읽기 실패: %s", type(exc).__name__)
        return set()


def save(doc_id: str, url: str, keyword_hit: dict, verdict, db=None, now=None) -> bool:
    """제외 기록 한 건을 doc_id 기준으로 덮어쓴다. 실패하면 False."""
    try:
        _coll(db).update_one(
            {"doc_id": str(doc_id)},
            {"$set": {"doc_id": str(doc_id), "source_url": url,
                      "keyword": ", ".join(x.get("phrase") or "" for x in keyword_hit.get("screens") or []), "acquisition_query": keyword_hit.get("acquisition_query"),
                      **verdict.record(), "screened_at": (now or datetime.now(KST)).isoformat(timespec="seconds")}},
            upsert=True)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("거르기 제외 기록 저장 실패(%s): %s", doc_id, exc)
        return False


def in_case(doc_id: str, db=None, complete_only: bool = False) -> bool:
    """case 에 활성 행(is_active 칸이 없는 옛 행 포함)이 있는지. complete_only 면 저장이 끝난 행(save_incomplete 아님)만 본다.

    complete_only=False(기본)는 일부 저장도 '있음'으로 본다: 저장된 판례는 다시 거르지 않고(재수집은 채우기만), reject 하거나 검토
    목록에 올리지도 않는다. complete_only=True 는 수동 저장(admit)이 일부 저장·옛 판본을 다시 받으려고 쓴다. 읽기 실패는 그대로 올린다."""
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    query = {"doc_id": str(doc_id), "metadata.is_active": {"$ne": False}}
    if complete_only:
        query["metadata.save_incomplete"] = {"$ne": True}
    return db["case"].find_one(query, {"_id": 1}) is not None


def manual_verdict(doc_id: str, db=None):
    """사람이 남긴 결정('in'|'out'). 결정이 없으면 None. 읽기 실패는 그대로 올린다(호출자가 그 문서를 실패로 다룬다)."""
    rec = _coll(db).find_one({"doc_id": str(doc_id)}, {"manual_verdict": 1})
    return (rec or {}).get("manual_verdict")
