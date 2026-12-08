import json
import os
from collections import Counter

import pytest

from scripts.core.relations import cli, doc, fetch, sync, sync_plan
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


def stored(edges, hash_="h", depends_on=None, mst="1", counts=True):
    out = {"parser_version": doc.PARSER_VERSION, "owner": {"doc_id": "1"}, "edges_hash": hash_,
           "source": {"mst": mst, "depends_on": depends_on}}
    if counts:
        out["counts"] = {"edges": edges}
    return out


@pytest.mark.parametrize("old, new, expected", [
    (stored(100, "a", {}), stored(97, "b", {}), "held"),              # 같은 판본에서 줄면 보류
    (stored(100, "a", {}), stored(103, "b", {}), "write"),            # 늘면 저장
    (stored(100, "a", {}), stored(100, "b", {}), "write"),            # 같은 수·다른 해시는 저장
    (stored(100, "a", {}), stored(97, "b", {}, mst="2"), "write"),    # 판본이 바뀌면 줄어도 저장(50% 이상)
    (stored(100, "a", {}), stored(49, "b", {}, mst="2"), "held"),     # 급감 막이
    (stored(100, "a", None), stored(100, "a", {}), "unchanged"),      # depends_on 없음 == {}
    (stored(100, "a", {}, counts=False), stored(5, "b", {}), "write"),  # counts 없는 옛 문서
])
def test_decide_write(old, new, expected):
    assert sync_plan.decide_write(old, new) == expected


def test_decide_write_force_allows_same_version_decrease():
    assert sync_plan.decide_write(stored(100, "a", {}), stored(97, "b", {}), force=True) == "write"


def test_recheck_holds_a_same_version_decrease(patched, monkeypatch):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"], kinds=["delegation"])
    kept = json.dumps(db["law_relation"].docs, sort_keys=True)
    full = load("lsDelegated")
    partial = json.loads(json.dumps(full))
    items = partial
    while "위임조문정보" not in items:
        items = next(v for v in items.values() if isinstance(v, dict))
    items["위임조문정보"] = items["위임조문정보"][:-5]
    monkeypatch.setattr(fetch, "fetch_delegated", lambda law_id, get=None: partial)
    summary = run(db, apply=True, owner_ids=["001872"], kinds=["delegation"], recheck=True)
    assert summary.held_targets == ["relation:delegation:law:001872"] and summary.counts["delegation"]["updated"] == 0
    assert json.dumps(db["law_relation"].docs, sort_keys=True) == kept


def test_same_version_rewrite_of_document_without_counts_does_not_stop_the_run(patched):
    db = make_db()
    run(db, apply=True, owner_ids=["001872"])
    for row in db["law_relation"].docs:
        row.pop("counts")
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
