import json
import os
from collections import Counter

import pytest

from scripts.core.relations import delegation, cli, doc, fetch, sync, sync_plan
from scripts.core.relations.store import RelationStore
from tests.fakes import FakeDB

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")


def load(name):
    with open(os.path.join(FIX, f"{name}_001872.json"), encoding="utf-8") as handle:
        return json.load(handle)


def law_row(law_id, title, doc_id, **meta):
    return {"doc_id": doc_id, "title": title,
            "metadata": {"law_id": law_id, "effective": "2026-10-08", "is_active": True, "is_upcoming": False, **meta}}


def make_db():
    db = FakeDB()
    db["law"].docs += [
        law_row("001872", "근로기준법", "285279"),
        law_row("001872", "근로기준법", "285279"),                    # 같은 문서의 다른 조문 행
        law_row("003058", "근로기준법 시행령", "270551-20251023"),
        law_row("006859", "근로기준법 시행규칙", "269393"),
        law_row("000129", "최저임금법", "218303"),                    # 핵심 18건 밖이 아님(아래 scope 시험에서 사용)
        law_row("민법", "민법", "1"),                                  # 제목 기반 법령ID 는 제외
    ]
    db["adrule"].docs.append({"doc_id": "2100000091949", "metadata": {"adrule_id": "44735"}})
    db["law"].docs.append({"doc_id": "999", "title": "근로기준법", "metadata": {"law_id": "001872", "is_active": True,
                                                                            "is_upcoming": True}})   # 시행 예정본 제외
    return db


@pytest.fixture
def patched(monkeypatch):
    calls = Counter()
    deleg_small = {"lsDelegated": {"법령": {"위임조문정보": []}}}

    def d(law_id, get=None):
        calls["delegated"] += 1
        return load("lsDelegated") if law_id == "001872" else deleg_small

    def t(mst, get=None):
        calls["thdcmp"] += 1
        return load("thdCmp")

    def h(mst, get=None):
        calls["hierarchy"] += 1
        return load("lsStmd")

    def e(law_id, get=None):
        calls["history"] += 1
        return load("eflaw")["LawSearch"]["law"]

    monkeypatch.setattr(fetch, "fetch_delegated", d)
    monkeypatch.setattr(fetch, "fetch_thdcmp", t)
    monkeypatch.setattr(fetch, "fetch_hierarchy", h)
    monkeypatch.setattr(fetch, "fetch_history", e)
    return calls


def run(db, **kw):
    kw.setdefault("sleep", lambda _s: None)
    return sync.run_sync(db, **kw)


def test_load_owners_current_numeric_ids_only():
    owners = {o.law_id: o for o in sync.load_owners(make_db(), "all")}
    assert set(owners) == {"000129", "001872", "003058", "006859"}
    assert (owners["001872"].level, owners["001872"].mst) == ("법률", "285279")
    assert (owners["003058"].level, owners["003058"].mst) == ("시행령", "270551")   # 시행일 접미사 제거
    assert owners["006859"].kinds() == [] and owners["003058"].kinds() == ["delegation"]
    assert owners["001872"].kinds() == ["delegation", "hierarchy"]
    assert [o.level for o in sync.load_owners(make_db(), "all")][:2] == ["법률", "법률"]       # 법률이 먼저


def test_preview_writes_nothing(patched):
    db = make_db()
    summary = run(db, apply=False, owner_ids=["001872"])
    assert db["law_relation"].docs == []
    assert summary.counts["delegation"]["updated"] == 1 and summary.counts["hierarchy"]["updated"] == 1
    assert all(row["bytes"] > 0 for row in summary.previews)


def test_apply_writes_documents_then_second_run_is_noop(patched):
    db = make_db()
    summary = run(db, apply=True, owner_ids=["001872", "003058"])
    ids = sorted(d["_id"] for d in db["law_relation"].docs)
    assert ids == ["delegation:law:001872", "delegation:law:003058", "hierarchy:law:001872"]
    deleg = RelationStore(db).get("delegation:law:001872")
    assert deleg["owner"]["law_id"] == "001872" and deleg["source"]["mst"] == "285279"
    assert deleg["source"]["targets"] == ["lsDelegated", "thdCmp"]            # 법률 주인만 thdCmp
    assert RelationStore(db).get("delegation:law:003058")["source"]["targets"] == ["lsDelegated"]
    assert deleg["source"]["depends_on"] == {"law:003058": "270551", "law:006859": "269393"}
    assert deleg["counts"]["skipped"]["이름없는_인용"] > 0
    assert "adrule:44735" in deleg["to_keys"]                                   # 체계도 등록부 밖 행정규칙은 DB adrule 에서
    hier = RelationStore(db).get("hierarchy:law:001872")
    assert hier["owner"]["full_revision_dates"] == ["2007-04-11"] and "law:003058" in hier["to_keys"]
    assert patched["thdcmp"] == 1                                              # 시행령 주인에는 thdCmp 호출 없음
    before = patched.copy()
    again = run(db, apply=True, owner_ids=["001872", "003058"])
    assert patched == before                                                   # 판정이 같아 API 를 부르지 않는다
    assert again.as_dict()["updated_total"] == 0 and again.as_dict()["unchanged"] == 3
    assert summary.as_dict()["failed"] == 0


def test_child_mst_change_rebuilds_parent(patched):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    for row in db["law"].docs:
        if row["title"] == "근로기준법 시행령":
            row["doc_id"] = "999000-20261201"
    patched.clear()
    summary = run(db, apply=True, owner_ids=["001872"])
    assert patched["delegated"] == 1 and summary.counts["delegation"]["updated"] == 1   # 하위 법령 판본만 바뀌어도 다시 계산
    stored = RelationStore(db).get("delegation:law:001872")
    assert stored["source"]["depends_on"]["law:003058"] == "999000"


def test_api_failure_keeps_old_document(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    old = json.dumps(RelationStore(db).get("delegation:law:001872"), sort_keys=True)
    for row in db["law"].docs:
        if row["doc_id"] == "285279":
            row["doc_id"] = "300000"

    def boom(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(fetch, "fetch_delegated", boom)
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    assert summary.failed_targets == ["relation:delegation:law:001872"]
    assert json.dumps(RelationStore(db).get("delegation:law:001872"), sort_keys=True) == old


def test_shape_error_skips_only_that_owner(patched, monkeypatch):
    db = make_db()
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: {"x": 1})
    summary = run(db, apply=True, owner_ids=["001872"])
    assert summary.failed_targets == ["relation:delegation:law:001872"]
    assert [d["_id"] for d in db["law_relation"].docs] == ["hierarchy:law:001872"]


def test_shrunk_result_is_held_and_force_overrides(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    for row in db["law"].docs:
        if row["doc_id"] == "285279":
            row["doc_id"] = "300000"
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: {"lsDelegated": {"법령": {"위임조문정보": []}}})
    monkeypatch.setattr(fetch, "fetch_thdcmp", lambda mst, get=None: {"X": {"위임조문삼단비교": {"법률조문": []}}})
    held = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    assert held.held_targets == ["relation:delegation:law:001872"]
    assert RelationStore(db).get("delegation:law:001872")["source"]["mst"] == "285279"
    forced = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"], force=True)
    assert forced.held_targets == [] and RelationStore(db).get("delegation:law:001872")["source"]["mst"] == "300000"


def test_recheck_rewrites_when_same_version_gives_different_edges(patched, monkeypatch):
    db = make_db()
    full = load("lsDelegated")
    partial = json.loads(json.dumps(full))
    items = partial
    while "위임조문정보" not in items:
        items = next(v for v in items.values() if isinstance(v, dict))
    items["위임조문정보"] = items["위임조문정보"][:-5]                      # 법제처 연결 자료가 덜 채워진 날
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: partial)
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    before = RelationStore(db).get("delegation:law:001872")["counts"]["edges"]
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: full)
    skipped = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    assert skipped.as_dict()["updated_total"] == 0                            # 판정만으로는 다시 계산하지 않는다
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"], recheck=True)
    after = RelationStore(db).get("delegation:law:001872")["counts"]["edges"]
    assert after > before and summary.counts["delegation"]["updated"] == 1
    assert summary.as_dict()["changed_same_version"] == [f"relation:delegation:law:001872 {before}→{after}"]


def test_recheck_with_same_edges_calls_api_but_does_not_write(patched):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    stored = json.dumps(db["law_relation"].docs, sort_keys=True)
    patched.clear()
    summary = run(db, apply=True, owner_ids=["001872"], recheck=True)
    assert patched["delegated"] == 1 and patched["hierarchy"] >= 1
    assert summary.as_dict()["unchanged"] == 2 and summary.as_dict()["changed_same_version"] == []
    assert json.dumps(db["law_relation"].docs, sort_keys=True) == stored      # updated_at 도 그대로


def test_recheck_keeps_shrink_guard(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    stored = json.dumps(db["law_relation"].docs, sort_keys=True)
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: {"lsDelegated": {"법령": {"위임조문정보": []}}})
    monkeypatch.setattr(fetch, "fetch_thdcmp", lambda mst, get=None: {"X": {"위임조문삼단비교": {"법률조문": []}}})
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"], recheck=True)
    assert summary.held_targets == ["relation:delegation:law:001872"]
    assert summary.as_dict()["changed_same_version"] == []
    assert json.dumps(db["law_relation"].docs, sort_keys=True) == stored


def test_version_change_is_not_reported_as_same_version(patched):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    for row in db["law"].docs:
        if row["doc_id"] == "285279":
            row["doc_id"] = "300000"
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"], recheck=True)
    assert summary.counts["delegation"]["updated"] == 1 and summary.as_dict()["changed_same_version"] == []


def reldoc(names, *, mst="1", day="2026-12-01", depends_on=None):
    source = {"mst": mst, "depends_on": depends_on}
    return doc.build_doc("delegation", {"key": "law:1", "doc_id": "1"}, source, [{"n": n} for n in names], now=day)


def kept(names, lost_names, count, last="2026-12-01", since="2026-12-01"):
    out = reldoc(names)
    out["removal_watch"] = [{"edge": sync_plan._record_key({"n": n}), "count": count, "since": since, "last": last}
                   for n in lost_names]
    return out


BASE = [f"e{i}" for i in range(20)]
LESS = BASE[5:]
SWAPPED = LESS + [f"x{i}" for i in range(5)]


@pytest.mark.parametrize("existing, new, verdict, count", [
    (None, reldoc(BASE), "write", None),
    (reldoc(BASE), reldoc(BASE), "unchanged", None),
    (reldoc(BASE, depends_on=None), reldoc(BASE, depends_on={}), "unchanged", None),
    (reldoc(BASE), reldoc(BASE + ["x"]), "write", None),                          # 추가만
    (reldoc(BASE), reldoc(BASE[1:], day="2026-12-02"), "pending", 1),             # 일부 빠짐
    (reldoc(BASE), reldoc(SWAPPED, day="2026-12-02"), "pending", 1),              # 5개 빠지고 5개 추가(수는 같음)
    (kept(BASE, BASE[:5], 1), reldoc(LESS, day="2026-12-02"), "pending", 2),
    (kept(BASE, BASE[:5], 1), reldoc(LESS + ["x"], day="2026-12-02"), "pending", 2),        # 추가가 있어도 빠진 묶음이 같으면 센다
    (kept(BASE, BASE[:5], 2, "2026-12-02"), reldoc(LESS, day="2026-12-03"), "removed", None),
    (kept(BASE, BASE[:5], 2, "2026-12-02"), reldoc(LESS, day="2026-12-02"), "pending", 2),  # 같은 날 재실행은 안 센다
    (kept(BASE, BASE[:5], 2, "2026-12-02"), reldoc(LESS, day="2026-12-05"), "removed", None),  # 날짜가 비어도 회차로 센다
    (kept(BASE, BASE[:5], 2), reldoc(BASE[1:], day="2026-12-02"), "removed", None),         # 넷은 돌아오고 하나만 3회차
    (reldoc(BASE), reldoc(BASE[:9]), "held", None),                               # 급감
    (kept(BASE, BASE[9:], 2), reldoc(BASE[:9], day="2026-12-02"), "held", None),  # 급감은 반복해도 자동 반영 안 함
    (reldoc(BASE), reldoc(BASE[1:], mst="2", day="2026-12-02"), "pending", 1),    # 판본이 바뀌어도 보류
    (reldoc(BASE), reldoc(BASE + ["x"], mst="2"), "write", None),
    (reldoc(BASE), reldoc(BASE[:9], mst="2"), "held", None),
])
def test_decide_write(existing, new, verdict, count):
    decision = sync_plan.decide_write(existing, new, hold_removals=True)
    assert (decision.verdict, max((r["count"] for r in decision.removal_watch or []), default=None)) == (verdict, count)


def test_each_edge_is_counted_on_its_own():
    existing = kept(BASE, ["e0"], 2)
    decision = sync_plan.decide_write(existing, reldoc(BASE[2:], day="2026-12-02"), hold_removals=True)
    assert (decision.verdict, decision.removed) == ("pending", 1)  # e0 은 3회차라 빠지고 e1 은 1회차
    assert [(r["edge"], r["count"]) for r in decision.removal_watch] == [(sync_plan._record_key({"n": "e1"}), 1)]
    assert sorted(e["n"] for e in decision.merged["edges"]) == sorted(BASE[1:])


BRIEF = {"from": {"article": "116", "paragraph": None}, "to": {"key": "law:2:60"}, "via": ["thdCmp"], "line": ""}
DETAILED = {"from": {"article": "116", "paragraph": "1"}, "to": {"key": "law:2:60"}, "via": ["lsDelegated", "thdCmp"],
            "line": "대통령령으로 정하는"}


@pytest.mark.parametrize("before, after, verdict", [
    ([BRIEF], [DETAILED], "write"),                                   # 빈 칸이 채워진 것은 빠진 게 아니다
    ([DETAILED], [BRIEF], "pending"),                                 # 상세가 사라지면 빠진 것
    ([BRIEF], [{**DETAILED, "to": {"key": "law:2:61"}}], "pending"),  # 대상이 바뀌면 빠진 것
])
def test_decide_write_treats_filled_in_detail_as_the_same_edge(before, after, verdict):
    def document(edges):
        return doc.build_doc("delegation", {"key": "law:1", "doc_id": "1"}, {"mst": "1"}, edges, now="2026-12-01")
    assert sync_plan.decide_write(document(before), document(after), hold_removals=True).verdict == verdict


def test_pending_keeps_lost_edges_and_takes_additions():
    decision = sync_plan.decide_write(reldoc(BASE), reldoc(SWAPPED, day="2026-12-02"), hold_removals=True)
    assert sorted(e["n"] for e in decision.merged["edges"]) == sorted(BASE + SWAPPED[len(LESS):])
    assert decision.merged["counts"]["edges"] == 25
    assert sorted(r["edge"] for r in decision.removal_watch) == sorted(sync_plan._record_key({"n": n}) for n in BASE[:5])
    assert {(r["count"], r["since"], r["last"]) for r in decision.removal_watch} == {(1, "2026-12-02", "2026-12-02")}


def test_pending_does_not_duplicate_a_thinner_form_of_a_lost_edge():
    def document(edges):
        return doc.build_doc("delegation", {"key": "law:1", "doc_id": "1"}, {"mst": "1"}, edges, now="2026-12-01")
    decision = sync_plan.decide_write(document([DETAILED]), document([BRIEF]), hold_removals=True)
    assert decision.merged["edges"] == [DETAILED]


def test_dicts_inside_lists_may_be_filled_in():
    assert sync_plan.lost_edges({"edges": [{"items": [{"a": "1", "b": None}]}]},
                                {"edges": [{"items": [{"a": "1", "b": "2"}, {"a": "3"}]}]}) == []


def test_decide_write_force_writes_a_decrease():
    assert sync_plan.decide_write(reldoc(BASE), reldoc(BASE[:2]), hold_removals=True, force=True).verdict == "write"


def partial_delegated():
    partial = load("lsDelegated")
    items = partial
    while "위임조문정보" not in items:
        items = next(v for v in items.values() if isinstance(v, dict))
    items["위임조문정보"] = items["위임조문정보"][:-1]
    return partial


def on_day(monkeypatch, day, data):
    monkeypatch.setattr(doc, "now_iso", lambda: f"{day}T00:10:00")
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: data)


def test_recheck_holds_a_removal_then_applies_the_third_same_result(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"])
    run(db, **only)
    store = RelationStore(db)
    full = store.get("delegation:law:001872")["counts"]["edges"]
    results = []
    for day in ("2099-01-01", "2099-01-02", "2099-01-03"):
        on_day(monkeypatch, day, partial_delegated())
        results.append(run(db, recheck=True, hold_removals=True, **only))
    first, second, third = results
    target = "relation:delegation:law:001872"
    assert (first.new_pending_targets, first.pending_targets, first.held_targets) == ([target], [target], [])
    assert (second.new_pending_targets, second.pending_targets, second.removed_targets) == ([], [target], [])
    assert third.removed_targets == [target] and third.pending_targets == [] and third.changed_same_version == []
    after = store.get("delegation:law:001872")
    assert after["counts"]["edges"] < full and "removal_watch" not in after


def test_recheck_forgets_the_pending_removal_when_the_edges_come_back(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"])
    run(db, **only)
    before = dict(RelationStore(db).get("delegation:law:001872"))
    on_day(monkeypatch, "2099-01-01", partial_delegated())
    run(db, recheck=True, hold_removals=True, **only)
    watched = RelationStore(db).get("delegation:law:001872")
    assert {r["count"] for r in watched["removal_watch"]} == {1} and watched["edges"] == before["edges"] and watched["updated_at"] == before["updated_at"]
    on_day(monkeypatch, "2099-01-02", load("lsDelegated"))
    run(db, recheck=True, hold_removals=True, **only)
    assert "removal_watch" not in RelationStore(db).get("delegation:law:001872")


def test_preview_does_not_record_a_pending_removal(patched, monkeypatch):
    db = make_db()
    only = dict(owner_ids=["001872"], kinds=["delegation"])
    run(db, apply=True, **only)
    on_day(monkeypatch, "2099-01-01", partial_delegated())
    run(db, apply=False, recheck=True, hold_removals=True, **only)
    assert "removal_watch" not in RelationStore(db).get("delegation:law:001872")


def test_recheck_writes_additions_while_a_removal_is_pending(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"])
    run(db, **only)
    store = RelationStore(db)
    stored = store.get("delegation:law:001872")
    gone = {**stored["edges"][0], "from": {"article": "999", "paragraph": None, "item": None}}
    missing = stored["edges"][-1]
    stored["edges"] = stored["edges"][:-1] + [gone]                 # 저장본: 하나는 새 결과에 없고, 하나는 새로 생길 것
    stored["edges_hash"] = "old"
    on_day(monkeypatch, "2099-01-01", load("lsDelegated"))
    summary = run(db, recheck=True, hold_removals=True, **only)
    after = store.get("delegation:law:001872")
    assert gone in after["edges"] and missing in after["edges"] and [r["count"] for r in after["removal_watch"]] == [1]
    assert summary.counts["delegation"]["updated"] == 1 and len(summary.pending_targets) == 1


def owners_of(summary):
    return [(p["owner"], p["kind"]) for p in summary.previews]


def test_resume_starts_after_the_owner_the_last_run_finished(patched):
    db = make_db()
    first = owners_of(run(db, apply=True, recheck=True, resume=True))
    store = RelationStore(db)
    names = list(dict.fromkeys(name for name, _ in first))
    store.save_cursor({o.name: o.law_id for o in sync.load_owners(db, "core")}[names[0]])
    resumed = owners_of(run(db, apply=True, recheck=True, resume=True))
    assert sorted(resumed) == sorted(first) and resumed[0][0] == names[1] and resumed[-1][0] == names[0]


def test_stopped_run_keeps_the_last_finished_owner(patched):
    db = make_db()
    # 첫 주인(근로기준법)의 마지막 호출(체계도 연혁)이 끝나면 시간이 다 된다
    summary = run(db, apply=True, resume=True, deadline=5, clock=lambda: 10 if patched["history"] else 0)
    assert summary.stopped_early and RelationStore(db).cursor() == "001872"


def test_preview_and_manual_runs_do_not_move_the_cursor(patched):
    db = make_db()
    run(db, apply=False, resume=True)
    run(db, apply=True)
    assert RelationStore(db).cursor() is None


def test_delegation_edges_do_not_depend_on_the_order_of_owners(patched):
    def edges(order):
        db = make_db()
        everyone = sync.load_owners(db, "all")
        run(db, apply=True, owners=everyone[::order])
        return {d["_id"]: (d["edges_hash"], d["source"]["depends_on"]) for d in db["law_relation"].docs
                if d["kind"] == "delegation"}
    assert edges(1) == edges(-1)


def test_a_changed_field_keeps_only_the_new_copy_while_another_removal_is_pending():
    def document(edges, day):
        return doc.build_doc("delegation", {"key": "law:1", "doc_id": "1"}, {"mst": "1"}, edges, now=day)
    other = {**DETAILED, "from": {"article": "117", "paragraph": "1"}}
    third = {**DETAILED, "from": {"article": "118", "paragraph": "1"}}
    changed = {**DETAILED, "line": "고친 원문"}
    decision = sync_plan.decide_write(document([DETAILED, other, third], "2026-12-01"),
                                      document([changed, third], "2026-12-02"),
                                      hold_removals=True)
    assert decision.verdict == "pending"
    assert sorted(decision.merged["edges"], key=str) == sorted([changed, other, third], key=str)


def test_pending_across_a_version_change_writes_the_new_version_mark():
    db = FakeDB()
    store = RelationStore(db)
    old = reldoc(BASE)
    db["law_relation"].docs.append(old)
    new = reldoc(BASE[1:], mst="2", day="2026-12-02")
    assert store.write(new, old, apply=True, hold_removals=True).verdict == "pending"
    saved = db["law_relation"].docs[0]
    assert saved["source"]["mst"] == "2" and saved["counts"]["edges"] == len(BASE) and [r["count"] for r in saved["removal_watch"]] == [1]


def test_a_same_day_rerun_is_not_a_new_pending_removal(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"])
    run(db, **only)
    on_day(monkeypatch, "2099-01-01", partial_delegated())
    first, again = run(db, recheck=True, hold_removals=True, **only), run(db, recheck=True, hold_removals=True, **only)
    assert len(first.new_pending_targets) == 1 and again.new_pending_targets == [] and len(again.pending_targets) == 1


def test_unknown_edge_shape_is_an_error():
    with pytest.raises(delegation.ShapeError):
        delegation._dedupe([{"x": 1}, {"y": 2}])


def test_manual_run_applies_a_removal_at_once_and_drops_the_hold(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"])
    run(db, **only)
    on_day(monkeypatch, "2099-01-01", partial_delegated())
    run(db, recheck=True, hold_removals=True, **only)
    full = RelationStore(db).get("delegation:law:001872")["counts"]["edges"]
    summary = run(db, recheck=True, **only)
    after = RelationStore(db).get("delegation:law:001872")
    assert after["counts"]["edges"] < full and "removal_watch" not in after and summary.pending_targets == []


def test_nothing_to_rebuild_reads_no_chart(patched):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872", "003058"])
    run(db, **only)
    before = patched["hierarchy"]
    run(db, **only)
    assert patched["hierarchy"] == before


@pytest.mark.parametrize("failures, computed", [(1, True), (2, False)])
def test_chart_failure_is_retried_once_then_delegation_is_skipped(patched, monkeypatch, failures, computed):
    ok = fetch.fetch_hierarchy
    left = [failures]

    def flaky(mst, get=None):
        if left[0]:
            left[0] -= 1
            raise ConnectionError("끊김")
        return ok(mst, get)

    monkeypatch.setattr(fetch, "fetch_hierarchy", flaky)
    db = make_db()
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    assert bool(db["law_relation"].docs) is computed
    assert (summary.failed_targets == []) is computed and patched["delegated"] == int(computed)


def test_chart_shape_error_is_not_fetched_again(patched, monkeypatch):
    calls = []

    def broken(mst, get=None):
        calls.append(mst)
        return {}

    monkeypatch.setattr(fetch, "fetch_hierarchy", broken)
    summary = run(make_db(), apply=True, owner_ids=["001872"])
    assert len(calls) == len(set(calls)) and len(summary.failed_targets) == 2


def test_only_successful_checks_are_counted(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872"], kinds=["delegation"], recheck=True, hold_removals=True)
    run(db, **only)

    def counts():
        return {r["count"] for r in RelationStore(db).get("delegation:law:001872")["removal_watch"]}

    on_day(monkeypatch, "2099-01-01", partial_delegated())
    run(db, **only)
    stored = json.dumps(db["law_relation"].docs, sort_keys=True)
    ok = fetch.fetch_hierarchy
    on_day(monkeypatch, "2099-01-02", partial_delegated())
    monkeypatch.setattr(fetch, "fetch_hierarchy", lambda mst, get=None: (_ for _ in ()).throw(ConnectionError()))
    assert run(db, **only).failed_targets
    run(db, deadline=1, clock=lambda: 2, **only)                          # 시간 초과
    run(db, maintenance=lambda: True, **only)                             # 점검
    assert json.dumps(db["law_relation"].docs, sort_keys=True) == stored
    monkeypatch.setattr(fetch, "fetch_hierarchy", ok)
    for _ in range(2):  # 여러 날이 비어도 이어 세고, 같은 날 재실행은 1번
        on_day(monkeypatch, "2099-01-10", partial_delegated())
        run(db, **only)
        assert counts() == {2}
    on_day(monkeypatch, "2099-01-20", partial_delegated())
    summary = run(db, **only)
    assert summary.removed_targets and summary.pending_targets == []
    assert "removal_watch" not in RelationStore(db).get("delegation:law:001872")


def test_a_sharp_drop_leaves_the_stored_document_and_its_hold(patched):
    db = FakeDB()
    old = kept(BASE, BASE[:1], 2)
    db["law_relation"].docs.append(old)
    decision = RelationStore(db).write(reldoc(BASE[:1], day="2026-12-02"), old, apply=True, hold_removals=True)
    assert decision.verdict == "held" and db["law_relation"].docs == [old]


def test_one_missing_chart_skips_every_delegation_of_the_run(patched, monkeypatch):
    db = make_db()
    only = dict(apply=True, owner_ids=["001872", "000129"], recheck=True, hold_removals=True)
    run(db, **only)
    before = [d for d in db["law_relation"].docs if d["kind"] == "delegation"]
    stored = json.dumps(before, sort_keys=True)
    ok = fetch.fetch_hierarchy

    def down_for_minimum_wage(mst, get=None):
        if mst == "218303":
            raise ConnectionError("끊김")
        return ok(mst, get)

    monkeypatch.setattr(fetch, "fetch_hierarchy", down_for_minimum_wage)
    on_day(monkeypatch, "2099-01-01", partial_delegated())
    summary = run(db, **only)
    assert {"relation:delegation:law:001872", "relation:delegation:law:000129"} <= set(summary.failed_targets)
    assert json.dumps([d for d in db["law_relation"].docs if d["kind"] == "delegation"], sort_keys=True) == stored


def test_one_owner_run_reads_the_names_of_the_whole_scope(patched, monkeypatch):
    asked = []
    ok = fetch.fetch_hierarchy
    monkeypatch.setattr(fetch, "fetch_hierarchy", lambda mst, get=None: (asked.append(mst), ok(mst, get))[1])
    run(make_db(), apply=True, owner_ids=["001872"], kinds=["delegation"])
    assert set(asked) == {"285279", "218303"}


def test_cli_recheck_is_passed_to_the_run(monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(cli, "_db", lambda: None)
    monkeypatch.setattr(cli, "run_sync", lambda db, **kwargs: (seen.update(kwargs), sync.Summary())[1])
    cli.main(["sync", "--recheck", "--owner", "001872"])
    assert seen["recheck"] is True and seen.get("hold_removals", False) is False


def test_run_reads_each_stored_document_once(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    reads = []
    original = RelationStore.get
    monkeypatch.setattr(RelationStore, "get", lambda self, i: reads.append(i) or original(self, i))
    run(db, apply=True, recheck=True, owner_ids=["001872"], kinds=["delegation"])
    assert reads == ["delegation:law:001872"]


def test_same_version_rewrite_of_document_without_counts_does_not_stop_the_run(patched):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    for row in db["law_relation"].docs:
        row.pop("counts")
        row.pop("edges")
        row["edges_hash"] = "old"
    summary = run(db, apply=True, owner_ids=["001872"], recheck=True)
    assert summary.failed_targets == [] and len(summary.changed_same_version) == 2
    assert summary.changed_same_version[0].split()[1].startswith("0→")


def test_maintenance_skips_stage(patched):
    db = make_db()
    summary = run(db, apply=True, maintenance=lambda: "점검 시간 미표시")
    assert summary.maintenance and not patched and db["law_relation"].docs == []


def test_deadline_stops_early(patched):
    summary = run(make_db(), apply=True, deadline=-1.0)
    assert summary.stopped_early and not patched


def test_level_by_name_not_only_suffix():
    db = make_db()
    db["law"].docs += [law_row("003057", "근로감독관규정", "290371"), law_row("006858", "근로감독관증 규칙", "184050"),
                       law_row("000777", "형법", "1111")]
    levels = {o.name: o.level for o in sync.load_owners(db, "all")}
    assert levels["근로감독관규정"] == "기타" and levels["근로감독관증 규칙"] == "기타" and levels["형법"] == "법률"
    assert [o.kinds() for o in sync.load_owners(db, "all") if o.level == "기타"] == [[], []]


def test_resolver_uses_all_laws_even_in_core_scope(patched):
    db = make_db()
    db["law"].docs.append(law_row("000777", "노동위원회법", "232203"))      # 핵심 18건 밖이지만 DB에 있는 법령
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    keys_ = RelationStore(db).get("delegation:law:001872")["to_keys"]
    assert "law:000777" in keys_ and "lawname:노동위원회법" not in keys_


def test_scope_core_limits_owners():
    names = {o.name for o in sync.load_owners(make_db(), "core")}
    assert names == {"근로기준법", "근로기준법 시행령", "근로기준법 시행규칙", "최저임금법"}


def test_prune_keeps_documents_of_out_of_scope_current_laws(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, scope="all", owner_ids=["000129"])
    assert RelationStore(db).get("delegation:law:000129") is not None
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["prune", "--apply"]) == 0                                  # 기본 범위(core)여도 현행 법령 문서는 남는다
    assert RelationStore(db).get("delegation:law:000129") is not None


def test_prune_lists_only_ownerless_documents_and_apply_deletes(patched, monkeypatch, capsys):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    db["law_relation"].docs.append({"_id": "delegation:law:777", "kind": "delegation", "owner": {"key": "law:777"}})
    store = RelationStore(db)
    live = {o.key for o in sync.load_owners(db, "all")}
    assert store.stale_owners(live) == ["delegation:law:777"]
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["prune"]) == 0
    assert len(db["law_relation"].docs) == 3                                   # 미리 보기는 지우지 않는다
    assert cli.main(["prune", "--apply"]) == 0
    assert [d["_id"] for d in db["law_relation"].docs if d["_id"] == "delegation:law:777"] == []


def test_init_indexes_preview_vs_apply(monkeypatch, capsys):
    db = FakeDB()
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["init-indexes"]) == 0
    assert db["law_relation"].index_calls == 0
    assert cli.main(["init-indexes", "--apply"]) == 0
    assert db["law_relation"].index_calls == 1
    assert doc.INDEX_KEYS == [("kind", 1), ("to_keys", 1), ("owner.decided_at", -1)]


def test_cli_sync_rejects_unsupported_kind(monkeypatch):
    monkeypatch.setattr(cli, "_db", lambda: FakeDB())
    assert cli.main(["sync", "--kind", "penalty"]) == 2


def test_cli_sync_preview_reports_sizes(patched, monkeypatch, capsys):
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["sync", "--owner", "001872", "--pause", "0"]) == 0
    out = capsys.readouterr().out
    assert "미리 보기" in out and "delegation" in out and "MB" in out and db["law_relation"].docs == []


def test_a_new_full_revision_date_is_saved_but_an_empty_answer_is_not():
    stored = {**reldoc(BASE), "owner": {"doc_id": "d", "full_revision_dates": ["2007-04-11"]}}
    newer = {**stored, "owner": {"doc_id": "d", "full_revision_dates": ["2007-04-11", "2026-01-01"]}}
    empty = {**stored, "owner": {"doc_id": "d", "full_revision_dates": []}}
    assert sync_plan.decide_write(stored, newer, hold_removals=True).verdict == "write"
    assert sync_plan.decide_write(stored, empty, hold_removals=True).verdict == "unchanged"
