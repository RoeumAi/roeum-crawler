"""판례 본문 법령 인용(case_body_citation): 줄글에서 인용 조각 찾기와 문서 만들기."""
from scripts.core.relations import body_citation, case_citation, doc


def _read(text, section="이유"):
    return [r.get("unparsed") or (r["name"], r["article"], r["paragraph"], r["item"], bool(r["old_law"]), r["speaker"])
            for r in body_citation.extract_refs(text, section)]


def test_plain_names_articles_and_continuations():
    assert _read("근로기준법 제23조 제1항 및 제24조, 노동조합 및 노동관계조정법 제81조 제1호에 따라 판단한다.") == [
        ("근로기준법", "23", 1, None, False, "court"), ("근로기준법", "24", None, None, False, "court"),
        ("노동조합 및 노동관계조정법", "81", None, 1, False, "court")]


def test_alias_in_old_law_note_keeps_old_mark_and_same_law():
    text = ("구 근로기준법(2007. 4. 11. 법률 제8372호로 전부 개정되기 전의 것, 이하 '법'이라 한다) 제30조 제1항에 따른다. "
            "법 제31조도 같다. 같은 법 시행령 제5조는 다르다.")
    got = _read(text)
    assert got[0][:5] == ("근로기준법", "30", 1, None, True)
    assert got[1][:5] == ("근로기준법", "31", None, None, True)      # 약칭 '법' = 앞서 정한 구법
    assert got[2][:5] == ("근로기준법 시행령", "5", None, None, True)  # 같은 법 시행령도 구법 표시를 잇는다


def test_alias_after_article_and_late_definition():
    got = _read("근로기준법 제2조(이하 '근기법'이라 한다)를 본다. 근기법 제3조를 본다.")
    assert [g[:2] for g in got] == [("근로기준법", "2"), ("근로기준법", "3")]


def test_bare_law_without_alias_or_same_without_antecedent_is_unparsed():
    got = body_citation.extract_refs("법 제5조와 같은 법 제6조는 어느 법인지 알 수 없다.")
    assert [r["unparsed"] for r in got] == ["법 제5조", "같은 법 제6조"]
    assert all("reason" in r for r in got)


def test_words_that_only_end_in_beop_are_skipped():
    assert _read("위 방법 제3조를 적용하였다.") == []


def test_party_claim_lower_court_and_court_speakers():
    text = ("원고는 근로기준법 제23조에 반한다고 주장한다. 원심은 근로기준법 제24조에 따라 정당하다고 판단하였다. "
            "근로기준법 제26조가 적용된다.")
    assert [g[-1] for g in _read(text)] == ["party", "lower_court", "court"]
    # 상고이유 섹션은 문장과 관계없이 당사자 주장
    assert _read("근로기준법 제23조를 위반하였다.", "상고이유")[0][-1] == "party"
    # 공포 주석의 마침표("2007. 4. 11.")가 있어도 주장 문장을 놓치지 않는다
    assert _read("피고는 구 근로기준법(2007. 4. 11. 법률 제8372호로 전부 개정되기 전의 것) 제30조라고 주장한다.")[0][-1] == "party"


def _rows(body, section="이유", **extra):
    base = {"doc_id": "9", "sub_title": "대법원 2010. 1. 1. 선고 2009다1 판결", "metadata": {"effective": "2010-01-01"}}
    return [{**base, "doc_type": section, "chunk_seq": 0, "content": body, "content_hash": "h", **extra}]


def _history(dates=("2007-04-11",), enacted="1953-08-10"):
    found = case_citation.LawHistory(list(dates), enacted)
    return lambda _id: found


def _build(rows, law_id="001872", dates=("2007-04-11",)):
    return body_citation.build_body_doc("case", "9", rows, lambda name: law_id, _history(dates), lambda *_: True, "v1")


def test_document_shape_marks_body_and_does_not_link_old_law():
    body = ("구 근로기준법(2007. 4. 11. 법률 제8372호로 전부 개정되기 전의 것) 제30조와 근로기준법 제23조. "
            "<br/>근로기준법 제23조.")
    built = _build(_rows(body))
    assert built["_id"] == "case_body_citation:doc:case:9" and built["kind"] == "case_body_citation"
    assert all(e["source"] == "body" and e["speaker"] == "court" for e in built["edges"])
    assert sorted(built["to_keys"]) == ["law:001872:23", "lawname:근로기준법:30"]  # 구법은 현행 조문에 잇지 않는다
    assert len(built["edges"]) == 2  # 같은 인용은 하나로
    assert body_citation.KIND in doc.KINDS


def test_same_citation_in_two_sections_is_merged_with_sections_listed():
    rows = _rows("근로기준법 제23조.", "이유") + _rows("근로기준법 제23조.", "판결요지")
    (edge,) = _build(rows)["edges"]
    assert edge["sections"] == ["이유", "판결요지"]


def test_reference_field_sections_are_not_read_and_no_body_means_no_document():
    assert body_citation.ROW_FILTER["doc_type"]["$nin"] and "참조조문" in body_citation.EXCLUDED_SECTIONS
    assert _build(_rows("인용이 없는 글이다.")) is None


def test_is_current_and_csv_rows():
    rows = _rows("근로기준법 제23조.")
    built = _build(rows)
    assert body_citation.is_current(built, rows, "v1", _history())
    assert not body_citation.is_current(built, rows, "v2", _history())
    assert not body_citation.is_current({**built, "source": {**built["source"], "body_parser": 0}}, rows, "v1", _history())
    (line,) = body_citation.csv_rows(built)
    assert len(line) == len(body_citation.CSV_COLUMNS) and line[body_citation.CSV_COLUMNS.index("to_key")] == "law:001872:23"


def test_field_citation_documents_are_unchanged_by_the_refactor():
    edges = case_citation.statute_edges("근로기준법 제30조", lambda n: "001872", "2010-01-01", _history(), lambda *_: True)
    assert [e["to"]["key"] for e in edges] == ["law:001872:30"]


# ---- 1차 리뷰 반영 ----
def _names(text, section="이유", known=None):
    return [(r.get("name") or r.get("unparsed"), r.get("article"), bool(r.get("old_law"))) for r in
            body_citation.extract_refs(text, section, known)]


def test_names_with_spaces_unknown_and_known():
    assert _names("근로자퇴직급여 보장법 제8조 제1항에 따라 판단한다.")[0][:2] == ("근로자퇴직급여 보장법", "8")
    assert _names("기간제 및 단시간근로자 보호 등에 관한 법률 제4조를 본다.")[0][:2] == (
        "기간제 및 단시간근로자 보호 등에 관한 법률", "4")
    assert _names("이 사건 근로기준법 제23조를 본다.")[0][:2] == ("근로기준법", "23")
    assert _names("그러므로 근로기준법 제23조를 본다.")[0][:2] == ("근로기준법", "23")
    known = {"근로자퇴직급여보장법", "근로자퇴직급여보장법시행령"}
    assert _names("원심은 근로자퇴직급여 보장법 시행령 제2조를 보았다.", known=known)[0][:2] == ("근로자퇴직급여 보장법 시행령", "2")
    assert _names("노동조합 및 노동관계조정법 제81조, 근로기준법 제23조.")[1][:2] == ("근로기준법", "23")


def test_alias_clause_only_for_iha_forms_and_none_safe():
    got = _names("구 근로기준법(2007. 4. 11. 법률 제8372호로 전부 개정되기 전의 것, 이하 '법'(구법)이라 한다) 제30조를 본다.")
    assert got == [("근로기준법", "30", True)]
    assert _names("근로기준법(상시 4명 이하(5명 미만) 사업장) 제11조를 본다.") == [("근로기준법", "11", False)]
    assert _names("근로기준법(이하 같다) 제11조를 본다. 법 제12조도 본다.")[0][:2] == ("근로기준법", "11")


def test_speaker_court_first_for_rulings_and_lower_court_first():
    court = "…근로기준법 제23조 제1항에 위반되어 무효이므로 이를 다투는 피고의 주장은 받아들일 수 없다."
    assert body_citation.extract_refs(court)[0]["speaker"] == "court"
    low = "원심은 피고의 주장을 배척하면서 근로기준법 제23조를 적용하였다."
    assert body_citation.extract_refs(low)[0]["speaker"] == "lower_court"
    assert body_citation.extract_refs("피고는 근로기준법 제23조를 위반하지 않았다고 주장한다.")[0]["speaker"] == "party"
    assert body_citation.extract_refs("근로기준법 제23조에 따라야 한다는 피고의 주장은 이유 없다.")[0]["speaker"] == "court"


def test_gu_prefix_only_with_space_and_alias_before_strip():
    assert _names("구강보건법 제3조를 본다.") == [("구강보건법", "3", False)]
    got = _names("구 근로기준법(이하 '구법'이라 한다) 제3조. 구법 제4조.")
    assert [g[1:] for g in got] == [("3", True), ("4", True)]


def test_same_law_uses_citation_text_rule():
    got = _names("근로기준법 시행령 제2조, 같은 법 시행규칙 제3조를 본다.")
    assert [g[:2] for g in got] == [("근로기준법 시행령", "2"), ("근로기준법 시행규칙", "3")]
    got = _names("근로기준법 시행령 제2조, 같은 법 제3조를 본다.")
    assert got[1][:2] == ("근로기준법", "3")


def test_same_decree_follows_previous_law():
    got = _names("근로기준법 제2조와 같은 영 제3조, 동 영 제4조를 본다.")
    assert [g[:2] for g in got] == [("근로기준법", "2"), ("근로기준법 시행령", "3"), ("근로기준법 시행령", "4")]
    got = body_citation.extract_refs("같은 영 제3조를 본다.")
    assert got[0]["unparsed"] and "reason" in got[0]


# ---- 2차 리뷰 반영 ----
def test_bare_beop_never_takes_preceding_words():
    got = _names("근로기준법(이하 '법'이라 한다) 제30조. 한편 법 제31조. 즉 법 제32조. 그런데 법 제33조. 개정된 법 제34조.")
    assert [g[:2] for g in got] == [("근로기준법", "30")] + [("근로기준법", str(n)) for n in (31, 32, 33, 34)]
    got = _names("근로기준법(이하 '법'이라 한다) 제30조. 한편 법 제31조.")
    assert got[1][:2] == ("근로기준법", "31")


def test_gu_before_corner_bracket_name():
    (got,) = [r for r in body_citation.extract_refs("구 「근로기준법」 제30조를 본다.")]
    assert got["name"] == "근로기준법" and got["old_law"] == "구"


def test_party_section_beats_lower_court_rule():
    (got,) = body_citation.extract_refs("원심이 근로기준법 제23조를 잘못 적용하였다.", "상고이유")
    assert got["speaker"] == "party"


def test_alias_clause_any_ending_but_needs_quoted_name():
    for tail in ("이라 한다", "이라 함", "이라고만 한다", "같다", ""):
        got = _names(f"근로기준법(이하 '법'{tail}) 제30조를 본다. 법 제31조를 본다.")
        assert [g[:2] for g in got] == [("근로기준법", "30"), ("근로기준법", "31")], tail
    got = _names("근로기준법(상시 4명 이하 사업장) 제11조를 본다. 법 제12조.")
    assert got[1][1] is None or got[1][0] != "근로기준법"  # 따옴표 이름 없으면 약칭 아님


def test_two_aliases_in_one_parenthesis_map_decree():
    got = _names("근로기준법(이하 '법'이라 하고, 그 시행령은 '시행령'이라 한다) 제30조를 본다. 법 제31조, 시행령 제2조.")
    assert [g[:2] for g in got] == [("근로기준법", "30"), ("근로기준법", "31"), ("근로기준법 시행령", "2")]


def test_alias_regexes_share_one_source():
    assert body_citation._ALIAS_CLAUSE.pattern.count(body_citation._ALIAS_HEAD) == 1
    assert body_citation._AFTER_ALIAS.pattern.count(body_citation._ALIAS_HEAD) == 1


# ---- 3차 리뷰 반영: 이름 해석 표(1·2·3차 리뷰 예문 모음). 입력 → [(이름 또는 unparsed, 조, 구법)] ----
KNOWN = {"근로자퇴직급여보장법", "근로자퇴직급여보장법시행령", "퇴직급여법"}
NAME_TABLE = [
    # ① 「」 ② 정식명 ③ 약칭 ④ 같은 법/영 ⑤ 맨 법 ⑥ 여러 낱말
    ("구 「근로기준법」 제30조를 본다.", [("근로기준법", "30", True)]),
    ("「근로기준법」 제30조를 본다.", [("근로기준법", "30", False)]),
    ("원심은 근로자퇴직급여 보장법 시행령 제2조를 보았다.", [("근로자퇴직급여 보장법 시행령", "2", False)]),
    ("근로자퇴직급여 보장법 제8조 제1항에 따라 판단한다.", [("근로자퇴직급여 보장법", "8", False)]),
    ("기간제 및 단시간근로자 보호 등에 관한 법률 제4조를 본다.", [("기간제 및 단시간근로자 보호 등에 관한 법률", "4", False)]),
    ("이 사건 근로기준법 제23조를 본다.", [("근로기준법", "23", False)]),
    ("구강보건법 제3조를 본다.", [("구강보건법", "3", False)]),
    ("위 방법 제3조를 적용하였다.", []),
    ("구 근로기준법(이하 '구법'이라 한다) 제3조. 구법 제4조.", [("근로기준법", "3", True), ("근로기준법", "4", True)]),
    ("근로기준법(이하 '법'이라 한다) 제30조. 한편 법 제31조. 즉 법 제32조. 개정된 법 제34조.",
     [("근로기준법", n, False) for n in ("30", "31", "32", "34")]),
    ("근로기준법 시행령 제2조, 같은 법 시행규칙 제3조를 본다.", [("근로기준법 시행령", "2", False), ("근로기준법 시행규칙", "3", False)]),
    ("근로기준법 시행령 제2조, 같은 법 제3조를 본다.", [("근로기준법 시행령", "2", False), ("근로기준법", "3", False)]),
    ("근로기준법 제2조와 같은 영 제3조, 동 영 제4조를 본다.",
     [("근로기준법", "2", False), ("근로기준법 시행령", "3", False), ("근로기준법 시행령", "4", False)]),
    ("같은 영 제3조를 본다.", [("같은 영 제3조", None, False)]),
    ("법 제5조와 같은 법 제6조는 어느 법인지 알 수 없다.", [("법 제5조", None, False), ("같은 법 제6조", None, False)]),
    # 3차: 같은 법 시행령이 '시행령' 약칭이 된 뒤 시행령 제5조 → 시행령을 또 붙이지 않는다
    ("근로기준법 제2조. 같은 법 시행령(이하 '시행령'이라 한다) 제4조. 시행령 제5조.",
     [("근로기준법", "2", False), ("근로기준법 시행령", "4", False), ("근로기준법 시행령", "5", False)]),
    ("근로기준법(이하 '법'이라 한다) 제2조. 한편 법 시행령 제3조.",
     [("근로기준법", "2", False), ("근로기준법 시행령", "3", False)]),
    ("근로기준법(이하 '법'이라 한다) 제2조. 개정된 법 시행규칙 제3조.",
     [("근로기준법", "2", False), ("근로기준법 시행규칙", "3", False)]),
    ("근로기준법 시행규칙(이하 '시행규칙'이라 한다) 제2조. 시행규칙 제3조.",
     [("근로기준법 시행규칙", "2", False), ("근로기준법 시행규칙", "3", False)]),
    ("한편 법 시행령 제3조.", [("법 시행령 제3조", None, False)]),  # 약칭 없으면 앞 낱말 없이 unparsed
    ("근로기준법(이하 '법'이라 하고, 그 시행령은 '시행령'이라 한다) 제30조를 본다. 법 제31조, 시행령 제2조.",
     [("근로기준법", "30", False), ("근로기준법", "31", False), ("근로기준법 시행령", "2", False)]),
    # 4차: ① 약칭이 정식명 목록보다 먼저 ② 꼬리 포함 약칭 ③ 「」 뒤 시행령 ④ 같은 법 앞 구 ⑤ '영' 약칭
    ("구 근로자퇴직급여 보장법(2011. 7. 25. 법률 제10967호로 전부 개정되기 전의 것, 이하 '퇴직급여법'이라 한다) 제8조. 퇴직급여법 시행령 제3조. 퇴직급여법 제9조",
     [("근로자퇴직급여 보장법", "8", True), ("근로자퇴직급여 보장법 시행령", "3", True), ("근로자퇴직급여 보장법", "9", True)]),
    ("구 근로기준법(이하 '구 파견법'이라 한다) 제3조. 구 파견법 제4조.", [("근로기준법", "3", True), ("근로기준법", "4", True)]),
    ("근로기준법 시행령(이하 '근기법 시행령'이라 한다) 제2조. 근기법 시행령 제3조.",
     [("근로기준법 시행령", "2", False), ("근로기준법 시행령", "3", False)]),
    ("구 근로기준법 시행령(2011. 7. 25. 대통령령 제1호로 전부 개정되기 전의 것, 이하 '법 시행령'이라 한다) 제2조. 법 시행령 제3조.",
     [("근로기준법 시행령", "2", True), ("근로기준법 시행령", "3", True)]),
    ("근로기준법 제1조를 본다. 「최저임금법」 시행령 제3조를 본다.", [("근로기준법", "1", False), ("최저임금법 시행령", "3", False)]),
    ("근로기준법 제30조, 구 같은 법 시행령 제5조", [("근로기준법", "30", False), ("근로기준법 시행령", "5", True)]),
    ("근로기준법 시행령(이하 '영'이라 한다) 제2조. 영 제3조.", [("근로기준법 시행령", "2", False), ("근로기준법 시행령", "3", False)]),
    ("근로기준법 제2조. 운영 제3조. 영업 제4조.", [("근로기준법", "2", False)]),
    # 5차(검수 표본): 접속·부사·수량 낱말과 앞 명사는 단일 낱말 이름에 붙이지 않는다
    ("각 형법 제37조, 한편 헌법 제37조, 우리 헌법 제11조, 법리 형법 제30조, 채 형사소송법 제325조",
     [("형법", "37", False), ("헌법", "37", False), ("헌법", "11", False), ("형법", "30", False), ("형사소송법", "325", False)]),
    ("상상적 경합 형법 제40조, 노역장 유치 형법 제70조, 원고에게 산재법 제5조, 따라 산재보험법 시행령 제3조",
     [("형법", "40", False), ("형법", "70", False), ("산재법", "5", False), ("산재보험법 시행령", "3", False)]),
    ("그런데 집회 및 시위에 관한 법률 제10조, 각 특정범죄 가중처벌 등에 관한 법률 제5조, 개정된 도시 및 주거환경정비법 제2조",
     [("집회 및 시위에 관한 법률", "10", False), ("특정범죄 가중처벌 등에 관한 법률", "5", False),
      ("도시 및 주거환경정비법", "2", False)]),
]

import pytest

@pytest.mark.parametrize("text,expected", NAME_TABLE, ids=[t[:30] for t, _ in NAME_TABLE])
def test_name_resolution_table(text, expected):
    got = [(r.get("name") or r["unparsed"], r.get("article"), bool(r.get("old_law")))
           for r in body_citation.extract_refs(text, "이유", KNOWN)]
    assert got == expected

def test_parser_version_is_4():
    assert body_citation.BODY_PARSER_VERSION == 4


def _resolver():
    from scripts.core.relations.name_resolver import NameResolver
    resolver = NameResolver()
    resolver.add_law("1", "산업재해보상보험법", ["산재보험법"])
    resolver.add_law("2", "산업재해보상보험법 시행령")
    resolver.add_law("3", "노동조합 및 노동관계조정법", ["노동조합법"])
    resolver.add_law("4", "노동조합 및 노동관계조정법 시행규칙")
    return resolver


@pytest.mark.parametrize("name,law_id", [
    ("산업재해보상보험법", "1"), ("산재보험법", "1"), ("산재법", "1"), ("산재법 시행령", "2"),
    ("산재보험법 시행령", "2"), ("산재보험법시행령", "2"), ("산재보험법 시행규칙", None),
    ("노조법", "3"), ("노조법 시행규칙", "4"), ("노동조합법 시행규칙", "4"), ("형법", None), ("법 시행령", None),
])
def test_make_resolve_alias_and_tail(name, law_id):
    assert body_citation.make_resolve(_resolver())(name) == law_id

def test_old_law_note_follows_alias():
    text = ("구 근로자퇴직급여 보장법(2011. 7. 25. 법률 제10967호로 전부 개정되기 전의 것, 이하 '퇴직급여법'이라 한다) 제8조. 퇴직급여법 제9조")
    first, second = body_citation.extract_refs(text, "이유", KNOWN)
    assert first["old_law"] == second["old_law"] and first["old_law"] != "구"


def test_bare_young_without_alias_is_unparsed():
    from scripts.core.relations.body_citation import extract_refs
    refs = extract_refs("근로기준법(이하 '법') 제1조. 최저임금법 제2조. 영 제3조.")
    assert not any(r.get("article") == "3" for r in refs), refs
    refs = extract_refs("근로기준법 제2조. 영 제3조.")
    assert any(r.get("unparsed") == "영 제3조" for r in refs), refs
