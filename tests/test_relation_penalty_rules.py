"""벌칙 파서 새 규칙(2026-12-22 벌칙 파서 규칙): 실제 6건 정답 대조 + 리뷰 1차 17건 예문.

예문은 모두 **합성 문장**이다(법제처 원문 아님). 실제 글 대조는 고정 자료(`penalty_core6_*_2026-12-22.json`)로만 하며 운영 DB에 닿지 않는다."""
import collections
import json
import os
import re

import pytest

from scripts.core.relations import penalty_text as pt


@pytest.fixture(autouse=True)
def accept_all_reviewed(monkeypatch):
    """검수 목록 시험은 `test_relation_penalty_review.py` 에서 한다. 여기서는 모든 글을 검수한 것으로 본다."""
    from scripts.core.relations import penalty_reviewed
    monkeypatch.setattr(penalty_reviewed, "load", lambda path=penalty_reviewed.PATH: penalty_reviewed.ACCEPT_ALL)

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")
TODAY = "2026-12-22"


def load(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as handle:
        return json.load(handle)


REAL = load("penalty_core6_real_2026-12-22.json")
TRUTH = load("penalty_core6_truth_2026-12-22.json")
CONDITIONS = {**TRUTH["conditions"], **TRUTH.get("annex_conditions", {})}


# ---------------------------------------------------------------- 정답 파일 읽기
def _art(text):
    m = re.match(r"^(\d+)(?:의(\d+))?$", text)
    return f"{int(m.group(1))}" + (f".{int(m.group(2))}" if m.group(2) else "")


def _truth_ref(text):
    condition = None
    m = re.search(r"\[(\w+)\]$", text)
    if m:
        condition, text = CONDITIONS[m.group(1)], text[:m.start()]
    part = None
    if "~" in text:
        text, part = text.split("~", 1)
    segs = text.split(":")
    item = None
    if len(segs) > 2:
        mm = re.match(r"^(\d+)(?:의(\d+))?$", segs[2])
        item = f"{int(mm.group(1))}.{int(mm.group(2))}" if mm.group(2) else int(mm.group(1))
    return _art(segs[0]), int(segs[1]) if len(segs) > 1 else None, item, part, condition


def _split_top(text):
    out, depth, cur = [], 0, ""
    for ch in text:
        depth += (ch == "[") - (ch == "]")
        if ch == "," and depth == 0:
            out.append(cur)
            cur = ""
        else:
            cur += ch
    return [o.strip() for o in out + [cur] if o.strip()]


def truth_links(value):
    """정답 한 칸 → ('L', {(관계, 조, 항, 호, 부분, 조건)}) / ('U'|'P'|'-', 빈 집합)."""
    if value[0] in "UP-":
        return value[0], set()
    links = set()
    for group in value.split(";"):
        group = group.strip()
        for ref in _split_top(group[2:]):
            links.add((group[0], *_truth_ref(ref)))
    return "L", links


def parsed_links(edges):
    return {(e["relation"][0].upper(), e["to"]["article"], e["to"]["paragraph"], e["to"]["item"], e["to"]["part"], e.get("condition"))
            for e in edges if e["type"] != "unparsed"}


def provision_key(origin):
    paragraph = "-" if origin["paragraph"] is None else str(origin["paragraph"])
    return paragraph + ("" if origin["item"] is None else "/" + str(origin["item"]).replace(".", "의"))


def article_report():
    """법·조·항호별 파서 결과와 정답의 차이: (틀린 것, 정답은 연결인데 unparsed 인 것, 맞은 것 수)."""
    wrong, more_unparsed, matched = [], [], 0
    for law in REAL["laws"]:
        known = set(law["known_articles"])
        for article in law["articles"]:
            number = article["article_number"]
            expected = TRUTH["articles"][law["name"]].get(number, {})
            by = collections.defaultdict(list)
            for edge in pt.parse_penalties(article["content"], TODAY, known):
                by[provision_key(edge["from"])].append(edge)
            for key in set(by) | set(expected):
                got = by.get(key, [])
                if key not in expected:
                    wrong.append((law["name"], number, key, "정답에 없는 항·호"))
                    continue
                kind, links = truth_links(expected[key])
                unparsed = [e for e in got if e["type"] == "unparsed"]
                if kind in ("-", "P"):
                    if got:
                        wrong.append((law["name"], number, key, "정답은 건너뜀인데 결과가 있음"))
                elif kind == "U":
                    if not unparsed or parsed_links(got):
                        wrong.append((law["name"], number, key, "정답은 연결 안 함"))
                elif unparsed:
                    more_unparsed.append((law["name"], number, key, unparsed[0]["reason"]))
                    if parsed_links(got):
                        wrong.append((law["name"], number, key, "unparsed 와 연결이 섞임"))
                elif parsed_links(got) != links:
                    wrong.append((law["name"], number, key, "연결이 다름"))
                else:
                    matched += 1
    return wrong, more_unparsed, matched


def test_articles_never_disagree_with_the_hand_written_answers():
    wrong, more_unparsed, matched = article_report()
    assert wrong == []                       # 틀린 연결 0 (unparsed 가 더 많은 것은 허용)
    assert matched >= 100 and len(more_unparsed) <= 15


def test_fine_annexes_never_disagree_with_the_hand_written_answers():
    subs = "abcdefgh"
    checked = 0
    for law in REAL["laws"]:
        known = set(law["known_articles"])
        for annex in law.get("annexes", []):
            blocks = (annex.get("metadata") or {}).get("document_blocks") or annex.get("document_blocks") or []
            rows = {}
            for r in pt.parse_fine_schedule(blocks)["rows"]:
                table, row = divmod(r["row"], 1000)
                rows[str(table), f"{row}" + (f".{subs[r['sub']]}" if r["sub"] is not None else "")] = r
            for table, expected in TRUTH["annexes"].get(law["name"], {}).items():
                if not table.isdigit():
                    continue
                for key, value in expected.items():
                    ranged = re.match(r"^(\d+)-(\d+)$", key)
                    for k in ([str(x) for x in range(int(ranged.group(1)), int(ranged.group(2)) + 1)] if ranged else [key]):
                        row = rows.get((table, k))
                        if row is None:
                            continue                         # 금액 칸이 없는 묶음 줄
                        kind, links = truth_links(value)
                        got = None if row["refs"] is None or row["basis"] is None else {
                            (rel[0].upper(), x["article"], x["paragraph"], x["item"], x["part"], x.get("condition")) for rel, x in row["refs"]}
                        if kind == "L" and got is not None:
                            assert got == links, (law["name"], table, k)
                            checked += 1
                        elif kind == "P":
                            continue                         # 시행 전 행: 검수 목록의 effective 가 막는다(G4, 아래 G5 시험)
                        elif kind != "L":
                            assert got is None, (law["name"], table, k)


# ---------------------------------------------------------------- 문장 모양 M1~M3
def read(text, **kw):
    return [(rel, ref["article"], ref["paragraph"], ref["item"], ref["part"], ref.get("condition")) for rel, ref in pt.read_sentence(text, **kw)]


def test_m1_violation_and_m2_two_violations_and_m3_basis():
    assert read("제5조제1항을 위반하여 신고를 하지 아니한 자") == [("violation", "5", 1, None, None, None)]
    assert read("제5조제1항 전단을 위반하여 신고를 하거나 같은 항 후단을 위반하여 보고한 자") == [
        ("violation", "5", 1, None, "전단", None), ("violation", "5", 1, None, "후단", None)]
    assert read("제5조에 따른 명령을 이행하지 아니한 자") == [("basis", "5", None, None, None, None)]


@pytest.mark.parametrize("text", [
    "제5조에 따른 신고를 하지 아니하거나 제6조에 따라 지정받은 자",                 # M3 뒷글에 조문 번호
    "제10조에 따라 지정받은 자가 제12조를 위반한 경우",                              # 자격 설명이 앞에
    "제10조를 위반하여 제11조에 따른 보고를 하지 아니하거나 거부한 자",             # M1 뒷글에 거나 + 조문 번호
    "제5장을 위반한 자",                                                            # 장
    "제5조제1호부터 제3호까지를 위반한 자",                                         # 호 범위
    "제5조의 규정에 의하여 신고한 자",                                              # 대상 뒤가 위반·따른 모양이 아님
])
def test_other_shapes_are_unreadable(text):
    with pytest.raises(pt.Unreadable):
        pt.read_sentence(text)


# ---------------------------------------------------------------- 리뷰 1차 17건 (합성 문장)
def fine(text, known=None, today=TODAY):
    return pt.parse_penalties(text, today, known)


def table(rows, header=("위반행위", "근거 법조문", "세부내용", "1차 위반(만원)", "2차 위반", "3차 위반")):
    cells = [{"row": 0, "column": c, "text": t} for c, t in enumerate(header)]
    for r, columns in enumerate(rows, start=1):
        for c, value in enumerate(columns):
            span = 1
            if isinstance(value, tuple):
                value, span = value
            if value is not None:
                cells.append({"row": r, "column": c, "text": value, "row_span": span})
    return [{"kind": "table", "cells": cells}]


def lines(blocks):
    return [(r["row"] % 1000, r["basis"] and r["basis"]["article"], r["refs"] and [(rel, x["article"], x["paragraph"], x["part"]) for rel, x in r["refs"]],
             r["amounts"], r["unit"]) for r in pt.parse_fine_schedule(blocks)["rows"]]


def test_01_merged_violation_cell_keeps_each_row_with_its_own_amounts():
    rows = lines(table([[("가. 법 제15조제1항을 위반한 경우", 2), ("법 제175조제5항제1호", 2), "1) 갑", "500", "500", "500"],
                        [None, None, "2) 을", "300", "400", "500"]]))
    assert [r[3] for r in rows] == [["500", "500", "500"], ["300", "400", "500"]]
    assert all(r[2] == [("violation", "15", 1, None)] for r in rows)


def test_02_group_heads_beyond_ha_are_recognised():
    rows = lines(table([["퍼. 법 제50조를 위반한 경우", "법 제160조제1항", "", "", "", ""],
                        ["허. 법 제60조를 위반한 경우", "법 제161조제1항", "", "", "", ""],
                        ["1) 가", "", "", "10", "20", "30"], ["2) 나", "", "", "40", "50", "60"]]))
    assert [(r[1], r[2][0][1]) for r in rows] == [("161", "60"), ("161", "60")]


def test_03_move_notes_are_not_read_as_targets():
    edges = fine("제9조(과태료)\n① 다음 각 호의 어느 하나에 해당하는 자에게는 500만원 이하의 과태료를 부과한다.\n"
                 "1. 제25조에 따른 보고를 하지 아니한 자\n[제30조에서 이동, 종전 제31조는 제33조로 이동 <2008. 3. 21.>]")
    assert [(e["relation"], e["to"]["article"]) for e in edges] == [("basis", "25")]


def test_04_annex_reference_runs_are_read_whole():
    def one(violation):
        return read(violation, allow_law=True)
    assert one("법 제10조제1항ㆍ제2항을 위반한 경우") == [("violation", "10", 1, None, None, None), ("violation", "10", 2, None, None, None)]
    assert read("법 제10조제1항 또는 제3항에 따른 명령을 이행하지 아니한 경우", allow_law=True) == [
        ("basis", "10", 1, None, None, None), ("basis", "10", 3, None, None, None)]
    assert one("법 제53조제4항 단서를 위반한 경우") == [("violation", "53", 4, None, "단서", None)]
    assert [x[1] for x in read("법 제5조부터 제7조까지를 위반한 경우", known={"5", "6", "7"}, allow_law=True)] == ["5", "6", "7"]


@pytest.mark.parametrize("text,sanction", [
    ("1억5천만원 이하의 과태료", "1억5천만원 이하의 과태료"), ("1천500만원 이하의 과태료", "1천500만원 이하의 과태료")])
def test_05_compound_amounts_are_whole(text, sanction):
    [edge] = fine(f"제3조를 위반한 자에게는 {text}를 부과한다.")
    assert edge["sanction"] == sanction


def test_06_second_violation_after_hageona_is_read_or_unparsed():
    [edge] = fine("제5조제1항을 위반하여 신고를 하지 아니하거나 제6조에 따른 자료를 제출하지 아니한 자는 1년 이하의 징역에 처한다.")
    assert edge["type"] == "unparsed"            # 거나 + 조문 번호 → 일부만 연결하지 않는다


def test_07_qualifier_article_is_not_a_target():
    [edge] = fine("제10조에 따라 지정받은 자가 제12조를 위반한 경우에는 1년 이하의 징역에 처한다.")
    assert edge["type"] == "unparsed"


def test_08_head_article_with_items_makes_all_items_unparsed():
    edges = fine("제9조(벌칙)\n① 제5조를 위반하여 다음 각 호의 어느 하나에 해당하는 행위를 한 자는 1년 이하의 징역에 처한다.\n1. 거짓 광고\n2. 제7조에 따른 서류의 위조")
    assert [e["type"] for e in edges] == ["unparsed", "unparsed"]


def test_09_range_covers_branch_articles_of_the_current_law():
    known = {"43", "43.2", "44", "44.2", "45", "46"}
    refs = pt.parse_targets("제43조부터 제45조까지", known)
    assert [r["article"] for r in refs] == ["43", "43.2", "44", "44.2", "45"]


def test_10_pending_effective_date_is_reported():
    edges, earliest = pt.parse_penalties_dated("제9조(벌칙)\n① 제3조를 위반한 자는 1년 이하의 징역에 처한다.\n[시행일: 2027. 1. 1.] 제9조제1항", TODAY)
    assert earliest == "2027-01-01" and edges == []


def test_12_sub_row_own_basis_and_article_come_first():
    rows = lines(table([["가. 법 제13조에 따른 요구를 이행하지 않은 경우", "법 제116조제2항제1호", "", "", "", ""],
                        ["1) 법 제14조를 위반한 경우", "법 제116조제1항제2호", "", "1", "2", "3"]]))
    assert rows == [(2, "116", [("violation", "14", None, None)], ["1", "2", "3"], "만원")]


def test_13_unit_comes_only_from_a_confirmed_source():
    cheon = lines(table([["가. 법 제3조를 위반한 경우", "법 제9조제1항", "", "500", "600", "700"]], ("위반행위", "근거 법조문", "세부내용", "1차(천원)", "2차", "3차")))
    assert cheon[0][3:] == (["500", "600", "700"], "천원")
    none = lines(table([["가. 법 제3조를 위반한 경우", "법 제9조제1항", "", "500", "600", "700"]], ("위반행위", "근거 법조문", "세부내용", "1차", "2차", "3차")))
    assert none[0][3:] == (None, None)


def test_14_offence_side_period_is_not_a_sanction():
    [edge] = fine("제9조(벌칙)\n3개월 이상 제3조를 위반한 자는 2년 이하의 징역에 처한다.")
    assert edge["type"] == "unparsed"                       # 숫자가 형량 앞에 남으면 unparsed
    [edge] = fine("제9조(벌칙)\n제3조를 위반하여 3개월 이상의 요양이 필요한 부상을 입힌 자는 2년 이하의 징역에 처한다.")
    assert edge["type"] == "형벌" and edge["sanction"] == "2년 이하의 징역"


def test_15_life_imprisonment_stays_in_the_sanction():
    [edge] = fine("제9조(벌칙)\n제3조를 위반하여 사람을 사망에 이르게 한 자는 무기 또는 5년 이상의 징역에 처한다.")
    assert edge["sanction"] == "무기 또는 5년 이상의 징역"


def test_parser_version_is_raised():
    assert pt.PENALTY_PARSER_VERSION == 3        # 10·11·16·17번(저장·동기화)은 test_relation_penalty.py 의 S1~S4 시험이 맡는다


# ---------------------------------------------------------------- 리드 보탬: 합친 칸 하위 행은 세부내용의 자기 조문이 먼저(합성 문장)
def merged(group_cell, details):
    """합친 위반행위·근거 칸 아래 세부내용 행들. details = [(세부내용, 금액 or None)]."""
    count = len(details)
    rows = []
    for i, (detail, amount) in enumerate(details):
        rows.append([(group_cell, count) if i == 0 else None, ("법 제175조제4항제3호", count) if i == 0 else None, detail,
                     *([amount, amount, amount] if amount else ["", "", ""])])
    return table(rows)


def test_merged_sub_row_uses_its_own_article_not_the_whole_group():
    rows = lines(merged("저. 법 제42조제1항ㆍ제5항ㆍ제6항을 위반하여 서류를 내지 않은 경우",
                        [("1) 법 제42조제1항을 위반하여 제출하지 않은 경우", None), ("2) 법 제42조제5항을 위반하여 갖추어 두지 않은 경우", "300"),
                         ("3) 법 제42조제6항을 위반하여 변경하지 않은 경우", None), ("가) 변경하지 않은 경우", "1000")]))
    assert [(r[2], r[3]) for r in rows] == [([("violation", "42", 5, None)], ["300", "300", "300"]),
                                            (None, ["1000", "1000", "1000"])]      # R18: 가)(3단)는 묶음을 바꾸지 않고 읽지 않는다


def test_sub_row_with_front_back_part_keeps_the_part_and_a_row_citing_a_non_law_article_is_unparsed():
    rows = lines(merged("모. 법 제49조제1항에 따른 명령을 위반하여 계획을 시행하지 않은 경우",
                        [("1) 법 제49조제1항 전단에 따라 계획을 수립ㆍ시행하지 않은 경우", "500"), ("2) 제37조를 위반하여 회의를 개최하지 않은 경우", "50")]))
    assert rows[0][2] == [("basis", "49", 1, "전단")] and rows[1][2] is None            # '법' 없는 제37조는 연결하지 않는다


def test_second_level_row_whose_own_article_is_not_a_sentence_is_unparsed():
    rows = lines(merged("저. 법 제42조를 위반한 경우", [("1) 법 제42조제1항을 위반한 경우", None), ("가) 법 제42조제1항제1호 또는 제2호에 해당하는 사업주", "300")]))
    assert rows[0][2] is None


def test_every_link_carries_the_text_of_its_clause():
    [edge] = fine("제9조(과태료)\n① 제3조를 위반한 자에게는 100만원 이하의 과태료를 부과한다.")
    assert edge["text"].startswith("제3조를 위반한 자")
    assert all("text" in r for r in pt.parse_fine_schedule(merged("가. 법 제3조를 위반한 경우", [("", "10")]))["rows"])


# ---------------------------------------------------------------- 리뷰 2차 R1~R10 (합성 문장)
def only(edges):
    return [e["type"] for e in edges]


@pytest.mark.parametrize("text", [
    "「근로기준법」 제36조를 위반한 자는 1년 이하의 징역에 처한다.",
    "근로기준법 제36조를 위반한 자는 1년 이하의 징역에 처한다.",
    "같은 법 제36조를 위반한 자는 1년 이하의 징역에 처한다.",
])
def test_r1_other_law_name_before_the_target_is_unparsed(text):
    assert only(fine(f"제9조(벌칙)\n{text}")) == ["unparsed"]
    assert only(fine("제9조(벌칙)\n이 법 제36조를 위반한 자는 1년 이하의 징역에 처한다.")) == ["형벌"]      # "이 법"은 예외


def test_r1_annex_decree_article_is_not_linked_to_the_act():
    [row] = pt.parse_fine_schedule(table([["가. 영 제5조를 위반한 경우", "법 제9조제1항", "", "1", "2", "3"]]))["rows"]
    assert row["refs"] is None
    [row] = pt.parse_fine_schedule(table([["가. 법 제5조를 위반한 경우", "법 제9조제1항", "", "1", "2", "3"]]))["rows"]
    assert row["refs"] is not None


@pytest.mark.parametrize("text", [
    "제5조를 위반한 자 및 제6조를 위반한 자는 1년 이하의 징역에 처한다.",
    "제5조를 위반하여 신고를 하지 아니한 자, 제6조를 위반하여 보고를 하지 아니한 자는 1년 이하의 징역에 처한다.",
])
def test_r2_a_second_violation_after_the_first_is_unparsed(text):
    assert only(fine(f"제9조(벌칙)\n{text}")) == ["unparsed"]


def test_r2_a_mok_inside_an_item_is_unparsed_and_modifier_articles_are_allowed():
    content = "제9조(벌칙)\n다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다.\n1. 제5조를 위반한 자\n가. 신고를 하지 아니한 경우\n나. 보고를 하지 아니한 경우"
    assert only(fine(content)) == ["unparsed"]
    [edge] = fine("제9조(벌칙)\n제5조를 위반하여 제6조에 따른 자료를 내지 아니한 자는 1년 이하의 징역에 처한다.")
    assert edge["type"] == "형벌" and edge["to"]["article"] == "5"                 # 꾸밈 "에 따른"은 허용


def test_r3_text_after_the_sanction_with_another_article_or_sanction_is_unparsed():
    assert only(fine("제9조(벌칙)\n제5조를 위반한 자는 1년 이하의 징역에 처한다. 다만, 제6조를 위반한 자는 3년 이하의 징역에 처한다.")) == ["unparsed"]
    head = "제9조(벌칙)\n① 다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다. 다만, 제3호는 3년 이하의 징역에 처한다.\n1. 제5조를 위반한 자"
    assert only(fine(head)) == ["unparsed"]
    ok = "제9조(벌칙)\n① 다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다. 이 경우 제3조는 적용하지 아니한다.\n1. 제5조를 위반한 자"
    assert only(fine(ok)) == ["형벌"]                       # 호가 있는 머리글은 다른 형량이 있을 때만


def test_r4_same_article_follows_the_open_article():
    refs = pt.parse_targets("제5조제1항, 제6조 및 같은 조 제2항")
    assert [(r["article"], r["paragraph"]) for r in refs] == [("5", 1), ("6", None), ("6", 2)]


@pytest.mark.parametrize("text", [
    "제10조에 따라 등록한 자가 보고를 하지 아니한 경우",
    "제10조에 따라 허가를 받은 자가 검사를 방해한 경우",
])
def test_r5_qualifier_after_ey_ttareun_is_unparsed(text):
    with pytest.raises(pt.Unreadable):
        pt.read_sentence(text)
    assert read("제10조에 따른 명령을 이행하지 아니한 자") == [("basis", "10", None, None, None, None)]           # 문장 끝의 "…한 자"는 해당 없음


@pytest.mark.parametrize("line", [
    "[시행일 미지정] 제9조제2호",
    "[시행일] 제55조제2항의 개정규정은 공포 후 1년이 지난 날부터 시행한다.",
])
def test_r6_unreadable_effective_date_text_makes_the_article_unparsed(line):
    assert only(fine(f"제9조(벌칙)\n① 제3조를 위반한 자는 1년 이하의 징역에 처한다.\n{line}")) == ["unparsed"]


def test_r6_effective_date_at_the_end_of_an_item_line_is_unparsed():
    content = "제9조(벌칙)\n① 다음 각 호의 어느 하나에 해당하는 자는 1년 이하의 징역에 처한다.\n1. 제3조를 위반한 자 [시행일: 2027. 1. 1.]"
    assert only(fine(content)) == ["unparsed"]


def test_r7_ratio_or_a_previous_sanction_fragment_before_the_sanction_is_unparsed():
    assert only(fine("제9조(벌칙)\n제3조를 위반하여 이익을 얻은 자는 이익의 5배 이하의 벌금 또는 1억원 이하의 벌금에 처한다.")) == ["unparsed"]
    assert only(fine("제9조(벌칙)\n제3조를 위반한 자는 이익의 100분의 50 이하의 벌금에 처한다.")) == ["unparsed"]


def test_r8_annex_ranges_expand_with_the_current_article_list():
    known = {"43", "43.2", "44", "44.2", "45"}
    [row] = pt.parse_fine_schedule(table([["가. 법 제43조부터 제45조까지를 위반한 경우", "법 제9조제1항", "", "1", "2", "3"]]), known)["rows"]
    assert [ref["article"] for _, ref in row["refs"]] == ["43", "43.2", "44", "44.2", "45"]


def test_r9_a_data_row_that_mentions_1cha_or_geumaek_is_not_a_header():
    [first] = pt.parse_fine_schedule(table([["가. 법 제5조에 따른 1차 시정명령을 이행하지 않은 경우", "법 제9조제1항", "", "10", "20", "30"]]))["rows"]
    assert first["amounts"] == ["10", "20", "30"] and first["refs"] == [("basis", {"article": "5", "paragraph": None, "item": None, "part": None})]
    single = [{"kind": "table", "cells": [{"row": 0, "column": 0, "text": "위반행위"}, {"row": 0, "column": 1, "text": "근거 법조문"},
                                          {"row": 0, "column": 2, "text": "과태료 금액(만원)"},
                                          {"row": 1, "column": 0, "text": "가. 법 제5조를 위반하여 금액을 적지 않은 경우"}, {"row": 1, "column": 1, "text": "법 제9조제1항"},
                                          {"row": 1, "column": 2, "text": "100"}]}]
    [row] = pt.parse_fine_schedule(single)["rows"]
    assert row["amount_text"] == ["100"] and row["refs"] is not None


def test_r10_sub_row_whose_own_article_cannot_be_read_is_unparsed_not_the_group():
    rows = pt.parse_fine_schedule(merged("저. 법 제42조를 위반한 경우", [("1) 법 제42조제5항에서 정한 서류를 갖추어 두지 않은 경우", "300")]))["rows"]
    assert rows[0]["refs"] is None


# ---------------------------------------------------------------- 리뷰 3차: 셈 검사 C1~C5, R15~R19 (합성 문장)
def test_c2_sanction_end_includes_hago_hamyeo_and_hal_su_itda():
    one = "제9조(벌칙)\n제5조를 위반한 자는 3년 이하의 징역에 처하고, 제6조를 위반한 자는 1천만원 이하의 벌금에 처한다."
    assert only(fine(one)) == ["unparsed"]
    two = "제9조(벌칙)\n제5조를 위반한 자는 3년 이하의 징역에 처할 수 있다. 다만, 제6조를 위반한 자는 5년 이하의 징역에 처한다."
    assert only(fine(two)) == ["unparsed"]
    three = "제9조(벌칙)\n① 다음 각 호의 어느 하나에 해당하는 자는 3년 이하의 징역에 처하고, 제2호의 경우에는 5천만원 이하의 벌금에 처한다.\n1. 제5조를 위반한 자\n2. 제6조를 위반한 자"
    assert only(fine(three)) == ["unparsed", "unparsed"]
    with pytest.raises(pt.Unreadable):
        pt.check_sanction_text("3년 이하의 징역에 처하고, 제6조를 위반한 자는 1천만원 이하의 벌금")
    assert only(fine("제9조(벌칙)\n제5조를 위반한 자는 3년 이하의 징역 또는 3천만원 이하의 벌금에 처한다.")) == ["형벌"]    # 한 끝 안의 "또는"은 하나


def test_c1_count_check_finds_an_article_number_nobody_read():
    pt.check_article_count("제5조를 위반한 자", [(0, 4)])
    with pytest.raises(pt.Unreadable):
        pt.check_article_count("제5조를 위반하여 제6조를 하지 아니한 자", [(0, 4)])
    pt.check_article_count("제5조를 위반한 자(제6조는 제외한다)", [(0, 4)])        # 괄호 안은 조건 글


def test_r15_what_follows_wibanhan_must_be_a_subject_word():
    for text in ("제5조를 위반한 사실을 신고한 근로자에게 불리한 처우를 한 자는 1년 이하의 징역에 처한다.",
                 "제5조를 위반한 자를 은닉한 자는 1년 이하의 징역에 처한다."):
        assert only(fine(f"제9조(벌칙)\n{text}")) == ["unparsed"]
    assert only(fine("제9조(벌칙)\n제5조를 위반한 자는 1년 이하의 징역에 처한다.")) == ["형벌"]


def test_r16_a_partly_effective_line_leaves_the_clause_unparsed_not_skipped():
    for line in ("[시행일: 2027. 1. 1.] 제116조제1항(제6조에 관한 부분으로 한정한다)", "[시행일: 2027. 1. 1.] 제116조제1항 단서"):
        edges, earliest = pt.parse_penalties_dated(f"제116조(과태료)\n① 제5조, 제6조를 위반한 자에게는 500만원 이하의 과태료를 부과한다.\n{line}", TODAY)
        assert [e["type"] for e in edges] == ["unparsed"] and earliest == "2027-01-01"


def amount_table(header, rows):
    cells = [{"row": 0, "column": c, "text": t} for c, t in enumerate(header)]
    for r, columns in enumerate(rows, start=1):
        cells += [{"row": r, "column": c, "text": t} for c, t in enumerate(columns)]
    return [{"kind": "table", "cells": cells}]


def test_c4_every_cell_under_the_amount_header_is_kept_and_the_unit_stays():
    two = pt.parse_fine_schedule(amount_table(["위반행위", "근거 법조문", "1차 위반(만원)", "2차 이상 위반"], [["가. 법 제5조를 위반한 경우", "법 제9조제1항", "100", "200"]]))["rows"][0]
    assert (two["amount_text"], two["amounts"], two["unit"]) == (["100", "200"], None, "만원")
    four = pt.parse_fine_schedule(amount_table(["위반행위", "근거 법조문", "1차", "2차", "3차", "4차 이상"], [["가. 법 제5조를 위반한 경우", "법 제9조제1항", "1", "2", "3", "4"]]))["rows"][0]
    assert four["amount_text"] == ["1", "2", "3", "4"] and four["amounts"] is None
    times = pt.parse_fine_schedule(amount_table(["위반행위", "근거 법조문", "1회", "2회", "3회 이상"], [["가. 법 제5조를 위반한 경우", "법 제9조제1항", "1", "2", "3"]]))["rows"][0]
    assert times["amount_text"] == ["1", "2", "3"] and times["amounts"] is None
    single = pt.parse_fine_schedule(amount_table(["위반행위", "근거 법조문", "과태료 금액(만원)"], [["가. 법 제5조를 위반한 경우", "법 제9조제1항", "100"]]))["rows"][0]
    assert (single["amount_text"], single["amounts"], single["unit"]) == (["100"], None, "만원")


def test_c4_real_asbestos_rows_keep_unit_man_won_without_amounts():
    law = next(l for l in REAL["laws"] if l["name"].startswith("산업"))
    annex = law["annexes"][0]
    result = pt.parse_fine_schedule(annex.get("document_blocks") or annex["metadata"]["document_blocks"], set(law["known_articles"]))
    rows = {r["row"] % 1000: r for r in result["rows"]}
    for number in (138, 139, 140):
        assert rows[number]["amounts"] is None and rows[number]["unit"] == "만원" and len(rows[number]["amount_text"]) == 3


def test_r19_packed_amount_cell_is_read_in_linear_time():
    import time
    for count in (12, 200):
        heads = "\n".join(f"가의{i}. 법 제{i}조를 위반한 경우" for i in range(1, count + 1))
        basis = " ".join("법 제9조제1항" for _ in range(count))
        amounts = "\n".join("100" for _ in range(count))
        started = time.monotonic()
        result = pt.parse_fine_schedule(amount_table(["위반행위", "근거 법조문", "과태료 금액(만원)"], [[heads, basis, amounts]]))
        assert time.monotonic() - started < 1 and len(result["rows"]) == count and result["rows"][0]["amount_text"] == ["100"]


def test_r17_annex_article_without_beop_is_unparsed_at_every_level():
    [row] = pt.parse_fine_schedule(table([["가. 제10조를 위반하여 보고하지 않은 경우", "법 제9조제1항", "", "1", "2", "3"]]))["rows"]
    assert row["refs"] is None
    [row] = pt.parse_fine_schedule(table([["가. 법 제5조를 위반한 경우", "법 제9조제1항", "", "1", "2", "3"]]))["rows"]
    assert row["refs"] is not None


def test_r18_third_level_row_is_unparsed_and_does_not_change_the_group():
    rows = pt.parse_fine_schedule(merged("가. 법 제5조를 위반한 경우", [("1) 제출하지 않은 경우", "10"), ("가) 법 제7조를 위반한 경우", "20"), ("2) 신고하지 않은 경우", "30")]))["rows"]
    assert [r["refs"] and r["refs"][0][1]["article"] for r in rows] == ["5", None, "5"]
    assert "3단" in rows[1]["reason"]


def test_c3_empty_amount_row_without_children_is_unread_and_heads_are_counted():
    result = pt.parse_fine_schedule(table([["가. 법 제5조를 위반한 경우", "법 제9조제1항", "", "", "", ""],
                                           ["나. 법 제6조를 위반한 경우", "법 제9조제2항", "", "1", "2", "3"]]))
    assert [u["reason"] for u in result["unread"]] == ["금액 칸이 비어 있음"] and len(result["rows"]) == 1 and result["heads"] == 0
    withkids = pt.parse_fine_schedule(table([["가. 법 제5조를 위반한 경우", "법 제9조제1항", "", "", "", ""], ["1) 갑", "", "", "1", "2", "3"]]))
    assert withkids["heads"] == 1 and withkids["unread"] == [] and len(withkids["rows"]) == 1
    assert pt.count_rows({"all": [1, 2], "row": [1], "unread": [], "head": [], "deleted": []}) is not None
    assert pt.count_rows({"all": [1, 2], "row": [1], "unread": [2], "head": [], "deleted": []}) is None


def test_c1_to_c4_hold_for_every_real_clause_and_table():
    for law in REAL["laws"]:
        known = set(law["known_articles"])
        for article in law["articles"]:
            for edge in pt.parse_penalties(article["content"], TODAY, known):
                if edge["type"] != "unparsed":
                    pt.check_sanction_text(edge["sanction"])                         # C2
                    assert not pt._ARTICLE_MENTION.search(edge["sanction"])
                    sentence = " ".join(edge["text"].split())
        for annex in law.get("annexes", []):
            result = pt.parse_fine_schedule(annex.get("document_blocks") or (annex.get("metadata") or {}).get("document_blocks") or [], known)
            assert not [u for u in result["unread"] if "셈이 맞지 않음" in u["reason"]]                     # C3
            assert len({len(r["amount_text"]) for r in result["rows"]}) <= 1                                 # C4: 한 표의 금액 칸 수는 같다


# ---------------------------------------------------------------- C5·R20 (저장)
def test_c5_title_is_compared_without_spaces_and_skipped_annexes_are_reported():
    from scripts.core.relations import penalty
    yes = {"article_number": "별표7", "article_title": "[별표 7] 과태료의 부과 기준(제60조 관련)", "content": ""}
    no = {"article_number": "별표8", "article_title": "[별표 8] 과태료 산정표", "content": ""}
    assert penalty.is_fine_annex(yes) and not penalty.is_fine_annex(no)
    assert penalty.fine_annex_skipped(yes) is None and "부과기준" in penalty.fine_annex_skipped(no)
