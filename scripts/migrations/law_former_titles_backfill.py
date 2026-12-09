"""법령 행 metadata 에 옛 법령 이름(`former_titles`)을 채운다(manual fix:former-titles, 기본 미리 보기, crawler#95).

`law` 의 법령ID마다 연혁 목록을 한 번 불러, 옛 이름이 있는 법의 **모든 행**(켜짐·꺼짐·옛 판본·검색 조각)에 쓴다.
값은 행의 제목(판본 이름)마다 따로 계산한다. 값의 뜻은 `scripts/core/law_former_titles.py`. 일일 수집은 새로 저장하는 문서에만 같은 칸을 넣는다.

`metadata.former_titles` 한 칸만 `$set` 한다. 본문·해시·임베딩·`metadata.updated_at` 은 건드리지 않는다(재임베딩 없음).
옛 이름이 없는 행에 이미 값이 있으면 지우지 않고 센다(`kept_without_history`). `--clear` 를 주면 그 칸을 지운다. 연혁 조회가 실패한 법은 건너뛰고 종료코드 1. 연혁 목록에 아직 없는 법(`no_history`)과 제목이 빈 행은
실패가 아니며 건드리지 않는다. 제목이 연혁 이름과 맞지 않는 행(`rows_title_mismatch`)도 건드리지 않는다.
`--law-id` 는 6자리로 맞추고, 저장된 행이 없는 ID 가 있으면 종료코드 1.
`--apply` 는 바꾸기 전 값을 남길 `--backup <새 파일>` 이 필요하다(줄마다 `_id`·`law_id`·`before`, 칸이 없었으면 null).
되돌리기: `before` 가 null 이면 그 행의 칸을 지우고, 아니면 `before` 값으로 `$set` 한다.

    python3 manual.py fix:former-titles                                   # 미리 보기(운영 DB 읽기만 + 연혁 API)
    python3 manual.py fix:former-titles --law-id 000130                   # 이 법만
    python3 manual.py fix:former-titles --apply --backup <새 파일>        # 운영 DB 에 쓴다
    python3 manual.py fix:former-titles --clear                           # 옛 이름이 없어진 행의 칸 지우기까지 미리 보기
"""
import argparse
import json
import os
import sys
import time
from typing import Callable, Dict, List, Optional

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.law_former_titles import META_KEY, fetch_history, former_titles  # noqa: E402

REQUEST_INTERVAL_SECONDS = 1.0
FIELD = f"metadata.{META_KEY}"
BATCH = 1000


def stored_rows(collection, law_ids: Optional[set] = None,
                skipped: Optional[Dict[str, int]] = None) -> Dict[str, List[dict]]:
    """법령ID → [{_id, metadata}]. 법령ID 가 없거나 숫자가 아닌 행(일일 수집의 대체값 = 법령 이름)은 연혁을 물을 수
    없어 빼고, 숫자가 아닌 것은 `skipped` 에 값마다 행 수를 센다."""
    query = {"metadata.law_id": {"$in": sorted(law_ids)}} if law_ids else {}
    rows: Dict[str, List[dict]] = {}
    for row in collection.find(query, {"title": 1, "metadata.law_id": 1, FIELD: 1}):
        law_id = str((row.get("metadata") or {}).get("law_id") or "")
        if law_id.isdigit():
            rows.setdefault(law_id, []).append(row)
        elif law_id and skipped is not None:
            skipped[law_id] = skipped.get(law_id, 0) + 1
    return rows


def run(db, *, law_ids: Optional[set] = None, apply: bool = False, backup=None, clear: bool = False,
        fetch: Callable = fetch_history, sleep: Callable = time.sleep, out=print) -> dict:
    collection = db["law"]
    skipped: Dict[str, int] = {}
    documents = stored_rows(collection, law_ids, skipped)
    for value, count in sorted(skipped.items()):
        out(f"  법령ID 아님: law_id={value} ({count}행)")
    not_found = sorted((law_ids or set()) - set(documents))
    for law_id in not_found:
        out(f"  경고: 저장된 행이 없는 법령ID: {law_id}")
    stat = {"law_ids_not_found": len(not_found), "laws": len(documents), "rows": sum(len(v) for v in documents.values()), "fetch_failed": 0,
            "laws_with_former_titles": 0, "laws_to_write": 0, "rows_to_write": 0, "rows_written": 0,
            "rows_to_clear": 0, "rows_cleared": 0, "kept_without_history": 0, "no_history": 0, "rows_title_mismatch": 0, "rows_not_law_id": sum(skipped.values())}
    for law_id, rows in sorted(documents.items()):
        try:
            history = fetch(law_id)
        except Exception as exc:  # noqa: BLE001 - 한 법의 실패는 세고 다음 법을 본다
            stat["fetch_failed"] += 1
            out(f"  조회 실패: law_id={law_id}: {exc}")
            continue
        finally:
            sleep(REQUEST_INTERVAL_SECONDS)
        if not history:  # 목록에 아직 없는 새 법령. 실패가 아니며 저장된 값도 건드리지 않는다
            stat["no_history"] += 1
            out(f"  연혁 없음: law_id={law_id}")
            continue
        by_title: Dict[str, List[dict]] = {}
        for row in rows:
            by_title.setdefault(str(row.get("title") or ""), []).append(row)
        found = changed_law = False
        for title, titled in sorted(by_title.items()):
            if not title.strip():  # 이름을 모르는 행은 무엇이 옛 이름인지 알 수 없다
                continue
            names = former_titles(history, law_id, title)
            if names is None:  # 연혁의 어느 이름과도 맞지 않는 제목: 추정하지 않고 값도 건드리지 않는다
                stat["rows_title_mismatch"] += len(titled)
                out(f"  제목 불일치: law_id={law_id} {title} ({len(titled)}행)")
                continue
            stored = [r for r in titled if (r.get("metadata") or {}).get(META_KEY)]
            if not names:
                if not clear:
                    stat["kept_without_history"] += len(stored)
                    continue
                changed, update, count = stored, {"$unset": {FIELD: ""}}, "rows_cleared"
                stat["rows_to_clear"] += len(changed)
            else:
                found = True
                changed = [r for r in titled if (r.get("metadata") or {}).get(META_KEY) != names]
                update, count = {"$set": {FIELD: names}}, "rows_written"
                stat["rows_to_write"] += len(changed)
            if names or changed:
                out(f"  law_id={law_id} {title}: {names} (바꿀 행 {len(changed)}/{len(titled)})")
            if not changed:
                continue
            changed_law = True
            if apply:
                _save_backup(backup, law_id, changed)
                ids = [r["_id"] for r in changed]
                for start in range(0, len(ids), BATCH):
                    result = collection.update_many({"_id": {"$in": ids[start:start + BATCH]}}, update)
                    stat[count] += result.modified_count
        stat["laws_with_former_titles"] += found
        stat["laws_to_write"] += changed_law
    return stat


def _save_backup(backup, law_id: str, rows: List[dict]) -> None:
    from bson import json_util
    for row in rows:
        backup.write(json_util.dumps({"_id": row["_id"], "law_id": law_id,
                                      "before": (row.get("metadata") or {}).get(META_KEY)}) + "\n")
    backup.flush()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--law-id", action="append", default=[], help="이 법령ID만(여러 번 줄 수 있다)")
    parser.add_argument("--dry-run", action="store_true", help="미리 보기(기본값)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다")
    parser.add_argument("--clear", action="store_true", help="옛 이름이 없는 행에 남은 값을 지운다")
    parser.add_argument("--backup", help="바꾸기 전 값을 남길 새 파일 경로(--apply 에 필수)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply 와 --dry-run 은 함께 쓰지 않는다")
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    from scripts.core.database.mongo_client import get_mongo_db
    backup = open(args.backup, "x", encoding="utf-8") if args.apply else None
    try:
        stat = run(get_mongo_db(), law_ids={law_id.zfill(6) for law_id in args.law_id} or None, apply=args.apply, backup=backup,
                   clear=args.clear)
    finally:
        if backup:
            backup.close()
    print("\n" + json.dumps(stat, ensure_ascii=False, indent=1))
    if not args.apply:
        print("미리 보기만 했다. 반영하려면 --apply --backup <새 파일>")
    return 1 if stat["fetch_failed"] or stat["law_ids_not_found"] else 0


if __name__ == "__main__":
    sys.exit(main())
