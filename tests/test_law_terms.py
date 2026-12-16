import json
from pathlib import Path

import pytest

from scripts.core.law_terms import Reference, extract_definitions
from scripts.migrations import law_term_definitions as tool

FIXTURE = json.loads((Path(__file__).parent / "fixtures" / "law_terms" / "article2_core.json").read_text(encoding="utf-8"))


def extract(name):
    row = FIXTURE[name]
    return extract_definitions(row["content"], law_name=name, law_id=row["law_id"], article_title=row["article_title"])


# 2026-12-17 법제처 Open API 현행판 제2조 표본
@pytest.mark.parametrize("name,count,delegating", [
    ("근로기준법", 9, 0), ("최저임금법", 3, 3), ("근로자퇴직급여 보장법", 16, 4),
    ("남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률", 4, 0), ("고용보험법", 6, 0), ("산업안전보건법", 13, 1),
])
def test_core_law_counts(name, count, delegating):
    result = extract(name)
    assert result.is_definition_article and len(result.definitions) == count
    assert sum(1 for d in result.definitions if d.delegates_to) == delegating
    assert result.unread == []


def test_labor_standards_terms_and_locations():
    result = extract("근로기준법")
    assert [d.term for d in result.definitions][:3] == ["근로자", "사용자", "근로"]
    wage = next(d for d in result.definitions if d.term == "평균임금")
    assert wage.location == "제2조제1항제6호" and (wage.paragraph, wage.item) == (1, "6")
    assert wage.definition.endswith("이에 준한다.")
    hours = next(d for d in result.definitions if d.term.startswith("소정"))
    assert hours.term == "소정(所定)근로시간"
    assert Reference("산업안전보건법", "제139조제1항") in hours.references
    assert hours.delegates_to is None   # 인용이 정의의 일부일 뿐, 정의 전체를 대신하지 않는다


def test_whole_definition_delegated_to_other_law():
    result = extract("근로자퇴직급여 보장법")
    worker = next(d for d in result.definitions if d.term == "근로자")
    assert worker.delegates_to == Reference("근로기준법", "제2조제1항제1호")
    assert worker.references == (worker.delegates_to,)


def test_multiple_terms_share_one_definition():
    result = extract("최저임금법")
    assert [d.term for d in result.definitions] == ["근로자", "사용자", "임금"]
    assert all(d.group_terms == ("근로자", "사용자", "임금") and d.location == "제2조" and d.paragraph is None
               for d in result.definitions)
    assert result.definitions[0].delegates_to == Reference("근로기준법", "제2조")


def test_sub_items_stay_with_their_item():
    result = extract("산업안전보건법")
    construction = next(d for d in result.definitions if d.term == "건설공사")
    assert construction.location == "제2조제11호" and len(construction.children) == 5
    assert construction.children[0].startswith("가. 「건설산업기본법」")
    assert len(extract("고용보험법").definitions[0].children) == 2


def test_non_definition_article_is_skipped():
    row = FIXTURE["고용보험법 시행령"]
    result = extract_definitions(row["content"], law_name="고용보험법 시행령")
    assert not result.is_definition_article and result.definitions == []


def test_abbreviation_only_article_has_no_terms():
    assert extract("산업안전보건법 시행규칙").definitions == []


def test_synthetic_structures():
    text = "\n".join([
        "[제2조(정의)]",
        "① 이 법에서 사용하는 용어의 뜻은 다음과 같다. <개정 2020.1.1>",
        "1. 삭제 <2019.1.1>",
        "2. \"갑\"이란 다음 각 목의 어느 하나를 말한다.",
        "가. 첫째",
        "나. 둘째",
        "2의2. \"을\"이라 함은 「다른법」 제3조에 따른 병을 말한다.",
        "3. 이 호는 정의가 아닌 글이다.",
        "② 이 조에서 \"정\"이란 무언가를 말한다.",
        "③ 다음 각 호에 해당하는 자는 제외한다.",
        "1. 정의가 아닌 호",
    ])
    result = extract_definitions(text, law_name="시험법")
    assert [(d.term, d.location) for d in result.definitions] == [
        ("갑", "제2조제1항제2호"), ("을", "제2조제1항제2의2호"), ("정", "제2조제2항")]
    assert result.deleted_items == 1
    assert result.unread == [("제2조제1항제3호", "이 호는 정의가 아닌 글이다.")]
    assert result.definitions[0].children == ("가. 첫째", "나. 둘째")
    assert result.definitions[1].delegates_to is None   # "을" 과 다른 용어(병)를 가리키므로 위임 아님
    assert result.definitions[1].references == (Reference("다른법", "제3조"),)


def test_definition_inside_sub_item_when_item_is_a_heading():
    text = "제2조(정의) 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. 소득\n가. \"월급\"이란 달마다 받는 돈을 말한다."
    result = extract_definitions(text)
    assert [(d.term, d.location) for d in result.definitions] == [("월급", "제2조제1호가목")]
    assert result.unread == []


def test_daily_chunk_style_without_spaces_after_markers():
    text = "제2조(정의)\n①이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1.“근로자”란 사람을 말한다."
    assert [d.term for d in extract_definitions(text).definitions] == ["근로자"]


def test_empty_content():
    result = extract_definitions("")
    assert result.definitions == [] and result.unread == []


def test_tool_summary_and_csv(tmp_path):
    names = ("근로기준법", "근로기준법 시행령", "없는 법")
    rows = {n: {"law_id": FIXTURE[n]["law_id"], "content": FIXTURE[n]["content"], "article_title": FIXTURE[n]["article_title"]}
            for n in names[:2]}
    summary = tool.summarize(rows, names)
    lines = []
    stat = tool.report(summary, out=lines.append)
    assert (stat["definitions"], stat["laws_missing"], stat["laws_without_definition_article"], stat["unread"]) == (9, 1, 1, 0)
    path = tmp_path / "terms.csv"
    assert tool.write_csv(str(path), summary) == 9
    assert path.read_text(encoding="utf-8-sig").splitlines()[0].startswith("law_name,law_id,term")


def _matches(row, query):
    """시험용 최소 질의 판정: 점 경로 값 비교, `{"$ne": x}`, 그 외는 같음."""
    for key, want in query.items():
        value = row
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        if isinstance(want, dict) and "$ne" in want:
            if value == want["$ne"]:
                return False
        elif value != want:
            return False
    return True


class _Collection:
    def __init__(self, rows):
        self.rows, self.query = rows, None

    def find(self, query, projection=None):
        self.query = query
        return iter([r for r in self.rows if _matches(r, query)])


def _row(title, content, effective, **meta):
    base = {"is_active": True, "law_id": "001872", "effective": effective}
    return {"title": title, "content": content, "article_title": "제2조(정의)", "article_number": "2", "metadata": {**base, **meta}}


def test_rows_from_db_reads_only_and_takes_latest_effective():
    collection = _Collection([_row("근로기준법", "old", "2025-01-01"), _row("근로기준법", "new", "2026-01-01")])
    out = tool.rows_from_db({"law": collection}, ["근로기준법"])
    assert out["근로기준법"]["content"] == "new"
    assert collection.query["metadata.is_active"] is True and collection.query["metadata.history"] == {"$ne": True}


def test_rows_from_db_skips_upcoming_search_only_and_history_rows():
    collection = _Collection([
        _row("근로기준법", "current", "2025-01-01"),
        _row("근로기준법", "upcoming", "2027-01-01", is_upcoming=True),
        _row("근로기준법", "search", "2028-01-01", search_only=True),
        _row("근로기준법", "past", "2029-01-01", history=True),
    ])
    assert tool.rows_from_db({"law": collection}, ["근로기준법"])["근로기준법"]["content"] == "current"
    assert collection.query["metadata.is_upcoming"] == {"$ne": True} and collection.query["metadata.search_only"] == {"$ne": True}


def test_rows_from_db_matches_title_with_abbreviation_suffix():
    collection = _Collection([_row("남녀고용평등과 일·가정 양립 지원에 관한 법률 ( 약칭: 남녀고용평등법 )", "x", "2026-01-01")])
    out = tool.rows_from_db({"law": collection}, ["남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률"])
    assert out["남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률"]["content"] == "x"


def test_main_exits_nonzero_when_a_law_is_missing(tmp_path, monkeypatch):
    rows = {"근로기준법": {"law_id": "1", "content": FIXTURE["근로기준법"]["content"], "article_title": "제2조(정의)", "effective": ""}}
    monkeypatch.setattr(tool, "rows_from_db", lambda db, names: rows)
    monkeypatch.setattr(tool, "present_laws", lambda db, names: {"근로기준법", "제2조 삭제법"})
    import scripts.core.database.mongo_client as mc
    monkeypatch.setattr(mc, "get_mongo_db", lambda: object())
    csv_path = str(tmp_path / "t.csv")
    assert tool.main(["--law", "근로기준법", "--law", "없는 법", "--csv", csv_path]) == 1
    assert tool.main(["--law", "근로기준법", "--csv", csv_path]) == 0
    assert tool.main(["--law", "근로기준법", "--law", "제2조 삭제법", "--csv", csv_path]) == 0  # 현행 행은 있고 제2조만 없음


def test_delegation_only_for_a_single_quoted_term():
    plain = extract_definitions("제2조(정의)\n① 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. \"근로자\"란 「근로기준법」 제2조제1항제1호에 따른 근로자를 말한다.")
    assert plain.definitions[0].delegates_to == Reference("근로기준법", "제2조제1항제1호")
    narrowed = extract_definitions("제2조(정의)\n① 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. \"고령자\"란 「근로기준법」 제2조제1항제1호에 따른 근로자 중 55세 이상인 사람을 말한다.")
    d = narrowed.definitions[0]
    assert d.delegates_to is None and d.references == (Reference("근로기준법", "제2조제1항제1호"),)
    for body in ("에 따른 근로자로서 55세 이상인 사람", "에 따른 갑, 을", "에 따른 근로자 가운데 일부"):
        r = extract_definitions(f"제2조(정의)\n① 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. \"갑\"이란 「근로기준법」 제2조{body}을 말한다.")
        assert r.definitions[0].delegates_to is None


def test_narrowed_or_joined_citations_are_not_delegation():
    """괄호 제외·관형절·접속·둘째 인용·나열 불일치는 위임이 아니다(references 만)."""
    from scripts.core.law_terms import _delegate
    narrowed = [
        ("「근로기준법」 제2조제1항제1호에 따른 근로자(일용근로자는 제외한다)를 말한다.", ("근로자",)),
        ("「고용보험법」 제2조에 따른 피보험자인 근로자를 말한다.", ("피보험자",)),
        ("「산업재해보상보험법」 제3조에 따른 사업을 경영하는 자를 말한다.", ("사업주",)),
        ("「근로기준법」 제2조제1항제1호에 따른 근로자와 같은 법 제2조에 따른 사용자를 말한다.", ("근로자",)),
        ("「X법」 제2조에 따른 갑 및 병을 말한다.", ("갑", "을")),
    ]
    for body, terms in narrowed:
        assert _delegate(body, terms) is None, body
    assert _delegate("「근로기준법」 제2조제1항제1호에 따른 근로자를 말한다.", ("근로자",)) is not None
    assert _delegate("「X법」 제2조에 따른 갑 및 을을 말한다.", ("갑", "을")) is not None


def _one(body, term="갑"):
    return extract_definitions(f"제2조(정의)\n① 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. \"{term}\"란 {body}").definitions[0]


def test_delegation_requires_same_term_and_article():
    """다른 용어(단시간근로자·피보험자)나 조 없는 인용은 위임이 아니다."""
    from scripts.core.law_terms import _delegate
    assert _delegate("「X법」 제2조에 따른 단시간근로자를 말한다.", ("근로자",)) is None
    assert _delegate("「X법」 제2조에 따른 피보험자를 말한다.", ("근로자",)) is None
    assert _delegate("「X법」에 따른 근로자를 말한다.", ("근로자",)) is None
    assert _delegate("「X법」 제2조에 따른 근로 자를 말한다.", ("근로자",)) == Reference("X법", "제2조")
    assert _one("「X법」에 따른 근로자를 말한다.", "근로자").delegates_to is None


def test_reference_mok_marker_is_real_marker_only():
    assert _one("「X법」 제2조 각 목의 어느 하나에 해당하는 자를 말한다.").references == (Reference("X법", "제2조"),)
    assert _one("「X법」 제2조제1항제4호 각 목의 자를 말한다.").references == (Reference("X법", "제2조제1항제4호"),)
    assert _one("「X법」 제2조제1항제4호가목에 따른 자를 말한다.").references == (Reference("X법", "제2조제1항제4호가목"),)


def test_definition_item_with_definition_sub_items():
    text = "\n".join(["제2조(정의)", "① 이 법에서 사용하는 용어의 뜻은 다음과 같다.",
                      "1. \"소득\"이란 다음 각 목을 말한다.", "가. \"월급\"이란 달마다 받는 돈을 말한다.", "나. 그 밖의 돈"])
    result = extract_definitions(text)
    assert [(d.term, d.location) for d in result.definitions] == [("소득", "제2조제1항제1호"), ("월급", "제2조제1항제1호가목")]


def test_amendment_note_lines_are_dropped():
    text = "\n".join(["제2조(정의)", "① 이 법에서 사용하는 용어의 뜻은 다음과 같다.",
                      "1. \"갑\"이란 가를 말한다.", "[시행일: 2027. 1. 1.]", "2. \"을\"이란 나를 말한다. [종전 제3호는 제4호로 이동 <2020.1.1>]"])
    result = extract_definitions(text)
    assert result.definitions[0].definition == "가를 말한다."
    assert result.definitions[1].definition == "나를 말한다."


def test_effective_date_note_line_with_trailing_article_is_dropped():
    from scripts.core.law_terms import extract_definitions
    content = "제2조(정의) 이 법에서 사용하는 용어의 뜻은 다음과 같다.\n1. \"근로자\"란 「근로기준법」 제2조제1항제1호에 따른 근로자를 말한다.\n[시행일 : 2027. 1. 1.] 제2조제1호\n2. \"사용자\"란 「근로기준법」 제2조제1항제2호에 따른 사용자를 말한다."
    defs = {d.term: d for d in extract_definitions(content, law_name="시험법").definitions}
    assert defs["근로자"].definition.endswith("말한다.")
    assert defs["근로자"].delegates_to is not None


def test_law_present_without_article_2_is_a_warning_not_failure():
    from scripts.migrations import law_term_definitions as tool
    stat = tool.report([("최저임금법 시행령", None, None), ("없는법", None, None)], out=lambda *_: None,
                       present={"최저임금법 시행령"})
    assert (stat["laws_without_article_2"], stat["laws_missing"]) == (1, 1)


def test_rows_from_api_reports_found_law_without_article_2(monkeypatch):
    import scripts.core.lawgokr_openapi as api
    def fake(url, params):
        if params.get("query"):
            return {"LawSearch": {"law": [{"법령명한글": params["query"], "법령일련번호": "1", "법령ID": "9"}]}}
        return {}
    monkeypatch.setattr(api, "request_json", fake)
    monkeypatch.setattr(tool, "parse_articles", lambda record: ([{"article_number": "1", "content": "x", "article_title": "제1조"}], None))
    found = set()
    assert tool.rows_from_api(["최저임금법 시행령"], sleep=lambda *_: None, found=found) == {}
    assert found == {"최저임금법 시행령"}


def test_rows_from_api_unreadable_detail_is_not_found(monkeypatch):
    import scripts.core.lawgokr_openapi as api
    monkeypatch.setattr(api, "request_json", lambda url, params: {"LawSearch": {"law": [{"법령명한글": "갑법", "법령일련번호": "1", "법령ID": "9"}]}} if params.get("query") else {})
    monkeypatch.setattr(tool, "parse_articles", lambda record: ([], None))
    found = set()
    tool.rows_from_api(["갑법"], sleep=lambda *_: None, found=found)
    assert found == set()
