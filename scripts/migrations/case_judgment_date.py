"""선고일이 빈 판례(`case`)의 `metadata.effective` 를 채운다(기본 미리 보기, roeum-crawler#107).

    python3 manual.py fix:case-judgment-date                               # 미리 보기
    python3 manual.py fix:case-judgment-date --apply --backup <새 파일>     # 저장
    python3 manual.py fix:case-judgment-date --from-citations              # 인용 날짜까지 미리 보기
    python3 manual.py fix:case-judgment-date --from-citations --min-citations 1   # 근거 1건짜리도 포함

대상: 웹 수집(`metadata.source_type="web"`) 활성 행 중 선고일이 빈 문서. 채우는 근거는 셋이다.
- 부제의 날짜: 법제처 판례 상세 API 의 `선고일자` 가 같을 때만 채운다.
- 여러 심급이 이어진 부제("…][…"): API 의 법원명·사건번호와 같은 토막의 날짜가 API `선고일자` 와 같을 때만 채운다(#122).
- `--from-citations`(기본 꺼짐): 부제에 날짜가 없는 문서(대부분 원천에 선고일이 없는 근로복지공단 산재판례)를, 다른
  판례가 "<법원> <날짜> 선고 <사건번호>" 로 인용한 날짜로 채운다. 원천의 값이 아니라 다른 판결문에 적힌 값이다.
  인용한 날짜가 모두 같고(자기 글에 적힌 날짜 포함), 그렇게 적은 다른 판례가 `--min-citations`(기본 2)건 이상이며,
  사건번호 연도보다 이르지 않고, API `선고일자` 가 비었거나(00010101) 같을 때만 채운다.
바꾸는 것은 `metadata.effective`·`metadata.updated_at` 둘이고 본문·해시·임베딩은 그대로다.
되돌리기: 백업 줄마다 `before` 에 있는 칸은 `_id` 로 `$set` 하고, 없는 칸은 `$unset` 한다(줄은 `bson.json_util.loads`).
"""
from __future__ import annotations

import argparse
import contextlib
import re
import sys
import time
from datetime import date, datetime, timedelta, timezone

from bson import json_util

from scripts.case.logic.scraper import extract_judgment_date
from scripts.core.relations import citation_text

KST = timezone(timedelta(hours=9))
FIELDS = ("effective", "updated_at")
EMPTY = {"$in": [None, ""]}
TARGET = {"metadata.source_type": "web", "metadata.is_active": {"$ne": False}, "metadata.effective": EMPTY}
PROJECTION = {"doc_id": 1, "sub_title": 1, "metadata.effective": 1, "metadata.updated_at": 1}
PAUSE_SECONDS = 1.0  # 상세 API 요청 간격
NO_DATE = "00010101"  # API 가 선고일을 모를 때 주는 값
CITING = {"metadata.is_active": {"$ne": False}, "metadata.search_only": {"$ne": True}}
_CITED = re.compile(rf"({citation_text._COURT.pattern})\s*(\d{{4}})\s*\.\s*(\d{{1,2}})\s*\.\s*(\d{{1,2}})\s*\.?\s*선고\s*")


def fetch_api_detail(doc_id: str) -> dict:
    """법제처 판례 상세 API 응답."""
    from scripts.core.lawgokr_openapi import service

    body = service("prec", ID=doc_id)
    return body.get("PrecService", body)


def fetch_api_date(doc_id: str) -> str:
    """법제처 판례 상세 API 의 선고일자("YYYYMMDD"). 응답에 칸이 없으면 예외 — 날짜 불일치로 세지 않는다."""
    return str(fetch_api_detail(doc_id)["선고일자"])


def instance_date(subtitle: str, court: str, number: str) -> str | None:
    """여러 심급이 이어진 부제에서 법원·사건번호가 맞는 토막 하나의 날짜. 없거나 둘 이상이면 None."""
    court, number = citation_text.canonical_court(court), re.sub(r"\s", "", number or "")
    if not court or not number:
        return None
    found = set()
    for segment in (subtitle or "").split("]["):
        segment = segment.strip("[] ")
        if any(ref["court"] == court and ref["number"] == number for ref in citation_text.parse_case_refs(segment)):
            found.add(extract_judgment_date(segment))
    return found.pop() if len(found) == 1 else None


def cited_dates(rows) -> dict[str, dict[str, set]]:
    """판례 행의 글 → {사건 키: {선고일: 그렇게 적은 doc_id}}. 법원·날짜·"선고"·번호가 붙어 있는 것만 읽는다."""
    found: dict[str, dict[str, set]] = {}
    for row in rows:
        plain = " ".join(str(row.get("content") or "").split())
        for match in _CITED.finditer(plain):
            docket = citation_text._DOCKET.match(plain, match.end())
            court = citation_text.canonical_court(match.group(1))
            if not docket or not court:
                continue
            try:
                day = date(*map(int, match.group(2, 3, 4))).isoformat()
            except ValueError:
                continue
            key = citation_text.case_key(court, citation_text.docket(*docket.groups()))
            found.setdefault(key, {}).setdefault(day, set()).add(str(row.get("doc_id")))
    return found


def citation_date(doc_id: str, subtitle: str, cited: dict) -> tuple[str | None, int]:
    """(이 사건에 적힌 날짜, 그렇게 적은 다른 판례 수). 날짜가 없는데 수가 있으면 날짜가 엇갈린 것이다.

    자기 글의 날짜는 근거로 세지 않지만, 다른 판례와 다르면 엇갈린 것으로 본다.
    """
    key, _ = citation_text.parse_subtitle(subtitle)
    others = {day: len(citing - {str(doc_id)}) for day, citing in (cited.get(key) or {}).items()} if key else {}
    if not any(others.values()):
        return None, 0
    if len(others) > 1:
        return None, sum(others.values())
    (day, count), = others.items()
    year = re.match(r"\d+", key.split("|")[1]).group()
    filed = int(year) if len(year) == 4 else 1900 + int(year)
    if filed <= int(day[:4]) and day <= datetime.now(KST).date().isoformat():
        return day, count
    return None, 0


def backup_line(row: dict) -> str:
    meta = row.get("metadata") or {}
    before = {f"metadata.{key}": meta[key] for key in FIELDS if key in meta}
    return json_util.dumps({"collection": "case", "_id": row["_id"], "doc_id": row["doc_id"], "before": before},
                           ensure_ascii=False) + "\n"


def run(args, db, out=print, fetch=fetch_api_date, sleep=time.sleep, detail=fetch_api_detail) -> dict:
    collection = db["case"]
    docs: dict[str, list] = {}
    for row in collection.find(TARGET, PROJECTION):
        docs.setdefault(row["doc_id"], []).append(row)

    stat = {"empty_docs": len(docs), "unreadable": 0, "docs": 0, "rows": 0, "mismatched": 0, "failed": 0,
            "written": 0, "by_basis": {"subtitle": 0, "instance": 0, "citation": 0},
            "citation_sources": {"1": 0, "2+": 0}, "citation_conflict": 0, "citation_below_min": 0}
    cited = cited_dates(collection.find(CITING, {"doc_id": 1, "content": 1})) if args.from_citations else {}
    called = 0
    shown: dict[str, int] = {}
    with open(args.backup, "x", encoding="utf-8") if args.apply else contextlib.nullcontext() as backup:
        for doc_id, rows in sorted(docs.items()):
            subtitles = {row.get("sub_title") or "" for row in rows}
            dates = {extract_judgment_date(subtitle) for subtitle in subtitles}
            judged = dates.pop() if len(dates) == 1 else None
            basis = "subtitle"
            mixed = not judged and len(subtitles) == 1 and "][" in next(iter(subtitles))
            if mixed:
                basis = "instance"
            elif not judged and args.from_citations and len(subtitles) == 1:
                basis = "citation"
                judged, sources = citation_date(doc_id, next(iter(subtitles)), cited)
                if not judged and sources:
                    stat["citation_conflict"] += 1
                    continue
                if judged and sources < args.min_citations:
                    stat["citation_below_min"] += 1
                    continue
            if not judged and not mixed:
                stat["unreadable"] += 1
                continue
            if called:
                sleep(PAUSE_SECONDS)
            called += 1
            try:
                if mixed:
                    body = detail(doc_id)
                    api_date = str(body["선고일자"])
                    judged = instance_date(next(iter(subtitles)), str(body["법원명"]), str(body["사건번호"]))
                else:
                    api_date = fetch(doc_id)
            except Exception as exc:  # noqa: BLE001 - 한 건 실패가 나머지를 막지 않게, 건수와 종료코드로 알린다
                stat["failed"] += 1
                out(f"  조회 실패 {doc_id}: {type(exc).__name__}")
                continue
            if not judged:
                stat["unreadable"] += 1
                continue
            accepted = {judged.replace("-", "")} | ({NO_DATE} if basis == "citation" else set())
            if api_date not in accepted:
                stat["mismatched"] += 1
                out(f"  보류 {doc_id}: {basis} {judged}, API 선고일자 {api_date}")
                continue
            stat["docs"] += 1
            stat["rows"] += len(rows)
            stat["by_basis"][basis] += 1
            label = basis
            if basis == "citation":
                group = "1" if sources == 1 else "2+"
                stat["citation_sources"][group] += 1
                label = f"citation 근거 {group}건"
            if shown.get(label, 0) < args.samples:
                shown[label] = shown.get(label, 0) + 1
                out(f"  [{label}] {doc_id}: {rows[0].get('sub_title')!r} -> {judged} ({len(rows)}행)")
            if not backup:
                continue
            backup.writelines(backup_line(row) for row in rows)
            backup.flush()  # 쓰기 전에 이전 값이 파일에 남아 있어야 한다
            now = datetime.now(KST).replace(tzinfo=None).isoformat()
            for row in rows:
                stat["written"] += collection.update_one(
                    {"_id": row["_id"], "metadata.effective": EMPTY},
                    {"$set": {"metadata.effective": judged, "metadata.updated_at": now}}).modified_count
    out(f"{'적용' if args.apply else '미리 보기'}: {stat}")
    if not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일>")
    return stat


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py fix:case-judgment-date", description="판례 선고일 채우기(기본 미리 보기)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다(없으면 미리 보기)")
    parser.add_argument("--backup", help="저장 전 값을 남길 새 파일 경로(--apply 에 필수)")
    parser.add_argument("--from-citations", action="store_true", help="다른 판례가 인용하며 적은 날짜로도 채운다")
    parser.add_argument("--min-citations", type=int, default=2,
                        help="--from-citations 로 채울 때 필요한 근거 판례 수(기본 2)")
    parser.add_argument("--samples", type=int, default=5, help="근거별로 보여 줄 변경 예시 수")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    if args.min_citations < 1:
        parser.error("--min-citations 는 1 이상이어야 한다")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    from scripts.core.database.mongo_client import get_mongo_db

    return 1 if run(args, get_mongo_db())["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
