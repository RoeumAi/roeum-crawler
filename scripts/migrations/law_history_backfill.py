"""법령 과거 시행본(행위시법)을 `law` 옛 판본 행으로 넣기(manual.py import:law-history, crawler#69 1단계).

기본은 미리 보기다(법제처 Open API 를 읽고 DB 는 읽기만 한다). `--apply` 는 넣은 행의 `_id` 를 남길 `--backup <새 파일>` 이 필요하다.
설계·규칙: docs/law-history-backfill.md

- 대상: 핵심 법령 18건(근로기준법·최저임금법·퇴직급여법·남녀고용평등법·고용보험법·산업안전보건법과 각 시행령·시행규칙)의
  `--since-year`(기본 2015) 이후 시행된 과거 시행본. 법제처 공식 Open API(`eflaw` 목록·상세)만 쓴다.
- 시행본마다 조 단위 행(+ 별표 글 행)을 `law` 에 `is_active=false`·`history=true` 로 **새로 넣는다**. 이미 있는 행의 본문·해시는 바꾸지 않는다.
  새 판본이 저장된 판본보다 앞서면(앞 붙이기) 저장된 연혁 행의 사슬 칸 3개(version·current_version·previous_version_id)만 다시 매기고,
  고친 행의 이전 값을 백업에 남긴다(`--undo <백업>` 으로 되돌림). 저장된 판본 사이에 끼우는 새 판본은 실패로 멈춘다.
- 같은 시행본(doc_id)이 이미 있으면 빠진 행만 채운다. 같은 주소·같은 (법령ID, 시행일)이 다른 doc_id 로 있으면 겹침으로 보고 건너뛴다.
"""
import argparse
import json
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from scripts.core import law_history as lh  # noqa: E402
from scripts.core import law_history_chain as chain  # noqa: E402
from scripts.core.failure_class import outcome  # noqa: E402
from scripts.core.lawgokr_openapi import SERVICE_URL, OpenApiError, request_json, search  # noqa: E402
from scripts.core.run_report import call_with_retry  # noqa: E402

BATCH = 200
EMBEDDING_FLOAT_BYTES = sum(1 + len(str(i)) + 1 + 8 for i in range(1024))  # BSON 배열 1024개(1개당 종류·키·값)
EMBED_FIELDS_BYTES = 250   # embedding_hash·embed_recipe·embedding_updated_at·is_searchable 등


# ---------------------------------------------------------------------------
# 법제처 호출
# ---------------------------------------------------------------------------

def resolve_laws(names: List[str], get=None, out=print) -> List[dict]:
    """이름 → 법령ID. 이름이 정확히 같은 현행 법령 하나만 인정한다."""
    laws = []
    for name in names:  # 못 정한 이름은 run 이 실패로 센다
        rows = list(search("eflaw", {"query": name, "nw": "3", "org": lh.DEPT_CODE}, row_keys=("law",), get=get))
        law_id = lh.pick_law_id(rows, name)
        if not law_id:
            out(f"  ⚠ 법령ID를 하나로 정하지 못함(건너뜀): {name}")
            continue
        laws.append({"name": name, "law_id": law_id})
    return laws


def list_history(law_id: str, get=None) -> List[dict]:
    return list(search("eflaw", {"LID": law_id, "nw": "1"}, row_keys=("law",), get=get))


def fetch_record(version: lh.Version, cache_dir: Optional[Path] = None, pause: float = 1.0, get=None) -> dict:
    """시행본 상세(조문·별표·부칙). 캐시가 있으면 호출하지 않는다(미리 보기와 저장이 같은 응답을 쓰게)."""
    path = cache_dir / f"{version.doc_id}.json" if cache_dir else None
    if path and path.exists():
        return json.loads(path.read_text(encoding="utf-8"))
    params = {"target": "eflaw", "MST": version.mst, "efYd": version.ef_ymd}
    record = call_with_retry(lambda: request_json(SERVICE_URL, params, get=get),
                             retry_if=lambda exc: not isinstance(exc, OpenApiError))
    if path and isinstance(record.get("법령"), dict):  # 본체가 없는 응답(no_body, C)은 build_rows 가 건수로 센다. 캐시하지 않는다
        cache_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(record, ensure_ascii=False), encoding="utf-8")
    if pause:
        time.sleep(pause)
    return record


# ---------------------------------------------------------------------------
# DB 확인(읽기)
# ---------------------------------------------------------------------------

def existing_rows(collection, version: lh.Version) -> Dict[str, object]:
    """이 시행본(doc_id)의 저장된 행 chunk_id → _id."""
    return {r["chunk_id"]: r["_id"] for r in collection.find({"doc_id": version.doc_id}, {"chunk_id": 1})}


def stored_chain(collection, version: lh.Version) -> Optional[Dict[str, dict]]:
    """이 시행본(doc_id)의 저장된 대표 행 조번호 → {_id, version} — 본체 없이 온 저장된 시행본의 사슬 자리를 저장 행에서 되살린다.

    검색 전용 조각 행(`search_only`, 별표 `:part:` 등)은 사슬에 들지 않으므로 뺀다. 남은 행 중 조번호·정수 version 이 없거나 한 조번호에
    대표 행이 둘 이상이면 어느 행에 이을지 정할 수 없으므로 None(호출처가 판단한다).
    """
    rows = list(collection.find({"doc_id": version.doc_id, "metadata.search_only": {"$ne": True}},
                                {"article_number": 1, "metadata.version": 1}))
    chain: Dict[str, dict] = {}
    for r in rows:
        key, number = r.get("article_number"), (r.get("metadata") or {}).get("version")
        if not key or not isinstance(number, int) or key in chain:
            return None
        chain[key] = {"_id": r["_id"], "version": number}
    return chain or None


def overlap(collection, version: lh.Version) -> Optional[str]:
    """같은 시행본이 다른 doc_id 로 이미 있으면 그 doc_id (없으면 None)."""
    by_url = collection.find_one({"metadata.source_url": version.source_url, "doc_id": {"$ne": version.doc_id}},
                                 {"doc_id": 1})
    if by_url:
        return str(by_url["doc_id"])
    by_key = collection.find_one({"metadata.law_id": version.law_id, "metadata.effective": version.effective,
                                  "metadata.search_only": {"$ne": True}, "doc_id": {"$ne": version.doc_id}},
                                 {"doc_id": 1})
    return str(by_key["doc_id"]) if by_key else None


def next_live(collection, law_id: str, effective: str) -> Optional[dict]:
    """이 시행일 뒤 가장 이른, 이미 저장된 시행본(doc_id·effective)."""
    row = collection.find_one({"metadata.law_id": law_id, "metadata.effective": {"$gt": effective},
                               "metadata.search_only": {"$ne": True}}, {"doc_id": 1, "metadata.effective": 1},
                              sort=[("metadata.effective", 1)])
    return {"doc_id": str(row["doc_id"]), "effective": row["metadata"]["effective"]} if row else None


# ---------------------------------------------------------------------------
# 계획
# ---------------------------------------------------------------------------

def row_bytes(row: dict) -> int:
    import bson
    return len(bson.encode(row))


def plan_law(law: dict, args, collection, get=None, out=print) -> dict:
    """법령 하나의 시행본별 행(사슬 연결 포함)과 센 값."""
    rows = list_history(law["law_id"], get=get)
    versions, list_stats = lh.plan_versions(rows, law["law_id"], args.since_year)
    after_cut = None   # --limit-versions 로 자르기 전 목록의 다음 판본: 마지막 판본의 종료일·다음 판본은 이것을 따른다
    if args.limit_versions:
        after_cut = versions[args.limit_versions] if len(versions) > args.limit_versions else None
        versions = versions[:args.limit_versions]
    live_next = next_live(collection, law["law_id"], versions[-1].effective) if versions and collection is not None else None
    cache_dir = Path(args.cache_dir) if args.cache_dir else None
    run_id = args.run_id
    previous: Dict[str, dict] = {}
    plan = {"law": law, "list_stats": list_stats, "versions": [], "failed": []}
    if not list_stats["listed"]:  # 법령ID를 정했는데 연혁 목록이 0건: 응답 이상(history_list_empty, A)
        if outcome("history_list_empty") == "fail":
            plan["failed"].append("연혁 목록에 이 법령 행이 0건(응답 이상)")
    elif not versions and not list_stats["unreadable_rows"]:  # 개정 이력이 없는 법령(no_history, B): 건수만 세고 --apply 를 막지 않는다
        plan["no_history"] = True
    if list_stats["unreadable_rows"] and outcome("history_row_unreadable") == "fail":
        plan["failed"].append(f"연혁 목록에서 시행일·일련번호를 읽지 못한 행 {list_stats['unreadable_rows']}개")
    # 겹침을 먼저 모두 확인한다. 뒤 시행본이 다른 doc_id 로 이미 있으면 앞 시행본의 superseded_by 는 그 실제 doc_id 를 가리켜야 한다.
    overlaps: Dict[str, Optional[str]] = {}
    for version in versions + ([after_cut] if after_cut else []):
        try:
            overlaps[version.doc_id] = overlap(collection, version) if collection is not None else None
        except Exception as exc:  # noqa: BLE001 - 확인하지 못한 시행본은 실패로 센다
            overlaps[version.doc_id] = None
            plan["failed"].append(f"{version.doc_id}: {type(exc).__name__}: {exc}")
            out(f"  ⚠ {law['name']} {version.doc_id} 겹침 확인 실패: {type(exc).__name__}: {exc}")
    unlinked: List[tuple] = []  # (순번, 설명) — 저장됐으나 본체 없이 와 사슬 자리를 되살리지 못한 시행본
    for i, version in enumerate(versions):
        item = {"version": version, "rows": [], "new_rows": [], "overlap": overlaps.get(version.doc_id), "stats": {}}
        nxt = versions[i + 1] if i + 1 < len(versions) else after_cut
        try:
            if item["overlap"]:
                plan["versions"].append(item)
                continue
            record = fetch_record(version, cache_dir, args.pause, get=get)
            next_effective = nxt.effective if nxt else (live_next or {}).get("effective")
            built, stats = lh.build_rows(
                record, version, doc_meta=not args.skip_doc_meta, run_id=run_id,
                effective_to=lh.effective_to_of(next_effective),
                superseded_by=(overlaps.get(nxt.doc_id) or nxt.doc_id) if nxt else (live_next or {}).get("doc_id"))
            have = existing_rows(collection, version) if collection is not None else {}
            lh.link_chain(built, previous, have)
            item.update(rows=built, stats=stats, new_rows=[r for r in built if r["chunk_id"] not in have],
                        existing_rows=len(built) - len([r for r in built if r["chunk_id"] not in have]))
            if stats.get("unreadable"):
                detail = f"{version.doc_id}: {'; '.join(stats['unreadable'])}"
                # 못 읽은 원소도 저장돼 있을 수 있다. 저장 행이 (읽은 행 + 못 읽은 원소 수) 이상일 때만 이번 저장이 바꿀 것이
                # 없다고 보고 경고로 둔다(읽은 행이 모두 저장돼 있어도 못 읽은 원소 쪽 행이 저장 안 된 것일 수 있다)
                if item["new_rows"] or len(have) < len(built) + stats.get("unreadable_count", 0):
                    plan["failed"].append(detail)
                else:
                    out(f"  ⚠ {law['name']} {detail} (넣을 행 없음)")
            if stats.get("meta_unreadable") and (item["new_rows"] or len(have) < len(built)):
                plan["failed"].append(f"{version.doc_id}: {'; '.join(stats['meta_unreadable'])}")
            if stats.get("doc_meta_warned") and item["new_rows"]:
                out(f"  ⚠ {law['name']} {version.doc_id} 문서 단위 칸 모양·해석 경고(C) — 읽은 칸만 넣는다(--skip-doc-meta 로 칸 없이도 가능)")
            if stats.get("no_body"):
                # 같은 응답 모양(no_body)이지만 연혁에서는 이 시행본만 빠지면 앞 판본의 superseded_by·effective_to 와 다음 판본의
                # previous_version_id 가 빠진 판본을 건너 이어져 재실행해도 고쳐지지 않는다. 그래서 호출처 동작으로 계획 실패(A)로 센다.
                # 단 이미 저장된 시행본이면 그 저장 행에서 조번호별 사슬 자리(_id·version)를 되살려 뒤 시행본이 그 행에 이어지게 한다 —
                # 사슬이 끊기지 않으므로 경고만. 저장 안 된 시행본만 실패다.
                detail = f"{version.doc_id}: 상세 응답에 법령 본체가 없음(no_body) — 이 시행본이 빠지면 판본 사슬이 끊긴다"
                recovered = stored_chain(collection, version) if have else None
                if recovered is not None:
                    # 앞 붙이기로 이 저장 행의 version 이 다시 매겨질 수 있다: 뒤 행이 재연결 뒤 값에 이어지게 version 을 chain.link 기준으로 바꾼다
                    relinked_versions = {str(r["_id"]): r["metadata"]["version"] for r in chain.link(
                        stored_history_rows(collection, law["law_id"])
                        + [r for it in plan["versions"] if not it["overlap"] for r in it["new_rows"]])}
                    for slot in recovered.values():
                        slot["version"] = relinked_versions.get(str(slot["_id"]), slot["version"])
                    previous.update(recovered)
                    out(f"  ⚠ {law['name']} {version.doc_id}: 본체 없이 왔으나 저장된 행으로 사슬을 잇는다(no_body)")
                elif not have:
                    if outcome("history_version_no_body") == "fail":
                        plan["failed"].append(detail)
                    out(f"  ⚠ {law['name']} {detail}")
                else:
                    # 저장돼 있으나 사슬 자리를 되살리지 못함: 뒤 시행본에 새로 넣을 행이 있을 때만 그 행이 이 시행본을 건너뛰므로 실패(반복 뒤 판정)
                    unlinked.append((i, detail))
                    out(f"  ⚠ {law['name']} {detail} (저장 행으로 사슬 자리를 되살리지 못함)")
            elif not built:
                plan["failed"].append(f"{version.doc_id}: 조문 행이 없음")
        except Exception as exc:  # noqa: BLE001 - 한 시행본 실패는 기록하고 나머지를 본다
            plan["failed"].append(f"{version.doc_id}: {type(exc).__name__}: {exc}")
            out(f"  ⚠ {law['name']} {version.doc_id} 실패: {type(exc).__name__}: {exc}")
        plan["versions"].append(item)
    for index, detail in unlinked:
        if any(later["new_rows"] for later in plan["versions"][index + 1:]) and outcome("history_version_no_body") == "fail":
            plan["failed"].append(detail)
    # 새로 넣을 앞 판본이 이미 저장된 뒤 판본보다 앞서면 version 번호가 밀리는데, 저장된 행은 바꾸지 않으므로 v1 이 둘이 되고 사슬이 끊긴다.
    # 저장 행의 version·previous_version_id·current_version 을 고치는 일은 이 도구가 하지 않는다(기존 행 불변·임베딩 변경 감지). 법령 단위 실패로 멈춘다.
    plan_chain_step(plan, law, collection, out)
    return plan


def stored_history_rows(collection, law_id: str) -> List[dict]:
    """이 법령의 저장된 연혁 행(`metadata.history=true`)만. 현행·보관·검색 조각 행은 사슬 입력이 아니다."""
    return list(collection.find({"metadata.history": True, "metadata.law_id": law_id, "metadata.search_only": {"$ne": True}},
                                chain.STORED_PROJECTION))

def plan_chain_step(plan: dict, law: dict, collection, out=print) -> None:
    """저장된 연혁 행 + 이번에 넣을 행(new_rows)을 한 사슬로 다시 세워 사슬을 다시 이을 저장 행(plan["relink"])을 정하고 I1~I5·I7 로 검사한다.

    사슬에 넣는 행은 이 둘뿐이다. DB 에 있는 다른 행(매일 수집이 넣은 현행·보관 행)은 후보도 저장 쪽도 아니다 —
    넣을 때 `relink_law` 가 다시 읽는 집합(저장된 연혁 행)과 같아야 계획과 적용이 어긋나지 않는다."""
    plan["relink"] = []
    built = [r for item in plan["versions"] if not item["overlap"] for r in item["rows"]]
    candidates = [r for item in plan["versions"] if not item["overlap"] for r in item["new_rows"]]
    if collection is None or plan["failed"] or not built:
        return
    try:
        stored = stored_history_rows(collection, law["law_id"])
        plan["stored_snapshot"] = stored_snapshot(stored)   # 넣기 직전에 그대로인지 대조한다(stored_changed_since_plan)
        new, relink = chain.plan_chain(stored, candidates)
        for row in new:   # 미리 보기·넣는 행의 사슬 칸을 저장 연혁 행까지 포함해 다시 센 값으로 맞춘다(둘이 어긋나면 넣을 때 틀린 사슬이 저장된다)
            target = next(c for c in candidates if str(c["_id"]) == str(row["_id"]))
            target["metadata"].update(chain.chain_of(row))
        problems = []
        if new and any(not isinstance(r["metadata"].get("version"), int) for r in stored):
            problems.append("저장 연혁 행 중 정수 version 이 없는 행이 있다")
        problems += chain.check(chain.link(stored + candidates), {r["_id"] for r in candidates})
        if problems:
            plan["failed"].append(f"사슬 검사 위반 {len(problems)}: " + " / ".join(problems[:3]))
            out(f"  ⚠ {law['name']} 사슬 검사 위반 {len(problems)}: {' / '.join(problems[:3])}")
            return
        plan["relink"] = relink
    except Exception as exc:  # noqa: BLE001 - 저장 연혁 행을 읽지 못한 법령은 실패로 센다
        plan["failed"].append(f"저장 연혁 행 확인 실패: {type(exc).__name__}: {exc}")
        out(f"  ⚠ {law['name']} 저장 연혁 행 확인 실패: {type(exc).__name__}: {exc}")

def summarize(plans: List[dict], out=print) -> dict:
    total = {"versions": 0, "overlap": 0, "rows": 0, "new_rows": 0, "existing_rows": 0, "annex_rows": 0, "bytes": 0,
             "failed": 0, "relink_rows": 0, "relink_laws": 0, "same_day_superseded": 0, "doc_meta_warned": 0, "annex_without_text": 0, "no_history": 0, "no_body": 0}
    out(f"{'법령':<32}{'시행본':>6}{'겹침':>5}{'제외':>5}{'행':>7}{'별표':>5}{'크기(MB)':>9}{'벡터 포함(MB)':>14}{'재연결':>7}")
    for plan in plans:
        items = plan["versions"]
        built = [i for i in items if i["rows"]]
        rows = sum(len(i["rows"]) for i in built)
        size = sum(row_bytes(r) for i in built for r in i["rows"])
        annex = sum(i["stats"].get("annex_rows", 0) for i in built)
        overlapped = sum(1 for i in items if i["overlap"])
        dropped = plan["list_stats"]["same_day_superseded"]
        with_vec = size + rows * (EMBEDDING_FLOAT_BYTES + EMBED_FIELDS_BYTES)
        out(f"{plan['law']['name'][:30]:<32}{len(items):>6}{overlapped:>5}{dropped:>5}{rows:>7}{annex:>5}"
            f"{size / 1e6:>9.1f}{with_vec / 1e6:>14.1f}{len(plan.get('relink') or []):>7}")
        total["relink_rows"] += len(plan.get("relink") or [])
        total["relink_laws"] += int(bool(plan.get("relink")))
        total["versions"] += len(items)
        total["overlap"] += overlapped
        total["same_day_superseded"] += dropped
        total["rows"] += rows
        total["new_rows"] += sum(len(i["new_rows"]) for i in built)
        total["existing_rows"] += sum(i.get("existing_rows", 0) for i in built)
        total["annex_rows"] += annex
        # 넣을 행이 있는 시행본만 센다. 행이 모두 있는 시행본은 이번 저장이 바꿀 것이 없다
        total["doc_meta_warned"] += sum(i["stats"].get("doc_meta_warned", 0) for i in built if i["new_rows"])
        total["no_history"] += int(bool(plan.get("no_history")))
        total["no_body"] += sum(i["stats"].get("no_body", 0) for i in items)
        total["annex_without_text"] += sum(i["stats"].get("annex_without_text", 0) for i in built)
        total["bytes"] += size
        total["failed"] += len(plan["failed"])
    with_vec = total["bytes"] + total["rows"] * (EMBEDDING_FLOAT_BYTES + EMBED_FIELDS_BYTES)
    out(f"{'합계':<32}{total['versions']:>6}{total['overlap']:>5}{total['same_day_superseded']:>5}{total['rows']:>7}"
        f"{total['annex_rows']:>5}{total['bytes'] / 1e6:>9.1f}{with_vec / 1e6:>14.1f}")
    out(f"사슬 다시 이을 저장 행 {total['relink_rows']:,}(법령 {total['relink_laws']}개) · 새로 넣을 행 {total['new_rows']:,} · 이미 있는 행 {total['existing_rows']:,} · 겹쳐 건너뛸 시행본 {total['overlap']} · "
        f"같은 시행일 먼저 공포본 제외 {total['same_day_superseded']} · 실패 {total['failed']} · "
        f"문서 단위 칸 모양·해석 경고 {total['doc_meta_warned']} · 개정 이력 없는 법령 {total['no_history']} · 본체 없는 시행본 {total['no_body']} · 글이 없어 넣지 않는 별표(파일만) {total['annex_without_text']}")
    out(f"벡터 포함 크기: 행마다 임베딩 1024칸({EMBEDDING_FLOAT_BYTES:,}바이트)+부가 칸 {EMBED_FIELDS_BYTES}바이트를 더한 값. "
        "인덱스·Atlas 벡터 검색 인덱스는 제외")
    total["with_vector_bytes"] = with_vec
    return total


def print_chain_samples(plans: List[dict], count: int, out=print) -> None:
    """사슬 연결 표본: 법령마다 시행본이 둘 이상인 첫 조문의 (시행일, version, 앞 행)."""
    shown = 0
    for plan in plans:
        built = [i for i in plan["versions"] if i["rows"]]
        if len(built) < 2:
            continue
        first, second = built[0]["rows"][0], None
        for row in built[1]["rows"]:
            if row["article_number"] == first["article_number"]:
                second = row
                break
        if second is None:
            continue
        out(f"  [{plan['law']['name']}] {first['article_title']}")
        for label, row in (("앞", first), ("뒤", second)):
            meta = row["metadata"]
            out(f"    {label}: {row['doc_id']} 시행 {meta['effective']} v{meta['version']} _id={row['_id']} "
                f"previous={meta['previous_version_id']} 종료 {meta.get('effective_to')} → {meta.get('superseded_by')}")
        shown += 1
        if shown >= count:
            break
    for plan in plans:
        if plan.get("relink"):
            after, before = plan["relink"][0]
            meta = after["metadata"]
            out(f"  [{plan['law']['name']}] 사슬 다시 잇기 표본(고치기 전 → 고친 뒤): {after['doc_id']} {after['article_number']}: "
                f"v{before['version']} previous={before['previous_version_id']} → v{meta['version']} previous={meta['previous_version_id']}")


def insert_plan(plans: List[dict], collection, backup, out=print) -> dict:
    """계획의 새 행을 시행본 단위로 넣고(넣기 전에 `_id` 를 백업에 남긴다), 법령마다 사슬을 다시 잇는다."""
    done = {"inserted": 0, "failed_versions": [], "relinked": 0, "conflicts": 0, "relink_failed": 0}
    for plan in plans:
        has_rows = any(item["new_rows"] and not item["overlap"] for item in plan["versions"])
        if (has_rows or plan.get("relink")) and stored_changed_since_plan(plan, collection, done, out):
            continue   # 넣고 나서 사슬을 못 고쳐 끊긴 채 남지 않게, 그 법령은 새 행도 넣지 않는다(리뷰 4차)
        insert_failed = False
        for item in plan["versions"]:
            rows = item["new_rows"]
            if item["overlap"] or not rows:
                continue
            try:
                for start in range(0, len(rows), BATCH):
                    batch = rows[start:start + BATCH]
                    for row in batch:
                        backup.write(json.dumps({"collection": "law", "_id": str(row["_id"]), "doc_id": row["doc_id"],
                                                 "chunk_id": row["chunk_id"]}, ensure_ascii=False) + "\n")
                    backup.flush()
                    collection.insert_many(batch, ordered=False)
                    done["inserted"] += len(batch)
            except Exception as exc:  # noqa: BLE001 - 한 시행본 실패는 기록하고 다음으로(다시 실행하면 빠진 행만 채운다)
                done["failed_versions"].append(f"{item['version'].doc_id}: {type(exc).__name__}: {exc}")
                out(f"  ⚠ {item['version'].doc_id} 저장 실패: {type(exc).__name__}: {exc} — 이 법령의 뒤 시행본은 넣지 않는다")
                insert_failed = True
                break   # 뒤 시행본의 previous_version_id 가 이 시행본의 행을 가리킨다. 다시 실행하면 빠진 행부터 채운다.
        if plan.get("relink") and not insert_failed:   # 넣기가 끝난 법령만, DB 를 다시 읽어 사슬을 고친다
            relink_law(plan, collection, backup, done, out)
    return done

def stored_snapshot(rows) -> set:
    """저장 연혁 행 전체의 (_id, 사슬 칸) — 계획과 적용 사이에 행이 늘거나 줄거나 사슬이 바뀌었는지 한 번에 본다."""
    return {json.dumps([str(r["_id"]), chain.dumps_chain(chain.chain_of(r))], sort_keys=True, default=str) for r in rows}


def stored_changed_since_plan(plan: dict, collection, done: dict, out=print) -> bool:
    """계획 때 읽은 그 법령의 저장 연혁 행 전체(행 수·_id·사슬 칸)가 지금도 같은지 본다. 다르거나 읽지 못하면 경합으로 센다.

    다시 이을 행만 보면 그사이 새로 저장된·지워진 연혁 행이나, 계획 때 다시 이을 행이 없던 법령의 변화를 놓친다(리뷰 4·5차)."""
    if "stored_snapshot" not in plan:
        return False
    law = plan["law"]
    try:
        now = stored_snapshot(stored_history_rows(collection, law["law_id"]))
    except Exception as exc:  # noqa: BLE001
        done["relink_failed"] += 1
        out(f"  ⚠ {law['name']} 저장 연혁 행 다시 읽기 실패: {type(exc).__name__}: {exc} — 이 법령은 넣지 않는다")
        return True
    if now != plan["stored_snapshot"]:
        done["conflicts"] += max(len(now ^ plan["stored_snapshot"]), 1)
        out(f"  ⚠ {law['name']}: 계획 뒤 저장 연혁 행이 바뀌어 넣지도 고치지도 않음(경합) — 다시 실행")
        return True
    return False


def _relink_key(relink) -> set:
    """다시 이을 행 목록을 비교용으로: (_id, 이전 사슬, 새 사슬)."""
    return {json.dumps([str(row["_id"]), chain.dumps_chain(before), chain.dumps_chain(chain.chain_of(row))], sort_keys=True, default=str)
            for row, before in relink}


def relink_law(plan: dict, collection, backup, done: dict, out=print) -> None:
    law = plan["law"]
    try:
        _, relink = chain.plan_chain(stored_history_rows(collection, law["law_id"]), [])
    except Exception as exc:  # noqa: BLE001
        done["relink_failed"] += 1
        out(f"  ⚠ {law['name']} 사슬 다시 읽기 실패: {type(exc).__name__}: {exc}")
        return
    # 계획(미리 보기·I1~I6 검사) 뒤 그사이 저장 연혁 행이 바뀌었으면 다시 읽은 사슬로 조용히 고치지 않는다 — 검사를 거치지 않은
    # 사슬이 되므로 그 법령 전체를 경합으로 세고 다시 실행하게 한다(리뷰 3차)
    if _relink_key(relink) != _relink_key(plan.get("relink") or []):
        done["conflicts"] += max(len(relink), 1)
        out(f"  ⚠ {law['name']}: 계획 뒤 저장 연혁 행이 바뀌어 사슬을 고치지 않음(경합) — 다시 실행")
        return
    for row, before in relink:
        meta = row["metadata"]
        try:   # 백업을 먼저 쓰고 flush 한 뒤에만 고친다
            backup.write(json.dumps({"collection": "law", "relink": True, "_id": str(row["_id"]), "law_id": meta["law_id"],
                                     "doc_id": row["doc_id"], "chunk_id": row["chunk_id"],
                                     "before": chain.dumps_chain(before), "after": chain.dumps_chain(chain.chain_of(row))},
                                    ensure_ascii=False) + "\n")
            backup.flush()
        except Exception as exc:  # noqa: BLE001
            done["relink_failed"] += 1
            out(f"  ⚠ {law['name']} {row['doc_id']} 백업을 쓰지 못해 사슬을 고치지 않는다: {type(exc).__name__}: {exc}")
            return
        try:
            result = collection.update_one(chain.relink_filter(row["_id"], meta["law_id"], before), chain.relink_update(row))
        except Exception as exc:  # noqa: BLE001
            done["relink_failed"] += 1
            out(f"  ⚠ {law['name']} {row['doc_id']} 사슬 고치기 실패: {type(exc).__name__}: {exc}")
            continue
        if result.matched_count:
            done["relinked"] += 1
        else:
            done["conflicts"] += 1
            out(f"  ⚠ {law['name']} {row['doc_id']} {row['article_number']}: 그사이 값이 바뀌어 고치지 않음(경합) — 다시 실행")

def _oid(value):
    from bson import ObjectId
    return ObjectId(value) if isinstance(value, str) and ObjectId.is_valid(value) else value

def run_undo(args, collection, out=print) -> dict:
    """백업 파일로 되돌린다: ① relink 줄을 역순으로 before 로(지금 값 = after 일 때만) ② 넣은 행 삭제(같은 run_id 의 history 행만)."""
    lines = [json.loads(line) for line in Path(args.undo).read_text(encoding="utf-8").splitlines() if line.strip()]
    ops = chain.undo_ops(lines)
    inserted = ops["inserted_ids"]

    def current(op):
        doc = collection.find_one({"_id": _oid(op["_id"])}, {"metadata": 1})
        return doc, doc is not None and chain.chain_of(doc) == op["after"]
    skipped = sum(1 for op in ops["relinks"] if not current(op)[1])
    result = {"relink": len(ops["relinks"]), "skipped": skipped, "inserted": len(inserted)}
    out(f"되돌릴 고친 행 {result['relink'] - skipped}(지금 값이 달라 건너뛸 행 {skipped}) · 지울 넣은 행 {len(inserted)}"
        + ("" if args.apply else " — 실행하려면 --undo <백업> --apply"))
    if not args.apply:
        return result
    relinked = deleted = relink_failed = 0
    for op in ops["relinks"]:
        doc, ok = current(op)
        if not ok:
            continue
        update = {"$set": {f"metadata.{k}": v for k, v in op["before"].items()}}
        if collection.update_one(chain.relink_filter(doc["_id"], doc["metadata"].get("law_id"), op["after"]), update).matched_count:
            relinked += 1
        else:
            relink_failed += 1
            out(f"  ⚠ {doc.get('doc_id')} 사슬 되돌리기: 그사이 값이 바뀌어 고치지 않음(경합)")
    # 아직 지우지 않을 행이 가리키는 넣은 행은 지우면 previous_version_id 가 끊기므로 남긴다(남은 행이 늘면 그 행이 가리키는 행도 남긴다)
    keep = _ids_to_keep(collection, inserted, out)
    for _id in inserted:
        if str(_id) in keep:
            continue
        deleted += collection.delete_one({"_id": _oid(_id), "metadata.history_run_id": ops["run_id"], "metadata.history": True}).deleted_count
    out(f"되돌림: 사슬 {relinked}행, 넣은 행 삭제 {deleted}행")
    result.update(relinked=relinked, deleted=deleted, kept=len(keep), relink_failed=relink_failed)
    return result


REFERRER_BATCH = 1000


def _ids_to_keep(collection, inserted, out) -> set:
    """넣은 행 중 아직 지우지 않을 행이 가리키는 것(= 지우면 previous_version_id 가 끊기는 것)을 고른다.

    가리키는 행은 `$in` 묶음으로 한 번에 읽고(넣은 행마다 색인 없는 조회를 하지 않는다 — 리뷰 2차), 남길 행 집합은 메모리에서
    더 늘지 않을 때까지 넓힌다(남긴 행이 가리키는 넣은 행도 남긴다)."""
    ids = {str(i) for i in inserted}
    pointed_by: dict = {}   # 넣은 행 _id → 그 행을 가리키는 행 _id 들
    keys = [_oid(i) for i in inserted]
    for start in range(0, len(keys), REFERRER_BATCH):
        query = {"metadata.previous_version_id": {"$in": keys[start:start + REFERRER_BATCH]}}
        for row in collection.find(query, {"_id": 1, "metadata.previous_version_id": 1}):
            target = str((row.get("metadata") or {}).get("previous_version_id"))
            pointed_by.setdefault(target, set()).add(str(row["_id"]))
    keep: set = set()
    grown = True
    while grown:
        grown = False
        for _id in ids - keep:
            if any(r not in ids or r in keep for r in pointed_by.get(_id, ())):
                keep.add(_id)
                grown = True
                out(f"  ⚠ 넣은 행 {_id} 는 아직 다른 행이 previous_version_id 로 가리켜 지우지 않음")
    return keep


def undo_failed(result: dict) -> bool:
    """--undo --apply 가 다 되돌리지 못했나: 건너뛴 사슬·조건부 갱신 0건·지우지 못한 넣은 행."""
    return bool(result.get("skipped") or result.get("relink_failed") or result.get("deleted", 0) < result.get("inserted", 0))


def run(args, collection, out=print, get=None) -> dict:
    names = args.law or list(lh.CORE_LAW_NAMES)
    laws = resolve_laws(names, get=get, out=out)
    out(f"대상 법령 {len(laws)}/{len(names)}건, {args.since_year}년 이후 시행본(연혁)")
    plans = [plan_law(law, args, collection, get=get, out=out) for law in laws]
    total = summarize(plans, out)
    unresolved = len(names) - len(laws)
    if unresolved and outcome("law_id_unresolved") == "fail":
        total["failed"] += unresolved
        out(f"  실패 법령ID를 정하지 못한 이름 {unresolved}개")
    print_chain_samples(plans, args.samples, out)
    for plan in plans:
        for message in plan["failed"]:
            out(f"  실패 {plan['law']['name']} {message}")
    result = {"total": total, "plans": plans}
    if not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일>")
        return result
    if total["failed"]:
        out("계획에 실패한 시행본이 있어 저장하지 않는다(다시 실행하거나 --law 로 나눠 실행).")
        result["aborted"] = True
        return result
    with open(args.backup, "x", encoding="utf-8") as backup:
        backup.write(json.dumps({"run_id": args.run_id, "created_at": datetime.now().isoformat(),
                                 "note": "넣은 행은 _id 로 지운다. relink 줄은 지우지 말고 before 로 되돌린다(--undo)."},
                                ensure_ascii=False) + "\n")
        result["done"] = insert_plan(plans, collection, backup, out)
    done = result["done"]
    out(f"저장 {done['inserted']:,}행, 사슬 고친 행 {done['relinked']}, 경합 {done['conflicts']}, 실패 시행본 {len(done['failed_versions'])}건")
    return result


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py import:law-history",
                                     description="법령 과거 시행본을 law 옛 판본 행으로 넣기(기본 미리 보기)")
    parser.add_argument("--law", action="append", help="법령 이름(여러 번 가능, 기본 핵심 18건)")
    parser.add_argument("--since-year", type=int, default=lh.DEFAULT_SINCE_YEAR, help="이 해 1월 1일 이후 시행본만(그날 시행 중이던 판본 하나 포함)")
    parser.add_argument("--limit-versions", type=int, default=0, help="법령마다 가장 오래된 N개 시행본만(시험용)")
    parser.add_argument("--cache-dir", help="상세 응답을 저장·재사용할 폴더(미리 보기와 저장이 같은 응답을 쓰게)")
    parser.add_argument("--pause", type=float, default=1.0, help="상세 호출 사이 쉬는 초")
    parser.add_argument("--skip-doc-meta", action="store_true", help="대표 행에 부칙·제개정이유 등을 넣지 않는다(크기 줄이기)")
    parser.add_argument("--samples", type=int, default=3, help="사슬 연결 표본 수")
    parser.add_argument("--no-db", action="store_true", help="DB 를 읽지 않는다(겹침·다음 시행본 확인 없이 미리 보기만)")
    parser.add_argument("--apply", action="store_true", help="실제로 저장한다(없으면 미리 보기)")
    parser.add_argument("--backup", help="넣은 행의 _id·고친 행의 이전 값을 남길 새 파일 경로(--apply 에 필수)")
    parser.add_argument("--undo", help="이 백업 파일로 되돌린다(기본 미리 보기, 실행은 --apply). 다른 옵션과 함께 쓰지 않는다")
    args = parser.parse_args(argv)
    if args.undo:
        if args.law or args.backup or args.no_db or args.limit_versions or args.cache_dir:
            parser.error("--undo 는 --law·--backup·--no-db·--limit-versions·--cache-dir 와 함께 쓸 수 없다")
        return args
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    if args.apply and args.no_db:
        parser.error("--apply 는 --no-db 와 함께 쓸 수 없다")
    args.run_id = f"law-history-{datetime.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:8]}"
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    collection = None
    if not args.no_db:
        from scripts.core.database.mongo_client import get_mongo_db
        collection = get_mongo_db()["law"]
    if args.undo:
        result = run_undo(args, collection)
        return 1 if args.apply and undo_failed(result) else 0
    result = run(args, collection)
    failed = (result["total"]["failed"] or result.get("aborted")
              or result.get("done", {}).get("failed_versions") or result.get("done", {}).get("conflicts")
              or result.get("done", {}).get("relink_failed"))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
