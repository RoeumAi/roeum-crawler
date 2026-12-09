"""판례 '검토 대기' 보관함 도구(roeum-work#82) — `python3 manual.py case:review-queue`.

거르기에서 노동 단어가 1~2회뿐이던 형사·민사 판례는 저장하지도 버리지도 않고 `case_screened_out` 에
verdict='review' 로 보관한다(예은 님이 직접 고른다). 이 도구는 세 가지를 한다.

  --list                  검토 대기 목록을 md 표로 출력(조회만, 법제처 상세 API 를 읽는다)
  --migrate [--apply]     규칙 판 1 기록을 2 로 옮긴다: B 규칙 1~2회 제외 기록 → 검토 대기(본문 없이 점수로 판단),
                          A 규칙 제외 기록 → 새 당사자 조건으로 상세 페이지를 다시 읽어 재판정(통과하면 case 에 저장)
  --add ID [ID ...] [--apply]  고른 판례를 case 에 저장하고 기록을 'added' 로 바꾼다(기록이 없는 판례도 가능)

기본은 미리 보기다. 운영 DB 에는 --apply 를 줄 때만 쓴다.
"""
import argparse
import asyncio
import re
import sys
from datetime import datetime

from scripts.case.logic import screened_out, screening

REVIEW = "review"
ADDED = "added"
DETAIL_URL = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={}"


def is_review(rec: dict) -> bool:
    return rec.get("verdict") == REVIEW


def migration_plan(records: list) -> dict:
    """규칙 판이 현재보다 낮은 기록을 나눈다(순수 함수). 이미 판정이 붙은 기록(verdict)은 건드리지 않는다."""
    plan = {"to_review": [], "rejudge_a": [], "unchanged": 0}
    for rec in records:
        if rec.get("verdict") or int(rec.get("rules_version") or 1) >= screening.RULES_VERSION:
            plan["unchanged"] += 1
        elif rec.get("rule") == screening.RULE_B and screening.LABOR_WORDS_REVIEW_MIN <= int(rec.get("score") or 0) < screening.LABOR_WORDS_MIN_TOTAL:
            plan["to_review"].append(rec)
        elif rec.get("rule") == screening.RULE_A:
            plan["rejudge_a"].append(rec)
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


def set_verdict(doc_id: str, verdict: str, db=None, now=None) -> None:
    _coll(db).update_one({"doc_id": str(doc_id)},
                         {"$set": {"verdict": verdict, "rules_version": screening.RULES_VERSION,
                                   "verdict_at": (now or datetime.now(screened_out.KST)).isoformat(timespec="seconds")}})


def migrate_to_review(plan: dict, db=None) -> int:
    for rec in plan["to_review"]:
        set_verdict(rec["doc_id"], REVIEW, db)
    return len(plan["to_review"])


def _hit(rec: dict, screens: list) -> dict:
    return {"url": rec.get("source_url") or DETAIL_URL.format(rec["doc_id"]),
            "acquisition_query": rec.get("acquisition_query") or "manual:case-review-queue",
            "data_provider": screened_out_provider(rec), "screens": screens}


def screened_out_provider(rec: dict) -> str:
    return rec.get("data_provider") or "대법원"


async def rejudge_a(records: list, scrape, db=None) -> dict:
    """A 규칙 기록을 실제 수집 경로로 다시 판정한다. 통과하면 case 에 저장되고 기록은 'added', 제외면 기록이 새 판으로 덮인다."""
    out = {"kept": [], "still_excluded": []}
    for rec in records:
        hit = _hit(rec, [{"rule": screening.RULE_A, "phrase": rec.get("keyword") or ""}])
        res = await scrape(hit)
        if (res or {}).get("status") == "failed":
            continue
        now = _coll(db).find_one({"doc_id": rec["doc_id"]}) or {}
        if int(now.get("rules_version") or 1) >= screening.RULES_VERSION:
            out["still_excluded"].append(rec["doc_id"])
        else:
            set_verdict(rec["doc_id"], ADDED, db)
            out["kept"].append(rec["doc_id"])
    return out


async def add_cases(doc_ids: list, scrape, db=None) -> dict:
    """고른 판례를 거르기 없이 case 에 저장하고, 보관 기록이 있으면 'added' 로 바꾼다."""
    out = {"added": [], "failed": []}
    for doc_id in doc_ids:
        rec = _coll(db).find_one({"doc_id": str(doc_id)}) or {"doc_id": str(doc_id)}
        res = await scrape(_hit(rec, []))
        if (res or {}).get("status") == "failed":
            out["failed"].append(doc_id)
            continue
        if rec.get("keyword") is not None or rec.get("verdict") or rec.get("rule"):
            set_verdict(doc_id, ADDED, db)
        out["added"].append(doc_id)
    return out


def fetch_review_rows(records: list, service=None) -> list:
    """법제처 판례 상세 API 로 사건번호·사건명·법원·선고일을 채운다."""
    if service is None:
        from scripts.core.lawgokr_openapi import service as service
    rows = []
    for rec in records:
        try:
            body = service("prec", ID=rec["doc_id"])
            body = body.get("PrecService", body)
        except Exception:  # noqa: BLE001 - 한 건 실패가 목록 전체를 막지 않게
            body = {}
        date = re.sub(r"(\d{4})(\d{2})(\d{2})", r"\1-\2-\3", str(body.get("선고일자") or ""))
        rows.append({"doc_id": rec["doc_id"], "case_no": body.get("사건번호"), "name": body.get("사건명"),
                     "court": body.get("법원명"), "date": date, "score": rec.get("score")})
    return rows


def _scraper():
    from scripts.case.logic.scraper import scrape_and_save
    import tempfile

    async def run(hit):
        return await scrape_and_save(hit, tempfile.mkdtemp(prefix="case-review-"), "case_review", save_jsonl=False)
    return run


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="manual.py case:review-queue", description=__doc__.split("\n\n")[0])
    ap.add_argument("--list", action="store_true", help="검토 대기 목록을 md 표로 출력")
    ap.add_argument("--migrate", action="store_true", help="규칙 판 1 기록을 2 로 옮기기")
    ap.add_argument("--add", nargs="+", metavar="ID", help="고른 판례일련번호를 case 에 저장")
    ap.add_argument("--apply", action="store_true", help="운영 DB 에 실제로 쓴다(없으면 미리 보기)")
    args = ap.parse_args(argv)
    if not (args.list or args.migrate or args.add):
        ap.print_help()
        return 2
    coll = _coll()
    if args.list:
        recs = list(coll.find({"verdict": REVIEW}, {"_id": 0}))
        print(f"검토 대기 {len(recs)}건\n")
        print(review_table(fetch_review_rows(recs)))
    if args.migrate:
        plan = migration_plan(list(coll.find({}, {"_id": 0})))
        print(f"이전 대상: B 1~2회 → 검토 대기 {len(plan['to_review'])}건, A 재판정 {len(plan['rejudge_a'])}건, 그대로 {plan['unchanged']}건")
        if args.apply:
            print("검토 대기로 옮김:", migrate_to_review(plan))
            print("A 재판정:", asyncio.run(rejudge_a(plan["rejudge_a"], _scraper())))
        else:
            print("미리 보기입니다. 실제 반영은 --apply")
    if args.add:
        print(f"저장 대상 {len(args.add)}건: {', '.join(args.add)}")
        if args.apply:
            print(asyncio.run(add_cases(args.add, _scraper())))
        else:
            print("미리 보기입니다. 실제 저장은 --apply")
    return 0


if __name__ == "__main__":
    sys.exit(main())
