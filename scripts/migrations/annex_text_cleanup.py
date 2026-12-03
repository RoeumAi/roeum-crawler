"""저장된 별표 본문의 `<br>` 흔적을 정리하고 못 고치는 품질 문제를 센다(manual.py fix:annex-text).

기본은 미리 보기다. `--apply` 는 바꾸기 전 행을 남길 `--backup <새 파일>` 이 필요하다.

- 고치는 것: `law`·`adrule` 활성 별표 행(대표 행과 검색 조각)의 `<br>`. 표 칸 안은 공백, 표 밖은 줄바꿈
  (scripts/utils/annex_text.py). 글자·숫자는 그대로다.
- 바뀐 행은 `content`·`content_hash`·`source_version_id`·`metadata.updated_at` 을 갱신한다. `content_hash` 가
  `embedding_hash` 와 달라져 야간 임베딩 작업이 다시 임베딩한다(미리 보기에 대상 수가 나온다).
  `document_blocks`·`is_searchable`·`is_active`·`version`·임베딩 칸은 건드리지 않는다.
- 세기만 하는 것(고치지 않는다): 사용자 정의 영역 문자(수식 깨짐, 원본 PDF 글꼴 문제), 문단 추출
  `needs_review`, 못 읽은 쪽(`unread_page_numbers`). 다시 읽으려면 `fix:annex` 계열·추출 서버가 필요하다.
"""
import argparse
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.core.database.source_versioning import build_source_version_id, sha256_content  # noqa: E402
from scripts.utils.annex_text import clean_annex_text, private_use_count  # noqa: E402

BATCH = 500
COLLECTIONS = ("law", "adrule")
ACTIVE_ANNEX = {"metadata.is_annex": True, "metadata.is_active": {"$ne": False}}
PROJECTION = {"content": 1, "doc_id": 1, "chunk_id": 1, "article_number": 1, "content_hash": 1, "embedding_hash": 1,
              "metadata.is_searchable": 1, "metadata.search_parent": 1, "metadata.search_only": 1,
              "metadata.unread_page_numbers": 1, "metadata.extraction_quality.paragraph_projection": 1}


def searchable(row: dict) -> bool:
    """검색에 쓰이는 행(검색 대표로 쪼갠 긴 별표의 대표 행은 제외)."""
    meta = row.get("metadata") or {}
    return bool(meta.get("is_searchable")) and not meta.get("search_parent")


def run(args, db, out=print) -> dict:
    from bson import json_util
    from pymongo import UpdateOne
    totals = {}
    backup = open(args.backup, "x", encoding="utf-8") if args.apply else None
    try:
        for name in args.collections:
            collection = db[name]
            stat = {"rows": 0, "br_rows": 0, "changed": 0, "reembed": 0, "written": 0,
                    "private_use_rows": 0, "private_use_docs": set(), "needs_review_rows": 0,
                    "unread_page_rows": 0, "unread_page_docs": set()}
            totals[name] = stat
            ops, shown = [], 0
            for row in collection.find(ACTIVE_ANNEX, PROJECTION):
                stat["rows"] += 1
                meta = row.get("metadata") or {}
                before = row.get("content")
                if not isinstance(before, str):
                    continue
                if private_use_count(before):
                    stat["private_use_rows"] += 1
                    stat["private_use_docs"].add(row.get("doc_id"))
                if ((meta.get("extraction_quality") or {}).get("paragraph_projection") or {}).get("status") == "needs_review":
                    stat["needs_review_rows"] += 1
                if meta.get("unread_page_numbers"):
                    stat["unread_page_rows"] += 1
                    stat["unread_page_docs"].add(row.get("doc_id"))
                after = clean_annex_text(before)
                if after == before:
                    continue
                stat["br_rows"] += 1
                stat["changed"] += 1
                stat["reembed"] += searchable(row)
                if shown < args.samples:
                    shown += 1
                    out(f"  [{name}] {row.get('doc_id')} {row.get('article_number')}: "
                        f"{before[:120]!r} → {after[:120]!r}")
                if args.apply:
                    content_hash = sha256_content(after)
                    chunk_id = str(row.get("chunk_id") or row.get("doc_id") or "").strip()
                    backup.write(json_util.dumps({"collection": name, "_id": row["_id"], "content": before,
                                                  "content_hash": row.get("content_hash")}, ensure_ascii=False) + "\n")
                    fields = {"content": after, "content_hash": content_hash,
                              "source_version_id": build_source_version_id(name, chunk_id, content_hash),
                              "metadata.updated_at": datetime.now().isoformat()}
                    ops.append(UpdateOne({"_id": row["_id"], "content": before}, {"$set": fields}))
                    if len(ops) >= BATCH:
                        backup.flush()
                        stat["written"] += collection.bulk_write(ops, ordered=False).modified_count
                        ops = []
            if ops:
                backup.flush()
                stat["written"] += collection.bulk_write(ops, ordered=False).modified_count
            out(f"[{name}] 활성 별표 행 {stat['rows']:,} · `<br>` 정리 대상 {stat['changed']:,}행"
                f"(재임베딩 대상 검색 행 {stat['reembed']:,}) · 저장 {stat['written']:,}행")
            out(f"  못 고침(세기만): 깨진 수식 글자 {stat['private_use_rows']}행/문서 {len(stat['private_use_docs'])}건 · "
                f"문단 재검토 필요 {stat['needs_review_rows']}행 · 못 읽은 쪽 {stat['unread_page_rows']}행/"
                f"문서 {len(stat['unread_page_docs'])}건")
    finally:
        if backup:
            backup.close()
    if not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일>")
    return totals


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py fix:annex-text", description="별표 본문 <br> 정리(기본 미리 보기)")
    parser.add_argument("--collections", nargs="+", choices=COLLECTIONS, default=list(COLLECTIONS))
    parser.add_argument("--samples", type=int, default=3, help="컬렉션별 표본 수")
    parser.add_argument("--apply", action="store_true", help="실제로 저장한다(없으면 미리 보기)")
    parser.add_argument("--backup", help="저장 전 본문을 남길 새 파일 경로(--apply 에 필수)")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    from scripts.core.database.mongo_client import get_mongo_db
    run(args, get_mongo_db())
    return 0


if __name__ == "__main__":
    sys.exit(main())
