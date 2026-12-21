"""벌칙·과태료 관계(penalty): 파서·별표 표·문서·동기화·CLI. 고정 자료는 tests/fixtures/relation/ (운영 DB에 닿지 않는다)."""
import copy
import csv
import json
import os

import pytest

from scripts.core import config
from scripts.core.relations import cli, daily, doc, penalty, penalty_text, store
from scripts.core.relations.store import RelationStore
from tests.fakes import FakeDB

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as handle:
        return json.load(handle)


ARTICLES = fixture("penalty_articles_001872.json")["rows"]
BLOCKS = fixture("annex7_blocks_001872.json")
CONTENT = {r["article_number"]: r["content"] for r in ARTICLES}


def edges_of(number):
    return penalty_text.parse_penalties(CONTENT[number])


def targets(edges, **origin):
    return [(e["to"]["article"], e["to"]["paragraph"], e["to"]["part"]) for e in edges
            if e["type"] != "unparsed" and e["to"] and all(e["from"].get(k) == v for k, v in origin.items())]


# ---------------------------------------------------------------- parse_penalties
def test_article_109_paragraph_1_has_three_targets_and_deleted_paragraph_is_skipped():
    edges = edges_of("109")
    assert targets(edges) == [("65", None, None), ("72", None, None), ("76.3", 6, None)]
    assert {e["from"]["paragraph"] for e in edges} == {1}                      # ② 삭제는 건너뜀
    assert {e["sanction"] for e in edges} == {"3년 이하의 징역 또는 3천만원 이하의 벌금"} and {e["type"] for e in edges} == {"형벌"}


def test_article_110_item_1_ranges_same_article_and_part():
    found = targets(edges_of("110"), item=1)
    assert ("53", 1, None) in found and ("53", 2, None) in found and ("53", 7, None) in found
    assert ("53", 4, "본문") in found                                           # "같은 조 제4항 본문"
    assert [("60", p, None) for p in (1, 2, 4, 5)] == [t for t in found if t[0] == "60"]      # "ㆍ"·"및"
    assert [t[1] for t in found if t[0] == "74"] == [1, 2, 3, 4, 5]                            # 제1항부터 제5항까지
    assert [t[0] for t in found if t[0] in ("78", "79", "80")] == ["78", "79", "80"]           # 제78조부터 제80조까지
    assert ("75", None, None) in found and ("22", 1, None) in found and ("10", None, None) in found


def test_article_110_item_2_command_targets_the_article_and_deleted_item_is_skipped():
    edges = edges_of("110")
    assert targets(edges, item=2) == [("53", 5, None)]
    assert not [e for e in edges if e["from"]["item"] == 4]


def test_junyong_item_is_unparsed_not_connected():
    edges = edges_of("110")
    [unparsed] = [e for e in edges if e["type"] == "unparsed"]
    assert unparsed["from"]["item"] == 5 and "준용" in unparsed["text"]


def test_article_116_fine_paragraphs_and_item_without_article_target():
    edges = edges_of("116")
    assert {e["type"] for e in edges} == {"과태료"}
    assert targets(edges, paragraph=1) == [("76.2", None, None)]
    assert targets(edges, paragraph=2, item=1) == [("13", None, None)]
    assert [t[:2] for t in targets(edges, paragraph=2, item=2)] == [("14", None), ("39", None), ("76.3", 2), ("76.3", 4), ("76.3", 5), ("76.3", 7)]
    [none_target] = [e for e in edges if e["from"]["item"] == 3]
    assert none_target["to"] is None and "시정명령" in none_target["target_text"] and none_target["sanction"] == "500만원 이하의 과태료"


@pytest.mark.parametrize("text", [
    "제12조의 규정을 「민법」 제3조와 함께 위반한 자는 1년 이하의 징역에 처한다.",   # 다른 법
    "제12조부터 제15조의2까지를 위반한 자는 1년 이하의 징역에 처한다.",           # 가지 조 범위
    "제5항부터 제1항까지를 위반한 자는 1년 이하의 징역에 처한다.",                  # 앞 조 없음
    "제3조를 위반한 자는 처한다.",                                                  # 형량을 읽지 못함
])
def test_unreadable_provision_is_unparsed(text):
    [edge] = penalty_text.parse_penalties(text)
    assert edge["type"] == "unparsed"


def test_ranges_and_shapes_in_parse_targets():
    assert [r["article"] for r in penalty_text.parse_targets("제10조부터 제12조까지, 제14조의2")] == ["10", "11", "12", "14.2"]
    refs = penalty_text.parse_targets("제53조제1항제2호ㆍ제3호, 같은 조 제5항 단서")
    assert [(r["article"], r["paragraph"], r["item"], r["part"]) for r in refs] == [
        ("53", 1, 2, None), ("53", 1, 3, None), ("53", 5, None, "단서")]
    assert penalty_text.parse_targets("명령을 위반한 자") == []


def test_penalty_row_filter_excludes_joint_liability_and_annex():
    rows = {r["article_number"]: r for r in ARTICLES}
    assert [penalty.is_penalty_row(rows[n]) for n in ("109", "110", "116", "111")] == [True, True, True, False]
    assert not penalty.is_penalty_row({"article_number": "별표7", "article_title": "[별표 7] 과태료"})


# ---------------------------------------------------------------- parse_fine_schedule
def test_fine_schedule_rows_amounts_basis_and_target():
    result = penalty_text.parse_fine_schedule(BLOCKS)
    rows = result["rows"]
    assert (result["tables"], result["skipped_tables"], len(rows)) == (1, 0, 6)
    first = rows[0]
    assert first["amounts"] == ["50", "100", "200"] and first["unit"] == "만원"
    assert first["basis"] == {"article": "116", "paragraph": 2, "item": 1, "part": None}
    assert [t["article"] for t in first["targets"]] == ["13"]
    assert "보고 또는 출석을 하지 않은 경우" in first["violation"] and first["violation"].startswith("가. 법 제13조")
    assert [r["amounts"] for r in rows] == [["50", "100", "200"], ["300", "300", "300"], ["30", "50", "100"],
                                           ["500", "1000", "1000"], ["300", "1000", "1000"], ["200", "500", "1000"]]
    assert rows[3]["basis"]["paragraph"] == 1 and rows[3]["basis"]["item"] is None
    assert [t["article"] for t in rows[3]["targets"]] == ["76.2"]


def mutate(fn):
    blocks = copy.deepcopy(BLOCKS)
    fn(next(b for b in blocks if b["kind"] == "table")["cells"])
    return blocks


def test_fine_schedule_non_amount_cell_is_unreadable_row():
    def change(cells):
        next(c for c in cells if c["row"] == 5 and c["column"] == 3)["text"] = "경고"
    rows = penalty_text.parse_fine_schedule(mutate(change))["rows"]
    assert [r["amounts"] for r in rows if r["row"] == 5] == [None]


def test_fine_schedule_merged_amount_cell_applies_to_all_three_columns():
    def change(cells):
        cells[:] = [c for c in cells if not (c["row"] == 4 and c["column"] in (3, 4))]
        next(c for c in cells if c["row"] == 4 and c["column"] == 2).update({"column_span": 3, "text": "300"})
    row = next(r for r in penalty_text.parse_fine_schedule(mutate(change))["rows"] if r["row"] == 4)
    assert row["amounts"] == ["300", "300", "300"]


def test_fine_schedule_without_a_recognisable_table_gives_nothing():
    assert penalty_text.parse_fine_schedule([{"kind": "text", "text": "표 없음"}]) == {"rows": [], "tables": 0, "skipped_tables": 0}
    other = [{"kind": "table", "cells": [{"row": 0, "column": 0, "text": "구분"}, {"row": 1, "column": 0, "text": "가"}]}]
    assert penalty_text.parse_fine_schedule(other) == {"rows": [], "tables": 0, "skipped_tables": 1}


def test_fine_schedule_decree_reference_is_not_linked_to_the_act():
    def change(cells):
        next(c for c in cells if c["row"] == 5 and c["column"] == 0)["text"] = "나. 영 제5조에 따른 게시를 위반한 경우"
    row = next(r for r in penalty_text.parse_fine_schedule(mutate(change))["rows"] if r["row"] == 5)
    assert row["targets"] == []


# ---------------------------------------------------------------- 동기화
def law_row(law_id, title, doc_id, number=None, article_title=None, content=None, **extra):
    row = {"doc_id": doc_id, "title": title,
           "metadata": {"law_id": law_id, "effective": "2026-10-08", "is_active": True, "is_upcoming": False}}
    if number:
        row.update(article_number=number, article_title=article_title or f"제{number}조(조문)", content=content or "본문")
    row.update(extra)
    return row


KNOWN = ["9", "10", "13", "14", "22", "26", "39", "51.2", "53", "60", "65", "72", "74", "75", "76.2", "76.3", "78", "79", "80"]


def make_db(blocks=None, annex_hash="h1"):
    db = FakeDB()
    rows = [law_row("001872", "근로기준법", "285279", n) for n in KNOWN]
    rows += [law_row("001872", "근로기준법", "285279", r["article_number"], r["article_title"], r["content"]) for r in ARTICLES]
    rows += [law_row("003058", "근로기준법 시행령", "270551-20251023"),
             law_row("003058", "근로기준법 시행령", "270551-20251023", "별표7", "[별표 7] 과태료의 부과기준(제60조 관련)", "과태료의 부과기준",
                     content_hash=annex_hash)]
    rows[-1]["metadata"]["document_blocks"] = copy.deepcopy(blocks if blocks is not None else BLOCKS)
    rows += [law_row("999001", "시험용법", "999001", "28", "제28조(벌칙)", "제28조(벌칙) 제6조를 위반한 자는 3년 이하의 징역에 처한다."),
             law_row("999001", "시험용법", "999001", "6"),
             {**law_row("001872", "근로기준법", "999", "110", "제110조(벌칙)", "시행 예정"), "metadata": {"law_id": "001872", "is_active": True, "is_upcoming": True}}]
    db["law"].docs += rows
    return db


def counting(db):
    calls = {"replace": 0}
    original = db["law_relation"].replace_one

    def counted(*a, **k):
        calls["replace"] += 1
        return original(*a, **k)
    db["law_relation"].replace_one = counted
    return calls


def test_preview_writes_nothing_and_never_touches_law():
    db = make_db()
    before = copy.deepcopy(db["law"].docs)
    calls = counting(db)
    summary = penalty.run_penalty_sync(db, apply=False, owner_ids=["001872"])
    assert calls["replace"] == 0 and db["law_relation"].docs == [] and db["law"].docs == before
    assert summary.counts["updated"] == 1 and summary.previews[0]["_id"] == "penalty:law:001872"


def test_apply_writes_one_document_with_edges_and_dependencies():
    db = make_db()
    summary = penalty.run_penalty_sync(db, apply=True)
    [stored] = db["law_relation"].docs
    assert stored["_id"] == "penalty:law:001872" and stored["kind"] == "penalty" and summary.as_dict()["failed"] == 0
    assert stored["owner"]["law_id"] == "001872" and stored["parser_version"] == penalty_text.PENALTY_PARSER_VERSION
    assert stored["source"]["depends_on"] == {"law:003058": "270551", "law:003058:별표7": "h1"}
    assert stored["source"]["penalty_parser"] == penalty_text.PENALTY_PARSER_VERSION and stored["source"]["type"] == "parsed"
    by_type = {}
    for edge in stored["edges"]:
        by_type.setdefault(edge["type"], []).append(edge)
    assert set(by_type) == {"형벌", "과태료", "과태료기준", "unparsed"} and len(by_type["과태료기준"]) == 6
    fine = next(e for e in by_type["과태료기준"] if e["from"]["row"] == 5)
    assert fine["from"]["key"] == "law:003058:별표7" and fine["to"]["key"] == "law:001872:14" and fine["amounts"] == ["30", "50", "100"]
    assert fine["basis"] == {"article": "116", "paragraph": 2, "item": 2}
    assert "law:001872:76.3" in stored["to_keys"] and "law:001872:53" in stored["to_keys"]
    assert stored["counts"]["unresolved"] == len(by_type["unparsed"]) and stored["counts"]["annex_tables"] == 1
    assert doc.edges_hash(stored["edges"]) == stored["edges_hash"]


def test_second_run_writes_nothing_and_changes_keep_updated_at():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    stamp = db["law_relation"].docs[0]["updated_at"]
    calls = counting(db)
    again = penalty.run_penalty_sync(db, apply=True)
    assert calls["replace"] == 0 and again.counts["unchanged"] == 1 and db["law_relation"].docs[0]["updated_at"] == stamp
    forced = penalty.run_penalty_sync(db, apply=True, force=True)     # 간선이 같으면 쓰지 않는다
    assert calls["replace"] == 0 and forced.counts["unchanged"] == 1 and db["law_relation"].docs[0]["updated_at"] == stamp


def test_annex_hash_change_rebuilds_even_when_everything_else_is_the_same():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    changed = [dict(c) for c in next(b for b in copy.deepcopy(BLOCKS) if b["kind"] == "table")["cells"]]
    next(c for c in changed if c["row"] == 5 and c["column"] == 2)["text"] = "40"
    annex = next(r for r in db["law"].docs if r.get("article_number") == "별표7")
    annex["content_hash"] = "h2"
    annex["metadata"]["document_blocks"] = [{"kind": "table", "cells": changed}]
    summary = penalty.run_penalty_sync(db, apply=True)
    assert summary.counts["updated"] == 1
    stored = db["law_relation"].docs[0]
    assert stored["source"]["depends_on"]["law:003058:별표7"] == "h2"
    assert next(e for e in stored["edges"] if e["type"] == "과태료기준" and e["from"]["row"] == 5)["amounts"][0] == "40"


def test_missing_annex_table_keeps_penalty_edges_and_reports_it():
    db = make_db(blocks=[{"kind": "text", "text": "표 없음"}])
    penalty.run_penalty_sync(db, apply=True)
    [stored] = db["law_relation"].docs
    assert {e["type"] for e in stored["edges"]} == {"형벌", "과태료", "unparsed"} and stored["counts"]["annex_tables"] == 0


def test_target_article_missing_from_current_law_is_unparsed():
    db = make_db()
    db["law"].docs = [r for r in db["law"].docs if r.get("article_number") != "72"]
    penalty.run_penalty_sync(db, apply=True)
    stored = db["law_relation"].docs[0]
    assert "law:001872:72" not in stored["to_keys"]
    assert any(e["type"] == "unparsed" and "제72조" in e["text"] for e in stored["edges"])


def test_sharp_drop_in_edges_is_held_unless_forced():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    before = copy.deepcopy(db["law_relation"].docs[0])
    for row in db["law"].docs:
        if row.get("article_number") == "110":
            row["content"] = "제110조(벌칙) 제10조를 위반한 자는 2년 이하의 징역에 처한다."
    calls = counting(db)
    held = penalty.run_penalty_sync(db, apply=True)
    assert held.held_targets == ["relation:penalty:law:001872"] and calls["replace"] == 0 and db["law_relation"].docs[0] == before
    forced = penalty.run_penalty_sync(db, apply=True, force=True)
    assert forced.counts["updated"] == 1 and calls["replace"] == 1


def test_one_failing_law_is_skipped_and_old_document_kept(monkeypatch):
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    before = copy.deepcopy(db["law_relation"].docs)

    def boom(*a, **k):
        raise ValueError("깨짐")
    monkeypatch.setattr(penalty, "build_penalty_doc", boom)
    summary = penalty.run_penalty_sync(db, apply=True, force=True)
    assert summary.failed_targets == ["relation:penalty:law:001872"] and db["law_relation"].docs == before


def test_law_without_penalty_articles_is_skipped_and_scope_core_only():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, scope="all")
    assert sorted(d["_id"] for d in db["law_relation"].docs) == ["penalty:law:001872", "penalty:law:999001"]
    only_core = make_db()
    penalty.run_penalty_sync(only_core, apply=True)
    assert [d["_id"] for d in only_core["law_relation"].docs] == ["penalty:law:001872"]
    minwage = next(d for d in db["law_relation"].docs if d["_id"] == "penalty:law:999001")
    assert [(e["type"], e["to"]["key"]) for e in minwage["edges"]] == [("형벌", "law:999001:6")]


def test_prune_lists_penalty_documents_of_vanished_laws():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    assert RelationStore(db).stale_owners({"law:001872"}) == []
    assert RelationStore(db).stale_owners(set()) == ["penalty:law:001872"]


# ---------------------------------------------------------------- CLI·일일
def test_cli_preview_prints_summary_and_writes_csv(monkeypatch, capsys, tmp_path):
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    out = tmp_path / "penalty.csv"
    assert cli.main(["sync", "--kind", "penalty", "--csv", str(out)]) == 0
    text = capsys.readouterr().out
    assert "미리 보기" in text and "근로기준법" in text and db["law_relation"].docs == []
    rows = list(csv.reader(out.read_text(encoding="utf-8-sig").splitlines()))
    assert rows[0] == penalty.CSV_COLUMNS and len(rows) > 40
    assert ["근로기준법", "형벌", "제109조제1항", "제76조의3", "제6항", "3년 이하의 징역 또는 3천만원 이하의 벌금"] in [r[:6] for r in rows[1:]]
    assert any(r[7] == "unparsed" for r in rows[1:]) and any(r[1] == "과태료기준" and r[5] == "30/50/100만원" for r in rows[1:])


def test_cli_apply_writes_only_penalty_documents(monkeypatch):
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["sync", "--kind", "penalty", "--apply"]) == 0
    assert [d["kind"] for d in db["law_relation"].docs] == ["penalty"]


def test_penalty_step_is_off_by_default_and_wired_when_on(monkeypatch):
    assert config.RELATION_SYNC.penalty is False and config.RelationSyncConfig().penalty is False

    class Done:
        def __init__(self, data):
            self.data = data

        def as_dict(self):
            return self.data

    seen = {}
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: "db")
    monkeypatch.setattr("scripts.core.relations.sync.run_sync", lambda db, **kw: Done({"updated": {"delegation": 1}, "held": 0, "failed": 0}))
    monkeypatch.setattr("scripts.core.relations.penalty.run_penalty_sync",
                        lambda db, **kw: seen.update(kw) or Done({"updated": {"penalty": 2}, "held": 1, "failed": 0}))
    assert "penalty" not in daily.run()          # 꺼짐: 벌칙 단계를 부르지 않는다
    assert seen == {}
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(enabled=True, penalty=True))
    result = daily.run()
    assert seen["apply"] is True and result["updated"] == {"delegation": 1, "penalty": 2} and result["held"] == 1


def test_penalty_failure_never_breaks_the_relation_step(monkeypatch):
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(enabled=True, penalty=True))
    monkeypatch.setattr("scripts.core.database.mongo_client.get_mongo_db", lambda: "db")

    class Done:
        def as_dict(self):
            return {"updated": {"delegation": 1}, "held": 0, "failed": 0}
    monkeypatch.setattr("scripts.core.relations.sync.run_sync", lambda db, **kw: Done())

    def boom(*a, **k):
        raise RuntimeError("x")
    monkeypatch.setattr("scripts.core.relations.penalty.run_penalty_sync", boom)
    result = daily.run()
    assert result["updated"] == {"delegation": 1} and result["failed"] == 1 and result["failed_targets"] == ["relation:penalty"]
