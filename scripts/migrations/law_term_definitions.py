"""핵심 법령 현행판 제2조(정의)에서 용어 정의를 뽑아 보여 준다(manual terms:definitions, 쓰기 없음, crawler#127 1단계).

규칙은 `scripts/core/law_terms.py`. 이 도구는 DB·법제처에 **쓰지 않는다**(저장은 2단계 설계 뒤).
- `--source db`(기본): `law` 컬렉션의 현행 행(`is_active`, 옛 판본 아님)에서 핵심 18건의 제2조를 읽는다(읽기만).
- `--source api`: 법제처 Open API(lawSearch·lawService)로 현행판을 받아 같은 규칙으로 뽑는다(DB 없이 시험).
법령별 건수·정의 조가 아닌 법·못 읽은 호를 출력하고, 용어 목록을 `--csv` 로 남긴다.

    python3 manual.py terms:definitions --csv /tmp/terms.csv
    python3 manual.py terms:definitions --source api --csv /tmp/terms.csv
    python3 manual.py terms:definitions --law "근로기준법"
"""
import argparse
import csv
import json
import os
import sys
import time
from typing import Callable, Dict, Iterable, List, Optional

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.law_history import CORE_LAW_NAMES, parse_articles  # noqa: E402
from scripts.core.law_terms import Result, extract_definitions  # noqa: E402
from scripts.core.relations.keys import normalize_name  # noqa: E402
from scripts.core.relations.name_resolver import strip_abbreviation  # noqa: E402
from scripts.core.relations.sync import CURRENT_FILTER  # noqa: E402

CSV_COLUMNS = ["law_name", "law_id", "term", "location", "group_terms", "delegates_to", "references", "definition"]


def _ref_text(ref) -> str:
    return f"「{ref.law_name}」{ref.article}" if ref else ""


def rows_from_db(db, names: Iterable[str]) -> Dict[str, dict]:
    """법령 이름 → {law_id, content, article_title}. 현행(`CURRENT_FILTER` 한 출처: 켜짐·시행 예정 아님·검색 전용 아님,
    옛 판본 아님) 제2조 행 중 시행일이 가장 늦은 것. 저장 제목의 `( 약칭: … )` 꼬리와 띄어쓰기·가운뎃점 차이는 이름 비교 함수로 맞춘다."""
    wanted = {normalize_name(n): n for n in names}
    out: Dict[str, dict] = {}
    query = {**CURRENT_FILTER, "metadata.history": {"$ne": True}, "article_number": "2"}
    for row in db["law"].find(query, {"title": 1, "content": 1, "article_title": 1, "metadata.law_id": 1, "metadata.effective": 1}):
        meta = row.get("metadata") or {}
        title = wanted.get(normalize_name(strip_abbreviation(row.get("title") or "")))
        if title is None:
            continue
        if title not in out or str(meta.get("effective") or "") > out[title]["effective"]:
            out[title] = {"law_id": str(meta.get("law_id") or ""), "content": row.get("content") or "",
                          "article_title": row.get("article_title") or "", "effective": str(meta.get("effective") or "")}
    return out

def present_laws(db, names: Iterable[str]) -> set:
    """현행 조문 행이 하나라도 있는 법령 이름 — 제2조만 없는 법령(삭제 등)과 법령 자체가 없는 경우를 가른다."""
    wanted = {normalize_name(n): n for n in names}
    titles = db["law"].distinct("title", {**CURRENT_FILTER, "metadata.history": {"$ne": True}})
    return {wanted[k] for k in (normalize_name(strip_abbreviation(t or "")) for t in titles) if k in wanted}


def rows_from_api(names: Iterable[str], sleep: Callable = time.sleep, found: Optional[set] = None) -> Dict[str, dict]:
    """`found` 를 주면 검색에서 찾은 법령 이름을 담는다(제2조만 없는 법령과 법령 없음을 가르는 데 쓴다)."""
    from scripts.core.lawgokr_openapi import SEARCH_URL, SERVICE_URL, request_json
    out: Dict[str, dict] = {}
    for name in names:
        data = request_json(SEARCH_URL, {"target": "law", "query": name, "display": 20})
        items = (data.get("LawSearch") or {}).get("law") or []
        items = items if isinstance(items, list) else [items]
        hit = next((i for i in items if i.get("법령명한글") == name), None)
        if not hit:
            continue
        record = request_json(SERVICE_URL, {"target": "law", "MST": hit["법령일련번호"]})
        articles, _ = parse_articles(record)
        if found is not None and articles:  # 조문을 실제로 읽은 법령만(읽기 실패는 '법령 없음' 실패로 남긴다)
            found.add(name)
        second = next((a for a in articles if a["article_number"] == "2"), None)
        if second:
            out[name] = {"law_id": str(hit["법령ID"]), "content": second["content"],
                         "article_title": second["article_title"], "effective": str(hit.get("시행일자") or "")}
        sleep(1.0)
    return out


def summarize(rows: Dict[str, dict], names: Iterable[str]) -> List[tuple]:
    """[(법령 이름, 행 정보 또는 None, Result 또는 None)] — 이름 순서대로."""
    out = []
    for name in names:
        row = rows.get(name)
        out.append((name, row, extract_definitions(row["content"], law_name=name, law_id=row["law_id"],
                                                   article_title=row["article_title"]) if row else None))
    return out


def write_csv(path: str, summary: List[tuple]) -> int:
    count = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as fh:
        writer = csv.writer(fh)
        writer.writerow(CSV_COLUMNS)
        for _, _, result in summary:
            for d in (result.definitions if result else []):
                writer.writerow([d.law_name, d.law_id, d.term, d.location, "|".join(d.group_terms), _ref_text(d.delegates_to),
                                 "|".join(_ref_text(r) for r in d.references), d.definition])
                count += 1
    return count


def report(summary: List[tuple], out=print, present: Optional[set] = None) -> dict:
    """`present`(현행 행이 있는 법령)가 주어지면 제2조만 없는 법령은 실패가 아니라 경고로 센다(최저임금법 시행령처럼 제2조 삭제)."""
    stat = {"laws": len(summary), "laws_missing": 0, "laws_without_article_2": 0, "laws_without_definition_article": 0,
            "definitions": 0, "delegating": 0, "unread": 0, "deleted_items": 0}
    for name, row, result in summary:
        if result is None:
            if present is not None and name in present:
                stat["laws_without_article_2"] += 1
                out(f"  {name}: 현행 행은 있으나 제2조 없음(삭제 등) — 건너뜀")
            else:
                stat["laws_missing"] += 1
                out(f"  {name}: 현행 행 없음(법령을 못 찾음)")
            continue
        n = len(result.definitions)
        stat["definitions"] += n
        stat["delegating"] += sum(1 for d in result.definitions if d.delegates_to)
        stat["unread"] += len(result.unread)
        stat["deleted_items"] += result.deleted_items
        if not result.is_definition_article:
            stat["laws_without_definition_article"] += 1
            out(f"  {name}: 제2조가 정의 조 아님({result.article_title}) — 건너뜀")
        else:
            out(f"  {name}: 용어 {n}건 (다른 법 인용으로 대신 {sum(1 for d in result.definitions if d.delegates_to)}, 삭제 호 {result.deleted_items})")
        for location, text in result.unread:
            out(f"    못 읽음 {location}: {text[:80]}")
    return stat


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", choices=("db", "api"), default="db")
    parser.add_argument("--law", action="append", default=[], help="이 법령 이름만(여러 번 줄 수 있다)")
    parser.add_argument("--csv", default="law-term-definitions.csv", help="용어 목록 CSV 경로")
    args = parser.parse_args(argv)
    names = tuple(args.law) or CORE_LAW_NAMES
    present: set = set()
    if args.source == "api":
        rows = rows_from_api(names, found=present)
    else:
        from scripts.core.database.mongo_client import get_mongo_db
        db = get_mongo_db()
        rows = rows_from_db(db, names)
        present = present_laws(db, names)
    summary = summarize(rows, names)
    stat = report(summary, present=present)
    stat["csv_rows"] = write_csv(args.csv, summary)
    print("\n" + json.dumps(stat, ensure_ascii=False, indent=1))
    print(f"용어 목록: {args.csv} (쓰기 없음 — 저장은 2단계)")
    if stat["laws_missing"]:
        print(f"현행 행을 못 찾은 법령 {stat['laws_missing']}건 — 종료 코드 1")
    return 1 if stat["unread"] or stat["laws_missing"] else 0


if __name__ == "__main__":
    sys.exit(main())
