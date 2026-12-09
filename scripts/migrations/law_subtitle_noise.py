"""법령 부제 끝의 수집 잡음("현재시행법령확인"·"입법예고안")을 떼고 공포일·개정 구분을 채운다 — `python3 manual.py fix:law-subtitle-noise`.

일일 수집은 이제 부제의 잡음을 떼고(scripts/core/law_subtitle) 공포일(`metadata.promulgation_date`)·개정 구분
(`metadata.revision_kind`)을 싣는다. 이미 저장된 판본(운영 실측 23개)은 다시 저장되지 않으므로 이 도구로 한 번 고친다.

- 고치는 것: `law` 행의 `sub_title`(잡음 제거), 칸이 비어 있을 때만 `metadata.promulgation_date`·`metadata.revision_kind`.
- 건드리지 않는 것: 본문·`content_hash`·`source_version_id`·`updated_at`·버전·임베딩 칸. 판본(doc_id) 단위로 같은 값을 쓴다.
- 기본은 미리 보기(읽기만). `--apply` 일 때만 쓴다. 다시 실행해도 안전하다(잡음이 붙은 행만 고른다).
- `--report PATH` 에 미리 보기 결과(건수·법령별 전후 부제)를 마크다운으로 쓴다.
- 순서: 이 도구를 `--apply` 한 뒤(또는 같은 날) 부제 정리가 든 크롤러 이미지가 배포되게 한다. 반대여도 일일 수집은
  시행일이 같은 문서를 다시 받지 않지만, 다시 저장되는 날에는 부제 차이로 새 버전이 생길 수 있다.

    python3 manual.py fix:law-subtitle-noise --report out.md   # 미리 보기
    python3 manual.py fix:law-subtitle-noise --apply            # 운영 DB 에 쓴다
"""
from __future__ import annotations

import argparse
from collections import defaultdict

from scripts.core.law_subtitle import parse_subtitle_meta, strip_subtitle_noise

NOISE_REGEX = r"(현재시행법령확인|입법예고안)\s*$"
PROJECTION = {"_id": 0, "doc_id": 1, "title": 1, "sub_title": 1,
              "metadata.law_id": 1, "metadata.effective": 1,
              "metadata.promulgation_date": 1, "metadata.revision_kind": 1}


def noisy_filter() -> dict:
    return {"sub_title": {"$regex": NOISE_REGEX}}


def plan(rows) -> list[dict]:
    """잡음이 붙은 행을 판본(doc_id)별로 묶어 고칠 값을 만든다. 한 판본의 행은 같은 부제를 갖는다."""
    docs: dict[str, dict] = {}
    for row in rows:
        doc_id = str(row.get("doc_id"))
        meta = row.get("metadata") or {}
        entry = docs.setdefault(doc_id, {
            "doc_id": doc_id, "title": row.get("title") or "", "law_id": meta.get("law_id"),
            "effective": meta.get("effective"), "before": set(), "rows": 0, "missing_meta_rows": 0})
        entry["before"].add(row.get("sub_title") or "")
        entry["rows"] += 1
        if not (meta.get("promulgation_date") and meta.get("revision_kind")):
            entry["missing_meta_rows"] += 1
    result = []
    for entry in docs.values():
        before = sorted(entry["before"])
        after = sorted({strip_subtitle_noise(b) for b in before})
        entry["before"], entry["after"] = before, after
        entry["meta"] = parse_subtitle_meta(after[0]) if len(after) == 1 else {}
        result.append(entry)
    return sorted(result, key=lambda e: (e["title"], e["effective"] or "", e["doc_id"]))


def render_report(entries: list[dict], applied: bool) -> str:
    laws = defaultdict(list)
    for e in entries:
        laws[e["title"]].append(e)
    lines = [f"# 법령 부제 잡음 정리 {'적용' if applied else '미리 보기(dry-run, 읽기만)'}", "",
             f"- 바뀔 판본(doc_id): {len(entries)}개 · 행: {sum(e['rows'] for e in entries)}개 · 법령(제명): {len(laws)}개",
             f"- 공포일·개정 구분 칸을 채울 행: {sum(e['missing_meta_rows'] for e in entries if e['meta'])}개",
             f"- 부제만 정리되고 칸은 못 읽는 판본: {sum(1 for e in entries if not e['meta'])}개", "",
             "| 법령 | doc_id | 시행일 | 행 | 전 | 후 | 채울 칸 |", "|---|---|---|---|---|---|---|"]
    for e in entries:
        meta = ", ".join(f"{k}={v}" for k, v in e["meta"].items()) or "-"
        lines.append(f"| {e['title']} | {e['doc_id']} | {e['effective'] or ''} | {e['rows']} | "
                     f"{' / '.join(e['before'])} | {' / '.join(e['after'])} | {meta} |")
    return "\n".join(lines) + "\n"


def run(args, db, out=print) -> dict:
    collection = db["law"]
    entries = plan(collection.find(noisy_filter(), PROJECTION))
    stat = {"docs": len(entries), "rows": sum(e["rows"] for e in entries), "written": 0}
    for e in entries[: args.samples]:
        out(f"  {e['title']} {e['doc_id']}: {' / '.join(e['before'])} → {' / '.join(e['after'])}")
    if args.apply:
        for e in entries:
            if len(e["after"]) != 1:
                out(f"  건너뜀(한 판본의 부제가 여럿): {e['doc_id']} {e['before']}")
                continue
            base = {"doc_id": e["doc_id"], **noisy_filter()}
            stat["written"] += collection.update_many(base, {"$set": {"sub_title": e["after"][0]}}).modified_count
            for key, value in e["meta"].items():  # 비어 있는 칸만 채운다
                collection.update_many({"doc_id": e["doc_id"], f"metadata.{key}": {"$exists": False}},
                                       {"$set": {f"metadata.{key}": value}})
    out(f"{'적용' if args.apply else '미리 보기'}: {stat}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(render_report(entries, args.apply))
    return stat


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 쓴다(없으면 미리 보기, 읽기만)")
    parser.add_argument("--samples", type=int, default=30, help="화면에 보여 줄 변경 예시 수")
    parser.add_argument("--report", default="", help="미리 보기 결과를 마크다운으로 쓸 파일 경로")
    args = parser.parse_args()
    from scripts.core.database.mongo_client import get_mongo_db

    run(args, get_mongo_db())


if __name__ == "__main__":
    main()
