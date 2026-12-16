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
    assert result.definitions[1].delegates_to == Reference("다른법", "제3조")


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


class _Collection:
    def __init__(self, rows):
        self.rows, self.query = rows, None

    def find(self, query, projection=None):
        self.query = query
        return iter(self.rows)


def test_rows_from_db_reads_only_and_takes_latest_effective():
    rows = [{"title": "근로기준법", "content": "old", "article_title": "제2조(정의)", "metadata": {"law_id": "001872", "effective": "2025-01-01"}},
            {"title": "근로기준법", "content": "new", "article_title": "제2조(정의)", "metadata": {"law_id": "001872", "effective": "2026-01-01"}}]
    collection = _Collection(rows)
    out = tool.rows_from_db({"law": collection}, ["근로기준법"])
    assert out["근로기준법"]["content"] == "new"
    assert collection.query["metadata.is_active"] is True and collection.query["metadata.history"] == {"$ne": True}
