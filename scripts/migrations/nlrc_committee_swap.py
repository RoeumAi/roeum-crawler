"""노동위 결정문(nlrc_decision)의 뒤바뀐 위원회 이름·사건번호 칸 바로잡기.

원본 Open API 가 담당부서에 가려진 사건번호를, 사건번호에 위원회 이름을 준 결정이 그대로 저장됐다.
저장된 두 값을 되돌리므로 API 를 부르지 않는다. 판정 기준은 수집기와 같다(nlrc_committee_and_number).
"""
import argparse
import contextlib
import sys
from datetime import datetime
from typing import Callable, Optional

from bson import json_util

from scripts.core.lawgokr_committee import (fallback_title, nlrc_agency, nlrc_committee_and_number,
                                           nlrc_sub_title)

ORGANIZATION = "노동위원회"   # 원본 기관명 칸(저장하지 않는 값)


def planned(row: dict) -> Optional[dict]:
    """행 하나의 변경 {set, unset}. 고칠 것이 없으면 None."""
    meta = row.get("metadata") or {}
    stored, stored_number = str(meta.get("committee") or ""), str(meta.get("masked_case_number") or "")
    committee, number = nlrc_committee_and_number(stored, stored_number)
    if (committee, number) == (stored, stored_number):
        return None
    fields, unset = {}, []
    if committee != stored:
        if committee:
            fields["metadata.committee"] = committee
        else:
            unset.append("metadata.committee")
        agency = nlrc_agency(committee, ORGANIZATION)
        fields["metadata.dept_name"] = agency
        fields["sub_title"] = nlrc_sub_title(agency, meta.get("registered_at"),
                                             meta.get("category", ""), meta.get("result", ""))
        seq = str(row.get("doc_id", "")).removeprefix("nlrc_")
        if row.get("title") == fallback_title(stored, seq):   # 옛 값으로 만든 제목
            fields["title"] = fields["metadata.chapter"] = fallback_title(committee, seq)
    if number != stored_number:
        if number:
            fields["metadata.masked_case_number"] = number
        else:
            unset.append("metadata.masked_case_number")
    return {"set": fields, "unset": unset}


def _before(row: dict) -> dict:
    meta = row.get("metadata") or {}
    keys = ("committee", "dept_name", "masked_case_number", "chapter", "updated_at")
    return {"sub_title": row.get("sub_title"), "title": row.get("title"),
            **{f"metadata.{k}": meta[k] for k in keys if k in meta}}


def run(collection, *, apply: bool = False, backup: Optional[str] = None,
        out: Callable[[str], None] = print) -> dict:
    totals = {"rows": 0, "docs": 0, "restored": 0, "emptied": 0, "written": 0}
    docs: dict = {}
    with open(backup, "x", encoding="utf-8") if apply else contextlib.nullcontext() as handle:
        for row in collection.find({}, {"doc_id": 1, "title": 1, "sub_title": 1, "metadata": 1}):
            change = planned(row)
            if change is None:
                continue
            totals["rows"] += 1
            if row["doc_id"] not in docs:
                docs[row["doc_id"]] = change
                totals["emptied" if "metadata.committee" in change["unset"] else "restored"] += 1
                out(f"{row['doc_id']} {row.get('sub_title')!r} -> {change['set'].get('sub_title')!r}"
                    f" set={change['set']} unset={change['unset']}")
            if apply:
                handle.write(json_util.dumps({"_id": row["_id"], "before": _before(row)}, ensure_ascii=False) + "\n")
                handle.flush()
                update = {"$set": {**change["set"], "metadata.updated_at": datetime.now().isoformat()}}
                if change["unset"]:
                    update["$unset"] = {name: "" for name in change["unset"]}
                # 읽은 값 그대로일 때만 바꾼다(그 사이 다시 수집된 행은 건드리지 않는다).
                guard = {"_id": row["_id"], "metadata.committee": (row.get("metadata") or {}).get("committee"),
                         "sub_title": row.get("sub_title")}
                modified = collection.update_one(guard, update).modified_count
                if modified != 1:   # 백업은 쓰기 전에 남기므로, 바꾸지 못한 행은 표시해 되돌리기에서 뺀다
                    handle.write(json_util.dumps({"_id": row["_id"], "not_applied": True}) + "\n")
                totals["written"] += modified
    totals["docs"] = len(docs)
    return totals


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="manual.py fix:nlrc-committee", description=__doc__.split("\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="미리 보기(기본값)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 반영")
    parser.add_argument("--backup", help="바꾸기 전 값을 남길 새 파일 경로(--apply 에 필수)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply 와 --dry-run 은 함께 쓸 수 없습니다")
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일>이 필요합니다")

    from scripts.core.database.mongo_client import get_mongo_db

    totals = run(get_mongo_db()["nlrc_decision"], apply=args.apply, backup=args.backup)
    print(totals)
    if not args.apply:
        print("미리 보기입니다. 반영하려면 --apply --backup <새 파일>")
        return 0
    return 0 if totals["written"] == totals["rows"] else 1


if __name__ == "__main__":
    sys.exit(main())
