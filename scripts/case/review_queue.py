"""판례 '검토 대기' 보관함 로직(roeum-work#82) — 명령은 `python3 manual.py scope:review list|migrate|admit|reject --collection case`.

거르기에서 노동 단어가 1~2회뿐이던 형사·민사 판례는 저장하지도 버리지도 않고 `case_screened_out` 에
verdict='review' 로 보관한다(예은 님이 직접 고른다). 이 도구는 네 가지를 한다.

  list                    검토 대기 목록을 md 표로 출력(조회만, 법제처 상세 API 를 읽는다)
  migrate [--apply]       규칙 판 1 기록을 2 로 옮긴다: B 규칙 1~2회 제외 기록 → 검토 대기(본문 없이 점수로 판단),
                          A 규칙 제외 기록 → 새 당사자 조건으로 상세 페이지를 다시 읽어 재판정(통과하면 case 에 저장)
  admit --ids ID [ID ...] [--apply]  고른 판례를 case 에 저장하고 사람 결정 manual_verdict='in' 을 남긴다(기록이 없는 판례도 가능)
  reject --ids ID [ID ...] [--apply] 검토 대기 중인 판례를 '넣지 않음'(manual_verdict='out')으로 닫는다
  사람 결정은 규칙 판(RULES_VERSION)·재수집과 무관하게 자동 판정보다 우선한다.

기본은 미리 보기다. 운영 DB 에는 --apply 를 줄 때만 쓴다.
"""
import asyncio
import contextlib
import logging
import re
import tempfile
import time
import sys
from datetime import datetime

from scripts.case.logic.list_scraper import KEYWORD_PAUSE_SECONDS
from scripts.core import provenance as prov
from scripts.case.logic import keywords, screened_out, screening

logger = logging.getLogger(__name__)

REVIEW = "review"
MANUAL_SOURCE = prov.MANUAL_REVIEW_SOURCE
ADDED = "in"  # 판정 값은 in(저장)·review(검토 대기)·out(제외) — 위원회 범위 기록(lawgokr_scope_checks)과 같은 이름
DETAIL_URL = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={}"


def is_review(rec: dict) -> bool:
    return rec.get("verdict") == REVIEW


def screens_of(rec: dict) -> list:
    """기록의 keyword 칸(', '로 이은 검색어)에서 거르기 대안을 되살린다. 규칙이 없는 검색어는 뺀다."""
    out = []
    for word in [w.strip() for w in str(rec.get("keyword") or "").split(",") if w.strip()]:
        rule = keywords.screen_rule(word, keywords.SEARCH_BY_NAME) or keywords.screen_rule(word, keywords.SEARCH_BY_BODY)
        if rule:
            out.append({"rule": rule, "phrase": word})
    return out


def migration_plan(records: list) -> dict:
    """규칙 판이 현재보다 낮은 기록을 나눈다(순수 함수). 이미 판정이 붙은 기록(verdict)은 건드리지 않는다.

    판 1 기록은 대안 중 최고 비율 판정 하나만 남아 있어서, A·B 검색어가 섞였거나 남은 판정이 다른 규칙이면
    본문을 다시 읽어 재판정한다(rejudge). B 검색어만이고 점수가 1~2회면 점수만으로 검토 대기로 옮긴다.
    """
    plan = {"to_review": [], "rejudge": [], "unchanged": 0}
    for rec in records:
        if rec.get("manual_verdict") or rec.get("verdict") or int(rec.get("rules_version") or 1) >= screening.RULES_VERSION:
            plan["unchanged"] += 1
            continue
        rules = {s["rule"] for s in screens_of(rec)} | {rec.get("rule")}
        has_a, has_b = screening.RULE_A in rules, screening.RULE_B in rules
        score = int(rec.get("score") or 0)
        if has_a or (has_b and rec.get("rule") != screening.RULE_B):
            plan["rejudge"].append(rec)
        elif rec.get("rule") == screening.RULE_B and screening.LABOR_WORDS_REVIEW_MIN <= score < screening.LABOR_WORDS_MIN_TOTAL:
            plan["to_review"].append(rec)
        else:
            plan["unchanged"] += 1
    return plan


def review_table(rows: list) -> str:
    """검토 대기 md 표. rows: {doc_id, case_no, name, court, date, score}."""
    lines = ["| 사건번호 | 사건명 | 법원 | 선고일 | 노동 단어 횟수 | 법제처 링크 |", "|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (r.get("date") or "", r["doc_id"])):
        name = str(r.get("name") or "").replace("|", "/")
        lines.append(f"| {r.get('case_no') or ''} | {name} | {r.get('court') or ''} | {r.get('date') or ''} "
                     f"| {r.get('score')} | [{r['doc_id']}]({DETAIL_URL.format(r['doc_id'])}) |")
    return "\n".join(lines)


def _coll(db=None):
    return screened_out._coll(db)


def set_verdict(doc_id: str, verdict: str, db=None, now=None, **extra) -> bool:
    """자동 판정 기록 갱신. 실패하면 False(한 건 실패가 일괄 작업을 멈추지 않게 호출자가 모은다)."""
    try:
        res = _coll(db).update_one({"doc_id": str(doc_id)},
                                   {"$set": {**extra, "verdict": verdict, "rules_version": screening.RULES_VERSION,
                                             "verdict_at": (now or datetime.now(screened_out.KST)).isoformat(timespec="seconds")}})
        return res.matched_count == 1
    except Exception as exc:  # noqa: BLE001
        logger.error("판정 기록 갱신 실패(%s): %s", doc_id, type(exc).__name__)
        return False


def set_manual(doc_id: str, verdict: str, db=None, now=None) -> bool:
    """사람의 결정(manual_verdict 'in'|'out')을 판 번호와 무관한 칸에 남긴다. 기록이 없으면 만든다. 실패하면 False(삼키지 않고 호출자가 모은다)."""
    try:
        _coll(db).update_one({"doc_id": str(doc_id)},
                             {"$set": {"doc_id": str(doc_id), "manual_verdict": verdict, "verdict": verdict,
                                       "manual_at": (now or datetime.now(screened_out.KST)).isoformat(timespec="seconds")}},
                             upsert=True)
        return True
    except Exception as exc:  # noqa: BLE001
        logger.error("사람 결정 기록 실패(%s): %s", doc_id, type(exc).__name__)
        return False


def effective_verdict(rec: dict) -> str | None:
    """사람의 결정이 있으면 그것이, 없으면 자동 판정(verdict)이 우선이다."""
    return rec.get("manual_verdict") or rec.get("verdict")


def migrate_to_review(plan: dict, db=None) -> dict:
    out = {"moved": 0, "record_failed": []}
    for rec in plan["to_review"]:
        if set_verdict(rec["doc_id"], REVIEW, db, reason=screening.REASON_LABOR_WORDS_FEW):
            out["moved"] += 1
        else:
            out["record_failed"].append(rec["doc_id"])
    return out


def _hit(rec: dict, screens: list, provider: str = "", manual: bool = False) -> dict:
    """provider: 상세 API 데이터출처명(없으면 비움). manual: 사람이 고른 admit 만 True(출처 표식을 붙인다)."""
    hit = {"url": rec.get("source_url") or DETAIL_URL.format(rec["doc_id"]),
           "acquisition_query": rec.get("acquisition_query") or "manual:scope-review",
           "data_provider": provider or rec.get("data_provider") or "", "screens": screens, "require_body": True}
    if manual:
        hit["acquisition_source"] = MANUAL_SOURCE
    return hit


def provider_from_api(doc_id: str, service=None) -> str:
    """법제처 상세 API 의 데이터출처명. 못 읽으면 빈 값."""
    if service is None:
        from scripts.core.lawgokr_openapi import service as service
    try:
        body = service("prec", ID=str(doc_id))
        return str((body.get("PrecService", body)).get("데이터출처명") or "").strip()
    except Exception as exc:  # noqa: BLE001
        logger.warning("데이터출처명 조회 실패(%s): %s", doc_id, type(exc).__name__)
        return ""


def _in_case(doc_id: str, db=None) -> bool:
    """활성(is_active 칸이 없는 옛 행 포함)이고 저장이 끝난 행이 있을 때만 '이미 있음'(옛 판본·저장 미완료 행은 다시 받는다)."""
    if db is None:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
    return db["case"].find_one({"doc_id": str(doc_id), "metadata.is_active": {"$ne": False},
                                "metadata.save_incomplete": {"$ne": True}}) is not None


async def _pause(index: int, pause_seconds, sleep) -> None:
    """상세 페이지·API 호출 사이 간격(목록 검색과 같은 KEYWORD_PAUSE_SECONDS)."""
    seconds = KEYWORD_PAUSE_SECONDS if pause_seconds is None else pause_seconds
    if index and seconds:
        await sleep(seconds)


async def rejudge(records: list, scrape, db=None, provider=provider_from_api, pause_seconds=None, sleep=asyncio.sleep) -> dict:
    """기록의 검색어 규칙(A·B·phrase)을 실제 수집 경로로 다시 판정한다. 본문을 못 읽으면 실패로 모은다(저장 안 함).

    통과하면 case 에 저장되고 기록은 'in', 아니면 기록이 새 판(review|out)으로 덮인다.
    """
    out = {"kept": [], "review": [], "out": [], "failed": [], "record_failed": []}
    for index, rec in enumerate(records):
        await _pause(index, pause_seconds, sleep)
        res = await scrape(_hit(rec, screens_of(rec) or [{"rule": rec.get("rule"), "phrase": rec.get("keyword") or ""}],
                                provider(rec["doc_id"])))
        if (res or {}).get("status") == "failed":
            out["failed"].append(rec["doc_id"])
            continue
        now = _coll(db).find_one({"doc_id": rec["doc_id"]}) or {}
        if int(now.get("rules_version") or 1) >= screening.RULES_VERSION:
            out["review" if now.get("verdict") == REVIEW else "out"].append(rec["doc_id"])
        else:
            screen = (res or {}).get("screen") or {}
            extra = {"reason": None, **{k: screen[k] for k in ("rule", "score", "threshold") if k in screen}}
            (out["kept"] if set_verdict(rec["doc_id"], ADDED, db, **extra) else out["record_failed"]).append(rec["doc_id"])
    return out


async def add_cases(doc_ids: list, scrape, db=None, provider=provider_from_api, pause_seconds=None, sleep=asyncio.sleep) -> dict:
    """고른 판례를 거르기 없이 case 에 저장하고 사람의 결정(manual_verdict='in')을 남긴다. case 에 이미 있으면 건너뛰되 결정은 남긴다."""
    out = {"added": [], "skipped": [], "failed": [], "record_failed": []}
    for index, doc_id in enumerate(doc_ids):
        await _pause(index, pause_seconds, sleep)
        rec = _coll(db).find_one({"doc_id": str(doc_id)}) or {"doc_id": str(doc_id)}
        if _in_case(doc_id, db):
            (out["skipped"] if set_manual(doc_id, ADDED, db) else out["record_failed"]).append(doc_id)
            continue
        res = await scrape(_hit(rec, [], provider(doc_id), manual=True))
        if (res or {}).get("status") == "failed":
            out["failed"].append(doc_id)
            continue
        (out["added"] if set_manual(doc_id, ADDED, db) else out["record_failed"]).append(doc_id)
    return out


def reject_cases(doc_ids: list, db=None) -> dict:
    """검토 대기 중이고 case 에 아직 없는 판례만 '넣지 않음'(manual_verdict='out')으로 닫는다. 그 밖의 ID 는 건너뛰고 알린다."""
    out = {"rejected": [], "skipped": [], "record_failed": []}
    for doc_id in doc_ids:
        rec = _coll(db).find_one({"doc_id": str(doc_id)}) or {}
        if effective_verdict(rec) != REVIEW or screened_out.has_case_row(doc_id, db):
            out["skipped"].append(doc_id)     # 검토 대기가 아니거나 case 에 이미 있는 판례(저장 문서는 reject 하지 않는다)
        else:
            (out["rejected"] if set_manual(doc_id, "out", db) else out["record_failed"]).append(doc_id)
    return out


def fetch_review_rows(records: list, service=None, pause_seconds: float = KEYWORD_PAUSE_SECONDS, sleep=time.sleep) -> list:
    """법제처 판례 상세 API 로 사건번호·사건명·법원·선고일을 채운다."""
    if service is None:
        from scripts.core.lawgokr_openapi import service as service
    rows = []
    for index, rec in enumerate(records):
        if index and pause_seconds:
            sleep(pause_seconds)  # 목록 검색과 같은 요청 간격
        try:
            body = service("prec", ID=rec["doc_id"])
            body = body.get("PrecService", body)
        except Exception as exc:  # noqa: BLE001 - 한 건 실패가 목록 전체를 막지 않게
            logger.warning("검토 대기 상세 조회 실패(%s): %s", rec["doc_id"], type(exc).__name__)
            rows.append({"doc_id": rec["doc_id"], "case_no": "조회 실패", "name": "", "court": "", "date": "",
                         "score": rec.get("score")})
            continue
        date = re.sub(r"(\d{4})(\d{2})(\d{2})", r"\1-\2-\3", str(body.get("선고일자") or ""))
        rows.append({"doc_id": rec["doc_id"], "case_no": body.get("사건번호"), "name": body.get("사건명"),
                     "court": body.get("법원명"), "date": date, "score": rec.get("score")})
    return rows


@contextlib.contextmanager
def scraper():
    """수동 수집 함수. 임시 폴더 하나를 공유하고 끝나면 지운다."""
    from scripts.case.logic.scraper import scrape_and_save

    with tempfile.TemporaryDirectory(prefix="case-review-") as tmp:
        async def run(hit):
            return await scrape_and_save(hit, tmp, "case_review", save_jsonl=False)
        yield run
