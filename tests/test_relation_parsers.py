import json
import os

import pytest

from scripts.core.relations import delegation, hierarchy
from scripts.core.relations.delegation import ShapeError
from scripts.core.relations.name_resolver import NameResolver

FIX = os.path.join(os.path.dirname(__file__), "fixtures", "relation")


def load(name):
    with open(os.path.join(FIX, f"{name}_001872.json"), encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture
def resolver():
    r = NameResolver()
    for law_id, name in (("001872", "근로기준법"), ("003058", "근로기준법 시행령"), ("006859", "근로기준법 시행규칙"),
                         ("009883", "근로자퇴직급여 보장법"), ("232203", "노동위원회법"), ("003057", "근로감독관규정")):
        r.add_law(law_id, name)
    return r


def wrap(items):
    return {"lsDelegated": {"법령": {"위임조문정보": items}}}


def test_parse_delegated_real_sample(resolver):
    edges, unresolved, skipped = delegation.parse_delegated(load("lsDelegated"), resolver, {"2100000091949": "44735"})
    by_type = {t: [e for e in edges if e["type"] == t] for t in {e["type"] for e in edges}}
    assert {"시행령", "시행규칙", "위임행정규칙", "위임규정", "인용"} >= set(by_type)
    assert len(by_type["시행령"]) >= 40 and len(by_type["시행규칙"]) == 4
    # 제17조 항·호 단위 위임: 법 제11조제2항 → 시행령 제7조, 제11조제3항 → 제7조의2
    pairs = {(e["from"]["article"], e["from"]["paragraph"], e["to"]["key"]) for e in by_type["시행령"]}
    assert ("11", 2, "law:003058:7") in pairs and ("11", 3, "law:003058:7.2") in pairs
    # 제12조 "모든조문" → 조 없이 법령 전체
    assert any(e["from"]["article"] == "12" and e["to"]["article"] is None and e["to"]["key"] == "law:003058"
               for e in by_type["시행령"])
    # 옛 일련번호(190421)와 무관하게 이름으로 같은 시행령
    assert {e["to"]["law_id"] for e in by_type["시행령"]} == {"003058", "003057"}
    # 위임행정규칙은 일련번호 → 행정규칙ID(체계도 등록부)로 adrule 키
    assert by_type["위임행정규칙"][0]["to"]["key"] == "adrule:44735"
    # 위임규정은 키 없이 이름만(공공기관 취업규칙 등)
    assert all(e["to"]["key"] is None and e["to"]["name"] for e in by_type["위임규정"])
    assert unresolved == 0 and skipped.get("이름없는_인용", 0) > 0


def test_adrule_ids_filled_from_db_serials_and_unmapped_counted(resolver):
    edges, unresolved, _ = delegation.parse_delegated(load("lsDelegated"), resolver, {})
    rule = [e for e in edges if e["type"] == "위임행정규칙"][0]
    assert unresolved == 0 and rule["to"]["key"] is None and rule["to"]["serial"] == "2100000091949"
    assert delegation.pending_adrule_serials(edges) == ["2100000091949"]
    assert delegation.apply_adrule_ids(edges, {}) == 1                      # 못 찾으면 키 없이 남고 센다
    assert delegation.apply_adrule_ids(edges, {"2100000091949": "44735"}) == 0
    assert rule["to"]["key"] == "adrule:44735"


def test_citations_only_when_named(resolver):
    edges, _, skipped = delegation.parse_delegated(load("lsDelegated"), resolver)
    cites = [e for e in edges if e["type"] == "인용"]
    assert cites and all(e["line"] for e in cites)
    # 「노동위원회법」 → 법령ID 해석, 「근로자퇴직급여 보장법」 제12조 → 조 키
    assert any(e["to"]["key"] == "law:232203" for e in cites)
    assert any(e["to"]["key"] == "law:009883:12" and e["from"]["article"] == "43.2" for e in cites)
    # 범위 밖 법령은 lawname 키(정상), 이름 없는 인용은 저장하지 않고 센다
    assert any(e["to"]["key"].startswith("lawname:") for e in cites)
    assert skipped["이름없는_인용"] > 0


def test_object_and_array_mixing_and_parallel_arrays(resolver):
    one = {"위임정보": {"위임법령제목": "근로기준법 시행령", "위임구분": "시행령",
                    "위임법령조문정보": {"라인텍스트": "대통령령으로", "위임법령조문번호": "8", "조항호목": "제17조제1항제5호",
                                   "위임법령조문제목": "x"}}, "조정보": {"조문번호": "17"}}
    many = {"위임정보": [{"위임법령제목": "근로기준법 시행령", "위임구분": "시행령",
                     "위임법령조문정보": [{"라인텍스트": "a", "위임법령조문번호": "7", "위임법령조문가지번호": "2",
                                    "조항호목": "제11조제3항", "위임법령조문제목": "x"}]}], "조정보": {"조문번호": "11"}}
    edges, _, _ = delegation.parse_delegated(wrap([one, many]), resolver)
    by = {e["from"]["article"]: e for e in edges}
    assert by["17"]["from"] == {"article": "17", "paragraph": 1, "item": 5} and by["17"]["to"]["key"] == "law:003058:8"
    assert by["11"]["to"]["key"] == "law:003058:7.2"
    parallel = {"위임정보": {"위임법령제목": ["근로자퇴직급여 보장법", "형법"], "위임법령일련번호": ["1", "2"],
                         "위임구분": ["인용법령", "인용법령"],
                         "위임법령조문정보": [{"라인텍스트": "「근로자퇴직급여 보장법」 제12조", "위임법령조문번호": "12",
                                        "조항호목": "제43조의2제1항", "위임법령조문제목": "y"},
                                       {"라인텍스트": "「형법」 제329조", "위임법령조문번호": "329",
                                        "조항호목": "제43조의2제1항", "위임법령조문제목": "z"},
                                       {"라인텍스트": "제36조", "위임법령조문번호": "36",
                                        "조항호목": "제43조의2제1항", "위임법령조문제목": "w"}]},
                "조정보": {"조문번호": "43", "조문가지번호": "2"}}
    edges, _, skipped = delegation.parse_delegated(wrap([parallel]), resolver)
    assert {e["to"]["key"] for e in edges} == {"law:009883:12", "lawname:형법:329"}
    assert skipped == {"이름없는_인용": 1}


def test_skipped_shapes_are_counted_not_stored(resolver):
    nameless = {"위임정보": [{"위임법령조문정보": [{"라인텍스트": "영 제2조", "위임법령조문번호": "2", "조항호목": "제4조"},
                                         {"라인텍스트": "법 제2조", "위임법령조문번호": "0", "조항호목": "제4조"}]}],
                "조정보": {"조문번호": "4"}}
    local = {"위임정보": {"위임구분": "위임자치법규", "위임자치법규조문정보": [{"위임자치법규제목": "조례", "조항호목": ""},
                                                                {"위임자치법규제목": "조례2", "조항호목": ""}]},
             "조정보": {"조문번호": "4"}}
    edges, unresolved, skipped = delegation.parse_delegated(wrap([nameless, local]), resolver)
    assert edges == [] and unresolved == 0
    assert skipped == {"제목없는_조문정보": 2, "위임자치법규": 2}


def test_unknown_shapes_raise(resolver):
    with pytest.raises(ShapeError):
        delegation.parse_delegated({"x": "y"}, resolver)
    odd = {"위임정보": {"새칸": 1}, "조정보": {"조문번호": "1"}}
    with pytest.raises(ShapeError):
        delegation.parse_delegated(wrap([odd]), resolver)
    mixed = {"위임정보": {"위임법령제목": ["가", "나"], "위임구분": ["시행령", "인용법령"],
                      "위임법령조문정보": [{"라인텍스트": "x", "위임법령조문번호": "1", "조항호목": "제1조"}]},
             "조정보": {"조문번호": "1"}}
    with pytest.raises(ShapeError):
        delegation.parse_delegated(wrap([mixed]), resolver)


def test_merge_thdcmp_adds_only_missing_pairs_and_merges_via(resolver):
    base, _, _ = delegation.parse_delegated(load("lsDelegated"), resolver)
    merged, unresolved = delegation.merge_thdcmp(base, load("thdCmp"), "001872", resolver)
    assert unresolved == 0
    assert len(merged) >= len(base)
    both = [e for e in merged if e["via"] == ["lsDelegated", "thdCmp"]]
    only = [e for e in merged if e["via"] == ["thdCmp"]]
    assert both and all(e["from"]["paragraph"] is None for e in only)
    # 제26조 → 시행규칙 제4조(thdCmp 표본에 있는 짝)
    assert any(e["from"]["article"] == "26" and e["to"]["key"] == "law:006859:4" for e in merged)
    # 원본 간선 목록은 바뀌지 않는다
    assert all(e["via"] == ["lsDelegated"] for e in base)


def test_merge_thdcmp_empty_law_name_uses_field_name(resolver):
    data = {"X": {"위임조문삼단비교": {"법률조문": [
        {"조번호": "0010", "조가지번호": "00", "시행령조문": {"법령명": "", "조번호": "0003", "조가지번호": "03"}}]}}}
    merged, unresolved = delegation.merge_thdcmp([], data, "001872", resolver)
    assert unresolved == 0 and merged[0]["to"]["key"] == "law:003058:3.3" and merged[0]["type"] == "시행령"
    empty = NameResolver()
    assert delegation.merge_thdcmp([], data, "001872", empty) == ([], 0)    # 모법 이름도 모르면 건너뜀


def test_thdcmp_pairs_normalize_numbers():
    data = {"X": {"위임조문삼단비교": {"법률조문": [
        {"조번호": "0026", "조가지번호": "00", "시행규칙조문": {"법령명": "근로기준법 시행규칙", "조번호": "0004", "조가지번호": "02"}},
        {"조번호": "0001", "조가지번호": "00", "조내용": "제1장 총칙"}]}}}
    assert delegation.thdcmp_pairs(data) == [("26", {"법령명": "근로기준법 시행규칙", "조번호": "0004", "조가지번호": "02",
                                                    "_칸": "시행규칙조문"})]
    with pytest.raises(ShapeError):
        delegation.thdcmp_pairs({"X": {}})


def test_parse_hierarchy_real_sample():
    root, edges, reg = hierarchy.parse_hierarchy(load("lsStmd"))
    assert root == {"law_id": "001872", "name": "근로기준법", "mst": "285279"}
    by_node = {}
    for e in edges:
        by_node.setdefault(e["node"], []).append(e)
    assert by_node["law:003058"][0]["level"] == "시행령" and by_node["law:003058"][0]["parent"] == "law:001872"
    assert by_node["law:006859"][0]["parent"] == "law:003058"            # 시행령 아래 시행규칙
    assert by_node["law:006858"][0]["parent"] == "law:003057"            # 근로감독관규정 → 근로감독관증 규칙
    assert by_node["adrule:22064"][0]["rule_kind"] == "훈령"             # 객체 하나
    assert {e["parent"] for e in by_node["adrule:22131"]} == {"law:001872", "law:003058"}  # 여러 체계도에 걸친 예규
    assert reg["adrule_ids"]["2100000243340"] == "22064"


def test_hierarchy_local_rules_counted_and_unknown_raises():
    data = load("lsStmd")
    data["법령체계도"]["상하위법"]["법률"]["자치법규"] = [{"기본정보": {}}, {"기본정보": {}}]
    _, _, reg = hierarchy.parse_hierarchy(data)
    assert reg["skipped"]["자치법규"] == 2
    data["법령체계도"]["상하위법"]["법률"]["새칸"] = {}
    with pytest.raises(ShapeError):
        hierarchy.parse_hierarchy(data)


def test_full_revision_dates():
    rows = load("eflaw")["LawSearch"]["law"]
    assert hierarchy.full_revision_dates(rows) == ["2007-04-11"]
    assert hierarchy.full_revision_dates([{"제개정구분명": "일부개정", "시행일자": "20200101"}]) == []
