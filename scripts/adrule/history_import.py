"""행정규칙 과거 버전(연혁) 넣기 — `python3 manual.py import:adrule-history`.

해마다 새로 고시되는 행정규칙(예: "2025년도 사업종류별 산재보험료율")은 law.go.kr 에서 같은 행정규칙ID(adrule_id)의 연혁으로
이어진다. 일일 크롤링은 현행·시행예정만 `adrule` 에 켜 두므로, 지난 해의 고시를 근거로 인용하려면 과거 버전을 따로 넣어야 한다.

- 저장 위치는 `adrule` 의 **옛 판본 행**(`metadata.is_active=false`·`history=true`)이다. 현행 판정·시행예정 비교는 켜진 행만
  읽으므로 건드리지 않고, 서버는 이 행을 고시 연혁으로 읽어 공개한다. 임베딩 칸은 쓰지 않는다.
- 본문은 일일 크롤링과 같은 경로(상세 페이지 + 첨부 원본 추출, 같은 저장 함수)로 읽되 **메모리에 먼저 받는다**. 온전히 읽은
  판본만 `adrule` 에 넣고, 실패·일부 추출·행정규칙ID·시행일 불일치 판본은 넣지 않고 실패로 보고한다(다음 실행에서 다시 시도).
- 추출 서버(DOCUMENT_EXTRACTION_URL)가 필요하므로 운영에서는 크롤러 ECS 태스크로 돌린다(docs/manual-tasks.md).
- "…안 고시"(결정 전 공고)와 자기 시행일에 뒤 발령본으로 바뀐 버전(적용된 날이 없다)은 넣지 않는다.
- 각 버전에 적용 종료일(effective_to = 다음 버전 시행일 전날)과 다음 버전 doc_id(superseded_by)를 남긴다.
- 일일 수집이 끈 옛 판본(켜진 행 없음, 연혁 표시 없음, 격리 아님)도 같은 방식으로 원문에서 다시 읽는다. 온전히 읽었을 때만
  저장된 꺼진 행을 백업한 뒤 새 연혁 행으로 바꾼다(서버는 연혁 표시가 있는 행만 읽는다). 미리 보기에 교체 대상 행 수를 낸다.
  다른 행의 `previous_version_id` 가 가리키는 옛 행은 같은 칸의 새 행이 그 `_id` 를 이어받는다(이을 행이 없으면 교체하지 않는다).
- 저장은 연혁 표시를 마지막에 켠다. 중간에 끊긴 판본은 공개되지 않고(`history_pending`) 다음 실행이 다시 넣는다.
- 본문이 "별지(N)와 같다"는데 그 번호의 별지가 저장 행에 없는 판본은 넣지 않는다(별지 단위는 저장 경로가 빈 서식으로 보고 뺀다).
- 그 밖의 기존 행은 연혁 행의 사슬 칸만 바뀔 수 있고, 현행 행은 바꾸지 않는다.

기본은 계획만 출력한다. `--extract` 는 본문까지 읽어 행 수·크기를 보고(쓰기 없음), `--apply --backup <새 파일 | ->` 로 저장한다.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import sys
import tempfile
import uuid
from datetime import date, datetime, timedelta

from scripts.core.lawgokr_openapi import search
from bson import json_util

from scripts.core.adrule_history_chain import STORED_PROJECTION, plan_chain, relink_update, slot_key
from scripts.core.database.memory_db import MemoryDB
from scripts.core.lawgokr_stable_id import iso_date
from scripts.migrations.adrule_history_to_adrule import (
    STDOUT_BACKUP, StdoutBackupWriter, is_incomplete, row_bytes, to_adrule_row,
)
from scripts.utils.logger_config import get_logger

logger = get_logger(__name__, scraper_type="adrule_history")

DETAIL_URL = "https://www.law.go.kr/admRulInfoP.do?admRulSeq={doc_id}"
TARGET = "adrule"
HISTORY_SOURCE = "import:adrule-history"
ANNUAL_SINCE_YEAR = 2015  # 법령 과거 시행본(import:law-history)과 같은 시작 해
# 본문이 표를 별지로 넘기는 말("별지와 같다"·"별지 제1호와 같다"). "…호 서식과 같다"는 빈 양식이라 해당하지 않는다.
FORM_REFERENCE = re.compile(r"별지(?:\s*(?:제\s*)?(\d+)\s*호?)?\s*[\])>】」]?\s*[와과]\s*같")
# 저장 글 안의 별지 제목 줄("[별지 1]"·"<별지 제1호>"). 본문의 "[별지]와 같다" 는 제목이 아니다.
FORM_HEADING = re.compile(r"(?m)^\s*[\[<【〔]\s*별지(?:\s*(?:제\s*)?(\d+)\s*호?)?[^\]>】〕\n]{0,10}[\]>】〕](?!\s*[와과]\s*같)")
FORM_ARTICLE = re.compile(r"^별지\s*(?:제\s*)?(\d+)?")  # 행의 article_number 가 별지인 경우("별지1"·"별지 제1호")
# 결정 전 공고("2026년 적용 최저임금안 고시")는 확정 고시가 아니다.
DRAFT_TITLE = re.compile(r"안\s*고시\s*$")


# 산재·임금의 해마다 바뀌는 고시(crawler#89): (행정규칙ID, 이름, 연혁 검색어 — 옛 이름까지 잡히는 말)
ANNUAL_NOTICES = (
    ("22271", "최고·최저 보상기준 금액", ("보상기준 금액",)),
    ("2036726", "사업종류별 산재보험료율", ("산재보험료율",)),
    ("85986", "노무제공자 직종별 산재보험료율", ("노무제공자 직종별 산재보험료율",)),
    ("85988", "노무제공자 최저 휴업급여 보장액", ("최저 휴업급여",)),
    ("22273", "전체 근로자의 임금 평균액의 증감률 및 소비자물가 변동률", ("임금 평균액의 증감률",)),
    ("2036806", "진폐고시임금", ("진폐고시임금",)),
    ("22274", "직업재활급여 상한금액", ("직업재활급여",)),
    ("22268", "간병급여 지급기준", ("간병급여",)),
    ("2002140", "간병료 지급기준", ("간병료",)),
    ("22265", "중·소기업 사업주 산재보험 보수액 및 평균임금", ("사업주에 대한 산재보험료",)),
    ("22258", "건설공사의 노무비율", ("노무비율",)),
    ("2036035", "건설업 월평균보수", ("건설업 월평균보수",)),
    ("2035216", "근로자의 기준보수", ("기준보수",)),
    ("38067", "임금채권보장법 사업주 부담금비율", ("임금채권",)),
    ("55577", "출산전후휴가 급여등 상한액", ("출산전후휴가 급여",)),
)


def search_versions(query: str, get=None) -> list[dict]:
    """law.go.kr 행정규칙 연혁 검색(nw=2) 결과 전체. 현행(nw=1)도 함께 받아 버전 줄을 끊기지 않게 잇는다.

    요청·재시도·오류 판정은 Open API 공통(lawgokr_openapi.search)."""
    rows: list[dict] = []
    for nw in (1, 2):
        rows.extend(search("admrul", {"query": query, "nw": nw}, row_keys=("admrul",), get=get))
    return rows


def _ordered_versions(rows: list[dict], adrule_id: str) -> list[dict]:
    """이 행정규칙ID 의 확정 고시를 시행일·발령일 순으로."""
    by_doc: dict[str, dict] = {}
    for row in rows:
        if str(row.get("행정규칙ID") or "") != str(adrule_id):
            continue
        title = str(row.get("행정규칙명") or "").strip()
        effective = iso_date(row.get("시행일자"))
        doc_id = str(row.get("행정규칙일련번호") or "").strip()
        if not doc_id or not effective or DRAFT_TITLE.search(title):
            continue
        by_doc[doc_id] = {
            "doc_id": doc_id,
            "title": title,
            "effective": effective,
            "promulgation_date": iso_date(row.get("발령일자")),
            "promulgation_number": str(row.get("발령번호") or "").strip() or None,
        }
    return sorted(by_doc.values(), key=lambda v: (v["effective"], v["promulgation_date"] or "", v["doc_id"]))


def same_day_replaced(rows: list[dict], adrule_id: str) -> dict[str, str]:
    """자기 시행일에 뒤 발령본으로 바뀌어 적용된 날이 없는 판본 {doc_id: 남는 doc_id}."""
    ordered = _ordered_versions(rows, adrule_id)
    last = {v["effective"]: v["doc_id"] for v in ordered}
    return {v["doc_id"]: last[v["effective"]] for v in ordered if last[v["effective"]] != v["doc_id"]}


def plan_history(rows: list[dict], adrule_id: str, existing_doc_ids: set[str],
                 since_year: int | None = None) -> list[dict]:
    """넣을 과거 버전 계획. 같은 adrule_id 의 확정 고시만 시행일 순으로 세워 적용 종료일·다음 버전을 정한다.

    existing_doc_ids(이미 adrule 에 있는 doc_id)는 다시 넣지 않지만, 앞 버전의 종료일 계산에는 쓴다.
    since_year 는 그 해 이후에 적용된 날이 있는 버전만 남긴다.
    """
    # 시행일이 같으면 마지막 발령본만 남긴다(앞의 것은 적용된 날이 없다). 그 뒤에 앞뒤를 잇는다.
    versions = list({v["effective"]: v for v in _ordered_versions(rows, adrule_id)}.values())
    planned = []
    for version, nxt in zip(versions, versions[1:]):  # 가장 최근 버전은 현행·시행예정(adrule)이 맡는다
        if version["doc_id"] in existing_doc_ids:
            continue
        effective_to = (date.fromisoformat(nxt["effective"]) - timedelta(days=1)).isoformat()
        if since_year and int(effective_to[:4]) < since_year:
            continue
        planned.append({**version, "effective_to": effective_to, "superseded_by": nxt["doc_id"],
                        "url": DETAIL_URL.format(doc_id=version["doc_id"])})
    return planned


def history_meta(version: dict) -> dict:
    """과거 버전 행 metadata 에 더할 값."""
    return {
        "history": True,
        "is_upcoming": False,
        "effective_to": version["effective_to"],
        "superseded_by": version["superseded_by"],
    }


def existing_doc_ids(db, adrule_id: str) -> set[str]:
    """다시 읽지 않을 doc_id: `adrule` 에 있는 것(현행·시행예정·옛 판본, 상태와 관계없이)."""
    return {str(d) for d in db[TARGET].distinct("doc_id", {"metadata.adrule_id": str(adrule_id)})}


async def _scrape(version: dict, tmp: str, dept_code: str | None) -> tuple[str, list[dict]]:
    """판본 하나를 일일 수집 경로로 읽어 메모리에 저장한다. (상태, 켜진 행)."""
    from scripts.adrule.logic.scraper import SaveTarget, scrape_and_save

    memory = MemoryDB()
    result = await scrape_and_save(
        {"url": version["url"]}, tmp, f"history_{version['doc_id']}", save_to_db=True, save_jsonl=False,
        dept_code=dept_code, target=SaveTarget(TARGET, history_meta(version), database=memory),
    )
    if (result or {}).get("error"):
        logger.warning(f"{version['doc_id']}: {result['error']}")
    rows = memory[TARGET].find({"doc_id": version["doc_id"], "metadata.is_active": True})  # 검색 조각 포함
    return (result or {}).get("status", "failed"), rows


def reject_reason(status: str, rows: list[dict], version: dict, adrule_id: str) -> str | None:
    """이 판본을 넣지 않을 이유(없으면 None). `adrule` 의 옛 판본 행은 바로 공개되므로 온전한 것만 받는다."""
    if status != "success":
        return "저장 실패(본문·별표를 읽지 못함)"
    if not rows:
        return "읽은 조문이 없음"
    if any(is_incomplete(r) for r in rows):
        return "일부만 읽음"
    if any(str(r["metadata"].get("adrule_id")) != str(adrule_id) for r in rows):
        return "행정규칙ID 를 확인하지 못함"
    found = {r["metadata"].get("effective") for r in rows}
    if found != {version["effective"]}:
        return f"시행일 불일치(본문 {sorted(map(str, found))}, 연혁 {version['effective']})"
    missing = missing_form_tables(rows)
    if missing:
        return f"본문이 가리키는 {'·'.join(missing)} 표가 저장되지 않음"
    return None


def missing_form_tables(rows: list[dict]) -> list[str]:
    """본문이 "…와 같다"로 넘긴 별지 가운데 저장 행에 제목이 없는 것. 번호 없는 "별지"는 아무 별지 제목이면 된다."""
    texts = [str(r.get("content") or "") for r in rows]
    referred = {m.group(1) or "" for text in texts for m in FORM_REFERENCE.finditer(text)}
    present = {m.group(1) or "" for text in texts for m in FORM_HEADING.finditer(text)}
    present |= {m.group(1) or "" for r in rows if (m := FORM_ARTICLE.match(str(r.get("article_number") or "")))}
    if "" in present and referred <= {"", "1"}:
        return []  # 본문이 가리키는 별지가 하나뿐이면 번호 없는 "[별지]" 제목이 그 표다
    return [f"별지 {n}".strip() for n in sorted(referred) if n not in present and not (n == "" and present)]


def switched_off_versions(db, adrule_id: str) -> dict[str, int]:
    """원문에서 다시 읽어 바꿀 판본 {doc_id: 행 수}: 켜진 행이 없고 격리 기록이 없는 문서 가운데, 일일 수집이 끈 것(연혁 표시
    없음)과 앞선 저장이 중간에 끊긴 것(`history_pending`)."""
    docs: dict[str, list[dict]] = {}
    projection = {"doc_id": 1, **{f"metadata.{k}": 1 for k in ("is_active", "history", "history_pending", "quarantine")}}
    for row in db[TARGET].find({"metadata.adrule_id": str(adrule_id)}, projection):
        docs.setdefault(str(row["doc_id"]), []).append(row.get("metadata") or {})
    return {doc_id: len(metas) for doc_id, metas in docs.items()
            if all(m.get("is_active") is False and not m.get("quarantine") for m in metas)
            and (any(m.get("history_pending") for m in metas) or not any(m.get("history") for m in metas))}


def _old_row(row: dict, run_id: str) -> dict:
    new = to_adrule_row(row, run_id)
    del new["metadata"]["moved_from"]
    new["metadata"]["history_source"] = HISTORY_SOURCE
    return new


def plan_rows(new_docs: dict[str, list[dict]], stored: list[dict], run_id: str) -> tuple[list[dict], list[tuple]]:
    """새로 읽은 판본 행과 저장된 연혁 행을 한 사슬로. → (넣을 행, [(사슬이 달라지는 저장 행, 지금 값)])"""
    return plan_chain(stored, [_old_row(row, run_id) for rows in new_docs.values() for row in rows])


def _replaced_filter(doc_id: str) -> dict:
    return {"doc_id": doc_id, "metadata.is_active": False}


def inherit_referenced_ids(db, doc_id: str, rows: list[dict]) -> str | None:
    """바꿀 옛 행 가운데 다른 행의 `previous_version_id` 가 가리키는 것은 같은 칸의 새 행이 `_id` 를 이어받는다.

    일일 수집의 현행 행이 꺼진 행을 앞 판본으로 가리키므로, `_id` 가 사라지면 사슬이 끊긴다. 이을 행이 없으면 그 이유."""
    old = list(db[TARGET].find(_replaced_filter(doc_id), {"doc_id": 1, "chunk_id": 1, "article_number": 1}))
    old_ids = [row["_id"] for row in old]
    pointed = {row["metadata"]["previous_version_id"]
               for row in db[TARGET].find({"metadata.previous_version_id": {"$in": old_ids}},
                                          {"metadata.previous_version_id": 1})
               if row["_id"] not in old_ids}
    free = {slot_key(row): row for row in rows}
    for row in old:
        if row["_id"] not in pointed:
            continue
        heir = free.pop(slot_key(row), None)
        if heir is None:
            return f"다른 행이 가리키는 옛 행({row.get('chunk_id')})을 이을 새 행이 없어 바꾸지 않음"
        heir["_id"] = row["_id"]
    return None


def write_version(collection, batch: list[dict], old: list[dict]) -> None:
    """판본 하나를 저장한다. 연혁 표시(`history`)를 마지막에 켜 중간에 끊긴 판본은 공개되지 않는다.
    옛 `_id` 를 이어받은 행은 지우지 않고 제자리에서 바꿔, 가리키는 행이 사라지는 순간이 없다."""
    staged = [{**row, "metadata": {**row["metadata"], "history": False, "history_pending": True}} for row in batch]
    old_ids = [row["_id"] for row in old]
    for row in staged:
        if row["_id"] in old_ids:
            collection.replace_one({"_id": row["_id"]}, row)
    fresh = [row for row in staged if row["_id"] not in old_ids]
    if fresh:
        collection.insert_many(fresh, ordered=False)
    kept = [row["_id"] for row in staged]
    stale = [i for i in old_ids if i not in kept]
    if stale:
        collection.delete_many({"_id": {"$in": stale}})
    collection.update_many({"_id": {"$in": kept}},
                           {"$set": {"metadata.history": True}, "$unset": {"metadata.history_pending": ""}})


def import_rule(db, adrule_id: str, planned: list[dict], extract, *, run_id: str, apply: bool, backup,
                out=print, switched_off: dict[str, int] | None = None) -> dict:
    """한 행정규칙의 계획 판본을 `extract(version)` → (상태, 행) 으로 읽어, 온전한 것만 옛 판본 행으로 넣는다.

    일일 수집이 끈 판본이면 저장된 꺼진 행을 백업하고 새 행으로 바꾼다. 계획이 비어도 저장된 연혁의 사슬은 다시 맞춘다
    (앞선 실행이 중간에 끊긴 경우)."""
    if switched_off is None:
        switched_off = switched_off_versions(db, adrule_id)
    docs, failed = {}, []
    for version in planned:
        try:
            status, rows = extract(version)
            rows = [dict(r) for r in rows if not r["metadata"].get("search_only")]  # 검색 조각은 연혁에 넣지 않는다
            reason = reject_reason(status, rows, version, adrule_id)
            if not reason and version["doc_id"] in switched_off:
                reason = inherit_referenced_ids(db, version["doc_id"], rows)
        except Exception as exc:  # noqa: BLE001 - 그 판본만 실패로 세고 다음 판본을 계속한다
            reason = f"{type(exc).__name__}: {exc}"
        if reason:
            failed.append({"doc_id": version["doc_id"], "effective": version["effective"], "reason": reason})
            out(f"  실패 {version['doc_id']} 시행 {version['effective']}: {reason}")
            continue
        docs[version["doc_id"]] = rows
        replacing = f", 꺼진 행 {switched_off[version['doc_id']]}개 교체" if version["doc_id"] in switched_off else ""
        out(f"  읽음 {version['doc_id']} 시행 {version['effective']}~{version['effective_to']} "
            f"{len(rows)}행 {sum(len(r.get('content') or '') for r in rows):,}자{replacing}")

    stored = [row for row in db[TARGET].find({"metadata.adrule_id": str(adrule_id), "metadata.history": True},
                                             STORED_PROJECTION)
              if str(row["doc_id"]) not in docs]  # 다시 넣는 판본의 행은 새 행으로만 센다
    inserts, relink = plan_rows(docs, stored, run_id)
    replaced = [doc_id for doc_id in docs if doc_id in switched_off]
    report = {"docs": len(docs), "rows": len(inserts), "bytes": sum(row_bytes(r) for r in inserts),
              "replace_docs": len(replaced), "replace_rows": sum(switched_off[d] for d in replaced),
              "relink": len(relink), "failed": failed, "inserted": 0}
    if not apply:
        return report

    def record(entry):
        # 바꾸는 행을 그대로 되살릴 수 있게 ObjectId·날짜 형을 지키는 확장 JSON 으로 남긴다.
        backup.write(json_util.dumps({"collection": TARGET, **entry}, ensure_ascii=False) + "\n")
        backup.flush()

    for doc_id in docs:
        batch = [r for r in inserts if str(r["doc_id"]) == doc_id]
        old = list(db[TARGET].find(_replaced_filter(doc_id))) if doc_id in switched_off else []
        for row in old:
            record({"replaced": True, "row": row})
        old_ids = [row["_id"] for row in old]
        for r in batch:
            if r["_id"] not in old_ids:
                record({"_id": str(r["_id"]), "doc_id": r["doc_id"], "chunk_id": r["chunk_id"]})
        write_version(db[TARGET], batch, old)
        report["inserted"] += len(batch)
    for row, before in relink:
        record({"relink": True, "_id": str(row["_id"]), "before": before})
        db[TARGET].update_one({"_id": row["_id"], "metadata.history": True}, relink_update(row))
    return report


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py import:adrule-history", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--annual", action="store_true",
                        help=f"산재·임금 연도 고시 {len(ANNUAL_NOTICES)}종(기본 {ANNUAL_SINCE_YEAR}년 이후)")
    parser.add_argument("--adrule-id", help="행정규칙ID 하나(예: 최저임금 고시 2002374). --query 와 함께")
    parser.add_argument("--query", help="law.go.kr 검색어 — 버전마다 이름이 달라도 모두 잡히는 말(예: '최저임금 고시')")
    parser.add_argument("--since-year", type=int, default=None, help="이 해 이후에 적용된 버전만(예: 2016)")
    parser.add_argument("--dept-code", default="1492000", help="소관부처 코드(기본 고용노동부)")
    parser.add_argument("--extract", action="store_true", help="미리 보기에서 본문까지 읽어 행 수·크기를 잰다(쓰기 없음)")
    parser.add_argument("--apply", action="store_true", help="실제로 저장한다")
    parser.add_argument("--backup", help="넣은 행의 _id 를 남길 새 파일(`-` 이면 BACKUP_JSONL 줄). --apply 에 필수")
    args = parser.parse_args(argv)
    if args.annual == bool(args.adrule_id) or bool(args.adrule_id) != bool(args.query):
        parser.error("--annual 또는 --adrule-id 와 --query 중 하나를 준다")
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일 | -> 이 필요하다")
    if args.annual and args.since_year is None:
        args.since_year = ANNUAL_SINCE_YEAR
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    targets = ANNUAL_NOTICES if args.annual else ((args.adrule_id, args.query, (args.query,)),)
    from scripts.core.database.mongo_client import get_mongo_db

    db = get_mongo_db()
    run_id = f"adrule-history-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    backup = None
    if args.apply:
        backup = StdoutBackupWriter() if args.backup == STDOUT_BACKUP else open(args.backup, "x", encoding="utf-8")
    total = {"rules": 0, "planned": 0, "docs": 0, "rows": 0, "bytes": 0, "inserted": 0,
             "replace_docs": 0, "replace_rows": 0, "relink": 0}
    failed: list[dict] = []
    try:
        with tempfile.TemporaryDirectory() as tmp:
            def extract(version):
                return asyncio.run(_scrape(version, tmp, args.dept_code))

            for adrule_id, name, queries in targets:
                try:
                    rows = [row for query in queries for row in search_versions(query)]
                    # 꺼진 판본(연혁 표시 없음)은 계획에 남겨 다시 읽는다.
                    existing = existing_doc_ids(db, adrule_id)
                    switched_off = switched_off_versions(db, adrule_id)
                    planned = plan_history(rows, adrule_id, existing - set(switched_off), args.since_year)
                    if not any(str(r.get("행정규칙ID")) == str(adrule_id) for r in rows):
                        raise ValueError("검색 결과에 이 행정규칙ID 가 없음")
                except Exception as exc:  # noqa: BLE001 - 그 규칙만 실패로 보고한다
                    failed.append({"doc_id": adrule_id, "effective": "", "reason": f"{name} 연혁 조회 실패: {exc}"})
                    print(failed[-1]["reason"])
                    continue
                total["rules"] += 1
                total["planned"] += len(planned)
                years = ", ".join(f"{v['effective']}({v['doc_id']})" for v in planned)
                print(f"[{adrule_id}] {name}: 넣을 과거 버전 {len(planned)}건 — {years or '없음'}")
                replacing = [v["doc_id"] for v in planned if v["doc_id"] in switched_off]
                if replacing:
                    print(f"  교체 대상(꺼진 행): {', '.join(f'{d} {switched_off[d]}행' for d in replacing)}")
                stale = {d: nxt for d, nxt in same_day_replaced(rows, adrule_id).items()
                         if d in existing and d not in switched_off}
                if stale:
                    print("  정리 대상(같은 시행일의 뒤 발령본 있음): " + ", ".join(f"{d}(뒤 {n})" for d, n in stale.items()))
                if not (args.apply or (args.extract and planned)):
                    continue
                try:
                    report = import_rule(db, adrule_id, planned, extract, run_id=run_id, apply=args.apply, backup=backup,
                                         switched_off=switched_off)
                except Exception as exc:  # noqa: BLE001 - DB 오류는 그 규칙의 실패로 남기고 다음 실행이 사슬을 맞춘다
                    failed.append({"doc_id": adrule_id, "effective": "", "reason": f"{name} 저장 실패: {exc}"})
                    print(failed[-1]["reason"])
                    continue
                failed.extend(report.pop("failed"))
                for key, value in report.items():
                    total[key] = total.get(key, 0) + value
    finally:
        if backup is not None:
            backup.close()
    mode = "저장" if args.apply else ("본문 미리 보기(쓰기 없음)" if args.extract else "계획(쓰기 없음)")
    print(f"[{mode}] run_id={run_id} {json.dumps(total, ensure_ascii=False)} 실패 {len(failed)}건")
    for f in failed:
        print(f"  실패 {f['doc_id']} {f['effective']}: {f['reason']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
