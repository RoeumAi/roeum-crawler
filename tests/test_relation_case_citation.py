"""판례 인용 관계: 참조조문·참조판례 읽기와 문서 만들기."""
import pytest

from scripts.core.relations import case_citation, citation_text, cli


def _refs(text):
    return [r.get("unparsed") or (r["name"], r["article"], r["paragraph"], r["item"])
            for r in citation_text.parse_statute_refs(text)]


def test_names_articles_paragraphs_and_items():
    assert _refs("[1] 근로기준법 제2조 제1항 제4호, 제5호\n[2] 민법 제750조, 제76조의3") == [
        ("근로기준법", "2", 1, 4), ("근로기준법", "2", 1, 5), ("민법", "750", None, None), ("민법", "76.3", None, None)]


def test_same_law_and_list_markers():
    assert _refs("가.나. 노동조합법 제35조\n다. 같은 법 제34조, 근로기준법 제27조, 제95조") == [
        ("노동조합법", "35", None, None), ("노동조합법", "34", None, None),
        ("근로기준법", "27", None, None), ("근로기준법", "95", None, None)]
    assert _refs("의료보험법 제25조,\n같은법시행령 제13조의2") == [
        ("의료보험법", "25", None, None), ("의료보험법 시행령", "13.2", None, None)]


def test_old_law_note_and_current_reference():
    found = citation_text.parse_statute_refs(
        "구 근로기준법(1997. 3. 13. 법률 제5309호로 제정되기 전의 것) 제14조(현행 근로기준법 제14조 참조)")
    assert len(found) == 1
    assert found[0]["name"] == "근로기준법" and "5309호" in found[0]["old_law"]
    assert found[0]["current_text"] == "근로기준법 제14조 참조"


def test_range_is_expanded_and_addenda_are_not_main_articles():
    assert [r[1] for r in _refs("근로기준법 제17조 내지 제19조")] == ["17", "18", "19"]
    assert _refs("노동조합 및 노동관계조정법 부칙 제11조") == ["노동조합 및 노동관계조정법 부칙 제11조"]
    assert _refs("제40조") == ["제40조"]


def test_precedent_refs_inherit_court_and_expand_serials():
    text = ("대법원 2003. 9. 2. 선고 2003다4815, 4822 판결(공2003하, 1945), 1987.4.14. 선고 86다카899 판결\n"
            "헌재 1998. 2. 27. 94헌바13등, 판례집 10-1, 32, 서울고법 1995. 1. 1. 선고 1994누12 판결")
    assert [r["key"] for r in citation_text.parse_case_refs(text)] == [
        "casenum:대법원|2003다4815", "casenum:대법원|2003다4822", "casenum:대법원|86다카899",
        "casenum:헌법재판소|94헌바13", "casenum:서울고등법원|94누12"]


def test_subtitle_gives_own_key_and_date():
    assert citation_text.parse_subtitle("대법원 2009. 8. 20. 선고 2009두6919 판결") == (
        "casenum:대법원|2009두6919", "2009-08-20")
    assert citation_text.parse_subtitle("전원재판부 97헌바84, 1999. 10. 21.") == (
        "casenum:헌법재판소|97헌바84", "1999-10-21")


def _rows(statute="근로기준법 제30조", precedent="대법원 1993. 2. 9. 선고 92다31668 판결"):
    base = {"doc_id": "1", "sub_title": "대법원 1996. 6. 28. 선고 96도1050 판결", "metadata": {"effective": "1996-06-28"}}
    return [{**base, "doc_type": "참조조문", "content": statute, "content_hash": "a"},
            {**base, "doc_type": "참조판례", "content": precedent, "content_hash": "b"}]


def _history(dates=("2007-04-11",), enacted="1953-08-10"):
    found = case_citation.LawHistory(list(dates), enacted)
    return lambda _id: found


def _build(rows, law_id="001872", dates=("2007-04-11",), official=True, enacted="1953-08-10"):
    return case_citation.build_case_doc("case", "1", rows, lambda name: law_id, _history(dates, enacted),
                                        lambda _id, _name: official, "v1")


def test_document_shape_and_pre_full_revision():
    built = _build(_rows())
    assert built["_id"] == "case_citation:doc:case:1"
    assert built["owner"]["case_key"] == "casenum:대법원|96도1050" and built["owner"]["decided_at"] == "1996-06-28"
    # 1996년 선고 → 2007년 전부개정 전: "구"가 없어도 현행 조문에 잇지 않는다
    assert built["to_keys"] == ["casenum:대법원|92다31668", "lawname:근로기준법:30"]
    statute = next(e for e in built["edges"] if e["type"] == "법령")
    assert statute["pre_full_revision"] is True and "law_id" not in statute["to"]
    (current,) = [e for e in _build(_rows(), dates=("1990-01-01",))["edges"] if e["type"] == "법령"]
    assert current["to"]["key"] == "law:001872:30" and current["pre_full_revision"] is False
    assert built["source"]["hash"].startswith("sha256:") and built["source"]["resolver_version"] == "v1"


def test_unknown_law_keeps_name_key_and_no_edges_means_no_document():
    built = _build(_rows(), law_id=None)
    assert "lawname:근로기준법:30" in built["to_keys"] and built["counts"]["unresolved"] == 1
    assert _build(_rows(statute="", precedent="")) is None


def test_abbreviation_is_not_linked_to_an_older_law():
    # "노동조합법"은 지금 법의 약칭이지만 1997년 전 판례와 "구" 인용은 폐지된 다른 법이다.
    old = _build(_rows(statute="노동조합법 제39조"), official=False, enacted="1997-03-13")
    assert "lawname:노동조합법:39" in old["to_keys"] and not any(k.startswith("law:") for k in old["to_keys"])
    later = _rows(statute="구 노동조합법(1996. 12. 31. 법률 제5244호로 폐지되기 전의 것) 제36조")
    for row in later:
        row["metadata"] = {"effective": "2001-05-08"}
    assert "lawname:노동조합법:36" in _build(later, official=False, enacted="1997-03-13")["to_keys"]
    current = _rows(statute="노동조합법 제39조")
    for row in current:
        row["metadata"] = {"effective": "2001-05-08"}
    assert "law:001872:39" in _build(current, official=False, enacted="1997-03-13", dates=())["to_keys"]
    # 공식 이름이어도 제정 전 선고면 잇지 않는다
    assert "lawname:근로기준법:30" in _build(_rows(), enacted="1997-03-13")["to_keys"]


def test_law_history_reads_enactment_and_full_revisions():
    rows = [{"시행일자": "20070411", "제개정구분명": "전부개정"}, {"시행일자": "19970313", "제개정구분명": "제정"}]
    assert case_citation.law_history(rows) == case_citation.LawHistory(["2007-04-11"], "1997-03-13")


def test_document_is_current_until_text_or_names_change():
    built = _build(_rows())
    assert case_citation.is_current(built, _rows(), "v1", _history())
    assert not case_citation.is_current(built, _rows(), "v2", _history())
    changed = _rows()
    changed[0]["content_hash"] = "c"
    assert not case_citation.is_current(built, changed, "v1", _history())
    for key, value in (("sub_title", "대법원 1996. 6. 29. 선고 96도1051 판결"), ("metadata", {"effective": "2008-01-01"})):
        assert not case_citation.is_current(built, [{**r, key: value} for r in _rows()], "v1", _history())
    assert not case_citation.is_current(built, _rows(), "v1", _history(("2007-04-11", "2020-01-01")))
    old_parser = {**built, "source": {**built["source"], "citation_parser": 1}}
    assert not case_citation.is_current(old_parser, _rows(), "v1", _history())


class _Collection:
    def __init__(self, rows=()):
        self.rows, self.writes, self.saved = list(rows), [], {}

    def distinct(self, key, query):
        return sorted({r[key] for r in self.rows})

    def find(self, query, projection=None):
        if "doc_id" in query:
            return [r for r in self.rows if r["doc_id"] in query["doc_id"]["$in"]]
        if query.get("kind"):
            return [d for d in self.saved.values() if d["owner"]["collection"] == query["owner.collection"]]
        return []

    def find_one(self, query):
        return self.saved.get(query["_id"])

    def replace_one(self, query, document, upsert=False):
        self.writes.append(document)
        self.saved[query["_id"]] = document

    def delete_one(self, query):
        self.saved.pop(query["_id"], None)


class _DB(dict):
    def __missing__(self, key):
        self[key] = _Collection()
        return self[key]


def test_preview_writes_nothing_and_skips_cases_without_law_history(monkeypatch):
    monkeypatch.setattr(case_citation, "load_owners", lambda database, scope: [])
    database = _DB(case=_Collection(_rows()))
    summary = case_citation.run_case_sync(database, apply=False, sleep=lambda s: None)
    assert summary.counts["updated"] == 1 and summary.bytes > 0
    assert database["law_relation"].writes == []
    assert summary.lawnames == {"근로기준법": 1}


def test_daily_step_does_not_include_case_citations():
    from scripts.core.relations.sync import KIND_LABELS

    assert case_citation.KIND not in KIND_LABELS
    assert cli.KIND == case_citation.KIND


def test_old_law_mark_is_not_carried_to_a_named_citation():
    found = citation_text.parse_statute_refs("구 근로기준법(1997. 3. 13. 법률 제5309호로 제정되기 전의 것) 제14조,\n"
                                             "근로기준법 제23조")
    assert [(f["article"], bool(f["old_law"])) for f in found] == [("14", True), ("23", False)]
    carried = citation_text.parse_statute_refs("구 근로기준법 제14조, 제15조, 같은 법 제16조")
    assert [f["old_law"] for f in carried] == ["구", "구", "구"]


def test_revision_note_is_not_an_old_law():
    note = "근로기준법(2007. 4. 11. 법률 제8372호로 개정된 것) 제23조"
    (found,) = citation_text.parse_statute_refs(note)
    assert found["old_law"] is None and "8372호" in found["version_note"]
    for old in ("근로기준법(1997. 3. 13. 법률 제5305호로 폐지되기 전의 것) 제23조",
                "구 근로기준법(2007. 4. 11. 법률 제8372호로 개정된 것) 제23조"):
        assert citation_text.parse_statute_refs(old)[0]["old_law"]


def test_clause_left_without_article_is_kept_as_unparsed():
    assert _refs("근로기준법 제23조 제1항, 같은 조 제2항, 제30조") == [
        ("근로기준법", "23", 1, None), "같은 조 제2항", ("근로기준법", "30", None, None)]
    assert _refs("근로기준법 제23조 단서, 제2항")[-1] == "단서, 제2항"
    assert _refs("근로기준법 제23조, 같은 조 제3항, 민법 제750조")[1:] == ["같은 조 제3항", ("민법", "750", None, None)]


def test_subtitle_date_and_key_are_not_guessed():
    parse = citation_text.parse_subtitle
    assert parse("대법원 2004. 3. 25. 선고 2003다67359 판결 (원심 2003. 1. 2. 선고)")[1] == "2004-03-25"
    assert parse("[대법원 2004. 3. 25. 선고 2003다1 판결][서울고법 2003. 1. 2. 선고 2002나1 판결]") == (None, None)
    assert parse("2004. 3. 25. 선고 2003다67359 판결")[0] is None
    assert _build([{**_rows()[1], "content": "1993. 2. 9. 선고 92다31668 판결"}])["edges"][0]["type"] == "unparsed"


def test_rows_without_active_flag_are_read():
    assert case_citation.ROW_FILTER["metadata.is_active"] == {"$ne": False}


def test_future_full_revision_does_not_mark_old_numbering():
    rows = [{"시행일자": "20070411", "제개정구분명": "전부개정"}, {"시행일자": "20990101", "제개정구분명": "전부개정"}]
    assert case_citation.law_history(rows, today="2026-12-14").full_revisions == ["2007-04-11"]


def _sync(database, monkeypatch, **kwargs):
    monkeypatch.setattr(case_citation, "load_owners", lambda database, scope: [])
    return case_citation.run_case_sync(database, sleep=lambda s: None, **kwargs)


def test_same_edges_refresh_source_and_keep_updated_at(monkeypatch):
    database = _DB(case=_Collection(_rows()))
    _sync(database, monkeypatch, apply=True)
    ((key, saved),) = database["law_relation"].saved.items()
    saved["updated_at"] = "2020-01-01T00:00:00+09:00"
    saved["source"]["resolver_version"] = "old"
    summary = _sync(database, monkeypatch, apply=True)
    now = database["law_relation"].saved[key]
    assert summary.counts["refreshed"] == 1 and now["updated_at"] == "2020-01-01T00:00:00+09:00"
    assert now["source"]["resolver_version"] != "old"
    assert _sync(database, monkeypatch, apply=True).counts["unchanged"] == 1


def test_documents_of_gone_or_edgeless_cases_are_removed_on_apply_only(monkeypatch):
    edgeless = [{**r, "content_hash": "empty"} for r in _rows(statute="", precedent="")]
    for rows in ([], edgeless):
        database = _DB(case=_Collection(_rows()))
        _sync(database, monkeypatch, apply=True)
        database["case"].rows = rows
        assert _sync(database, monkeypatch, apply=False).counts["removed"] == 1
        assert len(database["law_relation"].saved) == 1
        _sync(database, monkeypatch, apply=True)
        assert database["law_relation"].saved == {}


def test_prune_lists_documents_of_gone_cases(monkeypatch):
    database = _DB(case=_Collection(_rows()))
    _sync(database, monkeypatch, apply=True)
    store = case_citation.RelationStore(database)
    assert case_citation.stale_case_documents(database, store) == []
    database["case"].rows = []
    assert case_citation.stale_case_documents(database, store) == ["case_citation:doc:case:1"]


def test_article_ranges_are_expanded_and_the_law_continues():
    for text in ("근로기준법 제17조부터 제19조까지, 제30조", "근로기준법 제17조~제19조, 제30조",
                 "근로기준법 제17조 ～ 제19조, 제30조", "근로기준법 제17조 내지 제19조, 제30조",
                 "근로기준법 제17조부터 제19조까지의 규정, 제30조"):
        assert [r[1] for r in _refs(text)] == ["17", "18", "19", "30"], text
    assert _refs("근로기준법 제17조부터 제19조까지, 민법 제3조")[-1] == ("민법", "3", None, None)


def test_constitutional_court_is_not_carried_to_other_dockets():
    found = citation_text.parse_case_refs("헌법재판소 2004. 1. 29. 선고 2001헌마894 결정, 2003. 1. 1. 선고 2002두1234 판결")
    assert [(f["court"], f["key"] is None) for f in found] == [("헌법재판소", False), ("", True)]


def test_old_mark_follows_same_law_forms_only():
    found = citation_text.parse_statute_refs("구 근로기준법 제1조, 같은 법 시행령 제2조, 동법 제3조, 민법 제4조, "
                                             "같은 법 시행령 제5조")
    assert [(f["name"], bool(f["old_law"])) for f in found] == [
        ("근로기준법", True), ("근로기준법 시행령", True), ("근로기준법", True), ("민법", False), ("민법 시행령", False)]


def test_branch_court_is_part_of_the_court_name():
    for written, court in (("춘천지법 강릉지원", "춘천지방법원강릉지원"), ("대전지방법원천안지원", "대전지방법원천안지원")):
        (found,) = citation_text.parse_case_refs(f"{written} 2001. 1. 1. 선고 2000가합1 판결")
        assert found["court"] == court
    alone = citation_text.parse_case_refs("대법원 2000. 1. 1. 선고 99다1 판결, 강릉지원 2001. 1. 1. 선고 2000가합1 판결")
    assert alone[1]["key"] is None


def test_words_are_not_case_codes_and_the_real_number_is_read():
    for text in ("대법원 1985. 9. 24 선고 85누311 판결", "대법원 1985. 9. 24. 선고85누311 판결",
                 "대법원 1985.9.24 선고, 85누311 판결"):
        assert [(f["court"], f["number"]) for f in citation_text.parse_case_refs(text)] == [("대법원", "85누311")], text
        assert citation_text.unread_case_refs(text) == []
    text = "판례집 22-1하, 74, 81-82 대법원 2011. 3. 17. 선고 2007도482 판결, 243 헌재 2010. 1. 1. 2009헌바1"
    assert [f["number"] for f in citation_text.parse_case_refs(text)] == ["2007도482", "2009헌바1"]
    for code in ("1985.5.22. 자 85프1", "대법원 1983. 4. 2.자 83로8 결정"):
        assert len(citation_text.parse_case_refs(code)) == 1, code


def test_unread_number_after_pronouncement_is_kept_as_unparsed():
    text = "대법원 1985. 9. 24. 선고 85누 판결"
    assert citation_text.parse_case_refs(text) == []
    assert [e["type"] for e in case_citation.precedent_edges(text, None)] == ["unparsed"]


def _statute(rows_text, **kwargs):
    return _build(_rows(statute=rows_text, precedent=""), **kwargs)["edges"]


def test_marked_old_law_is_not_linked_even_with_official_name():
    for text in ("구 근로기준법 제23조",
                 "근로기준법(1997. 3. 13. 법률 제5305호로 폐지되기 전의 것) 제23조"):
        (edge,) = _statute(text)
        assert edge["to"]["key"] == "lawname:근로기준법:23" and edge["pre_full_revision"] is None
        assert "law_id" not in edge["to"]


def test_unknown_decision_date_links_only_laws_that_never_renumbered():
    rows = [{**r, "sub_title": "", "metadata": {}} for r in _rows(precedent="")]
    assert _build(rows)["to_keys"] == ["lawname:근로기준법:30"]
    assert _build(rows, dates=())["to_keys"] == ["law:001872:30"]
    assert _build(rows, dates=(), official=False)["to_keys"] == ["lawname:근로기준법:30"]


def _sync_resolved(monkeypatch, fetch):
    monkeypatch.setattr(case_citation, "build_resolver", lambda owners: _Resolver())
    monkeypatch.setattr(case_citation.law_former_titles, "fetch_history", fetch)
    database = _DB(case=_Collection(_rows()))
    return database["law_relation"].saved, _sync(database, monkeypatch, apply=True)


def test_empty_history_leaves_only_that_edge_undetermined(monkeypatch):
    saved, summary = _sync_resolved(monkeypatch, lambda law_id, get=None: [])
    (document,) = saved.values()
    edge = next(e for e in document["edges"] if e["type"] == "법령")
    assert edge["to"]["key"] == "lawname:근로기준법:30" and edge["pre_full_revision"] is None and edge["no_history"]
    assert "casenum:대법원|92다31668" in document["to_keys"]
    assert summary.failed_targets == [] and summary.counts["no_history_edges"] == 1


def test_history_request_error_fails_the_case(monkeypatch):
    def broken(law_id, get=None):
        raise OSError("down")

    saved, summary = _sync_resolved(monkeypatch, broken)
    assert saved == {} and summary.failed_targets == ["case:1"]


class _Resolver:
    def version(self):
        return "v"

    def resolve(self, name):
        return "001872"

    def name_of(self, law_id):
        return "근로기준법"


def test_leftover_names_annexes_and_ranges_are_kept():
    assert _refs("근로기준법 제23조 [별표 5]")[-1] == "[별표 5]"
    assert _refs("근로기준법 시행령 제10조(별표 1)")[-1] == "(별표 1)"
    assert _refs("근로기준법 제23조 참조조문 없음")[-1] == "참조조문 없음"
    assert "별표 3" in _refs("별표 3, 근로기준법 제23조")
    after = _refs("산업재해보상보험법 제57조 제2항 [별표 2], 제58조, 제59조")
    assert [r for r in after if r != "[별표 2]"] == [("산업재해보상보험법", "57", 2, None),
                                                    ("산업재해보상보험법", "58", None, None),
                                                    ("산업재해보상보험법", "59", None, None)]
    assert _refs("근로기준법 제23조 제1항 단서, 민법 제3조 본문") == [
        ("근로기준법", "23", 1, None), ("민법", "3", None, None)]
    assert [r[1] for r in _refs("근로기준법 제17조 내지 19조")] == ["17", "18", "19"]
    assert [r[1] for r in _refs("근로기준법 제17조의2 내지 제17조의5")] == ["17.2", "17.3", "17.4", "17.5"]
    wide = _refs("근로기준법 제17조 내지 제19조의2")
    assert "근로기준법 17 ~ 19.2" in wide and ("근로기준법", "19.2", None, None) in wide


def test_same_law_follows_the_base_law_written_last():
    found = citation_text.parse_statute_refs("구 근로기준법 제1조, 근로기준법 시행령 제2조, 같은 법 제3조, "
                                             "민법 제4조, 구 민법 제5조, 같은 법 제6조")
    assert [bool(f["old_law"]) for f in found] == [True, False, True, False, True, True]


def test_annex_only_citation_keeps_the_law_name():
    assert _refs("산업재해보상보험법 시행령 [별표 6]") == ["산업재해보상보험법 시행령 [별표 6]"]
    assert _refs("[별표 1]") == ["[별표 1]"]


def test_decree_version_note_is_not_moved_to_the_parent_law():
    note = "(2007. 4. 11. 대통령령 제100호로 개정된 것)"
    found = citation_text.parse_statute_refs(f"근로기준법 시행령{note} 제2조, 같은 법 제3조")
    assert found[0]["version_note"] and found[1]["version_note"] is None and found[1]["old_law"] is None
    old = citation_text.parse_statute_refs(f"구 근로기준법 시행령{note} 제2조, 같은 법 제3조")
    assert (old[1]["old_law"], old[1]["version_note"]) == ("구", None)


def test_bare_article_after_issue_mark_is_not_read_as_the_preceding_decree():
    """roeum-crawler#120. 운영 200187: 제28조(퇴직금)는 근로기준법이지 시행령이 아니다."""
    assert _refs("가. 근로기준법 제19조, 근로기준법시행령 제31조 제1항 나. 제28조") == [
        ("근로기준법", "19", None, None), ("근로기준법시행령", "31", 1, None), "제28조"]


def test_bare_article_after_issue_mark_is_not_read_as_the_parent_law_either():
    """운영 104209: 판결요지상 제71조·제82조는 근로기준법이다. 시행규칙의 모법(산업안전보건법)으로 읽어도 틀린다."""
    found = _refs("가. 근로기준법 제70조 제1항, 산업안전보건법 제33조 제1항, 같은법시행규칙 제49조 "
                  "나. 제71조 제3항, 제32조 제4항 다. 제82조제50조")
    assert found[3:] == ["제71조", "제32조", "제82조", "제50조"]


def test_issue_mark_still_carries_a_law_and_a_decree_named_again():
    assert _refs("[1] 민법 제750조 [2] 제751조") == [("민법", "750", None, None), ("민법", "751", None, None)]
    # 같은 쟁점 안에서는 시행령을 이어받는다
    assert _refs("[1] 근로기준법 시행령 제30조, 제31조") == [
        ("근로기준법 시행령", "30", None, None), ("근로기준법 시행령", "31", None, None)]
    # 새 쟁점이라도 이름을 적으면 읽고, 버린 조 뒤의 이름 있는 인용에는 영향이 없다
    assert _refs("[1] 근로기준법 시행령 제30조 [2] 제28조 [3] 민법 제2조") == [
        ("근로기준법 시행령", "30", None, None), "제28조", ("민법", "2", None, None)]


@pytest.mark.parametrize("text", [
    "[1] 근로기준법 시행령 제30조 / 제31조",
    "근로기준법 시행령 제30조 제1항 제2호 가. 제31조",
    "근로기준법 시행령 제30조, 1. 제31조",
])
def test_separator_inside_an_issue_keeps_the_decree(text):
    assert [r[:2] for r in _refs(text)] == [("근로기준법 시행령", "30"), ("근로기준법 시행령", "31")]


@pytest.mark.parametrize("mark", ["[2]", "나.", "2."])
def test_new_issue_mark_drops_the_decree(mark):
    assert _refs(f"근로기준법 시행령 제30조 {mark} 제28조")[1:] == ["제28조"]


def test_same_law_still_resolves_after_a_dropped_bare_article():
    assert _refs("[1] 근로기준법 시행령 제30조 [2] 제28조 제29조 [3] 같은 법 제2조") == [
        ("근로기준법 시행령", "30", None, None), "제28조", "제29조", ("근로기준법", "2", None, None)]
