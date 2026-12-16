"""행정심판 재결·헌재 결정·법제처 해석례의 사건번호·날짜·결과를 `sub_title` 에서 읽어 metadata 에 채운다.

    python3 manual.py fix:decision-meta                # 미리 보기(칸 채움률·못 읽은 건 목록)
    python3 manual.py fix:decision-meta --apply        # 운영 DB 에 쓴다

채우는 칸: metadata.case_number(번호만)·metadata.effective(YYYY-MM-DD 0패딩 사건 날짜)·metadata.result(재결·결정 결과).
읽는 규칙은 `scripts.utils.decision_sub_title`(일일 수집이 새 문서에 쓰는 것과 같다).
이미 값이 있는 칸은 덮어쓰지 않는다. 본문·sub_title·content_hash·source_version_id·updated_at 은 건드리지 않는다
(임베딩 해시·변경 감지·사이트맵 lastmod 가 흔들리지 않게). 못 읽은 값은 칸을 넣지 않는다.
"""
from __future__ import annotations

import argparse

from scripts.utils.decision_sub_title import COLLECTIONS, FIELDS, parse_decision_meta

BATCH = 500
PROJECTION = {"doc_id": 1, "sub_title": 1, "title": 1, "metadata.case_number": 1,
              "metadata.effective": 1, "metadata.result": 1}

def run(args, db, out=print) -> dict:
    from pymongo import UpdateMany

    stat = {}
    for name in COLLECTIONS:
        collection = db[name]
        docs: dict[tuple, dict] = {}   # (doc_id, sub_title) → {"has": 이미 채워진 칸}
        for row in collection.find({}, PROJECTION):
            meta = row.get("metadata") or {}
            entry = docs.setdefault((row.get("doc_id"), row.get("sub_title") or ""), {"title": row.get("title"), "has": set(FIELDS)})
            entry["has"] &= {f for f in FIELDS if meta.get(f) not in (None, "")}
        counts = {"문서": len(docs), **{f: 0 for f in FIELDS}, **{f"{f} 채울 문서": 0 for f in FIELDS}}
        unread, ops = [], []
        for (doc_id, sub_title), entry in docs.items():
            parsed = parse_decision_meta(name, sub_title)
            for f in FIELDS:
                if f in parsed:
                    counts[f] += 1
                    if f not in entry["has"]:
                        counts[f"{f} 채울 문서"] += 1
                        ops.append(UpdateMany({"doc_id": doc_id, "sub_title": sub_title,
                                               f"metadata.{f}": {"$exists": False}},
                                              {"$set": {f"metadata.{f}": parsed[f]}}))
            if not {"case_number", "effective"} <= parsed.keys():
                unread.append((doc_id, sub_title, entry["title"]))
        written = 0
        if args.apply:
            for start in range(0, len(ops), BATCH):
                written += collection.bulk_write(ops[start:start + BATCH], ordered=False).modified_count
        total = counts["문서"] or 1
        rates = {f: f"{counts[f]}/{counts['문서']} ({counts[f] * 100 // total}%)" for f in FIELDS}
        stat[name] = {**counts, "채움률": rates, "번호·날짜 못 읽은 문서": len(unread),
                      "쓴 행": written if args.apply else None}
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
