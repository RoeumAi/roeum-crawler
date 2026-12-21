"""`manual.py relation:*` 수동 명령 — sync · init-indexes · prune · report. 모두 미리 보기가 기본이고 `--apply` 로만 쓴다."""
import argparse
import csv
import io
import json
import random
import sys
from collections import Counter

from scripts.core.relations import doc
from scripts.core.relations import body_citation, penalty, penalty_reviewed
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
    summary = penalty.run_penalty_sync(_db(), apply=args.apply, scope=args.scope, owner_ids=owner_ids, force=args.force,
                                       preview=bool(args.csv) and not args.apply)   # CSV 는 검수 전 글도 파서 결과를 보여 주고 '검수' 칸에 표시한다
    mode = "저장" if args.apply else "미리 보기(쓰기 없음)"
    print(f"[{mode}] {summary.as_dict()}")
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


def cmd_penalty_accept(args) -> int:
    """검수 목록(`penalty_reviewed.json`)에 지금 글의 해시를 더한다. **파일만 고친다**(DB 는 읽기만, 쓰기 없음).
    법령 원문과 `relation:sync --kind penalty --csv` 결과를 사람이 대조한 뒤에만 쓴다. 바뀐 파일은 PR 로 검토한다."""
    from scripts.core.relations.sync import build_resolver
    if args.effective and not penalty_reviewed.valid_date(args.effective):
        print(f"--effective 는 YYYY-MM-DD(달력에 있는 날)만 됩니다: {args.effective!r}", file=sys.stderr)
        return 2
    if (args.effective or args.condition or args.clear_effective) and not args.unit:
        print("--effective·--condition·--clear-effective 는 --unit 과 함께 써야 합니다", file=sys.stderr)
        return 2
    if args.clear_effective and (args.effective or args.condition):
        print("--clear-effective 는 --effective·--condition 과 함께 쓸 수 없습니다", file=sys.stderr)
        return 2
    database = _db()
    everyone = load_owners(database, "all")
    by_id = {o.law_id: o for o in everyone}
    resolver = build_resolver(everyone)
    owners = [o for o in load_owners(database, "all") if o.level == "법률" and o.law_id == args.owner]
    if not owners:
        print(f"현행 법률 {args.owner!r} 을 찾지 못했습니다 — 법령ID(예: 001766)로 지정하세요", file=sys.stderr)
        return 2
    owner = owners[0]
    decree = penalty._decree_of(owner, resolver, by_id)
    articles, annexes, known, _skipped, incomplete = penalty._read(database, owner, decree)
    if incomplete:
        print("저장이 덜 끝난 행이 있어 검수 단위를 만들 수 없습니다", file=sys.stderr)
        return 2
    all_units = penalty.review_units(owner.law_id, articles, annexes, known)
    units = all_units
    laws = penalty_reviewed.load_raw(args.file or penalty_reviewed.PATH)
    listed = (laws.get(owner.law_id) or {}).get("units") or []
    now_keys = {penalty_reviewed.entry_key(u) for u in all_units}
    stale_ids = {e["unit"] for e in listed if penalty_reviewed.entry_key(e) not in now_keys}      # 글이 바뀌었거나 없어져 목록에만 남은 줄
    wanted = set(args.unit or [])
    removing = set()
    if wanted:
        missing = wanted - {u["unit"] for u in units}
        removing = {w for w in missing if w in stale_ids and args.clear_effective}      # 목록에만 남은 줄은 --clear-effective 로 지운다
        if missing - removing:
            print(f"없는 단위: {sorted(missing - removing)}", file=sys.stderr)
            return 2
        units = [u for u in units if u["unit"] in wanted]
    # H10: 시행일·조건이 적힌 줄이 바뀌거나 없어지는데 사람이 알고 하는 것이 아니면 멈춘다
    scope = {u["unit"] for u in units} if wanted else None
    lost = [e for e in listed if (e.get("effective") or e.get("condition")) and e["unit"] in stale_ids
            and (scope is None or e["unit"] in scope or e["unit"] in removing)
            and e["unit"] not in removing]
    if lost and not (args.effective or args.condition or args.clear_effective):
        print("시행일·조건이 적힌 검수 줄이 바뀌거나 없어집니다 — 어떻게 할지 정해 주세요(--unit <단위> 와 --effective/--condition 또는 --clear-effective):", file=sys.stderr)
        for e in lost:
            print(f"  {e['unit']}  시행일 {e.get('effective')}  조건 {e.get('condition')}", file=sys.stderr)
        return 2
    options = bool(args.effective or args.condition or args.clear_effective)
    if options and not all(penalty_reviewed.annex_of(u["unit"]) is not None for u in units):
        print("--effective·--condition·--clear-effective 는 별표 행 단위(--unit annex:<별표>:row:<번호>)에만 쓸 수 있습니다", file=sys.stderr)
        return 2
    current = {penalty_reviewed.entry_key(e): e for e in (laws.get(owner.law_id) or {}).get("units") or []}
    wanted_fields = ("unit", "label", "hash", "effective", "condition")
    changed, seen = [], set()
    for u in units:   # 별표 행은 글(해시)로 맞추므로 번호만 밀린 행은 바뀐 것이 아니고, 같은 글의 행은 한 줄이면 된다
        key = penalty_reviewed.entry_key(u)
        old = current.get(key, {})
        entry = {k: u[k] for k in ("unit", "label", "hash")}
        if old.get("hash") == u["hash"] and not args.clear_effective:   # H3: 옵션이 없으면 사람이 적어 둔 시행일·조건을 지키지 않고 지워 버리지 않는다
            for field in ("effective", "condition"):
                if old.get(field) is not None:
                    entry[field] = old[field]
        if args.effective:
            entry["effective"] = args.effective
        if args.condition:
            entry["condition"] = args.condition
        if key in seen or (old.get("hash") == u["hash"] and all(old.get(f) == entry.get(f) for f in wanted_fields[3:])):
            continue
        seen.add(key)
        changed.append(entry)
    print(f"{owner.name}: 단위 {len(units)}개 중 새로 넣거나 바뀐 것 {len(changed)}개")
    for unit in changed[:50]:
        print(f"  {unit['unit']}  {unit['label']}" + (f"  (시행일 {unit['effective']})" if unit.get("effective") else ""))
    penalty_reviewed.merge(laws, owner.law_id, owner.name, changed, sorted(removing))
    penalty_reviewed.dump(laws, args.file or penalty_reviewed.PATH)
    print(f"{args.file or penalty_reviewed.PATH} 를 고쳤습니다(DB 쓰기 없음). PR 로 검토하세요.")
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
    accept = sub.add_parser("penalty-accept", help="벌칙 검수 목록에 사람이 대조한 글의 해시를 더함(파일만 고침, DB 쓰기 없음)")
    accept.add_argument("--owner", required=True, help="법률 법령ID(예: 001766)")
    accept.add_argument("--unit", action="append", default=[], help="단위(예: article:110:1, annex:별표35:row33). 여러 번 가능, 비우면 그 법 전체")
    accept.add_argument("--effective", default="", help="--unit 의 별표 행 시행일(YYYY-MM-DD). 그날 전에는 연결하지 않는다")
    accept.add_argument("--condition", default="", help="--effective 와 함께 쓰는 시행 조건 문구(연결의 condition 에 실린다)")
    accept.add_argument("--clear-effective", action="store_true", help="--unit 의 시행일·조건을 지운다(옵션이 없으면 기존 값을 지킨다)")
    accept.add_argument("--file", default="", help="검수 목록 파일 경로(시험용, 비우면 scripts/core/relations/penalty_reviewed.json)")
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
