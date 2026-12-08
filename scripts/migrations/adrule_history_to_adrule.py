"""고시 연혁(`adrule_history`)을 `adrule` 옛 판본 행으로 옮기기(manual.py move:adrule-history, crawler#69 P1-2).

법령 옛 판본(`import:law-history`, docs/law-history-backfill.md)과 같은 원칙이다: 옛 판본은 새 컬렉션이 아니라 기존 컬렉션(`adrule`)에
`metadata.is_active=false`·`metadata.history=true` 행으로 둔다. 법제처를 다시 부르지 않고 DB 안에서 행을 옮긴다(추출 서버 불필요).

- 옮기는 행: `adrule_history` 의 켜진(`is_active != false`) 행. 문서(doc_id) 단위로 고른다 — 켜진 행이 있고 일부만 읽은 표시
  (`save_incomplete`·`pdf_extraction_status=partial`)가 없는 문서만 옮긴다(`import:adrule-history` 가 꺼 둔 실패·부분 추출 버전은 건너뛴다).
- `_id`·`doc_id`·`chunk_id`·본문·`content_hash`·`source_version_id` 는 그대로다. `doc_id` 는 행정규칙일련번호라 현행 `adrule` 행과 겹치지 않는다
  (겹치면 그 문서는 건너뛰고 센다). 같은 `_id` 를 쓰므로 다시 실행해도 빠진 행만 채운다.
- 바꾸는 칸: `metadata.is_active=false`, `history=true`, `is_upcoming=false`, `moved_from`·`history_run_id` 추가, 임베딩 칸
  (`embedding`·`embedding_hash`·`embed_recipe`·`embedding_updated_at`·`is_searchable`)은 비운다.
- 사슬: 같은 행정규칙ID(`metadata.adrule_id`) 안에서 옮길 문서를 시행일 순으로 세워, 같은 칸(chunk_id 에서 doc_id 를 뺀 것)의 앞 행 `_id` 를
  `previous_version_id`, 순서를 `version`(1부터, `current_version` 도 같은 값)로 쓴다. **현행 `adrule` 행은 하나도 바꾸지 않는다**(법령과 같은 안전 조건).
  시간 순서는 항상 `effective` 로 읽고, 가장 최근 옛 판본이 다음 판본을 가리키는 `superseded_by`·`effective_to` 는 `adrule_history` 에 이미 있다.
- `adrule_history` 컬렉션은 지우지 않는다(서버가 아직 읽는다). 기본은 미리 보기이고, `--apply` 는 `--backup <새 파일 | ->` 이 필요하다.
"""
from __future__ import annotations

import argparse
import json
import sys
import uuid
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Dict, Iterable, List, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

SOURCE = "adrule_history"
TARGET = "adrule"
BATCH = 200
EMBEDDING_FIELDS = ("embedding", "embedding_hash", "embed_recipe", "embedding_updated_at", "is_searchable")
STDOUT_BACKUP = "-"


def is_incomplete(row: dict) -> bool:
    meta = row.get("metadata") or {}
    return bool(meta.get("save_incomplete")) or meta.get("pdf_extraction_status") == "partial"


def split_documents(rows: Iterable[dict]) -> Tuple[Dict[str, List[dict]], Dict[str, str]]:
    """켜진 행을 문서(doc_id)별로 묶고, 옮기지 않을 문서와 이유를 돌려준다."""
    by_doc: Dict[str, List[dict]] = defaultdict(list)
    reasons: Dict[str, str] = {}
    all_docs = set()
    for row in rows:
        doc_id = str(row.get("doc_id") or "")
        if not doc_id:
            continue
        all_docs.add(doc_id)
        meta = row.get("metadata") or {}
        if meta.get("is_active") is False:
            continue
        by_doc[doc_id].append(row)
    for doc_id in all_docs - set(by_doc):
        reasons[doc_id] = "켜진 행 없음(추출 실패로 꺼 둔 버전)"
    for doc_id, doc_rows in list(by_doc.items()):
        if any(is_incomplete(r) for r in doc_rows):
            reasons[doc_id] = "일부만 읽은 행이 있음"
            del by_doc[doc_id]
        elif not (doc_rows[0].get("metadata") or {}).get("adrule_id"):
            reasons[doc_id] = "행정규칙ID 없음"
            del by_doc[doc_id]
    return dict(by_doc), reasons


def slot_key(row: dict) -> str:
    """같은 칸(조·별표·검색 조각)을 버전 사이에서 알아보는 키: chunk_id 에서 doc_id 를 뺀 것."""
    chunk_id = str(row.get("chunk_id") or "")
    doc_id = str(row.get("doc_id") or "")
    return chunk_id.replace(doc_id, "", 1) if doc_id and doc_id in chunk_id else (chunk_id or str(row.get("article_number") or ""))


def version_order(doc_rows: List[dict]) -> Tuple[str, str, str]:
    meta = doc_rows[0].get("metadata") or {}
    return (str(meta.get("effective") or ""), str(meta.get("promulgation_date") or ""), str(doc_rows[0].get("doc_id")))


def to_adrule_row(row: dict, run_id: str) -> dict:
    """`adrule_history` 행 → `adrule` 옛 판본 행(사슬 칸은 plan_chain 이 채운다)."""
    moved = {k: v for k, v in row.items() if k not in EMBEDDING_FIELDS}
    meta = {k: v for k, v in (row.get("metadata") or {}).items() if k not in EMBEDDING_FIELDS}
    meta.update({"is_active": False, "is_upcoming": False, "history": True,
                 "moved_from": SOURCE, "history_run_id": run_id})
    moved["metadata"] = meta
    return moved


def plan_chain(docs: Dict[str, List[dict]], run_id: str, convert=to_adrule_row) -> List[dict]:
    """옮길 문서들 → 사슬이 이어진 `adrule` 행 목록(행정규칙ID별 시행일 순)."""
    groups: Dict[str, List[List[dict]]] = defaultdict(list)
    for doc_rows in docs.values():
        groups[str((doc_rows[0].get("metadata") or {}).get("adrule_id"))].append(doc_rows)
    planned: List[dict] = []
    for adrule_id in sorted(groups):
        previous: Dict[str, dict] = {}
        for doc_rows in sorted(groups[adrule_id], key=version_order):
            for row in doc_rows:
                new = convert(row, run_id)
                key = slot_key(row)
                before = previous.get(key)
                meta = new["metadata"]
                meta["version"] = meta["current_version"] = before["version"] + 1 if before else 1
                meta["previous_version_id"] = before["_id"] if before else None
                previous[key] = {"_id": new["_id"], "version": meta["version"]}
                planned.append(new)
    return planned


def relink_changes(planned: List[dict], existing: Dict[str, dict]) -> List[Tuple[dict, dict]]:
    """이미 옮겨 둔 행(`moved_from`=adrule_history) 중 새 계획의 사슬 칸과 다른 것 → (계획 행, 지금 값).

    앞 판본이 나중에 옮겨지거나(추출을 고친 뒤) 더 옛 연혁이 더해지면 뒤 판본의 `previous_version_id`·`version` 이 달라진다."""
    changed = []
    for row in planned:
        have = existing.get(str(row["_id"]))
        meta = (have or {}).get("metadata") or {}
        if not have or meta.get("moved_from") != SOURCE:
            continue
        now = {"version": meta.get("version"), "current_version": meta.get("current_version"),
               "previous_version_id": meta.get("previous_version_id")}
        want = {k: row["metadata"][k] for k in now}
        if now != want:
            changed.append((row, now))
    return changed


def row_bytes(row: dict) -> int:
    import bson
    return len(bson.encode(row))


def run(args, db, out=print) -> dict:
    run_id = args.run_id
    source_rows = list(db[SOURCE].find({}))
    docs, skipped = split_documents(source_rows)
    target = db[TARGET]
    # 겹침: 같은 doc_id 가 adrule 에 이미 있으면(우리가 넣은 행이 아닌 것) 그 문서는 건너뛴다. 우리 행(같은 _id)은 다시 실행으로 본다.
    existing = {str(r["_id"]): r for r in target.find({"doc_id": {"$in": list(docs)}},
                                                      {"doc_id": 1, "metadata.moved_from": 1, "metadata.version": 1,
                                                       "metadata.current_version": 1, "metadata.previous_version_id": 1})}
    overlapping = {}
    for doc_id, doc_rows in list(docs.items()):
        ours = {str(r["_id"]) for r in doc_rows}
        theirs = {k for k, r in existing.items() if str(r["doc_id"]) == doc_id}
        if theirs - ours:
            overlapping[doc_id] = "adrule 에 같은 doc_id 가 이미 있음"
            del docs[doc_id]
    planned = plan_chain(docs, run_id)
    new_rows = [r for r in planned if str(r["_id"]) not in existing]
    relink = relink_changes(planned, existing)

    out(f"adrule_history 행 {len(source_rows)}개 → 옮길 문서 {len(docs)}건·행 {len(planned)}개 "
        f"(이미 옮긴 행 {len(planned) - len(new_rows)}, 새로 넣을 행 {len(new_rows)}, 사슬을 다시 이을 행 {len(relink)})")
    out(f"건너뛸 문서 {len(skipped) + len(overlapping)}건" + ("" if skipped or overlapping else ": 없음"))
    for doc_id, why in {**skipped, **overlapping}.items():
        out(f"  {doc_id}: {why}")
    ids = sorted({str((d[0].get('metadata') or {}).get('adrule_id')) for d in docs.values()})
    out(f"행정규칙ID {len(ids)}개, 크기 {sum(row_bytes(r) for r in planned) / 1e3:,.0f}KB(임베딩 없음)")
    for adrule_id in ids:
        versions = sorted((d for d in docs.values() if (d[0].get("metadata") or {}).get("adrule_id") == adrule_id), key=version_order)
        out(f"  [{adrule_id}] {(versions[0][0].get('title') or '')[:40]} — 판본 {len(versions)}: "
            + ", ".join(f"{d[0]['doc_id']}({(d[0].get('metadata') or {}).get('effective')}, {len(d)}행)" for d in versions))
    chained = [r for r in planned if r["metadata"]["previous_version_id"] is not None]
    out(f"사슬: previous_version_id 가 이어진 행 {len(chained)}개, 첫 판본 행 {len(planned) - len(chained)}개")
    for sample in (chained[: args.samples] if chained else planned[: args.samples]):
        m = sample["metadata"]
        out(f"  표본 {sample['doc_id']} {sample.get('article_title') or sample['chunk_id']} 시행 {m.get('effective')}~{m.get('effective_to')} "
            f"v{m['version']} _id={sample['_id']} previous={m['previous_version_id']} superseded_by={m.get('superseded_by')} "
            f"is_active={m['is_active']} history={m['history']}")
    result = {"source_rows": len(source_rows), "docs": len(docs), "rows": len(planned), "new_rows": len(new_rows),
              "relink": len(relink), "skipped": {**skipped, **overlapping}, "planned": planned}
    if not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일 | ->")
        return result
    backup = StdoutBackupWriter() if args.backup == STDOUT_BACKUP else open(args.backup, "x", encoding="utf-8")
    try:
        backup.write(json.dumps({"run_id": run_id, "created_at": datetime.now().isoformat(), "collection": TARGET,
                                 "note": "되돌릴 때: `relink` 표시가 없는 줄의 _id 는 이번에 넣은 행이라 adrule 에서 metadata.moved_from=adrule_history 인 것만 지운다. "
                                         "`relink: true` 줄은 이미 있던 행이라 지우지 말고 `before` 의 version·current_version·previous_version_id 로 되돌린다. "
                                         "현행 adrule 행·adrule_history 는 바꾸지 않았다."}, ensure_ascii=False) + "\n")
        inserted = 0
        for start in range(0, len(new_rows), BATCH):
            batch = new_rows[start:start + BATCH]
            for row in batch:
                backup.write(json.dumps({"collection": TARGET, "_id": str(row["_id"]), "doc_id": row["doc_id"],
                                         "chunk_id": row["chunk_id"]}, ensure_ascii=False) + "\n")
            backup.flush()
            target.insert_many(batch, ordered=False)
            inserted += len(batch)
        for row, before in relink:   # 먼저 옮긴 행 중 앞 판본이 뒤늦게 옮겨져 사슬이 달라진 것만 사슬 칸을 고친다(현행 adrule 행은 건드리지 않는다)
            backup.write(json.dumps({"collection": TARGET, "relink": True, "_id": str(row["_id"]), "before": before},
                                    ensure_ascii=False, default=str) + "\n")
            backup.flush()
            meta = row["metadata"]
            target.update_one({"_id": row["_id"], "metadata.moved_from": SOURCE},
                              {"$set": {"metadata.version": meta["version"], "metadata.current_version": meta["current_version"],
                                        "metadata.previous_version_id": meta["previous_version_id"]}})
    finally:
        backup.close()
    result["inserted"], result["relinked"] = inserted, len(relink)
    out(f"저장 {inserted}행, 사슬 다시 이은 행 {len(relink)}")
    return result


class StdoutBackupWriter:
    """`--backup -`: ECS 일회성 실행용. 줄마다 `BACKUP_JSONL <json>` 으로 표준 출력(CloudWatch 로그)에 남긴다."""

    def write(self, text: str) -> None:
        for line in text.split("\n"):
            if line:
                sys.stdout.write("BACKUP_JSONL " + line + "\n")

    def flush(self) -> None:
        sys.stdout.flush()

    def close(self) -> None:
        self.flush()


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py move:adrule-history",
                                     description="adrule_history 를 adrule 옛 판본 행으로 옮기기(기본 미리 보기)")
    parser.add_argument("--samples", type=int, default=3, help="사슬 표본 수")
    parser.add_argument("--apply", action="store_true", help="실제로 저장한다(없으면 미리 보기)")
    parser.add_argument("--backup", help="넣은 행의 _id 를 남길 새 파일 경로(`-` 이면 BACKUP_JSONL 줄로 표준 출력). --apply 에 필수")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일 | -> 이 필요하다")
    args.run_id = f"adrule-history-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    from scripts.core.database.mongo_client import get_mongo_db
    run(args, get_mongo_db())
    return 0


if __name__ == "__main__":
    sys.exit(main())
