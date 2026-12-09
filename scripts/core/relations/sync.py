"""관계 동기화(위임·체계도) — 설계 5-5. 일일 단계와 `manual.py relation:sync` 가 같은 함수를 쓴다.

흐름: `law` 컬렉션의 현행 법령(주인 후보)을 읽어 이름 해석기를 만들고, 주인마다 판정(`needs_rebuild`)해 필요한 것만
법제처 Open API 를 불러 문서를 만든 뒤 `RelationStore.write` 로 쓴다. `apply=False` 면 아무것도 쓰지 않는다.
실패는 그 주인만 건너뛰고 옛 문서를 유지한다(지우지 않는다).
"""
import logging
import time
from collections import Counter
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional

from scripts.core.law_history import CORE_LAW_NAMES
from scripts.core.relations import delegation, doc, fetch, hierarchy, keys
from scripts.core.relations.delegation import ShapeError
from scripts.core.relations.name_resolver import NameResolver, strip_abbreviation
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync_plan import edge_count, needs_rebuild, same_version

logger = logging.getLogger(__name__)

KIND_LABELS = {"delegation": "위임", "hierarchy": "체계도"}
CURRENT_FILTER = {"metadata.is_active": True, "metadata.is_upcoming": {"$ne": True},
                  "metadata.search_only": {"$ne": True}}
PROJECTION = {"doc_id": 1, "title": 1, "metadata.law_id": 1, "metadata.effective": 1, "metadata.abbreviation": 1}


@dataclass
class Owner:
    law_id: str
    name: str
    mst: str
    doc_id: str
    effective: str
    abbreviation: str = ""

    @property
    def key(self) -> str:
        return keys.law_key(self.law_id)

    @property
    def level(self) -> str:
        name = strip_abbreviation(self.name)
        if name.endswith("시행규칙"):
            return "시행규칙"
        if name.endswith("시행령"):
            return "시행령"
        # 법률은 이름이 "법"·"법률"로 끝난다. "…규정"(대통령령)·"…규칙"(부령) 같은 하위 법령은 주인으로 다루지 않는다.
        return "법률" if name.endswith(("법", "법률")) else "기타"

    def kinds(self) -> List[str]:
        """법률은 위임·체계도, 시행령은 위임만, 시행규칙은 없음(설계 5-5)."""
        return {"법률": ["delegation", "hierarchy"], "시행령": ["delegation"]}.get(self.level, [])

    def doc_owner(self, extra: Optional[dict] = None) -> dict:
        return {"key": self.key, "collection": "law", "law_id": self.law_id, "name": strip_abbreviation(self.name),
                "doc_id": self.doc_id, "effective": self.effective, **(extra or {})}


@dataclass
class Summary:
    counts: Dict[str, Counter] = field(default_factory=lambda: {k: Counter() for k in KIND_LABELS})
    failed_targets: List[str] = field(default_factory=list)
    held_targets: List[str] = field(default_factory=list)       # 급감이라 저장하지 않은 대상
    pending_targets: List[str] = field(default_factory=list)    # 간선 삭제를 확인하는 중(첫날 포함)
    new_pending_targets: List[str] = field(default_factory=list)  # 그중 오늘 처음 빠진 대상
    removed_targets: List[str] = field(default_factory=list)    # 확인이 끝나 간선 삭제를 반영
    skipped: Counter = field(default_factory=Counter)
    unresolved: List[str] = field(default_factory=list)
    changed_same_version: List[str] = field(default_factory=list)  # 판본은 그대로인데 간선이 달라져 다시 쓴 대상
    previews: List[dict] = field(default_factory=list)
    maintenance: bool = False
    stopped_early: bool = False

    def as_dict(self) -> dict:
        updated = sum(c["updated"] for c in self.counts.values())
        return {"updated": {k: c["updated"] for k, c in self.counts.items()},
                "unchanged": sum(c["unchanged"] for c in self.counts.values()),
                "held": len(self.held_targets), "failed": len(self.failed_targets),
                "updated_total": updated, "failed_targets": self.failed_targets, "held_targets": self.held_targets,
                "skipped": dict(self.skipped), "unresolved": len(self.unresolved),
                "changed_same_version": self.changed_same_version,
                "pending": len(self.pending_targets), "pending_new": len(self.new_pending_targets),
                "pending_targets": self.pending_targets, "removed_targets": self.removed_targets,
                "maintenance": self.maintenance, "stopped_early": self.stopped_early}


def load_owners(database, scope: str = "core") -> List[Owner]:
    """`law` 의 현행 판본(법령ID 가 숫자인 것만)을 주인 후보로. scope: "core"(핵심 18건) | "all"."""
    found: Dict[str, Owner] = {}
    for row in database["law"].find(CURRENT_FILTER, PROJECTION):
        meta = row.get("metadata") or {}
        law_id = str(meta.get("law_id") or "")
        doc_id_value = str(row.get("doc_id") or "")
        if not law_id.isdigit() or not doc_id_value:
            continue  # API 가 준 법령ID 만 키로 쓴다(5-2). 제목 기반 대체값은 제외
        found.setdefault(law_id, Owner(law_id, str(row.get("title") or ""), doc_id_value.split("-")[0], doc_id_value,
                                       str(meta.get("effective") or ""), str(meta.get("abbreviation") or "")))
    owners = sorted(found.values(), key=lambda o: (o.level != "법률", o.name))
    return select_scope(owners, scope)


def select_scope(owners: List[Owner], scope: str) -> List[Owner]:
    if scope != "core":
        return owners
    wanted = {keys.normalize_name(n) for n in CORE_LAW_NAMES}
    return [o for o in owners if keys.normalize_name(strip_abbreviation(o.name)) in wanted]


def build_resolver(owners: Iterable[Owner]) -> NameResolver:
    resolver = NameResolver()
    for owner in owners:
        resolver.add_law(owner.law_id, owner.name, [owner.abbreviation] if owner.abbreviation else [])
    return resolver


def _dependents(owner: Owner, resolver: NameResolver, by_id: Dict[str, Owner]) -> Dict[str, str]:
    """이 주인의 하위 법령 판본({law:ID: MST}). 하위 법령만 바뀌어도 다시 계산하려고 문서에 남긴다."""
    if owner.level == "시행규칙":
        return {}
    suffixes = ("시행령", "시행규칙") if owner.level == "법률" else ("시행규칙",)
    base = strip_abbreviation(owner.name)
    if owner.level == "시행령":
        base = base[: -len("시행령")].strip()
    out = {}
    for suffix in suffixes:
        child = by_id.get(resolver.resolve(f"{base} {suffix}") or "")
        if child:
            out[child.key] = child.mst
    return out


def run_sync(database, *, apply: bool, kinds: Optional[List[str]] = None, scope: str = "core",
             owner_ids: Optional[List[str]] = None, force: bool = False, pause_seconds: float = 1.0,
             deadline: Optional[float] = None, maintenance: Optional[Callable[[], Optional[str]]] = None,
             get: Optional[Callable] = None, sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic, owners: Optional[List[Owner]] = None,
             recheck: bool = False, resume: bool = False, hold_removals: bool = False) -> Summary:
    """`recheck` 는 판본이 그대로여도 다시 계산한다. 쓸지는 `sync_plan.decide_write` 가 정한다(`force` 와 다름).

    `hold_removals` 는 빠진 간선을 3번의 검사 회차에서 확인한 뒤에 뺀다. **일일 단계만** 켜고, 수동 실행은 바로 반영한다(급감 보류는 둘 다).

    `resume` 은 지난 실행이 마친 주인 다음부터 돈다. 시간 상한에 걸려도 늘 같은 뒤쪽 주인만 빠지지 않게 일일 단계가 쓴다.

    이름 해석기는 처음 쓰기 전에 실제로 다시 계산할 주인들의 상위 법 체계도 이름까지 모두 넣고 그 뒤로는 바꾸지 않는다. 계산 순서에
    따라 간선이 달라지지 않게 하기 위해서다. 하위 법령 판본(`depends_on`)은 DB 의 법령 이름만으로 정한다."""
    summary = Summary()
    # 이름 해석·하위 법령 판본은 범위와 상관없이 현행 법령 전체로 한다. 범위는 계산할 주인만 좁힌다.
    everyone = load_owners(database, "all") if owners is None else owners
    owners = select_scope(everyone, scope) if owners is None else owners
    if maintenance and maintenance():
        summary.maintenance = True  # 점검 중에는 단계를 건너뛴다(8절)
        return summary
    resolver, db_names = build_resolver(everyone), build_resolver(everyone)
    by_id = {o.law_id: o for o in everyone}
    store = RelationStore(database)
    wanted_kinds = set(kinds or KIND_LABELS)
    charts: Dict[str, object] = {}  # 법률 MST → parse_hierarchy 결과, 실패했으면 그 예외

    def call(fn, *args):
        sleep(pause_seconds)
        return fn(*args, get)

    def expired() -> bool:
        return deadline is not None and clock() > deadline

    def fetch_chart(law: Owner) -> dict:
        try:
            return call(fetch.fetch_hierarchy, law.mst)
        except ShapeError:  # 다시 받아도 같다
            raise
        except Exception as exc:  # noqa: BLE001 - 가져오기 오류만 한 번 더
            if expired():  # 시간 상한을 넘겨 다시 부르지 않는다
                raise
            logger.warning("체계도를 다시 받습니다 %s: %s", law.name, type(exc).__name__)
            return call(fetch.fetch_hierarchy, law.mst)

    def chart(law: Owner):
        if law.mst not in charts:  # 실패도 담아 같은 실행에서 다시 부르지 않는다
            try:
                charts[law.mst] = hierarchy.parse_hierarchy(fetch_chart(law))
            except Exception as exc:  # noqa: BLE001
                charts[law.mst] = exc
        if isinstance(charts[law.mst], Exception):
            raise charts[law.mst]
        return charts[law.mst]

    def parent_law(owner: Owner) -> Optional[Owner]:
        if owner.level != "시행령":
            return owner
        base = strip_abbreviation(owner.name)[: -len("시행령")].strip()
        return by_id.get(db_names.resolve(base) or "")

    # 다시 계산할지를 먼저 정한다. 계산할 것이 하나라도 있으면 범위 안 위임 주인 전체의 상위 법 이름을 읽는다.
    states: Dict[tuple, tuple] = {}  # (법령ID, 종류) → (depends_on, 저장 문서, 다시 계산할지)
    for owner in owners:
        if owner_ids and owner.law_id not in owner_ids:
            continue
        for kind in owner.kinds():
            if kind not in wanted_kinds:
                continue
            depends_on = _dependents(owner, db_names, by_id)
            existing = store.get(doc.doc_id(kind, owner.key))
            todo = force or recheck or needs_rebuild(existing, owner.mst, depends_on, owner.doc_id)
            states[owner.law_id, kind] = (depends_on, existing, todo)
    delegating = [o for o in owners if "delegation" in o.kinds()]  # owner_ids 와 무관: 범위가 같으면 이름도 같게
    names: List[str] = []  # 한 번 읽은 결과: "ok" | "failed"

    def load_names() -> str:
        """위임 간선을 처음 만들기 전에 상위 법 체계도 이름을 모두 넣는다. 하나라도 못 받으면 "failed" — 이름이 빠지면 다른 법의
        간선도 달라지므로 그 실행은 위임을 계산하지 않는다(검사 회차로 치지 않는다). 시간이 다 되면 "timeout"."""
        if names:
            return names[0]
        laws = {law.mst: law for law in map(parent_law, delegating) if law}
        for _, law in sorted(laws.items()):
            if expired():
                return "timeout"
            try:
                _, _, registry = chart(law)
            except Exception as exc:  # noqa: BLE001
                logger.warning("체계도를 받지 못해 이번 위임 계산을 모두 건너뜁니다 %s: %s", law.name, type(exc).__name__)
                names.append("failed")
                return "failed"
            for name, law_id in registry["laws"]:
                resolver.add(name, law_id)
        names.append("ok")
        return "ok"

    if resume:
        owners = _after(owners, store.cursor())
    done = None
    for owner in owners:
        for kind in owner.kinds():
            if (owner.law_id, kind) not in states:
                continue
            if expired():
                summary.stopped_early = True
                break
            target = f"relation:{kind}:{owner.key}"
            depends_on, existing, todo = states[owner.law_id, kind]
            if not todo:
                summary.counts[kind]["unchanged"] += 1
                continue
            if kind == "delegation":
                loaded = load_names()
                if loaded == "timeout":
                    summary.stopped_early = True
                    break
                if loaded == "failed":
                    summary.failed_targets.append(target)
                    continue
            try:
                new_doc = _build(database, kind, owner, depends_on, resolver, parent_law(owner), call, chart, summary)
                decision = store.write(new_doc, existing, apply=apply, force=force, hold_removals=hold_removals)
            except Exception as exc:  # noqa: BLE001 - 그 주인만 건너뛰고 옛 문서를 유지한다
                logger.warning("관계 계산 실패 %s: %s: %s", target, type(exc).__name__, exc)
                summary.failed_targets.append(target)
                continue
            verdict = decision.verdict
            written = decision.merged if verdict == "pending" else new_doc  # 실제로 남는(남길) 간선
            summary.previews.append({"kind": kind, "owner": owner.name, "verdict": verdict,
                                     "edges": written["counts"]["edges"], "bytes": len(_size_json(written))})
            change = f"{target} {edge_count(existing)}→{edge_count(written)}"
            if verdict == "held":
                logger.warning("간선이 급감해 저장 보류: %s", change)
                summary.held_targets.append(target)
                continue
            if decision.removed:
                logger.warning("이어 빠진 간선 %d개 삭제 반영: %s", decision.removed, change)
                summary.removed_targets.append(target)
            if verdict == "pending":
                summary.pending_targets.append(target)
                known = {record["edge"] for record in existing.get("removal_watch") or []}
                if any(record["edge"] not in known for record in decision.removal_watch):  # 같은 날 재실행은 새 보류가 아니다
                    logger.warning("저장된 간선 일부가 빠져 삭제를 보류: %s", change)
                    summary.new_pending_targets.append(target)
                else:
                    logger.info("간선 삭제 확인 중(%d개): %s", len(decision.removal_watch), change)
                if written["edges_hash"] == existing.get("edges_hash") and same_version(existing, written):
                    summary.counts[kind]["unchanged"] += 1
                    continue
            if verdict == "unchanged":
                summary.counts[kind]["unchanged"] += 1
                continue
            summary.counts[kind]["updated"] += 1
            if not decision.removed and same_version(existing, written):
                logger.info("판본은 같은데 간선이 달라 다시 씀: %s", change)
                summary.changed_same_version.append(change)
        if summary.stopped_early:
            break
        if not owner_ids or owner.law_id in owner_ids:
            done = owner.law_id
    if resume and apply and done:
        try:
            store.save_cursor(done)
        except Exception as exc:  # noqa: BLE001 - 커서를 못 남겨도 계산 결과는 보고한다
            logger.warning("관계 동기화 위치를 저장하지 못함: %s", type(exc).__name__)
    return summary


def _after(owners: List[Owner], last: Optional[str]) -> List[Owner]:
    """`last` 다음 주인부터. 없으면 처음부터."""
    ids = [o.law_id for o in owners]
    if last not in ids:
        return owners
    start = ids.index(last) + 1
    return owners[start:] + owners[:start]


def _size_json(document: dict) -> bytes:
    import json
    return json.dumps(document, ensure_ascii=False).encode("utf-8")


def _build(database, kind, owner, depends_on, resolver, parent, call, chart, summary: Summary) -> dict:
    skipped: Counter = Counter()
    if kind == "hierarchy":
        root, edges, reg = chart(owner)
        if root["law_id"] != owner.law_id:
            raise ShapeError(f"체계도 최상위 법령ID 불일치: {root['law_id']} != {owner.law_id}")
        skipped.update(reg["skipped"])
        dates = hierarchy.full_revision_dates(call(fetch.fetch_history, owner.law_id))
        source = {"type": "openapi", "targets": ["lsStmd", "eflaw"], "mst": owner.mst, "depends_on": depends_on}
        new_doc = doc.build_doc(kind, owner.doc_owner({"full_revision_dates": dates}), source, edges)
    else:
        adrule_ids = chart(parent)[2]["adrule_ids"] if parent else {}
        data = call(fetch.fetch_delegated, owner.law_id)
        edges, unresolved, cut = delegation.parse_delegated(data, resolver, adrule_ids)
        skipped.update(cut)
        pending = delegation.pending_adrule_serials(edges)
        found = {}
        if pending:  # 체계도 등록부에 없는 행정규칙은 DB adrule(doc_id=일련번호)에서 행정규칙ID 를 찾는다
            for row in database["adrule"].find({"doc_id": {"$in": pending}}, {"doc_id": 1, "metadata.adrule_id": 1}):
                adrule_id = (row.get("metadata") or {}).get("adrule_id")
                if adrule_id:
                    found[str(row["doc_id"])] = str(adrule_id)
        adrule_unmapped = delegation.apply_adrule_ids(edges, found)
        targets = ["lsDelegated"]
        if owner.level == "법률":  # 결정 (c): thdCmp 는 법률 주인에게만 합친다
            edges, more = delegation.merge_thdcmp(edges, call(fetch.fetch_thdcmp, owner.mst), owner.law_id, resolver)
            unresolved += more
            targets.append("thdCmp")
        source = {"type": "openapi", "targets": targets, "mst": owner.mst, "depends_on": depends_on}
        new_doc = doc.build_doc(kind, owner.doc_owner(), source, edges, unresolved=unresolved)
        if adrule_unmapped:
            new_doc["counts"]["adrule_unmapped"] = adrule_unmapped   # 우리 DB에 없는 행정규칙(키 없이 이름만)
        if unresolved:
            summary.unresolved.append(f"{kind}:{owner.key}")
    if skipped:
        new_doc["counts"]["skipped"] = dict(skipped)
        summary.skipped.update(skipped)
    return new_doc
