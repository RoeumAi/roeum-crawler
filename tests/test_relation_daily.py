import json

import pytest

from scripts.core import config
from scripts.core.relations import daily
from scripts.core.relations.sync import Summary
from scripts.notify import daily_summary


def test_relation_sync_is_on_for_core_scope():
    assert config.RELATION_SYNC.enabled is True and config.RELATION_SYNC.scope == "core"


def test_disabled_stage_does_nothing(monkeypatch):
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(enabled=False))
    assert daily.run() == {}


def test_daily_rechecks_every_owner_and_keeps_the_shrink_guard(monkeypatch):
    seen = {}

    class Done:
        def as_dict(self):
            return {"updated": {}}

    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(penalty=False))   # 위임·체계도 단계만 본다(벌칙 단계는 test_relation_penalty)
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: "db")
    monkeypatch.setattr("scripts.core.relations.sync.run_sync", lambda db, **kw: seen.update(kw) or Done())
    assert daily.run() == {"updated": {}}
    assert seen["apply"] is True and seen["recheck"] is True and seen["resume"] is True and seen["hold_removals"] is True and not seen.get("force")


def test_daily_refuses_a_scope_other_than_core(monkeypatch):
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(enabled=True, scope="all"))
    monkeypatch.setattr("scripts.core.relations.sync.run_sync", lambda *a, **k: pytest.fail("시작하면 안 된다"))
    assert daily.run()["failed_targets"] == ["relation:run"]


def test_daily_never_raises_and_writes_result(tmp_path, monkeypatch):
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(enabled=True))
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: (_ for _ in ()).throw(RuntimeError("x")))
    out = tmp_path / "relation.json"
    result = daily.run(str(out))
    assert result["failed"] == 1 and json.loads(out.read_text())["failed_targets"] == ["relation:run"]


def test_summary_line():
    line, warn = daily_summary.relation_line({"updated": {"delegation": 3, "hierarchy": 2}, "held": 1, "failed": 0,
                                              "skipped": {"자치법규": 6}})
    assert line == "🔗 관계 위임 3·체계도 2·벌칙 0·판례 0 갱신, 보류 1, 실패 0 · 키 없는 대상 6건 제외" and warn
    assert daily_summary.relation_line(None) == (None, False)
    assert daily_summary.relation_line({"updated": {}, "held": 0, "failed": 0})[1] is False


def test_summary_line_shows_same_version_changes():
    line, warn = daily_summary.relation_line({"updated": {"delegation": 2}, "held": 0, "failed": 0,
                                              "changed_same_version": ["relation:delegation:law:1 3→4",
                                                                       "relation:delegation:law:2 5→5"]})
    assert line.endswith("갱신, 보류 0, 실패 0 · 같은 판본 변경 2건") and warn is False


@pytest.mark.parametrize("fields, tail, warn", [
    ({"pending_targets": ["a", "b"]}, " · 삭제 확인 중 2건", False),              # 보류 둘째 날부터는 알림만
    ({"pending_targets": ["a"], "new_pending_targets": ["a"]}, " · 삭제 확인 중 1건", True),  # 보류 첫날
    ({"removed_targets": ["a"]}, " · 간선 삭제 반영 1건", True),                  # 반영한 날
    ({"stopped_early": True}, " (시간 예산 초과로 중단)", True),
])
def test_summary_line_pending_removed_and_stopped(fields, tail, warn):
    line, warned = daily_summary.relation_line(Summary(**fields).as_dict())   # 실제 결과 모양으로
    assert line.endswith(tail) and warned is warn


def test_message_has_relation_line_and_warn_status():
    base = dict(duration_min=1, attempts=1, date_str="d")
    plain = daily_summary.build_message({}, **base)
    assert "🔗" not in plain["embeds"][0]["description"]
    msg = daily_summary.build_message({}, relation={"updated": {"delegation": 1}, "held": 0, "failed": 2}, **base)
    embed = msg["embeds"][0]
    assert "🔗 관계 위임 1" in embed["description"] and "관계 정보 갱신 일부 못 함" in embed["title"]
    assert "[WARN]" in embed["footer"]["text"]
