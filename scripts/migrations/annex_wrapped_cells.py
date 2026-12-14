"""PDF 추출이 흩어 놓은 별표의 칸 안 줄바꿈을 법령 API 선 그림으로 잇는다(과거 판본 포함, 기본 미리 보기).

`fix:annex` 는 현행 행만 보므로 연혁 판본을 고칠 수 없다. 여기서는 현행·연혁의 별표 대표 행만 보고, 선 그림의
칸 줄바꿈과 저장 글이 정확히 맞는 줄만 바꾼다(`scripts/core/annex_wrapped_cells`). 검색 조각으로 나뉜 행은
건드리지 않고 알린다.

    python manual.py fix:annex-wrapped --doc-id 2100000234686                       # 미리 보기
    python manual.py fix:annex-wrapped --doc-id 2100000234686 --apply --backup 새파일
"""
import argparse
import contextlib
import difflib
import os
import sys
import time
from collections.abc import Callable
from datetime import datetime

project_root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.annex_audit import KINDS, document_seq  # noqa: E402
from scripts.core.annex_wrapped_cells import rejoin  # noqa: E402
from scripts.core.database.source_versioning import enrich_source_document  # noqa: E402
from scripts.core.lawgokr_stable_id import fetch_record  # noqa: E402

REQUEST_INTERVAL_SECONDS = 0.3
# 현행과 연혁 판본. 그 밖의 꺼진 행(지난 저장본)은 대상이 아니다.
SERVED = {"$or": [{"metadata.is_active": True}, {"metadata.history": True}]}
NOT_CHILD = {"metadata.search_only": {"$ne": True}}


def planned_rows(collection, kind, doc_id, record: dict) -> list:
    """[(저장 행, 새 행)] — 바뀌는 별표 대표 행만."""
    body = "\n".join(str(row.get("content") or "") for row in collection.find(
        {"doc_id": doc_id, "metadata.is_annex": {"$ne": True}, **NOT_CHILD, **SERVED}, {"content": 1}))
    layouts = {a.article_number: a.layout for a in kind.annexes(record, body)}
    changes = []
    for row in collection.find({"doc_id": doc_id, "metadata.is_annex": True, **NOT_CHILD, **SERVED}):
        layout = layouts.get(str(row.get("article_number")), "")
        metadata = dict(row.get("metadata") or {})
        content, blocks = rejoin(row.get("content") or "", metadata.get("document_blocks") or [], layout)
        if content == (row.get("content") or ""):
            continue
        if metadata.get("document_blocks"):
            metadata["document_blocks"] = blocks
        changes.append((row, enrich_source_document({**row, "content": content, "metadata": metadata},
                                                    kind.collection)))
    return changes


def save(collection, old: dict, new: dict) -> int:
    update = {key: new[key] for key in ("content", "content_hash", "source_version_id")}
    update["metadata.updated_at"] = datetime.now().isoformat()
    if "document_blocks" in new["metadata"]:
        update["metadata.document_blocks"] = new["metadata"]["document_blocks"]
    # 미리 본 본문 그대로일 때만 바꾼다(그 사이 다시 수집된 행은 건드리지 않는다).
    return collection.update_one({"_id": old["_id"], "content": old["content"]}, {"$set": update}).modified_count


def run(db, collections: list, *, doc_ids: set | None = None, apply: bool = False,
        backup: str | None = None, fetch: Callable | None = None,
        interval: float = REQUEST_INTERVAL_SECONDS, out: Callable[[str], None] = print) -> dict:
    fetch = fetch or fetch_record
    totals = {"documents": 0, "rows": 0, "skipped": 0, "errors": 0, "written": 0}
    with open(backup, "x", encoding="utf-8") if apply else contextlib.nullcontext() as handle:
        for name in collections:
            kind, collection = KINDS[name], db[name]
            query = {"metadata.is_annex": True, **NOT_CHILD, **SERVED}
            if doc_ids:
                query["doc_id"] = {"$in": sorted(doc_ids)}
            urls = {row["doc_id"]: (row.get("metadata") or {}).get("source_url") or ""
                    for row in collection.find(query, {"doc_id": 1, "metadata.source_url": 1})}
            for doc_id, url in sorted(urls.items(), key=lambda item: str(item[0])):
                totals["documents"] += 1
                record = fetch(kind.record_target, document_seq(url, kind) or str(doc_id).split("-")[0])
                if interval:
                    time.sleep(interval)
                if record is None:
                    totals["errors"] += 1
                    out(f"[{name}] {doc_id} ! 상세 API 조회 실패")
                    continue
                for old, new in planned_rows(collection, kind, doc_id, record):
                    label = f"[{name}] {doc_id} {old['article_number']} {old.get('title', '')}"
                    if (old.get("metadata") or {}).get("search_parent"):
                        totals["skipped"] += 1
                        out(f"{label} ? 검색 조각으로 나뉜 행이라 건드리지 않음")
                        continue
                    totals["rows"] += 1
                    out(f"{label} _id={old['_id']}")
                    for line in difflib.unified_diff(old["content"].split("\n"), new["content"].split("\n"),
                                                     lineterm="", n=1):
                        if not line.startswith(("---", "+++")):
                            out(f"    {line}")
                    if apply:
                        from bson import json_util
                        handle.write(json_util.dumps({"collection": name, "row": old}, ensure_ascii=False) + "\n")
                        handle.flush()
                        totals["written"] += save(collection, old, new)
    return totals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="manual.py fix:annex-wrapped", description=__doc__.split("\n")[0])
    parser.add_argument("--collections", nargs="+", choices=sorted(KINDS), default=["adrule"])
    parser.add_argument("--doc-id", action="append", default=[], help="이 문서만(여러 번 줄 수 있다)")
    parser.add_argument("--dry-run", action="store_true", help="미리 보기(기본값)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 반영")
    parser.add_argument("--backup", help="바꾸기 전 행을 남길 새 파일 경로(--apply 에 필수)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply 와 --dry-run 은 함께 쓸 수 없습니다")
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일>이 필요합니다")

    from scripts.core.database.mongo_client import get_mongo_db

    totals = run(get_mongo_db(), args.collections, doc_ids=set(args.doc_id) or None, apply=args.apply,
                 backup=args.backup)
    print(totals)
    if not args.apply:
        print("미리 보기입니다. 반영하려면 --apply --backup <새 파일>")
    return 1 if totals["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
