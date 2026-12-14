"""선고일이 빈 판례(`case`)의 `metadata.effective` 를 채운다(기본 미리 보기, roeum-crawler#107).

    python3 manual.py fix:case-judgment-date                               # 미리 보기
    python3 manual.py fix:case-judgment-date --apply --backup <새 파일>     # 저장

대상: 웹 수집(`metadata.source_type="web"`) 활성 행 중 선고일이 비었고 부제에서 날짜가 읽히는 문서.
법제처 판례 상세 API 의 `선고일자` 가 부제의 날짜와 같을 때만 채운다. 날짜가 없는 부제, 여러 심급의 날짜가 섞인 부제는
건드리지 않는다. 바꾸는 것은 `metadata.effective`·`metadata.updated_at` 둘이고 본문·해시·임베딩은 그대로다.
되돌리기: 백업 줄마다 `before` 에 있는 칸은 `_id` 로 `$set` 하고, 없는 칸은 `$unset` 한다(줄은 `bson.json_util.loads`).
"""
from __future__ import annotations

import argparse
import sys
import time
from datetime import datetime, timedelta, timezone

from bson import json_util

from scripts.case.logic.scraper import extract_judgment_date

KST = timezone(timedelta(hours=9))
FIELDS = ("effective", "updated_at")
EMPTY = {"$in": [None, ""]}
TARGET = {"metadata.source_type": "web", "metadata.is_active": {"$ne": False}, "metadata.effective": EMPTY}
PROJECTION = {"doc_id": 1, "sub_title": 1, "metadata.effective": 1, "metadata.updated_at": 1}
PAUSE_SECONDS = 1.0  # 상세 API 요청 간격


def fetch_api_date(doc_id: str) -> str:
    """법제처 판례 상세 API 의 선고일자("YYYYMMDD"). 응답에 칸이 없으면 예외 — 날짜 불일치로 세지 않는다."""
    from scripts.core.lawgokr_openapi import service

    body = service("prec", ID=doc_id)
    return str(body.get("PrecService", body)["선고일자"])


def backup_line(row: dict) -> str:
    meta = row.get("metadata") or {}
    before = {f"metadata.{key}": meta[key] for key in FIELDS if key in meta}
    return json_util.dumps({"collection": "case", "_id": row["_id"], "doc_id": row["doc_id"], "before": before},
                           ensure_ascii=False) + "\n"


def run(args, db, out=print, fetch=fetch_api_date, sleep=time.sleep) -> dict:
    collection = db["case"]
    docs: dict[str, list] = {}
    for row in collection.find(TARGET, PROJECTION):
        docs.setdefault(row["doc_id"], []).append(row)

    stat = {"empty_docs": len(docs), "unreadable": 0, "docs": 0, "rows": 0, "mismatched": 0, "failed": 0,
            "written": 0}
    backup = open(args.backup, "x", encoding="utf-8") if args.apply else None
    called = shown = 0
    try:
        for doc_id, rows in sorted(docs.items()):
            dates = {extract_judgment_date(row.get("sub_title") or "") for row in rows}
            judged = dates.pop() if len(dates) == 1 else None
            if not judged:
                stat["unreadable"] += 1
                continue
            if called:
                sleep(PAUSE_SECONDS)
            called += 1
            try:
                api_date = fetch(doc_id)
            except Exception as exc:  # noqa: BLE001 - 한 건 실패가 나머지를 막지 않게, 건수와 종료코드로 알린다
                stat["failed"] += 1
                out(f"  조회 실패 {doc_id}: {type(exc).__name__}")
                continue
            if api_date != judged.replace("-", ""):
                stat["mismatched"] += 1
                out(f"  보류 {doc_id}: 부제 {judged}, API 선고일자 {api_date}")
                continue
            stat["docs"] += 1
            stat["rows"] += len(rows)
            if shown < args.samples:
                shown += 1
                out(f"  {doc_id}: {rows[0].get('sub_title')!r} -> {judged} ({len(rows)}행)")
            if not backup:
                continue
            backup.writelines(backup_line(row) for row in rows)
            backup.flush()  # 쓰기 전에 이전 값이 파일에 남아 있어야 한다
            now = datetime.now(KST).replace(tzinfo=None).isoformat()
            for row in rows:
                stat["written"] += collection.update_one(
                    {"_id": row["_id"], "metadata.effective": EMPTY},
                    {"$set": {"metadata.effective": judged, "metadata.updated_at": now}}).modified_count
    finally:
        if backup:
            backup.close()
    out(f"{'적용' if args.apply else '미리 보기'}: {stat}")
    if not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일>")
    return stat


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py fix:case-judgment-date", description="판례 선고일 채우기(기본 미리 보기)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다(없으면 미리 보기)")
    parser.add_argument("--backup", help="저장 전 값을 남길 새 파일 경로(--apply 에 필수)")
    parser.add_argument("--samples", type=int, default=5, help="보여 줄 변경 예시 수")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    from scripts.core.database.mongo_client import get_mongo_db

    return 1 if run(args, get_mongo_db())["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
