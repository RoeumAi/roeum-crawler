"""수집 범위 '검토 대기' 공용 도구 — `python3 manual.py scope:review list|migrate|admit|reject --collection <이름>`.

판정 값은 in(저장)·review(검토 대기)·out(제외)이다. 컬렉션마다 어댑터를 ADAPTERS 에 등록한다
(판례 `case` = case_screened_out, 인권위 `nhrck_decision`·개인정보위 `ppc_decision` = lawgokr_scope_checks).
어댑터는 action(list·migrate·admit·reject)별 함수를 가진다(위원회 어댑터는 list·admit·reject, 함수는 scripts.core.committee_review). 기본은 미리 보기, 쓰기는 --apply.
"""
import argparse
import asyncio
import sys

from scripts.case import review_queue as rq
from scripts.core.committee_review import NHRCK_ADAPTER, PPC_ADAPTER


def _case_list() -> int:
    recs = list(rq._coll().find({"verdict": rq.REVIEW, "manual_verdict": {"$exists": False}}, {"_id": 0}))
    saved = [r for r in recs if rq.screened_out.has_case_row(r["doc_id"])]  # 이미 case 에 있는 건(일부 저장 포함)은 검토 대기가 아니다
    recs = [r for r in recs if r not in saved]
    if saved:
        print(f"이미 case 에 있어 뺌 {len(saved)}건: {', '.join(r['doc_id'] for r in saved)}", file=sys.stderr)
    print(f"검토 대기 {len(recs)}건\n")
    print(rq.review_table(rq.fetch_review_rows(recs)))
    return 0


def _case_migrate(apply: bool) -> int:
    plan = rq.migration_plan(list(rq._coll().find({}, {"_id": 0})))
    print(f"이전 대상: B 1~2회 → 검토 대기 {len(plan['to_review'])}건, 본문 재판정(A·혼합) {len(plan['rejudge'])}건, 그대로 {plan['unchanged']}건")
    if not apply:
        print("미리 보기입니다. 실제 반영은 --apply")
        return 0
    moved = rq.migrate_to_review(plan)
    print("검토 대기로 옮김:", moved["moved"])
    with rq.scraper() as scrape:
        out = asyncio.run(rq.rejudge(plan["rejudge"], scrape))
    print("재판정:", out)
    if out["failed"]:
        print("재판정 실패(다시 실행하면 이어서 한다):", ", ".join(out["failed"]), file=sys.stderr)
    record_failed = moved["record_failed"] + out["record_failed"]
    if record_failed:
        print("판정 기록 저장 실패(다시 실행):", ", ".join(record_failed), file=sys.stderr)
    return 1 if out["failed"] or record_failed else 0


def _case_admit(ids: list, apply: bool) -> int:
    print(f"저장 대상 {len(ids)}건: {', '.join(ids)}")
    if not apply:
        print("미리 보기입니다. 실제 저장은 --apply")
        return 0
    with rq.scraper() as scrape:
        out = asyncio.run(rq.add_cases(ids, scrape))
    print(out)
    if out["skipped"]:
        print("이미 case 에 있어 건너뜀:", ", ".join(out["skipped"]))
    if out["failed"]:
        print("가져오기 실패(다시 시도):", ", ".join(out["failed"]), file=sys.stderr)
    if out["record_failed"]:
        print("결정 기록 저장 실패(다시 실행):", ", ".join(out["record_failed"]), file=sys.stderr)
    return 1 if out["failed"] or out["record_failed"] else 0


def _case_reject(ids: list, apply: bool) -> int:
    print(f"넣지 않음 대상 {len(ids)}건: {', '.join(ids)}")
    if not apply:
        print("미리 보기입니다. 실제 반영은 --apply")
        return 0
    out = rq.reject_cases(ids)
    print(out)
    if out["skipped"]:
        print("검토 대기가 아니라 건너뜀:", ", ".join(out["skipped"]))
    if out["record_failed"]:
        print("결정 기록 저장 실패(다시 실행):", ", ".join(out["record_failed"]), file=sys.stderr)
    return 1 if out["record_failed"] else 0


ADAPTERS = {"case": {"list": lambda a: _case_list(), "migrate": lambda a: _case_migrate(a.apply),
                     "admit": lambda a: _case_admit(a.ids, a.apply),
                     "reject": lambda a: _case_reject(a.ids, a.apply)},
            "nhrck_decision": NHRCK_ADAPTER, "ppc_decision": PPC_ADAPTER}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="manual.py scope:review", description=__doc__.split("\n\n")[0])
    ap.add_argument("action", choices=("list", "migrate", "admit", "reject"))
    ap.add_argument("--collection", required=True, choices=sorted(ADAPTERS))
    ap.add_argument("--ids", nargs="+", default=[], metavar="ID", help="admit·reject 할 문서 ID(판례는 일련번호, 위원회 결정문은 nhrck_2782·ppc_10899)")
    ap.add_argument("--apply", action="store_true", help="운영 DB 에 실제로 쓴다(없으면 미리 보기)")
    args = ap.parse_args(argv)
    if args.action in ("admit", "reject") and not args.ids:
        ap.error("admit·reject 는 --ids 가 필요합니다")
    handler = ADAPTERS[args.collection].get(args.action)
    if handler is None:
        ap.error(f"{args.collection} 은 {args.action} 을 지원하지 않습니다")
    return handler(args)


if __name__ == "__main__":
    sys.exit(main())
