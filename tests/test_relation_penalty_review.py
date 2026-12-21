"""벌칙 검수 목록(G1~G5): 목록에 있는 글만 연결한다. 글은 고정 자료(`penalty_core6_*_2026-12-22.json`)와 합성 문장이며 운영 DB 에 닿지 않는다."""
import copy
import json
import os

import pytest

from scripts.core.relations import daily, penalty, penalty_reviewed as pr, penalty_text as pt
from scripts.notify import daily_summary
from tests.test_relation_penalty import make_db

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")
with open(os.path.join(FIX, "penalty_core6_real_2026-12-22.json"), encoding="utf-8") as handle:
    REAL = json.load(handle)
TODAY = "2026-12-22"


def annex_of(law):
    return [{"article_number": a["article_number"], "metadata": {"document_blocks": a["document_blocks"]}} for a in law["annexes"]]


def all_needed(reviewed, law, today=TODAY):
    needed, known = [], set(law["known_articles"])
    for article in law["articles"]:
        penalty.article_edges(law["law_id"], article, known, today, reviewed, needed)
    for annex in annex_of(law):
        penalty.annex_edges(law["law_id"], "D", annex, known, today, reviewed, needed)
    return needed


def test_g5_every_unit_of_the_six_laws_is_in_the_reviewed_list_and_nothing_is_needed():
    reviewed = pr.load()
    for law in REAL["laws"]:
        assert all_needed(reviewed, law) == [], law["name"]
    names = {law["law_id"]: law["name"] for law in REAL["laws"]}
    assert {k: v["name"] for k, v in reviewed.laws.items()} == names


def test_g5_one_changed_character_drops_only_that_clause_and_is_reported():
    reviewed = pr.load()
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known = set(law["known_articles"])
    article = next(a for a in law["articles"] if a["article_number"] == "168")
    before = penalty.article_edges(law["law_id"], article, known, TODAY, reviewed)[0]
    changed = {**article, "content": article["content"].replace("징역", "징력", 1)}
    needed = []
    after = penalty.article_edges(law["law_id"], changed, known, TODAY, reviewed, needed)[0]
    assert len(needed) == 1 and needed[0]["article"] == "168" and needed[0]["law_id"] == law["law_id"]
    paragraph = needed[0]["paragraph"]
    for old, new in zip(before, after):
        if (old["from"]["paragraph"] or 0) == paragraph:
            assert new["type"] == "unparsed"
        else:
            assert new == old
    assert sum(e["type"] != "unparsed" for e in after) < sum(e["type"] != "unparsed" for e in before)


def test_g5_annex_row_change_drops_only_that_row():
    reviewed = pr.load()
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known = set(law["known_articles"])
    annex = annex_of(law)[0]
    base = penalty.annex_edges(law["law_id"], "D", annex, known, TODAY, reviewed)[0]
    blocks = copy.deepcopy(annex["metadata"]["document_blocks"])
    cell = next(c for b in blocks if b["kind"] == "table" for c in b["cells"] if c["row"] == 76 and c["column"] == 0)
    cell["text"] += "가"
    needed = []
    edited = penalty.annex_edges(law["law_id"], "D", {**annex, "metadata": {"document_blocks": blocks}}, known, TODAY, reviewed, needed)[0]
    assert [n["row"] for n in needed] == [76]
    diff = [(a, b) for a, b in zip(base, edited) if a != b]
    assert diff and all(a["from"]["row"] == 76 and b["type"] == "unparsed" and b["reason"] == "검수 전 글" for a, b in diff)


def test_g4_annex_effective_rows_stay_unparsed_until_the_day_and_link_on_the_day():
    reviewed = pr.load()
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known, annex = set(law["known_articles"]), annex_of(law)[0]

    def state(today):
        edges, *_rest, pending = penalty.annex_edges(law["law_id"], "D", annex, known, today, reviewed)
        return {e["from"]["row"]: e for e in edges if e["from"].get("row") in (32, 33, 34, 35, 36, 37, 38, 39)}, pending
    before, pending = state("2026-12-31")                   # 시행일 전날
    assert pending == "2027-01-01"
    assert all(before[r]["type"] == "unparsed" and before[r]["reason"] == "시행 전" for r in (33, 34, 35, 36, 37, 38))
    assert before[32]["type"] == "과태료기준"
    same, pending = state("2027-01-01")                      # 시행일 당일
    assert pending is None and all(same[r]["type"] == "과태료기준" for r in (33, 34, 35, 36, 37, 38))


def test_g4_unreviewed_effective_text_makes_the_whole_annex_unparsed():
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known, annex = set(law["known_articles"]), annex_of(law)[0]
    blocks = copy.deepcopy(annex["metadata"]["document_blocks"])
    blocks[2]["text"] = blocks[2]["text"].replace("2027년 1월 1일", "2027년 7월 1일")
    needed = []
    edges, _t, _s, whole, _p = penalty.annex_edges(law["law_id"], "D", {**annex, "metadata": {"document_blocks": blocks}}, known, TODAY, pr.load(), needed)
    assert whole and [e["type"] for e in edges] == ["unparsed"] and edges[0]["reason"] == "검수하지 않은 시행일 글"
    assert needed[0]["unit"].endswith("시행일 글")


def test_g2_unreviewed_units_are_saved_as_unparsed_and_listed_in_the_summary():
    db = make_db()
    summary = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({}))
    stored = db["law_relation"].docs[0]
    assert all(e["type"] == "unparsed" for e in stored["edges"]) and "검수 전 글" in {e["reason"] for e in stored["edges"]}
    data = summary.as_dict()
    assert data["review_needed"] and {"law", "unit", "article", "paragraph"} <= set(data["review_needed"][0])
    assert penalty.run_penalty_sync(make_db(), apply=False, reviewed=pr.ACCEPT_ALL).as_dict()["review_needed"] == []


def test_g2_a_changed_reviewed_list_recomputes_even_when_the_law_text_is_the_same():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    assert penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL).counts["unchanged"] == 1
    again = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({"001872": {"units": []}}))
    assert again.counts["unchanged"] == 0 and again.held_targets == ["relation:penalty:law:001872"]   # 실제 연결이 전부 사라져 급감 보류


def test_links_10_plus_unparsed_30_to_links_15_without_unparsed_is_saved(monkeypatch):
    """저장된 문서(연결 10+unparsed 30, 총 40)에서 연결 15+unparsed 0(총 15)으로 가는 것은 실제 연결이 늘었으므로 보류하지 않는다."""
    db = make_db()

    def edges(links, unparsed):
        out = [{"type": "형벌", "from": {"article": "110", "paragraph": 1, "item": i}, "to": {"article": "6", "paragraph": i, "item": None, "part": None, "key": f"law:001872:{i}"},
                "relation": "violation", "sanction": "3년 이하의 징역", "text": "시험"} for i in range(1, links + 1)]
        out += [{"type": "unparsed", "from": {"article": "110", "paragraph": 2, "item": i}, "reason": "시험", "text": "시험"} for i in range(1, unparsed + 1)]
        return out
    plan = {"edges": edges(10, 30)}
    monkeypatch.setattr(penalty, "article_edges", lambda law_id, row, known, today=None, reviewed=None, needed=None, preview=False:
                        (plan["edges"], None) if row["article_number"] == "110" else ([], None))
    first = penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    assert first.counts["updated"] == 1
    plan["edges"] = edges(15, 0)
    monkeypatch.setattr(penalty, "is_current", lambda *a, **k: False)
    second = penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    assert second.held_targets == [] and second.counts["updated"] == 1
    stored = db["law_relation"].docs[0]
    own = [e for e in stored["edges"] if (e["from"].get("article")) == "110"]
    assert sum(e["type"] != "unparsed" for e in own) == 15 and not [e for e in own if e["type"] == "unparsed"]


@pytest.mark.parametrize("head", [
    "다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다.",
    "사업주가 다음 각 호의 어느 하나에 해당하는 위반행위를 한 경우에는 1천만원 이하의 과태료를 부과한다.",
])
def test_head_shape_accepts_the_whole_shape(head):
    assert pt.head_shape_ok(head[:head.index("1")] if False else head.split(" 1")[0])


@pytest.mark.parametrize("head", [
    "다음 각 호의 어느 하나에 해당하는 자 중 제2호의 경우에는",
    "다음 각 호의 어느 하나에 해당하는 상습적인 자는",
    "다음 각 호의 어느 하나에 해당하는 경우 제2호의 경우에는",
])
def test_head_qualifier_makes_items_unparsed(head):
    content = f"제5조(벌칙) ① {head} 1년 이하의 징역에 처한다.\n1. 제3조제1항을 위반한 자\n2. 제4조를 위반한 자"
    edges = pt.parse_penalties(content, TODAY, {"3", "4", "5"})
    assert edges and all(e["type"] == "unparsed" for e in edges)


def test_annex_same_law_is_unparsed():
    known = {"10", "15"}
    for target in ("같은 법 제10조를 위반한 경우", "동법 제10조를 위반한 경우"):
        row = pt.read_target(f"나. {target}", known)
        assert row[0] is None, target
    assert pt.read_target("나. 법 제10조를 위반한 경우", known)[0]


def test_daily_summary_warns_on_review_needed(monkeypatch):
    line, warn = daily_summary.relation_line({"updated": {}, "held": 0, "failed": 0,
                                              "review_needed": [{"law": "산업안전보건법", "unit": "제168조 제1항"}]})
    assert warn and "검수 전 글 1건" in line and "제168조 제1항" in line
    assert daily_summary.relation_line({"updated": {}, "held": 0, "failed": 0})[1] is False

    class Found:
        def as_dict(self):
            return {"updated": {"penalty": 1}, "held": 0, "failed": 0, "review_needed": [{"law": "L", "unit": "U"}]}
    monkeypatch.setattr("scripts.core.relations.penalty.run_penalty_sync", lambda db, **kw: Found())
    assert daily._with_penalty({"updated": {}, "held": 0, "failed": 0}, object())["review_needed"] == [{"law": "L", "unit": "U"}]
