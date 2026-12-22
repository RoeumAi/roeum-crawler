"""벌칙 검수 목록(G1~G5): 목록에 있는 글만 연결한다. 글은 고정 자료(`penalty_core6_*_2026-12-22.json`)와 합성 문장이며 운영 DB 에 닿지 않는다."""
import copy
import json
import os

import pytest

from scripts.core.relations import daily, penalty, penalty_review as rv, penalty_reviewed as pr, penalty_text as pt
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
    seen = penalty.run_penalty_sync(db, apply=False, preview=True, reviewed=pr.Reviewed({"001872": {"units": []}}))
    assert seen.as_dict()["links_removed"] > 0       # 미리 보기도 실제로 빠질 수를 보인다
    again = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({"001872": {"units": []}}))
    assert again.counts["unchanged"] == 0 and again.held_targets == [] and again.counts["updated"] == 1    # M2: 검수 전이라 빠진 연결은 급감 보류가 아니다
    assert again.review_needed and penalty._links(db["law_relation"].docs[0]) == 0
    assert again.as_dict()["links_removed"] > 0      # 검수 전이라 빠진 연결 수를 요약이 알린다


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
    line, warn = daily_summary.relation_line({"updated": {"penalty": 1}, "penalty": {"links_removed": 56}, "maintenance": True})
    assert warn and "벌칙 연결 56건 줄어듦" in line and "(위임·체계도는 법제처 점검으로 건너뜀)" in line

    class Found:
        def as_dict(self):
            return {"updated": {"penalty": 1}, "held": 0, "failed": 0, "review_needed": [{"law": "L", "unit": "U"}]}
    monkeypatch.setattr("scripts.core.relations.penalty.run_penalty_sync", lambda db, **kw: Found())
    assert daily._with_penalty({"updated": {}, "held": 0, "failed": 0}, object())["review_needed"] == [{"law": "L", "unit": "U"}]


def test_g4_condition_is_carried_on_the_link_and_joined_with_an_existing_one():
    reviewed = pr.load()
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known, annex = set(law["known_articles"]), annex_of(law)[0]
    edges = penalty.annex_edges(law["law_id"], "D", annex, known, "2027-01-01", reviewed)[0]
    row33 = [e for e in edges if e["from"].get("row") == 33]
    assert row33 and all(e["type"] == "과태료기준" and "2027. 1. 1.부터" in e["condition"] and "2028. 1. 1.부터" in e["condition"] for e in row33)
    row32 = [e for e in edges if e["from"].get("row") == 32]
    assert row32 and not any("2028" in str(e.get("condition")) for e in row32)
    # 원문 조건이 있으면 이어 쓴다
    entry = {"unit": "annex:별표35:row:40", "hash": "x", "condition": "추가"}
    assert pr.Reviewed({"L": {"units": [entry]}}).signature("L") != pr.Reviewed({"L": {"units": [{**entry, "condition": "다름"}]}}).signature("L")
    cond_edges = [e for e in edges if e.get("condition") and e["from"].get("row") in (40, 41, 131, 175)]
    assert cond_edges and all(" / " not in e["condition"] for e in cond_edges)          # 검수 조건이 없는 행은 그대로


def test_annex_rows_are_matched_by_text_so_an_inserted_row_only_flags_itself():
    reviewed = pr.load()
    law = next(x for x in REAL["laws"] if x["name"] == "산업안전보건법")
    known, annex = set(law["known_articles"]), annex_of(law)[0]
    base = penalty.annex_edges(law["law_id"], "D", annex, known, "2027-06-01", reviewed)[0]
    blocks = copy.deepcopy(annex["metadata"]["document_blocks"])
    table = next(b for b in blocks if b["kind"] == "table")
    at = 76
    source = [dict(c) for c in table["cells"] if c["row"] == at]
    for cell in table["cells"]:
        if cell["row"] >= at:
            cell["row"] += 1
    for cell in source:
        table["cells"].append({**cell, "row": at, "text": cell["text"] + " 끼움" if cell["column"] == 0 else cell["text"]})
    needed = []
    edges = penalty.annex_edges(law["law_id"], "D", {**annex, "metadata": {"document_blocks": blocks}}, known, "2027-06-01", reviewed, needed)[0]
    assert [n["row"] for n in needed] == [at]
    shifted = [(e["from"]["row"], e["type"]) for e in edges if e["type"] != "unparsed" and e["from"]["row"] != at]
    old = [(e["from"]["row"] + (1 if e["from"]["row"] >= at else 0), e["type"]) for e in base if e["type"] != "unparsed"]
    assert sorted(shifted) == sorted(old)



# ---------------------------------------------------------------- 리뷰 5차 H1~H6
def six(name):
    law = next(x for x in REAL["laws"] if x["name"] == name)
    return law, law["articles"], annex_of(law), set(law["known_articles"])


def pending(law, articles, annexes, known, reviewed=None):
    return penalty.unreviewed_units(law["law_id"], articles, annexes, known, reviewed or pr.load())


def cell_with(blocks, needle):
    return next(c for b in blocks if b["kind"] == "table" for c in b["cells"] if needle in c["text"])


def test_h1_gate_counts_units_before_the_parser_even_when_the_parser_cannot_read_them():
    law, articles, annexes, known = six("산업안전보건법")
    assert pending(law, articles, annexes, known) == []
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    cell = next(c for b in blocks if b["kind"] == "table" for c in b["cells"] if c["row"] == 76 and "위반하여" in c["text"])
    cell["text"] = cell["text"].replace("위반하여", "위반하거나 이를 어겨")      # 파서는 이 행을 unparsed 로 두지만 관문이 먼저 센다
    found = pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": blocks}}], known)
    assert [(n["annex"], n["row"]) for n in found] == [("별표35", 76)]


def test_h1_effective_line_added_to_an_article_is_a_review_needed_unit():
    law, articles, annexes, known = six("산업안전보건법")
    changed = [{**a, "content": a["content"] + "\n[시행일: 2027. 1. 1.] 제168조" if a["article_number"] == "168" else a["content"]} for a in articles]
    found = pending(law, changed, annexes, known)
    assert {n["article"] for n in found} == {"168"}


def test_h1_changed_annex_effective_text_is_reported_even_though_the_law_is_held(monkeypatch):
    law, articles, annexes, known = six("산업안전보건법")
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    blocks[2]["text"] = blocks[2]["text"].replace("2027년 1월 1일", "2027년 7월 1일")
    found = pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": blocks}}], known)
    assert [n["unit"] for n in found] == ["별표35 시행일 글"] + [f"별표35 행{r}" for r in (33, 34, 35, 36, 37, 38)]      # K3: 시행일이 적힌 줄도 검수 전
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    real = pt.parse_penalties_dated
    monkeypatch.setattr(pt, "parse_penalties_dated", lambda c, t=None, k=None: ([{"type": "unparsed", "from": e["from"], "text": "", "reason": "시험"} for e in real(c, t, k)[0]], None))
    for row in db["law"].docs:                       # 글이 달라져야 다시 계산한다
        if row.get("article_number") in {"109", "110", "116"}:
            row["content"] += " "
            row.pop("content_hash", None)
    held = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({"001872": {"units": []}}))      # 파서가 못 읽어 줄어든 것은 보류
    assert held.held_targets and held.review_needed


def test_h1_second_day_run_reports_the_same_units_even_though_the_document_is_unchanged():
    db = make_db()
    first = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({}))
    second = penalty.run_penalty_sync(db, apply=True, reviewed=pr.Reviewed({}))
    assert first.review_needed and second.counts["unchanged"] == 1
    assert second.review_needed == first.review_needed


def test_h2_header_unit_change_makes_every_row_of_the_table_unreviewed():
    law, articles, annexes, known = six("근로기준법")
    base = [u for u in penalty.review_units(law["law_id"], articles, annexes, known) if u["unit"].startswith("annex:")]
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    table = next(b for b in blocks if b["kind"] == "table")
    head = [c for c in table["cells"] if c["row"] == 0 and "만원" in c["text"]]
    assert head
    for cell in head:
        cell["text"] = cell["text"].replace("만원", "천원")
    found = pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": blocks}}], known)
    rows = [u for u in base if ":row:" in u["unit"] and int(u["unit"].rsplit(":", 1)[1]) < 100000]    # 표 밖 글은 머리글과 무관
    assert rows and {n["row"] for n in found if n.get("annex")} == {u["row"] for u in rows}



def test_h4_a_hand_edited_bad_effective_makes_that_law_fail_and_is_not_trusted():
    entry = {"unit": "annex:별표7:row:3", "hash": "sha256:x", "effective": "2027-1-1"}
    reviewed = pr.Reviewed({"001872": {"units": [entry]}})
    assert reviewed.invalid("001872")
    assert reviewed.check("001872", "annex:별표7:row:3", "x") is None
    summary = penalty.run_penalty_sync(make_db(), apply=True, reviewed=reviewed)
    assert summary.failed_targets == ["relation:penalty:law:001872"]


def test_h5_preview_includes_held_laws_with_reason_and_head_column(monkeypatch):
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    real = pt.parse_penalties_dated
    monkeypatch.setattr(pt, "parse_penalties_dated", lambda c, t=None, k=None: ([{"type": "unparsed", "from": e["from"], "text": e.get("text", "시험"), "reason": "시험"} for e in real(c, t, k)[0]], None))
    for row in db["law"].docs:
        if row.get("article_number") in {"109", "110", "116"}:
            row["content"] += " "
            row.pop("content_hash", None)
    summary = penalty.run_penalty_sync(db, apply=False, preview=True, reviewed=pr.Reviewed({"001872": {"units": []}}))
    assert summary.held_targets and summary.previews and summary.previews[0].get("hold_reason")
    rows = penalty.csv_rows(summary.previews[0])
    columns = penalty.CSV_COLUMNS
    assert rows and all(r[columns.index("보류")] for r in rows) and any(r[columns.index("머리글")] for r in rows)
    assert {r[columns.index("검수")] for r in rows} <= {"검수 전", ""}


def test_h6_head_subject_must_be_one_of_the_known_shapes():
    ok = "제5조(벌칙) 다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다.\n1. 제3조를 위반한 자"
    bad = "제5조(벌칙) 다음 각 호의 어느 하나에 해당하는 자로서 영리를 목적으로 한 자는 1년 이하의 징역에 처한다.\n1. 제3조를 위반한 자"
    assert any(e["type"] != "unparsed" for e in pt.parse_penalties(ok, TODAY, {"3", "5"}))
    assert all(e["type"] == "unparsed" for e in pt.parse_penalties(bad, TODAY, {"3", "5"}))


def test_every_listed_unit_is_a_unit_the_hand_written_answers_cover():
    """검수 목록의 모든 단위는 정답 파일(사람이 원문과 대조한 것)에 있는 항·행이어야 한다."""
    import re
    with open(os.path.join(FIX, "penalty_core6_truth_2026-12-22.json"), encoding="utf-8") as handle:
        truth = json.load(handle)
    reviewed = pr.load()
    for law in REAL["laws"]:
        covered = set()
        for number, kinds in truth["articles"][law["name"]].items():
            covered |= {pr.article_unit(number, 0 if k.split("/")[0] == "-" else int(k.split("/")[0])) for k in kinds}
        for annex in law["annexes"]:
            name = annex["article_number"]
            covered.add(pr.annex_effective_unit(name))
            for table, rows in truth["annexes"].get(law["name"], {}).items():
                if table.isdigit():
                    for key in rows:
                        m = re.match(r"^(\d+)-(\d+)$", key)
                        for r in (range(int(m.group(1)), int(m.group(2)) + 1) if m else [int(key.split(".")[0])]):
                            covered.add(pr.annex_row_unit(name, int(table) * 1000 + r))
        covered |= set(truth["annexes"].get(law["name"], {}).get("_non_link_units", []))      # 연결을 만들지 않는 것으로 확인한 단위(표 밖 글·머리글 없는 표·읽지 않는 행)
        listed = {e["unit"] for e in reviewed.laws[law["law_id"]]["units"]}
        assert listed <= covered, (law["name"], sorted(listed - covered)[:5])


def test_h7_non_link_units_in_the_answers_really_make_no_links():
    with open(os.path.join(FIX, "penalty_core6_truth_2026-12-22.json"), encoding="utf-8") as handle:
        truth = json.load(handle)
    for law in REAL["laws"]:
        known = set(law["known_articles"])
        non_link = {int(u.rsplit(":", 1)[1]) for u in truth["annexes"].get(law["name"], {}).get("_non_link_units", [])}
        for annex in annex_of(law):
            edges = penalty.annex_edges(law["law_id"], "D", annex, known, TODAY, pr.ACCEPT_ALL)[0]
            assert not [e for e in edges if e["type"] != "unparsed" and e["from"]["row"] in non_link], law["name"]


def test_h7_every_text_of_the_six_laws_belongs_to_exactly_one_unit():
    """별표의 모든 칸·줄은(삭제 행·머리글 행만 빼고) 어느 한 단위의 글 안에 들어 있다. 조문은 모든 항이 한 단위다."""
    def norm(text):
        return " ".join(str(text or "").split())
    for law in REAL["laws"]:
        known = set(law["known_articles"])
        units = penalty.review_units(law["law_id"], law["articles"], annex_of(law), known)
        bodies = [norm(u["text"]) for u in units]
        for article in law["articles"]:
            keys = {u["paragraph"] for u in units if u.get("article") == article["article_number"]}
            assert keys == set(pt.article_units(article["content"])), (law["name"], article["article_number"])
        for annex in law["annexes"]:
            deleted_rows = set()
            for block in annex["document_blocks"]:
                if block["kind"] != "table":
                    continue
                for cell in block["cells"]:
                    if norm(cell["text"]).startswith(("삭제",)) or " 삭제" in norm(cell["text"])[:6]:
                        deleted_rows.add(cell["row"])
            for number, block in enumerate(annex["document_blocks"]):
                if block["kind"] != "table":
                    texts = [norm(block["text"])]
                else:
                    texts = [norm(c["text"]) for c in block["cells"] if c["text"].strip() and c["row"] not in deleted_rows]
                for text in texts:
                    assert any(text in body for body in bodies), (law["name"], annex["article_number"], number, text[:60])


def test_h7_headless_table_and_outside_lines_and_empty_amount_rows_are_units():
    law, articles, annexes, known = six("남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률")
    units = penalty.review_units(law["law_id"], articles, annexes, known)
    assert any(u["row"] >= 200000 for u in units if "row" in u)                  # 머리글 없는 표 하나가 한 단위
    law, articles, annexes, known = six("산업안전보건법")
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    blocks.insert(5, {"kind": "text", "text": "가. 새로 끼운 줄"})
    assert [n["label"] if "label" in n else n["unit"] for n in pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": blocks}}], known)] != []
    two = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    cell = next(c for b in two if b["kind"] == "table" for c in b["cells"] if "금액" in c["text"] and c["row"] == 0)
    cell["text"] = "부과액"
    assert len(pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": two}}], known)) > 100          # 머리글 칸이 바뀌면 그 표의 모든 행
    three = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    table = next(b for b in three if b["kind"] == "table")
    target = next(c for c in table["cells"] if c["row"] == 33 and c["column"] >= 3)
    target["text"] = ""
    found = pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": three}}], known)
    assert [n["row"] for n in found] == [33]                                                   # 금액이 빈 행도 단위


def test_h8_inherited_group_basis_is_in_the_row_hash():
    law, articles, annexes, known = six("근로기준법")
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    table = next(b for b in blocks if b["kind"] == "table")
    group = next(c for c in table["cells"] if c["row"] == 2 and c["column"] == 0)      # "가." 묶음 머리(근거 법 제116조제2항제1호), 하위 행 근거 칸은 빔
    basis = next(c for c in table["cells"] if c["row"] == 2 and c["column"] == 1)
    basis["text"] = "법 제9조제2항"
    found = pending(law, articles, [{**annexes[0], "metadata": {"document_blocks": blocks}}], known)
    rows = {n["row"] for n in found}
    assert {r % 1000 for r in rows} == {2, 3, 4}          # 묶음 머리와 근거 칸이 빈 하위 행 모두(다른 묶음은 그대로)


def test_h9_csv_lists_every_unreviewed_unit_with_the_accept_ids():
    db = make_db()
    summary = penalty.run_penalty_sync(db, apply=False, preview=True, reviewed=pr.Reviewed({}))
    rows = penalty.csv_rows(summary.previews[0])
    listed = {r[7].replace("단위 ", "") for r in rows if r[1] == "검수 전 단위"}
    from scripts.core.relations.sync import build_resolver, load_owners
    owners = load_owners(db, "all")
    owner = next(o for o in owners if o.law_id == "001872")
    decree = penalty._decree_of(owner, build_resolver(owners), {o.law_id: o for o in owners})
    articles, annexes, known, _s, _i = penalty._read(db, owner, decree)
    assert listed == {u["unit"] for u in penalty.review_units("001872", articles, annexes, known)}
    law, articles2, annexes2, known2 = six("산업안전보건법")
    blocks = copy.deepcopy(annexes2[0]["metadata"]["document_blocks"])
    blocks.insert(1, {"kind": "text", "text": "[시행일: 2030. 1. 1.] 가목"})
    assert pending(law, articles2, [{**annexes2[0], "metadata": {"document_blocks": blocks}}], known2)



def test_h11_item_after_a_parenthesis_without_an_article_is_unreadable():
    with pytest.raises(pt.Unreadable):
        pt.read_sentence("제38조제1항제1호(제9조에서 준용하는 경우를 포함한다) 및 제2호를 위반한 자", {"38", "9"})
    assert [(x["article"], x["paragraph"], x["item"]) for _r, x in pt.read_sentence("제38조제1항제1호 및 제2호를 위반한 자", {"38"})] == [("38", 1, 1), ("38", 1, 2)]
    assert [x["paragraph"] for _r, x in pt.read_sentence("제38조제1항(제9조에서 준용하는 경우를 포함한다)ㆍ제2항을 위반한 자", {"38"})] == [1, 2]


# ---------------------------------------------------------------- 리뷰 7차 J1~J7: 파일로 내보내고 그대로 받아들이기
SAN = "산업안전보건법"


def san_units(blocks=None, content168=None):
    law, articles, annexes, known = six(SAN)
    if blocks is not None:
        annexes = [{**annexes[0], "metadata": {"document_blocks": blocks}}]
    if content168 is not None:
        articles = [{**a, "content": content168} if a["article_number"] == "168" else a for a in articles]
    return law, penalty.review_units(law["law_id"], articles, annexes, known)


def listed_of(law):
    return copy.deepcopy(pr.load().laws[law["law_id"]]["units"])


def insert_row(blocks, at, text=" 끼움"):
    """표의 `at` 행 앞에 새 행(같은 칸 구성, 위반행위 글만 다름)을 끼운다."""
    blocks = copy.deepcopy(blocks)
    table = next(b for b in blocks if b["kind"] == "table")
    source = [dict(c) for c in table["cells"] if c["row"] == at]
    for cell in table["cells"]:
        if cell["row"] >= at:
            cell["row"] += 1
    for cell in source:
        table["cells"].append({**cell, "row": at, "text": cell["text"] + text if cell["column"] == 0 else cell["text"]})
    return blocks


def change_cell(blocks, row, suffix=" 개정"):
    blocks = copy.deepcopy(blocks)
    cell = next(c for b in blocks if b["kind"] == "table" for c in b["cells"] if c["row"] == row and c["column"] == 0)
    cell["text"] += suffix
    return blocks


def file_rows(units, listed, accept=(), delete=(), **edit):
    """내보낸 파일을 사람이 채운 것처럼: `accept`·`delete` 는 단위 이름(또는 옛 줄 이름) 목록."""
    rows = rv.export_rows(units, listed)
    for row in rows:
        if row["단위"] in accept and row["상태"] != rv.STALE:
            row["결정"] = rv.ACCEPT
        if row["단위"] in delete and row["상태"] == rv.STALE:
            row["결정"] = rv.DELETE
    return rows


def machui2(entries):
    return next(e for e in entries if e["unit"].startswith("annex:별표35:row:") and e.get("effective"))


def test_j7_blank_file_for_every_law_changes_nothing():
    for law in REAL["laws"]:
        _l, articles, annexes, known = six(law["name"])
        units = penalty.review_units(law["law_id"], articles, annexes, known)
        listed = listed_of(law)
        rows = rv.export_rows(units, listed)
        assert {r["상태"] for r in rows} == {rv.REVIEWED}
        entries, errors = rv.decide(units, listed, rows)
        assert errors == [] and entries == listed, law["name"]        # 해시·시행일·조건·순서까지 그대로


def test_j1_export_marks_reviewed_unreviewed_and_old_rows_with_the_stored_effective_and_condition():
    law, _a, annexes, _k = six(SAN)
    blocks = annexes[0]["metadata"]["document_blocks"]
    inserted = insert_row(blocks, 33)
    units = san_units(inserted)[1]
    rows = rv.export_rows(units, listed_of(law))
    assert [r["상태"] for r in rows].count(rv.UNREVIEWED) == 1
    new = next(r for r in rows if r["상태"] == rv.UNREVIEWED)
    assert new["글 전체"] and new["단위"] == "annex:별표35:row:33" and new["결정"] == ""
    moved = next(r for r in rows if r["상태"] == rv.REVIEWED and r["단위"] == "annex:별표35:row:34")
    assert moved["시행일"] == "2027-01-01" and "2028. 1. 1." in moved["조건"]


def test_example_1_inserted_row_only_keeps_the_effective_date_and_renumbers():
    law, _a, annexes, _k = six(SAN)
    inserted = insert_row(annexes[0]["metadata"]["document_blocks"], 33)
    units = san_units(inserted)[1]
    listed = listed_of(law)
    entries, errors = rv.decide(units, listed, file_rows(units, listed, accept={"annex:별표35:row:33"}))
    assert errors == []
    kept = [e for e in entries if e.get("effective")]
    assert sorted(e["unit"] for e in kept) == [f"annex:별표35:row:{n}" for n in (34, 35, 36, 37, 38, 39)]      # 33~38 이 한 칸씩 밀림
    assert all(e["effective"] == "2027-01-01" and "2028. 1. 1." in e["condition"] for e in kept)
    assert len(entries) == len(listed) + 1 and any(e["unit"] == "annex:별표35:row:33" and not e.get("effective") for e in entries)


def changed_and_inserted():
    law, _a, annexes, _k = six(SAN)
    blocks = insert_row(annexes[0]["metadata"]["document_blocks"], 33)
    blocks = change_cell(blocks, 34)                               # 밀려난 머의2 의 글이 바뀜
    return law, san_units(blocks)[1], listed_of(law)


def test_example_2_changed_old_row_with_an_effective_date_blocks_the_annex_until_it_is_deleted():
    law, units, listed = changed_and_inserted()
    rows = rv.export_rows(units, listed)
    stale = [r for r in rows if r["상태"] == rv.STALE]
    assert stale and any(r["시행일"] for r in stale)
    new = [r["단위"] for r in rows if r["상태"] == rv.UNREVIEWED]
    entries, errors = rv.decide(units, listed, file_rows(units, listed, accept=set(new)))
    assert entries is None and errors and "옛 줄" in errors[0]
    old_names = {r["단위"] for r in stale}
    entries, errors = rv.decide(units, listed, file_rows(units, listed, accept=set(new), delete=old_names))
    assert errors == [] and not any(e["hash"] in {r["해시"] for r in stale} for e in entries)


def test_example_3_removing_the_old_row_from_the_file_is_the_same_as_not_deleting_it():
    law, units, listed = changed_and_inserted()
    rows = rv.export_rows(units, listed)
    new = {r["단위"] for r in rows if r["상태"] == rv.UNREVIEWED}
    kept = [r for r in file_rows(units, listed, accept=new) if r["상태"] != rv.STALE]
    entries, errors = rv.decide(units, listed, kept)
    assert entries is None and errors


def test_j3_decision_rows_whose_hash_is_not_in_the_current_text_are_refused():
    law, units, listed = changed_and_inserted()
    rows = file_rows(units, listed, accept={"annex:별표35:row:33"})
    rows[0]["해시"] = "sha256:" + "0" * 64
    rows[0]["결정"] = rv.ACCEPT
    assert rv.decide(units, listed, rows)[0] is None
    rows = file_rows(units, listed, accept={"annex:별표35:row:33"})
    target = next(r for r in rows if r["결정"] == rv.ACCEPT)
    target["글 전체"] = target["글 전체"] + "다른 글"                      # 파일의 글과 해시가 서로 맞지 않음
    entries, errors = rv.decide(units, listed, rows)
    assert entries is None and "맞지 않" in errors[0]


def test_j6_bad_dates_and_effective_on_non_annex_units_are_refused_before_writing():
    law, _a, annexes, _k = six(SAN)
    units = san_units()[1]
    listed = listed_of(law)
    for bad in ("2027-1-1", "2027.01.01", "2027-02-30", "20270101"):
        rows = rv.export_rows(units, listed)
        row = next(r for r in rows if r["단위"].startswith("annex:") and ":row:" in r["단위"])
        row["시행일"], row["결정"] = bad, rv.ACCEPT
        assert rv.decide(units, listed, rows)[0] is None
    rows = rv.export_rows(units, listed)
    article = next(r for r in rows if r["단위"].startswith("article:"))
    article["시행일"], article["결정"] = "2030-01-01", rv.ACCEPT
    entries, errors = rv.decide(units, listed, rows)
    assert entries is None and "별표 행" in errors[0]
    rows = rv.export_rows(units, listed)
    stale_free = next(r for r in rows if r["시행일"])
    stale_free["시행일"] = "2031-01-01"                                      # 결정 없이 고친 시행일은 조용히 버리지 않는다
    assert rv.decide(units, listed, rows)[0] is None


def cli_setup(tmp_path, monkeypatch):
    import argparse
    from scripts.core.relations import cli
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    listing = tmp_path / "list.json"

    def export(out):
        return cli.cmd_penalty_review_export(argparse.Namespace(owner="001872", out=str(out), list=str(listing)))

    def accept(path):
        return cli.cmd_penalty_accept(argparse.Namespace(owner="001872", file=str(path), list=str(listing)))
    return db, listing, export, accept


def fill(path, decision=rv.ACCEPT):
    import csv
    with open(path, newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    for row in rows:
        if row["상태"] == rv.UNREVIEWED:
            row["결정"] = decision
    with open(path, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=rv.COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def test_example_4_text_changed_after_export_is_refused_and_the_list_file_is_untouched(tmp_path, monkeypatch, capsys):
    db, listing, export, accept = cli_setup(tmp_path, monkeypatch)
    out = tmp_path / "review.csv"
    assert export(out) == 0
    fill(out)
    assert accept(out) == 0
    first = listing.read_bytes()
    assert export(out) == 0
    fill(out)
    for row in db["law"].docs:                                       # 내보낸 뒤 조문 글이 바뀐다
        if row.get("article_number") == "109":
            assert "3년" in row["content"]
            row["content"] = row["content"].replace("3년", "4년", 1)
    export2 = tmp_path / "later.csv"
    assert export(export2) == 0
    import csv
    with open(out, newline="", encoding="utf-8-sig") as handle:
        stale_file = list(csv.DictReader(handle))
    for row in stale_file:
        if row["단위"].startswith("article:109"):
            row["결정"] = rv.ACCEPT
            row["상태"] = rv.UNREVIEWED
    with open(out, "w", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=rv.COLUMNS)
        writer.writeheader()
        writer.writerows(stale_file)
    assert accept(out) == 2 and listing.read_bytes() == first
    assert "내보낸 뒤 글이 바뀌었" in capsys.readouterr().err


def test_example_5_accepting_an_unchanged_law_leaves_the_list_file_as_it_is(tmp_path, monkeypatch, capsys):
    db, listing, export, accept = cli_setup(tmp_path, monkeypatch)
    out = tmp_path / "review.csv"
    assert export(out) == 0
    fill(out)
    assert accept(out) == 0
    first, stamp = listing.read_bytes(), listing.stat().st_mtime_ns
    assert export(out) == 0 and accept(out) == 0                     # 결정 칸이 모두 빈칸
    assert listing.read_bytes() == first and listing.stat().st_mtime_ns == stamp
    assert "바뀐 것이 없습니다" in capsys.readouterr().out


def test_j6_the_list_is_replaced_in_one_step_so_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    db, listing, export, accept = cli_setup(tmp_path, monkeypatch)
    out = tmp_path / "review.csv"
    export(out)
    fill(out)
    assert accept(out) == 0
    before = listing.read_bytes()
    entries = json.loads(before)["laws"]
    entries["001872"]["units"] = entries["001872"]["units"][:-1]
    listing.write_text(json.dumps({"version": 1, "laws": entries}, ensure_ascii=False), encoding="utf-8")
    broken = listing.read_bytes()
    export(out)
    fill(out)
    monkeypatch.setattr(os, "replace", lambda *a: (_ for _ in ()).throw(OSError("디스크")))
    with pytest.raises(OSError):
        accept(out)
    assert listing.read_bytes() == broken


# ---------------------------------------------------------------- 리뷰 8차 K1~K6
def test_k1_effective_bracket_inside_an_article_line_keeps_the_rest_as_a_unit():
    single = "제1조(벌칙) 제3조를 위반한 자는 1년 이하의 징역에 처한다. [시행일: 2027. 1. 1.]"
    units = pt.article_units(single)
    assert list(units) == [0] and "제3조를 위반한 자는 1년 이하의 징역에 처한다." in units[0] and "[시행일: 2027. 1. 1.]" in units[0]
    assert all(e["type"] == "unparsed" for e in pt.parse_penalties(single, TODAY, {"1", "3"}))        # 읽지 못한 시행일 글: 결과는 unparsed
    several = "제1조(벌칙)\n① 제3조를 위반한 자는 1년 이하의 징역에 처한다. [시행일: 2027. 1. 1.]\n② 제4조를 위반한 자는 1년 이하의 징역에 처한다."
    assert set(pt.article_units(several)) == {1, 2}
    assert all(e["type"] == "unparsed" for e in pt.parse_penalties(several, TODAY, {"1", "3", "4"}))
    changed = several.replace("② 제4조", "② 제5조")
    assert pt.article_units(changed)[2] != pt.article_units(several)[2]


def test_k2_selected_documents_never_have_zero_units():
    units = penalty.review_units("X", [{"article_number": "1", "article_title": "제1조(벌칙)", "content": ""}],
                                 [{"article_number": "별표7", "title": "과태료 부과기준"},
                                  {"article_number": "별표8", "metadata": {"document_blocks": [{"kind": "table", "cells": []}]}, "content": "표"}], set())
    assert [u["unit"] for u in units].count("article:1:0") == 1
    assert {u["annex"] for u in units if "annex" in u} == {"별표7", "별표8"}
    for law in REAL["laws"]:
        found = penalty.review_units(law["law_id"], law["articles"], annex_of(law), set(law["known_articles"]))
        assert {u["article"] for u in found if "article" in u} == {a["article_number"] for a in law["articles"]}
        assert {u["annex"] for u in found if "annex" in u} == {a["article_number"] for a in law["annexes"]}


def test_k3_new_annex_effective_text_requires_every_dated_row_to_be_reviewed_again():
    law, _a, annexes, _k = six(SAN)
    blocks = copy.deepcopy(annexes[0]["metadata"]["document_blocks"])
    blocks[2]["text"] = blocks[2]["text"].replace("2027년 1월 1일", "2029년 1월 1일")
    units = san_units(blocks)[1]
    listed = listed_of(law)
    rows = rv.export_rows(units, listed)
    dated = [r for r in rows if r["시행일"]]
    assert dated and all(r["상태"] == rv.UNREVIEWED for r in dated)                    # 시행일 글이 새 글이면 시행일 줄도 검수 전
    effective = {"annex:별표35:effective"}
    entries, errors = rv.decide(units, listed, file_rows(units, listed, accept=effective))
    assert entries is None and errors and "annex:별표35:row:33" in " ".join(errors)    # 시행일 글만 검수하면 거절
    every = effective | {r["단위"] for r in dated}
    entries, errors = rv.decide(units, listed, file_rows(units, listed, accept=every))
    assert errors == [] and len([e for e in entries if e.get("effective")]) == len(dated)
    # 시행일 글이 검수 전인 동안은 2027-01-01 이 지나도 행33~38 은 연결하지 않는다
    after = penalty.annex_edges(law["law_id"], "D", {**annexes[0], "metadata": {"document_blocks": blocks}}, set(law["known_articles"]), "2027-01-02", pr.load())[0]
    assert all(e["type"] == "unparsed" for e in after)


def test_k4_csv_preview_of_a_held_law_without_a_new_document_is_a_line_not_a_failure(tmp_path, monkeypatch):
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    for row in db["law"].docs:
        if (row.get("metadata") or {}).get("law_id") == "001872":
            row["metadata"]["save_incomplete"] = True
            if row.get("article_number") in {"109", "110", "116"}:
                row["article_title"] = "제" + row["article_number"] + "조(정의)"          # 벌칙·과태료 조문이 하나도 없는 채 저장된 문서가 있다
    summary = penalty.run_penalty_sync(db, apply=False, preview=True, reviewed=pr.ACCEPT_ALL)
    assert summary.failed_targets == [] and summary.held_targets == ["relation:penalty:law:001872"]
    rows = penalty.csv_rows(summary.previews[0])
    assert rows[0][0] == "근로기준법" and rows[0][1] == "보류" and "저장이 덜 끝난" in rows[0][-1]
    import argparse
    from scripts.core.relations import cli
    monkeypatch.setattr(cli, "_db", lambda: db)
    out = tmp_path / "k4.csv"
    return_code = cli.cmd_sync_penalty(argparse.Namespace(owner="", apply=False, scope="core", force=False, csv=str(out)))
    assert out.exists()
    assert return_code == 0


def test_k5_k6_do_not_change_the_six_laws():
    from tests.test_relation_penalty_rules import article_report
    wrong, _more, matched = article_report()
    assert wrong == [] and matched >= 100


def test_k6_unmarked_article_in_the_detail_cell_makes_the_row_unparsed():
    header = ("위반행위", "근거 법조문", "세부내용", "1차 위반(만원)", "2차 위반", "3차 위반")
    cells = [{"row": 0, "column": c, "text": t} for c, t in enumerate(header)]
    cells += [{"row": 1, "column": 0, "text": "가. 법 제3조를 위반한 경우", "row_span": 2}, {"row": 1, "column": 1, "text": "법 제175조제5항제1호", "row_span": 2},
              {"row": 1, "column": 2, "text": "법 제5조를 위반하여 거짓으로 보고한 경우"}, {"row": 1, "column": 3, "text": "100"},
              {"row": 1, "column": 4, "text": "200"}, {"row": 1, "column": 5, "text": "300"},
              {"row": 2, "column": 2, "text": "그 밖의 경우"}, {"row": 2, "column": 3, "text": "10"}, {"row": 2, "column": 4, "text": "20"}, {"row": 2, "column": 5, "text": "30"}]
    rows = {r["row"]: r for r in pt.parse_fine_schedule([{"kind": "table", "cells": cells}], {"3", "5", "175"})["rows"]}
    assert rows[1]["refs"] is None and "표식 없이" in rows[1]["reason"]


def test_k5_a_paragraph_with_a_not_so_proviso_after_the_sanction_is_unparsed_as_a_whole():
    content = ("제5조(벌칙) ① 다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다. 다만, 제2호의 경우에는 그러하지 아니하다.\n"
               "1. 제3조를 위반한 자\n2. 제4조를 위반한 자")
    edges = pt.parse_penalties(content, TODAY, {"3", "4", "5"})
    assert edges and all(e["type"] == "unparsed" for e in edges)
    law, articles, _annexes, known = six("근로자퇴직급여 보장법")
    found = [e for e in penalty.article_edges(law["law_id"], next(a for a in articles if a["article_number"] == "43"), known, TODAY)[0]]
    assert {e["from"]["item"] for e in found if e["type"] != "unparsed"} == {1, 2, 3}         # 공소 제기 단서는 연결을 막지 않는다


# ---------------------------------------------------------------- 리뷰 9차 M1~M3
def fake_reviewed(db, skip=lambda unit: False, law_id="001872"):
    """가짜 DB 의 지금 단위를 모두(skip 이 아닌 것만) 검수한 목록 — 사람이 검수 파일을 채운 결과와 같다."""
    from scripts.core.relations.sync import build_resolver, load_owners
    owners = load_owners(db, "all")
    owner = next(o for o in owners if o.law_id == law_id)
    articles, annexes, known, _s, _i = penalty._read(db, owner, penalty._decree_of(owner, build_resolver(owners), {o.law_id: o for o in owners}))
    entries = [{"unit": u["unit"], "label": u["label"], "hash": u["hash"]} for u in penalty.review_units(law_id, articles, annexes, known) if not skip(u["unit"])]
    return pr.Reviewed({law_id: {"name": owner.name, "units": entries}})


def test_m1_signature_changes_when_only_the_hash_of_a_unit_changes():
    one = pr.Reviewed({"L": {"units": [{"unit": "article:107:1", "hash": "sha256:a"}, {"unit": "annex:별표7:effective", "hash": "sha256:e1"}]}})
    two = pr.Reviewed({"L": {"units": [{"unit": "article:107:1", "hash": "sha256:b"}, {"unit": "annex:별표7:effective", "hash": "sha256:e1"}]}})
    three = pr.Reviewed({"L": {"units": [{"unit": "article:107:1", "hash": "sha256:a"}, {"unit": "annex:별표7:effective", "hash": "sha256:e2"}]}})
    assert len({one.signature("L"), two.signature("L"), three.signature("L")}) == 3


def test_m1_flow_saved_then_text_changed_then_reviewed_then_the_next_run_recomputes_and_links():
    db = make_db()
    reviewed = fake_reviewed(db)
    assert penalty.run_penalty_sync(db, apply=True, reviewed=reviewed).counts["updated"] == 1
    assert penalty.run_penalty_sync(db, apply=True, reviewed=reviewed).counts["unchanged"] == 1
    for row in db["law"].docs:                                        # 제109조 글이 바뀐다
        if row.get("article_number") == "109":
            row["content"] = row["content"].replace("3년", "4년", 1)
            row.pop("content_hash", None)
    day2 = penalty.run_penalty_sync(db, apply=True, reviewed=reviewed)
    assert day2.counts["updated"] == 1 and day2.review_needed
    stored = db["law_relation"].docs[0]
    assert [e for e in stored["edges"] if e["from"].get("article") == "109" and e["type"] != "unparsed"] == []      # 검수 전으로 저장
    from scripts.core.relations.sync import build_resolver, load_owners
    owners = load_owners(db, "all")
    owner = next(o for o in owners if o.law_id == "001872")
    articles, annexes, known, _s, _i = penalty._read(db, owner, penalty._decree_of(owner, build_resolver(owners), {o.law_id: o for o in owners}))
    units = penalty.review_units("001872", articles, annexes, known)
    entries, errors = rv.decide(units, reviewed.laws["001872"]["units"], file_rows(units, reviewed.laws["001872"]["units"],
                                accept={u["unit"] for u in units if u.get("article") == "109"}, delete={"article:109:1"}))
    assert errors == []
    reviewed2 = pr.Reviewed({"001872": {"units": entries}})
    day3 = penalty.run_penalty_sync(db, apply=True, reviewed=reviewed2)
    assert day3.counts["unchanged"] == 0 and day3.counts["updated"] == 1 and day3.review_needed == []
    assert [e for e in db["law_relation"].docs[0]["edges"] if e["from"].get("article") == "109" and e["type"] != "unparsed"]       # 연결이 생김
    assert penalty.run_penalty_sync(db, apply=True, reviewed=reviewed2).counts["unchanged"] == 1


def test_m2_header_change_is_saved_not_held_and_old_annex_links_are_gone():
    db = make_db()
    reviewed = fake_reviewed(db)
    penalty.run_penalty_sync(db, apply=True, reviewed=reviewed)
    before = db["law_relation"].docs[0]
    assert any(e["type"] == "과태료기준" for e in before["edges"])
    for row in db["law"].docs:
        for block in (row.get("metadata") or {}).get("document_blocks", []) or []:
            for cell in block.get("cells", []):
                if cell["row"] == 0 and "만원" in cell["text"]:
                    cell["text"] = cell["text"].replace("만원", "천원")
        if row.get("article_number") == "109":                       # 다른 항의 새 연결도 있다
            row["content"] = row["content"].replace("3년", "4년", 1)
            row.pop("content_hash", None)
    newer = fake_reviewed(db, skip=lambda unit: unit.startswith("annex:") and ":row:" in unit)
    summary = penalty.run_penalty_sync(db, apply=True, reviewed=newer)
    assert summary.held_targets == [] and summary.counts["updated"] == 1 and summary.review_needed
    stored = db["law_relation"].docs[0]
    assert not [e for e in stored["edges"] if e["type"] == "과태료기준"]                                  # 옛 금액·옛 연결 0건
    assert [e for e in stored["edges"] if e["from"].get("article") == "109" and e["type"] != "unparsed"]  # 다른 항의 새 연결은 저장


def test_m3_effective_line_that_matches_no_paragraph_makes_the_article_unparsed_and_changes_the_unit_text():
    plain = "제1조(벌칙) 제5조를 위반한 자는 3년 이하의 징역에 처한다."
    dated = plain + "\n[시행일: 2027. 1. 1.] 제1조제1항"
    assert [e["type"] for e in pt.parse_penalties(plain, TODAY, {"1", "5"})] == ["형벌"]
    assert [e["type"] for e in pt.parse_penalties(dated, TODAY, {"1", "5"})] == ["unparsed"]
    assert "[시행일: 2027. 1. 1.] 제1조제1항" in pt.article_units(dated)[0]
    assert pr.text_hash(pt.article_units(dated)[0]) != pr.text_hash(pt.article_units(plain)[0])
    edges = penalty.article_edges("L", {"article_number": "1", "content": dated}, {"1", "5"}, TODAY, pr.ACCEPT_ALL)[0]
    assert [e["type"] for e in edges] == ["unparsed"]


def test_m3_one_unmatched_target_among_several_is_enough():
    body = "제1조(벌칙) ① 제5조를 위반한 자는 3년 이하의 징역에 처한다.\n② 제6조를 위반한 자는 1년 이하의 징역에 처한다."
    known = {"1", "5", "6"}
    ok = body + "\n[시행일: 2027. 1. 1.] 제1조제1항, 제1조제2항"
    mixed = body + "\n[시행일: 2027. 1. 1.] 제1조제1항, 제1조제3항"
    assert pt.unmatched_effective_lines(ok) == []
    assert [e["type"] for e in pt.parse_penalties(mixed, TODAY, known)] == ["unparsed"]
    assert all("제1조제3항" in text for text in pt.article_units(mixed).values())


# ---------------------------------------------------------------- 리뷰 10차 N1~N6
def merged_table(rows, header=("위반행위", "근거 법조문", "세부내용", "1차 위반(만원)", "2차 위반", "3차 위반")):
    cells = [{"row": 0, "column": c, "text": t} for c, t in enumerate(header)]
    for r, columns in enumerate(rows, start=1):
        for c, value in enumerate(columns):
            span = 1
            if isinstance(value, tuple):
                value, span = value
            if value is not None:
                cells.append({"row": r, "column": c, "text": value, "row_span": span})
    return [{"kind": "table", "cells": cells}]


def row_hashes(blocks):
    units = penalty.review_units("L", [], [{"article_number": "별표1", "metadata": {"document_blocks": blocks}}], {"3", "14", "17", "175"})
    return {u["row"]: u["hash"] for u in units if u.get("row") is not None and u["row"] < 100000}


def test_n1_cells_merged_from_above_are_part_of_every_row_it_covers():
    def blocks(amount):
        return merged_table([["가. 법 제3조를 위반한 경우", "법 제175조제5항제1호", "1) 갑", (amount, 2), ("200", 2), ("300", 2)],
                             [None, None, "2) 을", None, None, None]])
    one, two = row_hashes(blocks("100")), row_hashes(blocks("150"))
    assert one[1] != two[1] and one[2] != two[2]                                  # 둘째 행 해시도 합쳐진 금액 칸 때문에 바뀐다
    def vio(text):
        return merged_table([[("1) " + text, 2), ("법 제175조제5항제1호", 2), "가) 갑", "100", "200", "300"], [None, None, "나) 을", "100", "200", "300"]])
    a, b = row_hashes(vio("법 제14조를 위반한 경우")), row_hashes(vio("법 제17조를 위반한 경우"))
    assert a[1] != b[1] and a[2] != b[2]


def test_n1_merged_cells_in_the_six_laws_have_the_same_value_as_the_inherited_group_text_and_basis():
    law, articles, annexes, known = six(SAN)
    rows = {u["row"]: u["text"] for u in penalty.review_units(law["law_id"], articles, annexes, known) if u.get("row") is not None and u["row"] < 100000}
    assert pr.load().check(law["law_id"], "annex:별표35:row:6", rows[6]) is not None


def test_n2_only_future_lines_pointing_at_this_article_are_checked():
    content = "제107조(벌칙)\n① 제5조를 위반한 자는 3년 이하의 징역에 처한다.\n[시행일: 2020. 1. 1.] 제36조제2항, 제107조제1항"
    assert [e["type"] for e in pt.parse_penalties(content, TODAY, {"5", "36", "107"})] == ["형벌"]
    future_missing = content.replace("2020. 1. 1.", "2027. 1. 1.").replace("제107조제1항", "제107조제3항")
    assert [e["type"] for e in pt.parse_penalties(future_missing, TODAY, {"5", "36", "107"})] == ["unparsed"]
    past_missing = content.replace("제107조제1항", "제107조제3항")
    assert [e["type"] for e in pt.parse_penalties(past_missing, TODAY, {"5", "36", "107"})] == ["형벌"]            # 이미 시행된 줄은 버린다


def test_n3_parenthesis_between_the_article_and_its_paragraph_is_unreadable():
    with pytest.raises(pt.Unreadable):
        pt.read_sentence("제7조(제8조에서 준용하는 경우를 포함한다)제2항을 위반한 자", {"7", "8"})
    edges = pt.parse_penalties("제1조(벌칙) 제7조(제8조에서 준용하는 경우를 포함한다)제2항을 위반한 자는 5년 이하의 징역에 처한다.", TODAY, {"1", "7", "8"})
    assert [e["type"] for e in edges] == ["unparsed"]
    assert [x["paragraph"] for _r, x in pt.read_sentence("제55조제1항(제9조에서 준용하는 경우를 포함한다)ㆍ제2항을 위반한 자", {"55"})] == [1, 2]


def test_n4_not_so_proviso_makes_a_paragraph_without_items_unparsed():
    content = "제1조(벌칙) ① 제7조를 위반한 자는 5년 이하의 징역에 처한다. 다만, 과실인 경우에는 그러하지 아니하다."
    assert [e["type"] for e in pt.parse_penalties(content, TODAY, {"1", "7"})] == ["unparsed"]
    assert [e["type"] for e in pt.parse_penalties(content.split(" 다만")[0], TODAY, {"1", "7"})] == ["형벌"]


def test_n5_csv_preview_includes_a_law_held_because_its_penalty_articles_disappeared():
    db = make_db()
    penalty.run_penalty_sync(db, apply=True, reviewed=pr.ACCEPT_ALL)
    for row in db["law"].docs:
        if (row.get("metadata") or {}).get("law_id") == "001872" and row.get("article_number") in {"109", "110", "116"}:
            row["article_title"] = "제" + row["article_number"] + "조(정의)"
    summary = penalty.run_penalty_sync(db, apply=False, preview=True, reviewed=pr.ACCEPT_ALL)
    assert summary.failed_targets == [] and summary.held_targets == ["relation:penalty:law:001872"]
    rows = penalty.csv_rows(summary.previews[0])
    assert rows[0][0] == "근로기준법" and rows[0][1] == "보류" and "조문이 없어" in rows[0][-1]


def test_n6_listed_annex_effective_entry_without_an_effective_text_now_holds_back_dated_rows():
    law, articles, annexes, known = six("근로기준법")
    laws = copy.deepcopy(pr.load().laws)
    entries = laws[law["law_id"]]["units"]
    dated = next(e for e in entries if e["unit"].startswith("annex:별표7:row:"))
    dated["effective"] = "2030-01-01"
    entries.append({"unit": "annex:별표7:effective", "label": "별표7 시행일 글", "hash": "sha256:" + "1" * 64})
    reviewed = pr.Reviewed(laws)
    found = penalty.unreviewed_units(law["law_id"], articles, annexes, known, reviewed)
    assert [n["id"] for n in found] == [dated["unit"]]                                   # 시행일이 적힌 줄이 검수 전으로 본다
    edges = penalty.annex_edges(law["law_id"], "D", annexes[0], known, "2031-01-01", reviewed)[0]
    row = int(dated["unit"].rsplit(":", 1)[1])
    assert all(e["type"] == "unparsed" for e in edges if e["from"].get("row") == row)
    units = penalty.review_units(law["law_id"], articles, annexes, known)
    rows = rv.export_rows(units, entries)
    assert any(r["상태"] == rv.STALE and r["단위"] == "annex:별표7:effective" for r in rows)
    assert next(r for r in rows if r["단위"] == dated["unit"])["상태"] == rv.UNREVIEWED
    file = rv.export_rows(units, entries)
    for r in file:
        if r["단위"] == dated["unit"] or r["상태"] == rv.STALE:
            r["결정"] = rv.ACCEPT if r["상태"] != rv.STALE else rv.DELETE
    kept, errors = rv.decide(units, entries, file)
    assert errors == [] and not any(e["unit"] == "annex:별표7:effective" for e in kept)
    only_row = rv.export_rows(units, entries)
    for r in only_row:
        if r["단위"] == dated["unit"]:
            r["결정"] = rv.ACCEPT
    refused, errors = rv.decide(units, entries, only_row)
    assert refused is None and "삭제" in errors[0]


# ---------------------------------------------------------------- 리뷰 11차
def test_p1_owner_outside_the_core_scope_is_found_and_an_unknown_id_is_a_failure():
    db = make_db()
    found = penalty.run_penalty_sync(db, apply=False, owner_ids=["999001"], reviewed=pr.ACCEPT_ALL)
    assert found.failed_targets == [] and found.counts["updated"] == 1 and found.previews[0]["owner"]["law_id"] == "999001"
    missing = penalty.run_penalty_sync(db, apply=False, owner_ids=["999001", "123456"], reviewed=pr.ACCEPT_ALL)
    assert missing.failed_targets == ["relation:penalty:law:123456"] and missing.counts["updated"] == 1


def test_p1_cli_returns_a_nonzero_code_for_an_unknown_owner(tmp_path, monkeypatch):
    import argparse
    from scripts.core.relations import cli
    monkeypatch.setattr(cli, "_db", lambda: make_db())
    args = argparse.Namespace(owner="123456", apply=False, scope="core", force=False, csv="")
    assert cli.cmd_sync_penalty(args) == 1


def test_p2_csv_and_apply_together_are_refused(tmp_path, monkeypatch, capsys):
    import argparse
    from scripts.core.relations import cli
    db = make_db()
    monkeypatch.setattr(cli, "_db", lambda: db)
    out = tmp_path / "x.csv"
    args = argparse.Namespace(owner="", apply=True, scope="core", force=False, csv=str(out))
    assert cli.cmd_sync_penalty(args) == 2 and not out.exists() and db["law_relation"].docs == []
    assert "함께 쓸 수 없습니다" in capsys.readouterr().err


def test_p3_effective_or_condition_on_an_unreviewed_row_without_a_decision_is_refused():
    law, _a, annexes, _k = six(SAN)
    inserted = insert_row(annexes[0]["metadata"]["document_blocks"], 33)
    units = san_units(inserted)[1]
    listed = listed_of(law)
    rows = rv.export_rows(units, listed)
    new = next(r for r in rows if r["상태"] == rv.UNREVIEWED)
    new["시행일"] = "2030-01-01"                                      # 결정 칸은 비워 둔다
    entries, errors = rv.decide(units, listed, rows)
    assert entries is None and "결정에 '검수'" in errors[0]
    rows = rv.export_rows(units, listed)
    next(r for r in rows if r["상태"] == rv.UNREVIEWED)["조건"] = "조건만"
    assert rv.decide(units, listed, rows)[0] is None
    stale_case = rv.export_rows(units, listed)
    assert rv.decide(units, listed, stale_case)[1] == []              # 적지 않으면 그대로 통과


# ---------------------------------------------------------------- 리뷰 12차
def test_q1_deleting_a_stale_entry_rewrites_the_source_once_and_then_is_unchanged():
    db = make_db()
    base = copy.deepcopy(pr.load().laws)
    with_stale = copy.deepcopy(base)
    with_stale["001872"]["units"].append({"unit": "article:999:1", "label": "옛 줄", "hash": "sha256:" + "2" * 64})
    old, new = pr.Reviewed(with_stale), pr.Reviewed(base)
    penalty.run_penalty_sync(db, apply=True, reviewed=old)
    stored = db["law_relation"].docs[0]
    assert stored["source"]["reviewed_hash"] == old.signature("001872")
    again = penalty.run_penalty_sync(db, apply=True, reviewed=new)                       # 연결은 같고 목록만 달라졌다
    assert again.counts["updated"] == 1 and again.counts["unchanged"] == 0
    assert db["law_relation"].docs[0]["source"]["reviewed_hash"] == new.signature("001872")
    third = penalty.run_penalty_sync(db, apply=True, reviewed=new)
    assert third.counts["unchanged"] == 1 and third.counts["updated"] == 0
