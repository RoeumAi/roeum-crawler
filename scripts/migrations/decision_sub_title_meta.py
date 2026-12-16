"""행정심판 재결·헌재 결정·법제처 해석례의 사건번호·날짜·결과를 `sub_title` 에서 읽어 metadata 에 채운다.

    python3 manual.py fix:decision-meta                # 미리 보기(칸 채움률·못 읽은 건 목록)
    python3 manual.py fix:decision-meta --apply        # 운영 DB 에 쓴다

채우는 칸: metadata.case_number(번호만)·metadata.effective(YYYY-MM-DD 0패딩 사건 날짜)·metadata.result(재결·결정 결과).
읽는 규칙은 `scripts.utils.decision_sub_title`(일일 수집이 새 문서에 쓰는 것과 같다).
이미 값이 있는 칸은 덮어쓰지 않는다(빈 값 = None·""·키 없음, effective 는 0패딩 ISO 가 아니어도 빈 값). 본문·sub_title·content_hash·source_version_id·updated_at 은 건드리지 않는다
(임베딩 해시·변경 감지·사이트맵 lastmod 가 흔들리지 않게). 못 읽은 값은 칸을 넣지 않는다.
"""
from __future__ import annotations

import argparse
import re

from scripts.utils.decision_sub_title import COLLECTIONS, FIELDS, has_result_cell, parse_decision_meta

BATCH = 500
PROJECTION = {"doc_id": 1, "sub_title": 1, "title": 1, "metadata": 1}
_ISO_DATE = r"^\d{4}-\d{2}-\d{2}$"

def is_blank(field: str, value) -> bool:
    """채울 칸인가. None·""·키 없음은 빈 값. effective 는 YYYY-MM-DD 0패딩이 아니어도 빈 값으로 본다.
    미리 보기 집계와 --apply 필터(`blank_filter`)가 같은 뜻이어야 해서 한 곳에 둔다."""
    if field == "effective":
        return not (isinstance(value, str) and re.match(_ISO_DATE, value))
    return value is None or value == ""

def blank_filter(field: str) -> dict:
    """`is_blank` 와 같은 뜻의 Mongo 조건(키 없음·null 은 $in:[None] 이, $not/$regex 는 비문자열도 잡는다)."""
    if field == "effective":
        return {f"metadata.{field}": {"$not": {"$regex": _ISO_DATE}}}
    return {f"metadata.{field}": {"$in": [None, ""]}}

def run(args, db, out=print) -> dict:
    from pymongo import UpdateMany
    from pymongo.errors import BulkWriteError

    stat = {}
    for name in COLLECTIONS:
        collection = db[name]
        # (doc_id, sub_title) → has: 모든 행이 채워진 칸, bad_effective: 형식이 틀린 effective 가 있는 행 존재
        docs: dict[tuple, dict] = {}
        bad_metadata_rows = 0
        for row in collection.find({}, PROJECTION):
            meta = row.get("metadata")
            if "metadata" in row and not isinstance(meta, dict):
                bad_metadata_rows += 1   # null·배열 등: $set 이 실패한다(쓰기 때 오류로 보고)
            if not isinstance(meta, dict):
                meta = {}
            entry = docs.setdefault((row.get("doc_id"), row.get("sub_title") or ""),
                                    {"title": row.get("title"), "has": set(FIELDS), "bad_effective": False})
            entry["has"] &= {f for f in FIELDS if not is_blank(f, meta.get(f))}
            value = meta.get("effective")
            if value not in (None, "") and is_blank("effective", value):
                entry["bad_effective"] = True
        counts = {"문서": len(docs), **{f: 0 for f in FIELDS}, **{f"{f} 채울 문서": 0 for f in FIELDS}}
        fixed_format = result_cells = result_read = 0
        unread, ops = [], []
        for (doc_id, sub_title), entry in docs.items():
            parsed = parse_decision_meta(name, sub_title)
            if has_result_cell(name, sub_title):
                result_cells += 1
                result_read += "result" in parsed
            for f in FIELDS:
                if f in parsed:
                    counts[f] += 1
                    if f not in entry["has"]:
                        counts[f"{f} 채울 문서"] += 1
                        if f == "effective" and entry["bad_effective"]:
                            fixed_format += 1
                        ops.append(UpdateMany({"doc_id": doc_id, "sub_title": sub_title, **blank_filter(f)},
                                              {"$set": {f"metadata.{f}": parsed[f]}}))
            if not {"case_number", "effective"} <= parsed.keys():
                unread.append((doc_id, sub_title, entry["title"]))
        written = errors = 0
        if args.apply:
            for start in range(0, len(ops), BATCH):
                try:
                    written += collection.bulk_write(ops[start:start + BATCH], ordered=False).modified_count
                except BulkWriteError as exc:
                    details = exc.details or {}
                    written += details.get("nModified", 0)
                    batch_errors = details.get("writeErrors") or []
                    errors += len(batch_errors) or 1
                    first = batch_errors[0].get("errmsg") if batch_errors else str(exc)
                    out(f"  {name}: 쓰기 오류 {len(batch_errors) or 1}건(배치 {start // BATCH + 1}), 계속 진행 — {first}")
        total = counts["문서"] or 1
        rates = {f: f"{counts[f]}/{counts['문서']} ({counts[f] * 100 // total}%)" for f in FIELDS}
        result_rate = f"{result_read}/{result_cells} ({result_read * 100 // (result_cells or 1)}%)"
        stat[name] = {**counts, "채움률": rates, "결과 칸 있는 부제 중 읽은 비율": result_rate,
                      "effective 형식 고침": fixed_format, "metadata 비객체 행": bad_metadata_rows,
                      "번호·날짜 못 읽은 문서": len(unread),
                      "쓴 행": written if args.apply else None, "쓰기 오류": errors if args.apply else None}
        out(f"  {name}: {stat[name]}")
        for doc_id, sub_title, title in unread[:args.samples]:
            out(f"    못 읽음 {doc_id}: sub_title={sub_title!r} title={title!r}")
    out(f"{'적용' if args.apply else '미리 보기'} 끝")
    return stat

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다(없으면 미리 보기)")
    parser.add_argument("--samples", type=int, default=30, help="컬렉션마다 보여 줄 못 읽은 건 수")
    args = parser.parse_args()
    from scripts.core.database.mongo_client import get_mongo_db

    run(args, get_mongo_db())

if __name__ == "__main__":
    main()
