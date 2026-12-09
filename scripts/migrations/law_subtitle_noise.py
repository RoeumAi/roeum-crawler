"""법령 부제의 수집 잡음을 떼고 공포일·개정 구분·공포번호를 채운다 — `python3 manual.py fix:law-subtitle-noise`.

일일 수집은 이제 부제의 잡음("현재시행법령확인"·"입법예고안")을 떼고(scripts/core/law_subtitle) 공포일
(`metadata.promulgation_date`)·개정 구분(`metadata.revision_kind`)·공포번호(`metadata.promulgation_number`, 연혁 행과 같은
모양)를 싣는다. 이미 저장된 행은 다시 저장되지 않으므로 이 도구로 한 번 고친다. 두 집합을 따로 처리한다.

- (a) 부제 끝에 잡음이 붙은 판본(운영 실측 23개): `sub_title` 에서 잡음을 뗀다. 정리하면 빈 문자열이 되는 행은 건너뛰고 따로 센다.
- (b) 부제가 있는데 `promulgation_date` 가 없거나 null·빈 값인 `law` 행 전부(연혁·판본 가리지 않음): 정리한 부제를
  `<번호>, YYYY. M. D., <구분>` 으로 읽어, 비어 있는 칸(없음·null·빈 값)만 채운다. 못 읽는 부제는 건드리지 않고 센다.
- 건드리지 않는 것: 본문·`content_hash`·`source_version_id`·`updated_at`·버전·임베딩 칸.
- 순서: 칸 채우기를 먼저, `sub_title` 정리를 나중에 한다(중간에 멈춰도 다시 실행하면 이어진다. 칸 채우기는 정리 전 부제로 찾는다).
- 기본은 미리 보기(읽기만). `--apply` 일 때만 쓴다. 미리 보기 건수는 쓰기 조건과 같은 판정으로 센다.
- `--report PATH` 에 미리 보기 결과(두 집합의 건수·법령별 전후 부제)를 마크다운으로 쓴다.
- 배포 순서와 상관없이 새 판본은 생기지 않는다(수집 비교가 저장된 부제의 잡음을 떼고 견준다). 그래도 `--apply` 를 먼저 하는 편이 낫다.

    python3 manual.py fix:law-subtitle-noise --report out.md   # 미리 보기
    python3 manual.py fix:law-subtitle-noise --apply            # 운영 DB 에 쓴다
"""
from __future__ import annotations

import argparse
from collections import defaultdict

from scripts.core.law_subtitle import parse_subtitle_meta, strip_subtitle_noise

KEYS = ("promulgation_date", "revision_kind", "promulgation_number")
PROJECTION = {"_id": 0, "doc_id": 1, "title": 1, "sub_title": 1, "metadata.effective": 1,
              **{f"metadata.{k}": 1 for k in KEYS}}


def is_blank(value) -> bool:
    """칸이 없음·null·빈 값이면 True — 쓰기 조건 `{$in: [None, ""]}` 과 같은 판정."""
    return value is None or value == ""


def blank_filter(key: str) -> dict:
    return {f"metadata.{key}": {"$in": [None, ""]}}


def plan(rows) -> dict:
    """행을 (doc_id, 저장된 부제)로 묶어 고칠 값과 건수를 만든다."""
    groups: dict[tuple, dict] = {}
    for row in rows:
        sub = row.get("sub_title") or ""
        meta = row.get("metadata") or {}
        g = groups.setdefault((str(row.get("doc_id")), sub), {
            "doc_id": str(row.get("doc_id")), "title": row.get("title") or "", "effective": meta.get("effective"),
            "before": sub, "rows": 0, "fill_rows": {k: 0 for k in KEYS}, "date_missing_rows": 0})
        g["rows"] += 1
        if sub.strip() and is_blank(meta.get("promulgation_date")):
            g["date_missing_rows"] += 1
        for key in KEYS:
            if is_blank(meta.get(key)):
                g["fill_rows"][key] += 1
    noisy, fill, stat = [], [], defaultdict(int)
    for g in groups.values():
        cleaned = strip_subtitle_noise(g["before"])
        g["after"], g["meta"] = cleaned, parse_subtitle_meta(cleaned)
        if cleaned != g["before"].strip():
            if cleaned:
                noisy.append(g)
                stat["a_rows"] += g["rows"]
            else:
                stat["a_skipped_empty_rows"] += g["rows"]
        if g["date_missing_rows"]:
            stat["b_rows"] += g["date_missing_rows"]
            if g["meta"]:
                fill.append(g)
                stat["b_readable_rows"] += g["date_missing_rows"]
            else:
                stat["b_unreadable_rows"] += g["date_missing_rows"]
        if g["meta"] and (g["date_missing_rows"] or g in noisy):  # 쓰기 대상(fill·noisy)인 묶음만 한 번씩 센다
            for key in KEYS:
                if g["meta"].get(key):
                    stat[f"fill_{key}_rows"] += g["fill_rows"][key]
    stat["a_docs"] = len({g["doc_id"] for g in noisy})
    stat["b_docs"] = len({g["doc_id"] for g in fill})
    key = lambda g: (g["title"], g["effective"] or "", g["doc_id"])  # noqa: E731
    return {"noisy": sorted(noisy, key=key), "fill": sorted(fill, key=key), "stat": dict(stat)}


def cell(text) -> str:
    """마크다운 표 칸에 넣을 글: '|' 는 이스케이프하고 줄바꿈은 공백으로 바꾼다."""
    return " ".join(str(text).split()).replace("|", "\\|")


def render_report(result: dict, applied: bool) -> str:
    s = result["stat"]
    lines = [f"# 법령 부제 잡음 정리 {'적용' if applied else '미리 보기(dry-run, 읽기만)'}", "",
             "## (a) 부제 끝에 잡음이 붙은 판본 — `sub_title` 정리", "",
             f"- 판본(doc_id) {s.get('a_docs', 0)}개 · 행 {s.get('a_rows', 0)}개 · 정리하면 빈 부제가 되어 건너뛴 행 {s.get('a_skipped_empty_rows', 0)}개", "",
             "| 법령 | doc_id | 시행일 | 행 | 전 | 후 |", "|---|---|---|---|---|---|"]
    for g in result["noisy"]:
        lines.append(f"| {cell(g['title'])} | {cell(g['doc_id'])} | {cell(g['effective'] or '')} | {g['rows']} | "
                     f"{cell(g['before'])} | {cell(g['after'])} |")
    by_title = defaultdict(lambda: [0, set()])
    for g in result["fill"]:
        by_title[g["title"]][0] += g["date_missing_rows"]
        by_title[g["title"]][1].add(g["doc_id"])
    lines += ["", "## (b) 부제는 있는데 `promulgation_date` 가 없거나 비어 있는 행 — 칸 채우기", "",
              f"- 대상 행 {s.get('b_rows', 0)}개 중 읽을 수 있는 행 {s.get('b_readable_rows', 0)}개(판본 {s.get('b_docs', 0)}개), 못 읽어 건드리지 않는 행 {s.get('b_unreadable_rows', 0)}개",
              "- 칸별로 채울 행(비어 있는 것만): " + " · ".join(f"{k} {s.get(f'fill_{k}_rows', 0)}개" for k in KEYS), "",
              "| 법령 | 판본 | 채울 행 |", "|---|---|---|"]
    for title, (rows, docs) in sorted(by_title.items()):
        lines.append(f"| {cell(title)} | {len(docs)} | {rows} |")
    return "\n".join(lines) + "\n"


def run(args, db, out=print) -> dict:
    collection = db["law"]
    result = plan(collection.find({}, PROJECTION))
    stat = dict(result["stat"])
    stat["written"] = 0
    for g in result["noisy"][: args.samples]:
        out(f"  {g['title']} {g['doc_id']}: {g['before']} → {g['after']}")
    if args.apply:
        seen = set()
        for g in result["fill"] + result["noisy"]:  # 1) 칸 채우기(정리 전 부제로 찾는다)
            if (g["doc_id"], g["before"]) in seen:
                continue
            seen.add((g["doc_id"], g["before"]))
            for key, value in g["meta"].items():
                stat["written"] += collection.update_many(
                    {"doc_id": g["doc_id"], "sub_title": g["before"], **blank_filter(key)},
                    {"$set": {f"metadata.{key}": value}}).modified_count
        for g in result["noisy"]:  # 2) 부제 정리
            stat["written"] += collection.update_many(
                {"doc_id": g["doc_id"], "sub_title": g["before"]}, {"$set": {"sub_title": g["after"]}}).modified_count
    out(f"{'적용' if args.apply else '미리 보기'}: {stat}")
    if args.report:
        with open(args.report, "w", encoding="utf-8") as fh:
            fh.write(render_report(result, args.apply))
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
