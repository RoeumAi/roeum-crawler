import json

from scripts.core import config
from scripts.core.relations import daily
from scripts.notify import daily_summary


def test_relation_sync_is_off_by_default():
    assert config.RELATION_SYNC.enabled is False
    assert daily.run() == {}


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


def test_message_has_relation_line_and_warn_status():
    base = dict(duration_min=1, attempts=1, date_str="d")
    plain = daily_summary.build_message({}, **base)
    assert "🔗" not in plain["embeds"][0]["description"]
    msg = daily_summary.build_message({}, relation={"updated": {"delegation": 1}, "held": 0, "failed": 2}, **base)
    embed = msg["embeds"][0]
    assert "🔗 관계 위임 1" in embed["description"] and "관계 정보 갱신 일부 못 함" in embed["title"]
    assert "[WARN]" in embed["footer"]["text"]
