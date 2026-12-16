"""법령 대표 행 metadata 에 부칙·제개정이유·약칭·담당부서·조문 시행일·삭제 조문·서식 목록을 채운다(manage fix:law-meta, 기본 미리 보기).

대상은 `law` 의 켜진 문서 전부(현행·시행 예정, 일일 목록에 없는 문서 포함). 문서마다 상세 API(`target=law&MST=`)를 한 번 부른다.
칸의 뜻과 대표 행 고르는 법은 `scripts/core/law_meta.py`. 일일 수집은 새로 저장하는 문서에만 같은 칸을 넣으므로,
이미 저장된 문서는 이 도구로 한 번 채운다.

본문(`content`)·`content_hash`·`embedding_hash`·임베딩은 건드리지 않는다. 값이 바뀐 대표 행만 `metadata.updated_at` 을 갱신한다.
저장된 칸이 이번 응답에서 안 나오면 기본은 그대로 둔다. `--unset-vanished` 를 함께 줄 때만, 그것도 응답에 근거가 있는 칸
(`law_meta.removable_keys`: 약칭·조문 시행일·서식)만 지운다. 미리 보기의 `unset_keys`(지울 수 있는 칸)·`kept_keys`(근거가
없어 두는 칸)와 '지울 칸' 줄로 먼저 확인한다.
되돌리려면 대표 행에서 일곱 칸을 지우고 다시 채운다(원본 응답에서 만든 값이라 따로 백업하지 않는다).
한 문서의 해석·쓰기 실패는 `parse_failed`·`write_failed` 로 세고 다음 문서를 계속한다. 다시 받으면 고쳐질 수 있는 것(서식 목록·조문 단위
원소·링크 값, A)을 읽지 못한 문서는 `parse_failed` 이고 쓰지 않는다. 다시 받아도 같은 원자료 모양(`meta_shape`·`meta_exception`·`no_body`, C)은
건수만 세고 읽은 칸은 쓴다(분류: docs/failure-classification.md). 조회 실패·`parse_failed`·`write_failed` 가 하나라도 있으면 종료코드 1.
대표 행·MST 없는 문서는 건수만 보인다.

    python3 manual.py fix:law-meta                       # 미리 보기(운영 DB 읽기만 + 상세 API 호출)
    python3 manual.py fix:law-meta --samples 3           # 표본 diff 를 더 보기
    python3 manual.py fix:law-meta --doc-id 285279       # 이 문서만
    python3 manual.py fix:law-meta --apply               # 운영 DB 에 쓴다
    python3 manual.py fix:law-meta --apply --unset-vanished   # 원문에서 없어진 칸도 지운다
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlparse

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.failure_class import details, outcome  # noqa: E402
from scripts.core.law_meta import META_KEYS, read_document_meta, removable_keys  # noqa: E402
from scripts.core.lawgokr_stable_id import fetch_record  # noqa: E402

REQUEST_INTERVAL_SECONDS = 1.2
# 실패(failure_class A): 하나라도 있으면 종료코드 1. 본체 없음·메타 칸 모양·해석 예외(C)와 대표 행·MST 없는 문서(B)는 다시 해도
# 같아 건수만 보인다
FAILURE_KEYS = ("fetch_failed", "parse_failed", "write_failed")
UNSET_LINES = 20  # '지울 칸' 줄은 앞에서 이만큼만(전체 건수는 unset_keys)
PROJECTION = {"doc_id": 1, "article_number": 1, "metadata.article_index": 1, "metadata.source_url": 1,
              "metadata.effective": 1, "metadata.is_upcoming": 1, **{f"metadata.{k}": 1 for k in META_KEYS}}


def representative(rows: List[dict]) -> Optional[dict]:
    """문서의 대표 행: 별표가 아닌 조문 행 중 article_index 가 가장 앞선 행(없으면 별표 포함 전체에서)."""
    def index(row):
        value = (row.get("metadata") or {}).get("article_index")
        return value if isinstance(value, (int, float)) else float("inf")
    articles = [r for r in rows if not str(r.get("article_number") or "").startswith("별표")]
    pool = articles or rows
    return min(pool, key=lambda r: (index(r), str(r.get("_id")))) if pool else None


def law_mst(doc_id: str, source_url: Optional[str]) -> Optional[str]:
    """상세 API 의 MST(법령일련번호). 주소의 lsiSeq 가 정본이고 없으면 doc_id 의 시행일 꼬리표를 뗀 값."""
    if source_url:
        value = (parse_qs(urlparse(source_url).query).get("lsiSeq") or [None])[0]
        if value:
            return value
    base = str(doc_id or "").split("-")[0]
    return base if base.isdigit() else None


def plan_row(row: dict, wanted: Dict[str, object]) -> Dict[str, object]:
    """저장된 칸과 달라진 칸만 {칸: 값}."""
    stored = row.get("metadata") or {}
    return {key: value for key, value in wanted.items() if stored.get(key) != value}


def vanished_keys(row: dict, wanted: Dict[str, object]) -> List[str]:
    """저장돼 있는데 이번 응답에서 안 나온 META_KEYS 칸. 지울지는 removable_keys 가 가른다."""
    stored = row.get("metadata") or {}
    return [key for key in META_KEYS if key in stored and key not in wanted]


def stored_documents(collection, doc_ids: Optional[set] = None) -> Dict[str, List[dict]]:
    query = {"metadata.is_active": True, "metadata.search_only": {"$ne": True}}
    if doc_ids:
        query["doc_id"] = {"$in": sorted(doc_ids)}
    documents: Dict[str, List[dict]] = {}
    for row in collection.find(query, PROJECTION):
        documents.setdefault(str(row["doc_id"]), []).append(row)
    return documents


def run(db, *, doc_ids: Optional[set] = None, apply: bool = False, samples: int = 2, limit: int = 0,
        unset_vanished: bool = False, fetch: Callable = fetch_record, sleep: Callable = time.sleep, out=print) -> dict:
    collection = db["law"]
    documents = stored_documents(collection, doc_ids)
    stat = {"documents": len(documents), "fetch_failed": 0, "no_body": 0, "unchanged": 0, "to_write": 0,
            "written": 0, "no_representative": 0, "no_mst": 0, "keys": {k: 0 for k in META_KEYS},
            "deleted_total": 0, "docs_with_deleted": 0, "docs_with_later_deleted": 0, "forms_total": 0, "max_meta_bytes": 0,
            "total_meta_bytes": 0, "parse_failed": 0, "write_failed": 0, "meta_shape": 0, "meta_exception": 0, "unset_keys": {k: 0 for k in META_KEYS},
            "kept_keys": {k: 0 for k in META_KEYS}}
    shown = unset_lines = 0
    for number, (doc_id, rows) in enumerate(sorted(documents.items()), start=1):
        if limit and number > limit:
            break
        rep = representative(rows)
        if not rep:
            stat["no_representative"] += 1
            continue
        mst = law_mst(doc_id, (rep.get("metadata") or {}).get("source_url"))
        if not mst:
            stat["no_mst"] += 1
            continue
        record = fetch("law", mst)
        sleep(REQUEST_INTERVAL_SECONDS)
        if record is None:
            stat["fetch_failed"] += 1
            out(f"  조회 실패: {doc_id} (MST {mst})")
            continue
        wanted, found = read_document_meta(record)
        failures = details(found)
        warnings = [f for f in found if outcome(f.reason) == "warn"]
        if failures:  # 일부만 읽은 값으로 저장된 칸을 덮지 않는다(A: 다시 받으면 고쳐질 수 있다)
            stat["parse_failed"] += 1
            out(f"  해석 실패: {doc_id} (MST {mst}): {'; '.join(failures)}")
            continue
        for reason in sorted({f.reason for f in warnings}):  # C: 읽은 칸은 쓴다(다시 받아도 같아 경고 건수만 남긴다)
            stat[reason] += 1
        if warnings:
            out(f"  해석 경고: {doc_id} (MST {mst}): {'; '.join(f.detail for f in warnings)} — 읽은 칸은 쓴다")
        excepted = any(f.reason == "meta_exception" for f in warnings)  # 아무것도 읽지 못했으면 칸을 지우지도 않는다
        if not wanted and (excepted or not removable_keys(record)):
            if not excepted:
                stat["no_body"] += 1
                out(f"  법령 본체 없음: {doc_id} (MST {mst})")
            continue
        size = len(json.dumps(wanted, ensure_ascii=False).encode())
        stat["max_meta_bytes"] = max(stat["max_meta_bytes"], size)
        stat["total_meta_bytes"] += size
        deleted = wanted.get("deleted_articles") or []
        stat["deleted_total"] += len(deleted)
        stat["docs_with_deleted"] += bool(deleted)
        stat["docs_with_later_deleted"] += any(d.get("effective") for d in deleted)
        stat["forms_total"] += len(wanted.get("forms") or [])
        for key in wanted:
            stat["keys"][key] += 1
        changed = plan_row(rep, wanted)
        vanished = vanished_keys(rep, wanted)
        evidence = removable_keys(record) if vanished and not excepted else set()
        removable = [key for key in vanished if key in evidence]
        for key in vanished:
            stat["unset_keys" if key in evidence else "kept_keys"][key] += 1
        if removable and unset_lines < UNSET_LINES:
            unset_lines += 1
            out(f"  지울 칸{'' if unset_vanished else '(--unset-vanished 를 줘야 지움)'}: doc_id={doc_id} MST={mst} "
                f"대표 행 {rep.get('article_number')}: {', '.join(removable)}")
        removed = removable if unset_vanished else []
        if not changed and not removed:
            stat["unchanged"] += 1
            continue
        stat["to_write"] += 1
        if shown < samples:
            shown += 1
            out(f"  [표본] doc_id={doc_id} MST={mst} 대표 행 {rep.get('article_number')} 새 칸: "
                + (", ".join(f"{k}({len(json.dumps(v, ensure_ascii=False))}자)" for k, v in changed.items()) or "없음")
                + (f" · 지울 칸: {', '.join(removed)}" if removed else ""))
            for key in ("abbreviation", "deleted_articles", "article_effective_dates", "forms"):
                if key in changed:
                    out(f"      {key}: {json.dumps(changed[key], ensure_ascii=False)[:400]}")
        if apply:
            update = {"$set": {f"metadata.{k}": v for k, v in changed.items()}}
            update["$set"]["metadata.updated_at"] = datetime.now().isoformat()
            if removed:
                update["$unset"] = {f"metadata.{k}": "" for k in removed}
            try:
                stat["written"] += collection.update_one({"_id": rep["_id"]}, update).modified_count
            except Exception as exc:
                stat["write_failed"] += 1
                out(f"  쓰기 실패: {doc_id} (MST {mst}): {type(exc).__name__}: {exc}")
    return stat


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--doc-id", action="append", default=[], help="이 문서만(여러 번 줄 수 있다)")
    parser.add_argument("--samples", type=int, default=2, help="미리 보기에서 보여 줄 문서 수")
    parser.add_argument("--limit", type=int, default=0, help="앞에서 이 수만큼만(0=전부)")
    parser.add_argument("--dry-run", action="store_true", help="미리 보기(기본값)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다")
    parser.add_argument("--unset-vanished", action="store_true",
                        help="원문 응답에서 없어진 것이 확인되는 칸을 지운다(--apply 와 함께)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply 와 --dry-run 은 함께 쓰지 않는다")
    from scripts.core.database.mongo_client import get_mongo_db
    from scripts.core.run_report import start_run_report
    start_run_report("law-meta-backfill")
    stat = run(get_mongo_db(), doc_ids=set(args.doc_id) or None, apply=args.apply, samples=args.samples,
               limit=args.limit, unset_vanished=args.unset_vanished)
    print("\n" + json.dumps(stat, ensure_ascii=False, indent=1))
    if not args.apply:
        print("미리 보기만 했다. 반영하려면 --apply")
    return 1 if any(stat[key] for key in FAILURE_KEYS) else 0


if __name__ == "__main__":
    sys.exit(main())
