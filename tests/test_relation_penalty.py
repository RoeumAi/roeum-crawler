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


@pytest.fixture(autouse=True)
def accept_all_reviewed(monkeypatch):
    """검수 목록 시험은 `test_relation_penalty_review.py` 에서 한다. 여기서는 모든 글을 검수한 것으로 본다."""
    from scripts.core.relations import penalty_reviewed
    monkeypatch.setattr(penalty_reviewed, "load", lambda path=penalty_reviewed.PATH: penalty_reviewed.ACCEPT_ALL)

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")


def fixture(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as handle:
        return json.load(handle)


ARTICLES = fixture("penalty_articles_synthetic.json")["rows"]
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


def test_penalty_row_filter_excludes_joint_liability_and_annex():
    rows = {r["article_number"]: r for r in ARTICLES}
    assert [penalty.is_penalty_row(rows[n]) for n in ("109", "110", "116", "111")] == [True, True, True, False]
    assert not penalty.is_penalty_row({"article_number": "별표7", "article_title": "[별표 7] 과태료"})


# ---------------------------------------------------------------- parse_fine_schedule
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
    assert set(stored["source"]["depends_on"]) == {"law:003058", "law:003058:별표7"} and stored["source"]["depends_on"]["law:003058"] == "270551"
    assert stored["source"]["depends_on"]["law:003058:별표7"].startswith("sha256:")      # R14: 표에서 만든 해시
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
    first = copy.deepcopy(db["law_relation"].docs[0])
    changed = [dict(c) for c in next(b for b in copy.deepcopy(BLOCKS) if b["kind"] == "table")["cells"]]
    next(c for c in changed if c["row"] == 5 and c["column"] == 2)["text"] = "40"
    annex = next(r for r in db["law"].docs if r.get("article_number") == "별표7")
    annex["metadata"]["document_blocks"] = [{"kind": "table", "cells": changed}]
    summary = penalty.run_penalty_sync(db, apply=True)
    assert summary.counts["updated"] == 1
    stored = db["law_relation"].docs[0]
    assert stored["source"]["depends_on"]["law:003058:별표7"] != first["source"]["depends_on"]["law:003058:별표7"]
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
    first = next(r for r in rows[1:] if r[1] == "형벌" and r[2] == "제109조제1항" and r[3] == "제76조의3")
    assert first[3:6] == ["제76조의3", "제6항", "3년 이하의 징역 또는 3천만원 이하의 벌금"] and first[7] == "위반한 조"
    assert any(r[1] == "unparsed" and r[7] for r in rows[1:]) and any(r[1] == "과태료기준" and r[5] == "30/50/100만원" for r in rows[1:])


def test_cli_apply_writes_only_penalty_documents(monkeypatch):
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    assert cli.main(["sync", "--kind", "penalty", "--apply"]) == 0
    assert [d["kind"] for d in db["law_relation"].docs] == ["penalty"]


def test_penalty_step_is_on_by_default_and_skipped_when_off(monkeypatch):
    assert config.RELATION_SYNC.penalty is True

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
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RelationSyncConfig(penalty=False))
    assert "penalty" not in daily.run()          # 꺼짐: 벌칙 단계를 부르지 않는다
    assert seen == {}
    monkeypatch.setattr(daily, "RELATION_SYNC", config.RELATION_SYNC)      # 운영 설정 그대로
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


# ---------------------------------------------------------------- 실제 조문 10개(우리 법률 DB의 2026-12 현행 본문) — 기대값은 원문을 읽고 손으로 적었다
REAL = {(r["law"], r["article_number"]): r for r in fixture("penalty_articles_real_2026-12.json")["rows"]}
TODAY = "2026-12-21"


def real_edges(law, number, today=TODAY):
    return penalty_text.parse_penalties(REAL[law, number]["content"], today=today)


def shape(edges):
    """(항, 호, 대상 조, 항, 호, 부분) 목록 — 정렬해 비교한다."""
    return sorted(((e["from"]["paragraph"] or 0, e["from"]["item"] or 0, e["to"]["article"], e["to"]["paragraph"] or 0,
                    e["to"]["item"] or 0, e["to"]["part"] or "") for e in edges if e["type"] != "unparsed" and e["to"]))


def plain(items, para=0, item=0):
    """조 번호 문자열 목록 → 항·호가 없는 대상."""
    return [(para, item, n, 0, 0, "") for n in items]


def test_real_107_article_has_thirteen_targets_and_the_procedure_paragraph_is_absent():
    edges = real_edges("근로기준법", "107")
    expected = plain(["7", "8", "9", "36", "40", "43", "44", "44.2", "46", "51.3", "56"], para=1) + [
        (1, 0, "23", 2, 0, ""), (1, 0, "52", 2, 2, "")]
    assert shape(edges) == sorted(expected) and len(edges) == 13                 # ② 공소 제기 항은 간선도 unparsed 도 없다
    assert {e["sanction"] for e in edges} == {"5년 이하의 징역 또는 5천만원 이하의 벌금"} and {e["type"] for e in edges} == {"형벌"}


def test_real_109_and_113_and_111():
    assert shape(real_edges("근로기준법", "109")) == sorted([(1, 0, "65", 0, 0, ""), (1, 0, "72", 0, 0, ""), (1, 0, "76.3", 6, 0, "")])
    assert shape(real_edges("근로기준법", "113")) == [(0, 0, "45", 0, 0, "")]
    [edge] = real_edges("근로기준법", "111")      # "위반"이 없는 글은 앞 조문 전체가 대상이다
    assert (edge["to"]["article"], edge["to"]["paragraph"], edge["sanction"]) == ("31", 3, "1년 이하의 징역 또는 1천만원 이하의 벌금")


def test_real_110_item_1_has_thirty_four_targets_and_item_2_one():
    edges = real_edges("근로기준법", "110")
    item1 = plain(["10", "26", "50", "54", "55", "69", "71", "75", "78", "79", "80", "82", "83", "104"], item=1) + [
        (0, 1, "22", 1, 0, ""), (0, 1, "51.2", 2, 0, ""), (0, 1, "52", 2, 1, ""),
        (0, 1, "53", 1, 0, ""), (0, 1, "53", 2, 0, ""), (0, 1, "53", 4, 0, "본문"), (0, 1, "53", 7, 0, ""),
        (0, 1, "59", 2, 0, ""), (0, 1, "60", 1, 0, ""), (0, 1, "60", 2, 0, ""), (0, 1, "60", 4, 0, ""), (0, 1, "60", 5, 0, ""),
        (0, 1, "64", 1, 0, ""), (0, 1, "70", 1, 0, ""), (0, 1, "70", 2, 0, "")] + [(0, 1, "74", n, 0, "") for n in range(1, 6)]
    assert shape(edges) == sorted(item1 + [(0, 2, "53", 5, 0, "")]) and len(edges) == 35


def test_real_114_item_1_has_seventeen_targets_and_item_2_one():
    edges = real_edges("근로기준법", "114")
    item1 = plain(["6", "16", "17", "20", "21", "47", "70", "73", "77", "94", "95", "100"], item=1)
    item1 += [(0, 1, "22", 2, 0, ""), (0, 1, "53", 4, 0, "단서"), (0, 1, "67", 1, 0, ""), (0, 1, "67", 3, 0, ""), (0, 1, "74", 6, 0, "")]
    item1[item1.index((0, 1, "70", 0, 0, ""))] = (0, 1, "70", 3, 0, "")
    assert shape(edges) == sorted(item1 + [(0, 2, "96", 2, 0, "")]) and len(edges) == 18 and {e["sanction"] for e in edges} == {"500만원 이하의 벌금"}


def test_real_116_item_2_appears_once_the_effective_date_has_arrived_and_only_for_paragraph_6():
    edges = real_edges("근로기준법", "116", today="2027-01-01")
    [added] = [e for e in edges if (e["from"]["paragraph"], e["from"]["item"]) == (1, 2)]
    assert (added["to"]["article"], added["to"]["paragraph"], added["to"]["item"]) == ("44.4", 6, None)   # P2: 뒤의 "같은 조 제1항"은 아니다
    assert len(edges) == 20


def test_effective_date_line_with_an_unreadable_target_makes_the_whole_article_unparsed():
    content = REAL["근로기준법", "116"]["content"].replace("[시행일: 2027. 1. 1.] 제116조제1항제2호", "[시행일: 2027. 1. 1.] 이 조의 일부")
    [edge] = penalty_text.parse_penalties(content, today=TODAY)
    assert edge["type"] == "unparsed"
    assert penalty_text.parse_penalties(content, today="2027-01-01")      # 이미 시행된 줄은 그냥 뗀다
    assert penalty_text.kst_today() == doc.now_iso()[:10]


def test_real_minimum_wage_articles():
    assert shape(real_edges("최저임금법", "28")) == sorted([(1, 0, "6", 1, 0, ""), (1, 0, "6", 2, 0, ""), (2, 0, "6", 7, 0, ""), (3, 0, "6.2", 0, 0, "")])
    sanctions = {(e["from"]["paragraph"]): e["sanction"] for e in real_edges("최저임금법", "28")}
    assert sanctions == {1: "3년 이하의 징역 또는 2천만원 이하의 벌금", 2: "2년 이하의 징역 또는 1천만원 이하의 벌금", 3: "500만원 이하의 벌금"}
    fines = real_edges("최저임금법", "31")           # ②~⑤는 부과·징수·이의·법원 통보·징수 절차 항
    assert shape(fines) == sorted([(1, 1, "11", 0, 0, ""), (1, 2, "25", 0, 0, ""), (1, 3, "26", 2, 0, "")]) and len(fines) == 3


# ---------------------------------------------------------------- 저장·동기화 보강 S1~S5 (계획서 "벌칙 연결 재설계 판단")
def with_116(db, text):
    """근로기준법 제116조 행의 본문을 바꾼다(합성이 아닌 실제 본문을 바탕으로)."""
    for row in db["law"].docs:
        if row.get("article_number") == "116" and not row["metadata"].get("is_upcoming"):
            row["content"] = text


def real_db():
    db = make_db()
    db["law"].docs = [r for r in db["law"].docs if r.get("article_number") not in {"109", "110", "111", "116"}
                      or r["metadata"].get("is_upcoming")]
    real = REAL["근로기준법", "116"]
    db["law"].docs.append(law_row("001872", "근로기준법", "285279", "116", real["article_title"], real["content"]))
    db["law"].docs += [law_row("001872", "근로기준법", "285279", n) for n in ("44.4", "76.2", "13", "14", "39", "41", "42", "48", "66",
                                                                              "74", "76.3", "91", "93", "98", "99", "51.2")]
    return db


def test_s1_pending_effective_is_recorded_and_the_document_is_recomputed_when_the_day_comes():
    db = real_db()
    penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], today="2026-12-21")
    stored = db["law_relation"].docs[0]
    assert stored["source"]["pending_effective"] == "2027-01-01"
    assert not [e for e in stored["edges"] if e["from"].get("paragraph") == 1 and e["from"].get("item") == 2]
    calls = counting(db)
    same_day = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], today="2026-12-31")
    assert same_day.counts["unchanged"] == 1 and calls["replace"] == 0                    # 시행일 전에는 다시 계산하지 않는다
    arrived = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], today="2027-01-01")
    after = db["law_relation"].docs[0]
    assert arrived.counts["updated"] == 1 and "pending_effective" not in after["source"]
    assert [(e["to"]["key"], e["to"]["paragraph"]) for e in after["edges"]
            if e["from"].get("paragraph") == 1 and e["from"].get("item") == 2] == [("law:001872:44.4", 6)]


def test_s2_unreadable_fine_annex_is_unparsed_per_annex_counted_and_never_wipes_stored_fines():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    before = copy.deepcopy(db["law_relation"].docs[0])
    assert any(e["type"] == "과태료기준" for e in before["edges"])
    annex = next(r for r in db["law"].docs if r.get("article_number") == "별표7")
    annex["content_hash"] = "h-new"
    annex["metadata"]["document_blocks"] = [{"kind": "text", "text": "표 없음"}]
    calls = counting(db)
    held = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    assert held.held_targets == ["relation:penalty:law:001872"] and calls["replace"] == 0 and db["law_relation"].docs[0] == before
    forced = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], force=True)
    stored = db["law_relation"].docs[0]
    unread = [e for e in stored["edges"] if e["type"] == "unparsed" and e["from"].get("key") == "law:003058:별표7"]
    assert len(unread) == 1 and unread[0]["from"]["row"] is None and stored["counts"]["annexes_unread"] == 1
    assert forced.counts["annexes_unread"] == 1 and forced.as_dict()["annexes_unread"] == 1


def test_s2_first_time_unreadable_annex_is_saved_with_the_unparsed_edge():
    db = make_db(blocks=[{"kind": "text", "text": "표 없음"}])
    summary = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    assert summary.as_dict()["annexes_unread"] == 1 and summary.held_targets == []
    assert sum(1 for e in db["law_relation"].docs[0]["edges"]
               if e["type"] == "unparsed" and e["from"].get("key") == "law:003058:별표7" and e["from"].get("row") is None) == 1


def test_s3_vanished_penalty_articles_hold_the_stored_document_until_forced():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    before = copy.deepcopy(db["law_relation"].docs[0])
    db["law"].docs = [r for r in db["law"].docs if not (r.get("article_number") in {"109", "110", "116", "111"})]
    calls = counting(db)
    held = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    assert held.held_targets == ["relation:penalty:law:001872"] and calls["replace"] == 0 and db["law_relation"].docs[0] == before
    forced = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], force=True)
    assert forced.counts["updated"] == 1 and db["law_relation"].docs[0]["edges"] == []
    assert not forced.held_targets


def test_s3_a_law_that_never_had_penalty_articles_is_not_written_even_when_forced():
    db = make_db()
    db["law"].docs = [r for r in db["law"].docs if not (r.get("article_number") in {"109", "110", "116", "111"})]
    summary = penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"], force=True)
    assert db["law_relation"].docs == [] and summary.skipped["no_penalty_articles"] == 1


def test_s4_fine_row_pointing_at_an_article_that_is_not_current_leaves_an_unparsed_edge():
    db = make_db()
    db["law"].docs = [r for r in db["law"].docs if r.get("article_number") != "14"]
    penalty.run_penalty_sync(db, apply=True, owner_ids=["001872"])
    edges = db["law_relation"].docs[0]["edges"]
    assert any(e["type"] == "unparsed" and e["from"].get("row") == 5 and "제14조" in e["text"] for e in edges)
    assert not any(e["type"] == "과태료기준" and e["from"].get("row") == 5 for e in edges)


def test_s5_range_over_branch_articles_expands_with_the_current_article_list():
    known = {"42", "43", "43.2", "43.3", "44", "45", "45.2", "46"}
    refs = penalty_text.parse_targets("제43조부터 제45조까지", known)
    assert [r["article"] for r in refs] == ["43", "43.2", "43.3", "44", "45"]           # 시작 조의 가지 조 포함, 끝 조의 가지 조(45의2)는 제외
    assert [r["article"] for r in penalty_text.parse_targets("제43조의2부터 제45조까지", known)] == ["43.2", "43.3", "44", "45"]
    with pytest.raises(penalty_text.Unreadable):
        penalty_text.parse_targets("제43조부터 제50조까지", known)                        # 끝 조가 현행 조문에 없다
    assert [r["article"] for r in penalty_text.parse_targets("제43조부터 제45조까지")] == ["43", "44", "45"]   # 목록이 없으면 옛 방식(정수 조만)


# ---------------------------------------------------------------- 리뷰 2차 저장 R11~R14
def test_r11_all_links_turning_into_unparsed_is_held_even_though_the_edge_count_is_the_same(monkeypatch):
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    before = copy.deepcopy(db["law_relation"].docs)
    real = penalty_text.parse_penalties_dated

    def all_unparsed(content, today=None, known=None):
        edges, pending = real(content, today, known)
        return [{"type": "unparsed", "from": e["from"], "text": "", "reason": "시험"} for e in edges], pending
    monkeypatch.setattr(penalty_text, "parse_penalties_dated", all_unparsed)
    for row in db["law"].docs:                       # 글이 달라져야 다시 계산한다
        if row.get("article_number") in {"109", "110", "116"}:
            row["content"] += " "
            row.pop("content_hash", None)
    summary = penalty.run_penalty_sync(db, apply=True)
    assert summary.held_targets == ["relation:penalty:law:001872"] and db["law_relation"].docs == before
    assert penalty.run_penalty_sync(db, apply=True, force=True).counts["updated"] == 1      # --force 로만 반영


def test_r12_a_document_emptied_with_force_is_unchanged_on_the_next_run():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    db["law"].docs = [r for r in db["law"].docs if not penalty.is_penalty_row(r)]
    assert penalty.run_penalty_sync(db, apply=True).held_targets == ["relation:penalty:law:001872"]
    assert penalty.run_penalty_sync(db, apply=True, force=True).counts["updated"] == 1
    assert db["law_relation"].docs[0]["edges"] == []
    calls = counting(db)
    again = penalty.run_penalty_sync(db, apply=True)
    assert again.counts["unchanged"] == 1 and again.held_targets == [] and calls["replace"] == 0


def test_r13_an_article_added_later_makes_the_document_recompute():
    db = make_db()
    db["law"].docs = [r for r in db["law"].docs if r.get("article_number") != "13" or r["metadata"].get("law_id") != "001872"]
    penalty.run_penalty_sync(db, apply=True)
    assert penalty.run_penalty_sync(db, apply=True).counts["unchanged"] == 1
    db["law"].docs.append(law_row("001872", "근로기준법", "285279", "13"))      # 부분 저장으로 빠졌던 조가 들어옴
    assert penalty.run_penalty_sync(db, apply=True).counts["updated"] == 1


def test_r14_annex_hash_changes_when_only_the_table_changes_and_the_stored_hash_stays():
    row = {"content_hash": "same", "content": "표", "metadata": {"document_blocks": [{"kind": "table", "cells": [{"row": 0, "column": 0, "text": "10"}]}]}}
    other = {**row, "metadata": {"document_blocks": [{"kind": "table", "cells": [{"row": 0, "column": 0, "text": "20"}]}]}}
    assert penalty.annex_hash(row) != penalty.annex_hash(other)


def test_c5_a_skipped_fine_annex_is_kept_in_source_and_summary():
    db = make_db()
    db["law"].docs.append(law_row("003058", "근로기준법 시행령", "270551-20251023", "별표8", "[별표 8] 과태료 산정표", "과태료 산정표"))
    summary = penalty.run_penalty_sync(db, apply=True)
    [stored] = db["law_relation"].docs
    assert stored["source"]["annexes_skipped"] == [{"annex": "별표8", "reason": "제목에 '부과기준'이 없어 과태료 부과기준 별표로 읽지 않음"}]
    assert summary.as_dict()["annexes_skipped"] == 1


def test_r20_a_row_whose_save_is_incomplete_holds_the_document():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    before = copy.deepcopy(db["law_relation"].docs)
    row = next(r for r in db["law"].docs if r.get("article_number") == "109")
    row["content"] += " "
    row["metadata"]["save_incomplete"] = True
    summary = penalty.run_penalty_sync(db, apply=True)
    assert summary.held_targets == ["relation:penalty:law:001872"] and db["law_relation"].docs == before
    decree_row = next(r for r in db["law"].docs if r.get("article_number") == "별표7")
    row["metadata"].pop("save_incomplete")
    decree_row["metadata"]["save_incomplete"] = True                           # 시행령 행도 같다
    assert penalty.run_penalty_sync(db, apply=True, force=False).held_targets == ["relation:penalty:law:001872"]


@pytest.mark.parametrize("law_id, title, old, number, content", [
    ("001872", "근로기준법", "270000", "110", "제110조(벌칙) 제6조를 위반한 자는 1년 이하의 징역에 처한다."),   # 옛 공포 판본
    ("001872", "근로기준법", "285279-20251023", "110", "제110조(벌칙) 옛 글"),                              # 같은 공포, 다른 시행일
    ("003058", "근로기준법 시행령", "260000", "3", "본문"),                                                 # 시행령
])
def test_two_active_versions_hold_the_document(law_id, title, old, number, content):
    """새 시행본을 저장한 날 현행 재계산이 실패하면 옛 판본도 켜진 채 남는다. 두 판본을 합쳐 쓰지 않고 보류한다."""
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    before = copy.deepcopy(db["law_relation"].docs)
    stale = law_row(law_id, title, old, number, "제110조(벌칙)" if number == "110" else None, content)
    db["law"].docs.append(stale)
    summary = penalty.run_penalty_sync(db, apply=True)
    assert "relation:penalty:law:001872" in summary.held_targets and db["law_relation"].docs == before
    db["law"].docs.remove(stale)
    assert penalty.run_penalty_sync(db, apply=True).held_targets == []


def test_links_removed_is_not_hidden_by_new_links():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True)
    row = next(r for r in db["law"].docs if r.get("article_number") == "28" and r["metadata"]["law_id"] == "999001")
    row["content"] = "제28조(벌칙) 제7조를 위반한 자는 3년 이하의 징역에 처한다."       # 대상 조가 바뀜: 하나 빠지고 하나 생긴다
    db["law"].docs.append(law_row("999001", "시험용법", "999001", "7"))
    summary = penalty.run_penalty_sync(db, apply=True, owner_ids=["999001"], force=True)
    assert summary.counts["updated"] == 1 and summary.as_dict()["links_removed"] == 0      # 처음 쓰는 문서
    row["content"] = "제28조(벌칙) 제6조를 위반한 자는 3년 이하의 징역에 처한다."
    assert penalty.run_penalty_sync(db, apply=True, owner_ids=["999001"]).as_dict()["links_removed"] == 1
