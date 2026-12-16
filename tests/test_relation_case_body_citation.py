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
