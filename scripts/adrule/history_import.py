"""행정규칙 과거 버전(연혁) 넣기 — `python3 manual.py import:adrule-history`.

해마다 새로 고시되는 행정규칙(예: "2025년도 사업종류별 산재보험료율")은 law.go.kr 에서 같은 행정규칙ID(adrule_id)의 연혁으로
이어진다. 일일 크롤링은 현행·시행예정만 `adrule` 에 켜 두므로, 지난 해의 고시를 근거로 인용하려면 과거 버전을 따로 넣어야 한다.

- 저장 위치는 `adrule` 의 **옛 판본 행**(`metadata.is_active=false`·`history=true`)이다. 현행 판정·시행예정 비교는 켜진 행만
  읽으므로 건드리지 않고, 서버는 이 행을 고시 연혁으로 읽어 공개한다. 임베딩 칸은 쓰지 않는다.
- 본문은 일일 크롤링과 같은 경로(상세 페이지 + 첨부 원본 추출, 같은 저장 함수)로 읽되 **메모리에 먼저 받는다**. 온전히 읽은
  판본만 `adrule` 에 넣고, 실패·일부 추출·행정규칙ID·시행일 불일치 판본은 넣지 않고 실패로 보고한다(다음 실행에서 다시 시도).
- 추출 서버(DOCUMENT_EXTRACTION_URL)가 필요하므로 운영에서는 크롤러 ECS 태스크로 돌린다(docs/manual-tasks.md).
- 적용 종료일이 오늘(KST) 이후인 판본(지금 시행 중·시행 예정)은 넣지 않는다. 일일 수집이 켜진 행으로 맡는다.
- "…안 고시"(결정 전 공고)와 자기 시행일에 뒤 발령본으로 바뀐 버전(적용된 날이 없다)은 넣지 않는다.
- 각 버전에 적용 종료일(effective_to = 다음 버전 시행일 전날)과 다음 버전 doc_id(superseded_by)를 남긴다.
- **기존 행은 지우거나 교체하지 않는다.** `adrule` 에 이미 있는 판본(행정규칙ID 나 doc_id 로 찾는다)은 다시 넣지 않는다.
  일일 수집이 꺼 둔 판본은 "이미 있음(꺼진 판본)"으로 알리기만 한다.
- 새 판본의 적용 기간이 이미 저장된 연혁 판본의 기간과 겹치면(저장 행의 종료일·다음 판본이 이번 계획과 다름) 새 판본을
  "불일치" 보류한다. 저장 행은 고치지 않는다.
- 같은 시행일의 앞 발령본이 이미 연혁에 있으면 뒤 발령본은 보류한다. 같은 시행일 판본 가운데 발령일자가 빠진 것이 있으면
  순서를 추정하지 않고 그 판본들과 바로 앞 판본을 보류한다.
- `--annual` 은 판본 시행일 사이가 1년(늦은 고시를 감안해 397일)을 넘는 규칙을 통째로 실패로 둔다(검색이 중간 판본을 놓치면
  앞 판본의 종료일·다음 판본이 틀린다).
- 저장은 연혁 표시를 마지막에 켠다. 중간에 실패하면 이번에 넣은 행을 되돌린다. 프로세스가 끊겨 `history_pending` 이 남은
  판본은 다음 `--apply` 가 그 판본을 **다시 쓰기 직전에** 그 실행이 넣은 행 전체(일부가 이미 공개됐어도)를 백업하고 지운다.
  이번에 다시 쓰지 않으면(읽기 실패·보류·대상 밖) 남겨 두고 실패로 보고한다(되돌릴 수 없는 중단 저장도 실패다).
- 다음 판본을 이번에 넣지 못하거나(실패·보류) `adrule` 에도 이번 삽입에도 없으면 앞 판본도 보류한다(없는 판본을 가리키지 않게).
  그래서 최신 판본부터 넣는다. 일일 수집이 꺼 둔 행은 저장된 것으로 본다.
- 본문이 "별지(N)와 같다"는데 그 번호의 별지가 저장 행에 없는 판본은 넣지 않는다(별지 단위는 저장 경로가 빈 서식으로 보고 뺀다).
  설계상 거절이라 '보류'로 세고 종료 코드에는 넣지 않는다.
- 이미 있는 연혁 행은 사슬 칸(`version`·`previous_version_id`)만 바뀔 수 있고, 현행 행은 바꾸지 않는다.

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
from datetime import date, datetime, timedelta, timezone

from scripts.core.lawgokr_openapi import search
from bson import json_util

from scripts.core.adrule_history_chain import STORED_PROJECTION, plan_chain, relink_update, version_sort_key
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
KST = timezone(timedelta(hours=9))
ANNUAL_SINCE_YEAR = 2015  # 법령 과거 시행본(import:law-history)과 같은 시작 해
ANNUAL_GAP_LIMIT_DAYS = 397  # 1년 + 한 달(해를 넘겨 늦게 시행한 고시)
FORM_OPEN, FORM_CLOSE = r"\[<【〔「", r"\]>】〕」"  # 별지를 감싸는 괄호
FORM_REJECT = "본문이 가리키는"  # 설계상 거절(보류) 사유의 머리말
# 본문이 표를 별지로 넘기는 말("별지와 같다"·"별지 제1호와 같다"). "…호 서식과 같다", "…와 같은 신청서"는 빈 양식을 가리키므로
# 해당하지 않는다.
FORM_REFERENCE = re.compile(
    r"별지(?:\s*(?:제\s*)?(\d+)\s*호?)?\s*[)" + FORM_CLOSE + r"]?\s*[와과]\s*같"
    r"(?![은이][^.,\n]{0,20}?(?:서식|양식|대장|(?:신청|청구|신고|보고|확인|통지|통보|증명|계획|동의|명세|결정|확약|위임)서))")
# 저장 글 안의 별지 제목 줄("[별지 1]"·"<별지 제1호>"). 본문의 "[별지]와 같다" 는 제목이 아니다.
FORM_HEADING = re.compile(rf"(?m)^\s*[{FORM_OPEN}]\s*별지(?:\s*(?:제\s*)?(\d+)\s*호?)?[^{FORM_CLOSE}\n]{{0,10}}[{FORM_CLOSE}]"
                          r"(?!\s*[와과]\s*같)")
FORM_ARTICLE = re.compile(r"^별지\s*(?:제\s*)?(\d+)?")  # 행의 article_number 가 별지인 경우("별지1"·"별지 제1호")
# 결정 전 공고("2026년 적용 최저임금안 고시")는 확정 고시가 아니다.
DRAFT_TITLE = re.compile(r"안\s*고시\s*$")


# 산재·임금의 해마다 바뀌는 고시(crawler#89): (행정규칙ID, 이름, 연혁 검색어 — 옛 이름까지 잡히는 말).
# 판본 사이가 비지 않은 것만 둔다. 원문 확인이 필요한 9종은 docs/manual-tasks.md 의 목록에 있다.
ANNUAL_NOTICES = (
    ("22271", "최고·최저 보상기준 금액", ("보상기준 금액",)),
    ("2036726", "사업종류별 산재보험료율", ("산재보험료율",)),
    ("22273", "전체 근로자의 임금 평균액의 증감률 및 소비자물가 변동률", ("임금 평균액의 증감률",)),
    ("2036806", "진폐고시임금", ("진폐고시임금",)),
    ("22265", "중·소기업 사업주 산재보험 보수액 및 평균임금", ("사업주에 대한 산재보험료",)),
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
    return sorted(by_doc.values(), key=lambda v: version_sort_key(v["effective"], v["promulgation_date"], v["doc_id"]))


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


def year_gaps(rows: list[dict], adrule_id: str, since_year: int | None) -> list[str]:
    """해마다 나오는 고시인데 판본 사이가 1년 넘게 빈 곳. 넣는 범위(since_year 이후)만 본다."""
    effective = sorted({v["effective"] for v in _ordered_versions(rows, adrule_id)})
    return [f"{a}→{b}" for a, b in zip(effective, effective[1:])
            if (date.fromisoformat(b) - date.fromisoformat(a)).days > ANNUAL_GAP_LIMIT_DAYS
            and (not since_year or b > f"{since_year}-01-01")]


def blocked_versions(rows: list[dict], adrule_id: str, stored: dict[str, list[dict]]) -> dict[str, str]:
    """{doc_id: 보류 사유} — 같은 시행일 판본의 순서를 알 수 없거나, 이미 연혁에 있는 판본과 겹치는 것."""
    ordered = _ordered_versions(rows, adrule_id)
    days: dict[str, list[dict]] = {}
    for v in ordered:
        days.setdefault(v["effective"], []).append(v)
    undecided = {v["doc_id"] for group in days.values()
                 if len(group) > 1 and any(not v["promulgation_date"] for v in group) for v in group}
    blocked = {doc_id: "같은 시행일 판본의 발령일자가 빠져 순서를 알 수 없음" for doc_id in undecided}
    for v in plan_history(rows, adrule_id, set()):
        if v["superseded_by"] in undecided:
            blocked.setdefault(v["doc_id"], "다음 판본을 정할 수 없음(같은 시행일 판본의 발령일자 누락)")
    public = {v["effective"]: v["doc_id"] for v in ordered
              if any(m.get("history") for m in stored.get(v["doc_id"], []))}
    for v in ordered:
        if public.get(v["effective"], v["doc_id"]) != v["doc_id"]:
            blocked[v["doc_id"]] = f"같은 시행일의 {public[v['effective']]} 이 이미 연혁에 있음"
    return blocked


def overlapping_stored(planned: list[dict], stored: dict[str, list[dict]]) -> dict[str, str]:
    """{doc_id: 보류 사유} — 적용 기간이 저장된 연혁 판본과 겹치는 새 판본. 저장 행을 고치지 않으므로 넣으면 기간이 겹친
    두 판본이 함께 공개된다."""
    periods = [(doc_id, str(m.get("effective") or ""), str(m.get("effective_to") or ""), m.get("superseded_by"))
               for doc_id, metas in stored.items() for m in metas[:1] if m.get("history")]
    found = {}
    for v in planned:
        for doc_id, start, end, nxt in periods:
            if doc_id != v["doc_id"] and start and end and start <= v["effective_to"] and v["effective"] <= end:
                found[v["doc_id"]] = f"불일치: 저장된 판본 {doc_id}({start}~{end}, 다음 {nxt})과 적용 기간이 겹침"
                break
    return found


def grouped(entries: list[dict]) -> list[str]:
    """보류 목록 출력: 사유가 같은 판본은 한 줄로 묶는다."""
    by_reason: dict[str, list[str]] = {}
    for entry in entries:
        by_reason.setdefault(entry["reason"], []).append(f"{entry['doc_id']}({entry['effective']})")
    return [f"  보류 {len(docs)}건 {', '.join(docs)}: {reason}" for reason, docs in by_reason.items()]


def split_daily_owned(planned: list[dict], today: str) -> tuple[list[dict], list[dict]]:
    """(넣을 과거 판본, 일일 수집 몫). 적용 종료일이 오늘 이후면 아직 현행이거나 시행 예정이다 — 꺼진 행으로 넣으면
    일일 수집이 '이미 있음'으로 보고 켜진 행을 만들지 않는다."""
    return ([v for v in planned if v["effective_to"] < today], [v for v in planned if v["effective_to"] >= today])


def history_meta(version: dict) -> dict:
    """과거 버전 행 metadata 에 더할 값."""
    return {
        "history": True,
        "is_upcoming": False,
        "effective_to": version["effective_to"],
        "superseded_by": version["superseded_by"],
    }


def stored_versions(db, adrule_id: str, doc_ids) -> dict[str, list[dict]]:
    """`adrule` 에 이미 있는 판본 {doc_id: 행 metadata}. 행정규칙ID 로도, 연혁의 doc_id 로도 찾는다(행정규칙ID 없이 저장된
    행이 있어도 같은 판본이 두 벌 되지 않게)."""
    projection = {"doc_id": 1, **{f"metadata.{k}": 1 for k in ("is_active", "history", "history_pending", "history_source", "history_run_id",
                                                       "effective", "effective_to", "superseded_by")}}
    found: dict = {}
    for flt in ({"metadata.adrule_id": str(adrule_id)}, {"doc_id": {"$in": sorted(doc_ids)}}):
        for row in db[TARGET].find(flt, projection):
            found[row["_id"]] = row
    docs: dict[str, list[dict]] = {}
    for row in found.values():
        docs.setdefault(str(row["doc_id"]), []).append(row.get("metadata") or {})
    return docs


def switched_off(stored: dict[str, list[dict]]) -> list[str]:
    """일일 수집이 꺼 둔 판본(켜진 행도 연혁 표시도 없음). 알리기만 하고 건드리지 않는다."""
    return sorted(doc_id for doc_id, metas in stored.items()
                  if all(m.get("is_active") is False and not m.get("history") and not m.get("history_pending")
                         for m in metas))


def interrupted(stored: dict[str, list[dict]]) -> list[str]:
    """앞선 저장이 중간에 끊긴 판본(`history_pending` 행이 있음. 일부 행은 이미 공개됐을 수 있다)."""
    return sorted(doc_id for doc_id, metas in stored.items() if any(m.get("history_pending") for m in metas))


def recoverable(stored: dict[str, list[dict]]) -> dict[str, list[str]]:
    """중단된 저장 가운데 되돌리고 다시 넣을 수 있는 것 {doc_id: 그때의 run_id}. 모든 행이 이 도구가 그 실행에서 넣은
    것일 때만이다."""
    found = {}
    for doc_id in interrupted(stored):
        metas = stored[doc_id]
        runs = {m.get("history_run_id") for m in metas if m.get("history_pending")}
        if all(m.get("history_source") == HISTORY_SOURCE and m.get("history_run_id") in runs
               and m.get("is_active") is False for m in metas):
            found[doc_id] = sorted(map(str, runs))
    return found


def remove_interrupted(collection, doc_id: str, runs: list[str], record) -> int:
    """중단된 저장이 넣은 행을 백업하고 지운다(이 도구가 넣은 꺼진 행만)."""
    flt = {"doc_id": doc_id, "metadata.history_source": HISTORY_SOURCE, "metadata.history_run_id": {"$in": runs},
           "metadata.is_active": False}
    for row in collection.find(flt):
        record({"removed_interrupted": True, "row": row})
    return collection.delete_many(flt).deleted_count


def missing_successors(planned: list[dict], stored: dict[str, list[dict]]) -> set:
    """다음 판본 가운데 `adrule` 에 없고 이번에 넣을 것도 아닌 doc_id(끊긴 저장은 없는 것으로 본다)."""
    present = (set(stored) - set(interrupted(stored))) | {v["doc_id"] for v in planned}
    return {v["superseded_by"] for v in planned} - present


def hold_predecessors(planned: list[dict], unavailable: set) -> list[tuple[dict, str]]:
    """다음 판본을 넣지 못하는 앞 판본 [(판본, 사유)]. 최신부터 거슬러 이어 보류하고 `unavailable` 에 더한다.
    사유에는 줄줄이 보류의 시작 판본을 적는다(한 사유로 묶인다)."""
    held, roots = [], {}
    for v in sorted(planned, key=lambda v: v["effective"], reverse=True):
        if v["doc_id"] not in unavailable and v["superseded_by"] in unavailable:
            unavailable.add(v["doc_id"])
            root = roots[v["doc_id"]] = roots.get(v["superseded_by"], v["superseded_by"])
            held.append((v, f"다음 판본 {root} 을 넣지 못해 함께 보류"))
    return held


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
    status = (result or {}).get("status", "failed")
    if status != "success" and (result or {}).get("error"):
        status = f"{status}: {result['error']}"
    return status, rows


def reject_reason(status: str, rows: list[dict], version: dict, adrule_id: str) -> str | None:
    """이 판본을 넣지 않을 이유(없으면 None). `adrule` 의 옛 판본 행은 바로 공개되므로 온전한 것만 받는다."""
    if status != "success":
        return f"저장 실패(본문·별표를 읽지 못함, {status})"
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
        return f"{FORM_REJECT} {'·'.join(missing)} 표가 저장되지 않음"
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


def _old_row(row: dict, run_id: str) -> dict:
    new = to_adrule_row(row, run_id)
    del new["metadata"]["moved_from"]
    new["metadata"]["history_source"] = HISTORY_SOURCE
    return new


def plan_rows(new_docs: dict[str, list[dict]], stored: list[dict], run_id: str) -> tuple[list[dict], list[tuple]]:
    """새로 읽은 판본 행과 저장된 연혁 행을 한 사슬로. → (넣을 행, [(사슬이 달라지는 저장 행, 지금 값)])"""
    return plan_chain(stored, [_old_row(row, run_id) for rows in new_docs.values() for row in rows])


def write_version(collection, batch: list[dict]) -> None:
    """판본 하나의 행을 넣는다. 연혁 표시(`history`)를 마지막에 켜 중간에 끊긴 판본은 공개되지 않고, 실패하면 이번에 넣은
    행만 되돌린다."""
    staged = [{**row, "metadata": {**row["metadata"], "history": False, "history_pending": True}} for row in batch]
    ids = [row["_id"] for row in staged]
    try:
        collection.insert_many(staged, ordered=False)
        collection.update_many({"_id": {"$in": ids}},
                               {"$set": {"metadata.history": True}, "$unset": {"metadata.history_pending": ""}})
    except Exception:
        try:
            collection.delete_many({"_id": {"$in": ids}})
        except Exception as exc:  # noqa: BLE001 - 남은 행은 공개되지 않고 다음 계획에 '중단된 저장'으로 보인다
            logger.warning(f"넣다 만 행을 되돌리지 못함: {type(exc).__name__}")
        raise


def import_rule(db, adrule_id: str, planned: list[dict], extract, *, run_id: str, apply: bool, backup,
                out=print, broken: dict[str, list[str]] | None = None, blocked: set | None = None) -> dict:
    """한 행정규칙의 계획 판본을 `extract(version)` → (상태, 행) 으로 읽어, 온전한 것만 옛 판본 행으로 넣는다.

    계획이 비어도 저장된 연혁의 사슬은 다시 맞춘다(앞선 실행이 중간에 끊긴 경우)."""
    docs, failed, held = {}, [], []
    effective = {v["doc_id"]: v["effective"] for v in planned}
    for version in planned:
        try:
            status, rows = extract(version)
            rows = [dict(r) for r in rows if not r["metadata"].get("search_only")]  # 검색 조각은 연혁에 넣지 않는다
            reason = reject_reason(status, rows, version, adrule_id)
        except Exception as exc:  # noqa: BLE001 - 그 판본만 실패로 세고 다음 판본을 계속한다
            reason = f"{type(exc).__name__}: {exc}"
        if reason:
            design = reason.startswith(FORM_REJECT)
            (held if design else failed).append(
                {"doc_id": version["doc_id"], "effective": version["effective"], "reason": reason})
            out(f"  {'보류' if design else '실패'} {version['doc_id']} 시행 {version['effective']}: {reason}")
            continue
        docs[version["doc_id"]] = rows
        out(f"  읽음 {version['doc_id']} 시행 {version['effective']}~{version['effective_to']} "
            f"{len(rows)}행 {sum(len(r.get('content') or '') for r in rows):,}자")

    unavailable = set(blocked or ()) | {entry["doc_id"] for entry in failed + held}
    for version, reason in hold_predecessors(planned, unavailable):
        docs.pop(version["doc_id"], None)
        held.append({"doc_id": version["doc_id"], "effective": version["effective"], "reason": reason})
        out(f"  보류 {version['doc_id']} 시행 {version['effective']}: {reason}")

    def stored() -> list[dict]:
        return list(db[TARGET].find({"metadata.adrule_id": str(adrule_id), "metadata.history": True}, STORED_PROJECTION))

    inserts, relink = plan_rows(docs, stored(), run_id)
    report = {"docs": len(docs), "rows": len(inserts), "bytes": sum(row_bytes(r) for r in inserts),
              "relink": len(relink), "failed": failed, "held": held, "inserted": 0, "removed": 0}
    if not apply:
        return report

    def record(entry):
        # 확장 JSON 으로 남겨 ObjectId 형이 지켜진다(그대로 지우기·되돌리기에 쓴다).
        backup.write(json_util.dumps({"collection": TARGET, **entry}, ensure_ascii=False) + "\n")
        backup.flush()

    # 최신 판본부터 넣는다: 앞 판본이 가리키는 다음 판본이 늘 먼저 있다. 판본마다 지금 저장된 행 기준으로 사슬을 계산하고,
    # 뒤에 넣은 옛 판본에 맞춰 마지막에 한 번 더 잇는다.
    rewritten: set = set()
    for version in sorted((v for v in planned if v["doc_id"] in docs), key=lambda v: v["effective"], reverse=True):
        doc_id = version["doc_id"]
        if version["superseded_by"] in unavailable:
            unavailable.add(doc_id)
            reason = f"다음 판본 {version['superseded_by']} 을 넣지 못해 함께 보류"
            held.append({"doc_id": doc_id, "effective": version["effective"], "reason": reason})
            out(f"  보류 {doc_id} 시행 {version['effective']}: {reason}")
            continue
        try:
            if doc_id in (broken or {}):  # 다시 쓸 수 있을 때만, 쓰기 직전에 반쪽 저장을 걷어 낸다
                report["removed"] += remove_interrupted(db[TARGET], doc_id, broken[doc_id], record)
                rewritten.add(doc_id)
            batch, _ = plan_rows({doc_id: docs[doc_id]}, stored(), run_id)
            for r in batch:
                record({"_id": r["_id"], "doc_id": r["doc_id"], "chunk_id": r["chunk_id"]})
            write_version(db[TARGET], batch)
            report["inserted"] += len(batch)
        except Exception as exc:  # noqa: BLE001 - 그 판본(과 앞 판본)만 빠지고 나머지는 계속한다
            unavailable.add(doc_id)
            failed.append({"doc_id": doc_id, "effective": effective[doc_id], "reason": f"저장 실패: {exc}"})
            out(f"  저장 실패 {doc_id} 시행 {effective[doc_id]}: {exc}")
    for doc_id in sorted(set(broken or {}) - rewritten):
        reason = "중단된 저장을 그대로 둠(이번에 다시 쓰지 않음, 일부 행이 공개돼 있을 수 있음)"
        failed.append({"doc_id": doc_id, "effective": effective.get(doc_id, ""), "reason": reason})
        out(f"  실패 {doc_id}: {reason}")

    report["relink"] = 0
    row = {}
    try:
        _, relink = plan_rows({}, stored(), run_id)
        for row, before in relink:
            record({"relink": True, "_id": row["_id"], "before": before})
            db[TARGET].update_one({"_id": row["_id"], "metadata.history": True}, relink_update(row))
            report["relink"] += 1
    except Exception as exc:  # noqa: BLE001 - 사슬은 다음 실행이 다시 맞춘다. 넣은 수는 그대로 보고한다
        failed.append({"doc_id": row.get("doc_id", adrule_id),
                       "effective": (row.get("metadata") or {}).get("effective", ""), "reason": f"저장 실패: {exc}"})
        out(f"  저장 실패(사슬): {exc}")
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
    run_id = f"adrule-history-{datetime.now(KST).strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    backup = None
    if args.apply:
        backup = StdoutBackupWriter() if args.backup == STDOUT_BACKUP else open(args.backup, "x", encoding="utf-8")
    total = {"rules": 0, "planned": 0, "switched_off": 0, "docs": 0, "rows": 0, "bytes": 0, "inserted": 0, "relink": 0,
             "removed": 0}
    failed: list[dict] = []
    held: list[dict] = []
    today = datetime.now(KST).date().isoformat()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            def extract(version):
                return asyncio.run(_scrape(version, tmp, args.dept_code))

            for adrule_id, name, queries in targets:
                try:
                    rows = [row for query in queries for row in search_versions(query)]
                    stored = stored_versions(db, adrule_id, [v["doc_id"] for v in _ordered_versions(rows, adrule_id)])
                    broken = recoverable(stored)  # 되돌리고 다시 넣을 것은 없는 것으로 보고 계획한다
                    stuck = [d for d in interrupted(stored) if d not in broken]
                    stored = {d: metas for d, metas in stored.items() if d not in broken}
                    planned, daily_owned = split_daily_owned(
                        plan_history(rows, adrule_id, set(stored), args.since_year), today)
                    if not any(str(r.get("행정규칙ID")) == str(adrule_id) for r in rows):
                        raise ValueError("검색 결과에 이 행정규칙ID 가 없음")
                    if args.annual and (gaps := year_gaps(rows, adrule_id, args.since_year)):
                        raise ValueError(f"판본 사이가 1년 넘게 빔(중간 판본을 놓쳤을 수 있음): {', '.join(gaps)}")
                except Exception as exc:  # noqa: BLE001 - 그 규칙만 실패로 보고한다
                    failed.append({"doc_id": adrule_id, "effective": "", "reason": f"{name} 연혁 확인 실패: {exc}"})
                    print(failed[-1]["reason"])
                    continue
                total["rules"] += 1
                off = switched_off(stored)
                blocked = blocked_versions(rows, adrule_id, stored)
                for doc_id, reason in overlapping_stored(planned, stored).items():
                    blocked.setdefault(doc_id, reason)
                missing = missing_successors(planned, stored)
                unavailable = set(blocked) | missing
                for version, reason in hold_predecessors(planned, unavailable):
                    blocked[version["doc_id"]] = (
                        f"다음 판본 {version['superseded_by']} 이 adrule 에 없고 이번에 넣지도 않아 보류"
                        if version["superseded_by"] in missing else reason)
                entries = [{"doc_id": v["doc_id"], "effective": v["effective"], "reason": blocked[v["doc_id"]]}
                           for v in planned if v["doc_id"] in blocked]
                held.extend(entries)
                for line in grouped(entries):
                    print(line)
                planned = [v for v in planned if v["doc_id"] not in blocked]
                total["planned"] += len(planned)
                years = ", ".join(f"{v['effective']}({v['doc_id']})" for v in planned)
                print(f"[{adrule_id}] {name}: 넣을 과거 버전 {len(planned)}건 — {years or '없음'}")
                if daily_owned:
                    print("  일일 수집 몫(현행·시행예정, 넣지 않음): "
                          + ", ".join(f"{v['doc_id']}({v['effective']})" for v in daily_owned))
                if off:
                    total["switched_off"] += len(off)
                    print(f"  이미 있음(꺼진 판본 {len(off)}건, 건드리지 않음): {', '.join(off)}")
                if broken:
                    print(f"  중단된 저장(--apply 가 다시 쓰는 판본만 그때 넣은 행을 지우고 넣음): {', '.join(broken)}")
                if stuck:
                    print(f"  중단된 저장(이 도구가 넣은 것만이 아니라 건드리지 않음 — 확인 필요): {', '.join(stuck)}")
                    failed.extend({"doc_id": d, "effective": "", "reason": "중단된 저장이 남아 있음(수동 확인 필요)"}
                                  for d in stuck)
                stale = {d: nxt for d, nxt in same_day_replaced(rows, adrule_id).items()
                         if d in stored and d not in blocked}
                if stale:
                    print("  정리 대상(같은 시행일의 뒤 발령본 있음): " + ", ".join(f"{d}(뒤 {n})" for d, n in stale.items()))
                if not (args.apply or (args.extract and planned)):
                    continue
                try:
                    report = import_rule(db, adrule_id, planned, extract, run_id=run_id, apply=args.apply, backup=backup,
                                         broken=broken, blocked=set(blocked) | missing)
                except Exception as exc:  # noqa: BLE001 - DB 오류는 그 규칙의 실패로 남기고 다음 실행이 사슬을 맞춘다
                    failed.append({"doc_id": adrule_id, "effective": "", "reason": f"{name} 저장 실패: {exc}"})
                    print(failed[-1]["reason"])
                    continue
                failed.extend(report.pop("failed"))
                held.extend(report.pop("held"))
                for key, value in report.items():
                    total[key] = total.get(key, 0) + value
    finally:
        if backup is not None:
            backup.close()
    mode = "저장" if args.apply else ("본문 미리 보기(쓰기 없음)" if args.extract else "계획(쓰기 없음)")
    print(f"[{mode}] run_id={run_id} {json.dumps(total, ensure_ascii=False)} 실패 {len(failed)}건 · 보류 {len(held)}건")
    for line in grouped(held):
        print(line)
    for f in failed:
        print(f"  실패 {f['doc_id']} {f['effective']}: {f['reason']}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
