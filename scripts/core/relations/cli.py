"""`manual.py relation:*` 수동 명령 — sync · init-indexes · prune · report. 모두 미리 보기가 기본이고 `--apply` 로만 쓴다."""
import argparse
import csv
import io
import json
import random
import sys
from collections import Counter

from scripts.core.relations import doc
from scripts.core.relations import body_citation, penalty, penalty_review, penalty_reviewed
from scripts.core.relations.case_citation import KIND, run_case_sync, stale_case_documents
from scripts.core.relations.store import RelationStore
from scripts.core.relations.decision_citation import run_decision_sync, stale_decision_documents
from scripts.core.relations.sync import KIND_LABELS, load_owners, run_sync


def _db():
    from scripts.core.database.mongo_client import get_mongo_db
    return get_mongo_db()


def cmd_sync(args) -> int:
    kinds = [k for k in args.kind.split(",") if k] if args.kind else None
    if kinds == [KIND]:
        return cmd_sync_cases(args)
    if kinds == [body_citation.KIND]:
        return cmd_sync_case_body(args)
    if kinds == ["decision_citation"]:
        return cmd_sync_decisions(args)
    if kinds == [penalty.KIND]:
        return cmd_sync_penalty(args)
    bad = [k for k in kinds or [] if k not in KIND_LABELS]
    if bad:
        print(f"이번 판에서 지원하지 않는 종류: {bad} (지원: {', '.join(KIND_LABELS)})", file=sys.stderr)
        return 2
    summary = run_sync(_db(), apply=args.apply, kinds=kinds, scope=args.scope,
                       owner_ids=[o for o in args.owner.split(",") if o] if args.owner else None,
                       force=args.force, recheck=args.recheck, pause_seconds=args.pause)
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
    total = 0
    for row in summary.previews:
        total += row["bytes"]
        print(f"  {row['kind']:<10} {row['verdict']:<9} 간선 {row['edges']:>5} · {row['bytes'] / 1024:>7.1f}KB  {row['owner']}")
    print(f"  문서 {len(summary.previews)}개 합계 {total / 1024 / 1024:.2f}MB")
    return 1 if summary.failed_targets else 0


def cmd_sync_cases(args) -> int:
    """판례 인용. 일일 단계에는 없고 이 명령으로만 계산한다."""
    owner_ids = [o for o in args.owner.split(",") if o] if args.owner else None
    summary = run_case_sync(_db(), apply=args.apply, owner_ids=owner_ids, force=args.force, pause_seconds=args.pause)
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
    sizes = sorted(len(json.dumps(d, ensure_ascii=False).encode("utf-8")) for d in summary.previews)
    if sizes:
        print(f"  문서 {len(sizes)}개 · JSON 합계 {sum(sizes) / 1024 / 1024:.2f}MB · "
              f"중앙값 {sizes[len(sizes) // 2]:,}B · 최대 {sizes[-1]:,}B")
    print("  현행 법령에 잇지 않은 이름(많은 순):", summary.lawnames.most_common(20))
    for sample in random.Random(0).sample(summary.previews, min(args.sample, len(summary.previews))):
        print(json.dumps(sample, ensure_ascii=False, indent=1))
    return 1 if summary.failed_targets else 0


def cmd_sync_case_body(args) -> int:
    """판례 본문 인용(기본 미리 보기). 일일 단계에는 없다. `--csv` 로 간선 한 줄씩 검수 표본을 남긴다."""
    owner_ids = [o for o in args.owner.split(",") if o] if args.owner else None
    summary = body_citation.run_body_sync(_db(), apply=args.apply, owner_ids=owner_ids, force=args.force,
                                          pause_seconds=args.pause)
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
    sizes = sorted(len(json.dumps(d, ensure_ascii=False).encode("utf-8")) for d in summary.previews)
    if sizes:
        print(f"  문서 {len(sizes)}개 · JSON 합계 {sum(sizes) / 1024 / 1024:.2f}MB · "
              f"중앙값 {sizes[len(sizes) // 2]:,}B · 최대 {sizes[-1]:,}B")
    print("  현행 법령에 잇지 않은 이름(많은 순):", summary.lawnames.most_common(30))
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(body_citation.CSV_COLUMNS)
            for found in summary.previews:
                writer.writerows(body_citation.csv_rows(found))
        print(f"  검수 CSV: {args.csv}")
    return 1 if summary.failed_targets else 0


def cmd_sync_penalty(args) -> int:
    """벌칙·과태료 연결(기본 미리 보기, 외부 호출 없음). `--csv` 로 간선 한 줄씩 검수표를 남긴다."""
    owner_ids = [o for o in args.owner.split(",") if o] if args.owner else None
    if args.csv and args.apply:   # 검수 칸·검수 전 줄이 빠진 CSV 가 경고 없이 나오지 않게 둘을 함께 쓰지 못하게 한다
        print("--csv 는 미리 보기 전용입니다 — --apply 와 함께 쓸 수 없습니다(아무것도 하지 않았습니다)", file=sys.stderr)
        return 2
    summary = penalty.run_penalty_sync(_db(), apply=args.apply, scope=args.scope, owner_ids=owner_ids, force=args.force,
                                       preview=bool(args.csv) and not args.apply)   # CSV 는 검수 전 글도 파서 결과를 보여 주고 '검수' 칸에 표시한다
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
    for target in summary.failed_targets:
        print(f"  실패: {target}", file=sys.stderr)
    for found in summary.previews:
        counts = Counter(edge["type"] for edge in found["edges"])
        print(f"  {found['owner']['name']:<16} 간선 {found['counts']['edges']:>4} {dict(counts)} · "
              f"unparsed {found['counts']['unresolved']} · 별표 표 {found['counts'].get('annex_tables', 0)}개 읽음")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.writer(handle)
            writer.writerow(penalty.CSV_COLUMNS)
            for found in summary.previews:
                writer.writerows(penalty.csv_rows(found))
        print(f"  검수 CSV: {args.csv}")
    return 1 if summary.failed_targets else 0


def _penalty_units(args):
    """검수 단위 계산에 필요한 읽기(DB 는 읽기만): (법, 지금 단위들, 목록 줄들, 전체 목록). 못 찾으면 (None, …)."""
    from scripts.core.relations.sync import build_resolver
    database = _db()
    owners = load_owners(database, "all")
    by_id = {o.law_id: o for o in owners}
    found = [o for o in owners if o.level == "법률" and o.law_id == args.owner]
    if not found:
        print(f"현행 법률 {args.owner!r} 을 찾지 못했습니다 — 법령ID(예: 001766)로 지정하세요", file=sys.stderr)
        return None, None, None, None
    owner = found[0]
    articles, annexes, known, _skipped, incomplete = penalty._read(database, owner, penalty._decree_of(owner, build_resolver(owners), by_id))
    if incomplete:
        print("저장이 덜 끝난 행이 있거나 현행 판본이 둘 이상이라(현행 재계산 확인) 검수 단위를 만들 수 없습니다", file=sys.stderr)
        return None, None, None, None
    path = args.list or penalty_reviewed.PATH
    laws = penalty_reviewed.load_raw(path)
    return owner, penalty.review_units(owner.law_id, articles, annexes, known), (laws.get(owner.law_id) or {}).get("units") or [], laws


def cmd_penalty_review_export(args) -> int:
    """그 법의 검수 단위 전부와 목록에만 남은 옛 줄을 검수 파일(CSV)로 내보낸다. 읽기만 한다(DB·목록 파일 쓰기 없음)."""
    owner, units, listed, _laws = _penalty_units(args)
    if owner is None:
        return 2
    rows = penalty_review.export_rows(units, listed)
    with open(args.out, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=penalty_review.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    counts = Counter(r["상태"] for r in rows)
    print(f"{owner.name}: {dict(counts)} → {args.out} (결정 칸에 '검수'·'삭제'를 적고 penalty-accept --file 로 받아들이세요)")
    return 0


def cmd_penalty_accept(args) -> int:
    """사람이 채운 검수 파일을 그대로 받아들여 검수 목록(`penalty_reviewed.json`)을 고친다. **목록 파일만 고친다**(DB 는 읽기만).
    글이 바뀌었거나 규칙에 어긋나면 아무것도 쓰지 않고 종료 코드 2 로 이유를 보인다. 저장은 임시 파일에 쓴 뒤 바꿔 끼워 전부 되거나 전혀 안 된다."""
    owner, units, listed, laws = _penalty_units(args)
    if owner is None:
        return 2
    with open(args.file, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    entries, errors = penalty_review.decide(units, listed, rows)
    if errors:
        print("검수를 받아들일 수 없습니다 — 아무것도 쓰지 않았습니다:", file=sys.stderr)
        for error in errors:
            print(f"  {error}", file=sys.stderr)
        return 2
    path = args.list or penalty_reviewed.PATH
    if entries == listed:
        print(f"{owner.name}: 바뀐 것이 없습니다 — 목록 파일을 건드리지 않았습니다")
        return 0
    laws.setdefault(owner.law_id, {"name": owner.name, "units": []})
    laws[owner.law_id]["name"] = owner.name
    laws[owner.law_id]["units"] = entries
    penalty_reviewed.dump(laws, path)      # 임시 파일에 쓰고 바꿔 끼운다
    added = len(entries) - len(listed)
    print(f"{owner.name}: 검수 목록 {len(listed)}줄 → {len(entries)}줄({'+' if added >= 0 else ''}{added}). {path} 를 고쳤습니다(DB 쓰기 없음). PR 로 검토하세요.")
    return 0


def cmd_sync_decisions(args) -> int:
    """행정해석·노동위 판정·재결이 인용한 판례(저장 종류는 case_citation). 일일 단계에는 없다."""
    owner_ids = [o for o in args.owner.split(",") if o] if args.owner else None
    collections = [c for c in args.collection.split(",") if c] or None
    from scripts.core.relations.decision_citation import DECISION_COLLECTIONS
    bad = [c for c in collections or [] if c not in DECISION_COLLECTIONS]
    if bad:
        print(f"지원하지 않는 컬렉션: {bad} (지원: {', '.join(DECISION_COLLECTIONS)}) — 아무것도 쓰지 않았습니다", file=sys.stderr)
        return 2
    summary = run_decision_sync(_db(), apply=args.apply, collections=collections, owner_ids=owner_ids, force=args.force)
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
    edges = sum(d["counts"]["edges"] for d in summary.previews)
    print(f"  새로 쓸 문서 {len(summary.previews)}개 · 간선 {edges}개 · JSON {summary.bytes / 1024 / 1024:.2f}MB")
    for sample in random.Random(0).sample(summary.previews, min(args.sample, len(summary.previews))):
        print(json.dumps(sample, ensure_ascii=False, indent=1))
    return 1 if summary.failed_targets else 0


def cmd_change_candidates(args) -> int:
    """대법원 판례 변경 표시 후보(읽기 전용). 사람이 status 칸을 채운 CSV 만 이후 표시에 쓴다."""
    from scripts.core.relations.change_candidates import collect, to_csv
    text = to_csv(collect(_db()))
    if args.out:
        with open(args.out, "w", encoding="utf-8", newline="") as handle:
            handle.write(text)
        print(f"{max(text.count(chr(10)) - 1, 0)}행을 {args.out} 에 썼습니다(저장 없음, DB 변경 없음).")
    else:
        sys.stdout.write(text)
    return 0


def cmd_init_indexes(args) -> int:
    store = RelationStore(_db())
    exists = doc.INDEX_NAME in store.existing_indexes()
    print(f"컬렉션 original_db.{doc.COLLECTION} 색인 {doc.INDEX_NAME} {doc.INDEX_KEYS} — "
          f"{'이미 있음' if exists else '없음'}")
    if not args.apply:
        print("미리 보기입니다. 만들려면 --apply (운영 DB 변경: 컬렉션·색인 생성, 인웅 님 승인 필요)")
        return 0
    store.ensure_index()
    print("색인을 만들었습니다.")
    return 0


def cmd_prune(args) -> int:
    db = _db()
    live = {o.key for o in load_owners(db, "all")}  # 범위(core)와 무관하게 현행 법령 전체가 주인 후보
    store = RelationStore(db)
    stale = (store.stale_owners(live) + stale_case_documents(db, store) + body_citation.stale_body_documents(db, store)
             + stale_decision_documents(db, store))
    print(f"주인이 현행 범위에 없는 관계 문서 {len(stale)}개")
    for doc_id in stale[:50]:
        print(" ", doc_id)
    if args.apply and stale:
        print(f"{store.delete(stale)}개 삭제")
    elif stale:
        print("미리 보기입니다. 지우려면 --apply")
    return 0


def cmd_report(args) -> int:
    """검수용 CSV: 키 없는 대상(해석 못 한 위임)과 `lawname:` 대상 목록."""
    store = RelationStore(_db())
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["_id", "type", "from_article", "to_key", "to_name"])
    for found in store.collection.find({"kind": {"$in": list(KIND_LABELS)}}):
        for edge in found.get("edges") or []:
            to = edge.get("to") or {}
            key = to.get("key")
            if edge.get("type") in ("인용", "위임규정") or (key and not key.startswith("lawname:")):
                continue
            writer.writerow([found["_id"], edge.get("type"), (edge.get("from") or {}).get("article"), key, to.get("name")])
    sys.stdout.write(out.getvalue())
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="법령 관계 정보 수동 명령")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sync = sub.add_parser("sync", help="위임·체계도·판례 인용 계산(기본 미리 보기)")
    sync.add_argument("--apply", action="store_true", help="운영 law_relation 에 쓴다")
    sync.add_argument("--kind", default="", help="delegation,hierarchy 또는 case_citation·case_body_citation·decision_citation·penalty(각각 단독)")
    sync.add_argument("--owner", default="", help="법령ID(판례 인용은 판례 doc_id, 쉼표). 비우면 전체")
    sync.add_argument("--collection", default="", help="decision_citation 대상 컬렉션(쉼표). 비우면 4개 모두")
    sync.add_argument("--sample", type=int, default=3, help="판례 인용 미리 보기에 보일 문서 수")
    sync.add_argument("--csv", default="", help="case_body_citation·penalty 미리 보기 간선을 CSV 로 저장할 경로")
    sync.add_argument("--scope", choices=("core", "all"), default="core")
    sync.add_argument("--recheck", action="store_true", help="판본이 같아도 다시 계산한다(급감 막이는 유지)")
    sync.add_argument("--force", action="store_true", help="판정·간선 급감 막이를 무시하고 다시 쓴다")
    sync.add_argument("--pause", type=float, default=1.0, help="Open API 호출 간격(초)")
    sync.set_defaults(func=cmd_sync)
    export = sub.add_parser("penalty-review-export", help="벌칙 검수 파일(CSV) 내보내기(읽기만, 쓰기 없음)")
    export.add_argument("--owner", required=True, help="법률 법령ID(예: 001766)")
    export.add_argument("--out", required=True, help="내보낼 검수 파일 경로(CSV)")
    export.add_argument("--list", default="", help="검수 목록 파일 경로(시험용, 비우면 scripts/core/relations/penalty_reviewed.json)")
    export.set_defaults(func=cmd_penalty_review_export)
    accept = sub.add_parser("penalty-accept", help="사람이 채운 벌칙 검수 파일을 받아들여 검수 목록을 고침(목록 파일만 고침, DB 쓰기 없음)")
    accept.add_argument("--owner", required=True, help="법률 법령ID(예: 001766)")
    accept.add_argument("--file", required=True, help="penalty-review-export 로 내보내 사람이 '결정' 칸을 채운 파일")
    accept.add_argument("--list", default="", help="검수 목록 파일 경로(시험용, 비우면 scripts/core/relations/penalty_reviewed.json)")
    accept.set_defaults(func=cmd_penalty_accept)
    init = sub.add_parser("init-indexes", help="색인 생성(컬렉션도 이때 생긴다, 기본 미리 보기)")
    init.add_argument("--apply", action="store_true")
    init.set_defaults(func=cmd_init_indexes)
    prune = sub.add_parser("prune", help="주인이 없어진 관계 문서 정리(기본 미리 보기)")
    prune.add_argument("--apply", action="store_true")
    prune.set_defaults(func=cmd_prune)
    cand = sub.add_parser("change-candidates", help="대법원 판례 변경 표시 후보 목록(읽기 전용 CSV)")
    cand.add_argument("--out", default="", help="CSV 파일 경로(비우면 표준출력)")
    cand.set_defaults(func=cmd_change_candidates)
    sub.add_parser("report", help="검수용 CSV(해석 못 한 대상)").set_defaults(func=cmd_report)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
