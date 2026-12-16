"""행정해석·판정·재결의 판례 인용(crawler#125)과 대법원 변경 표시 후보. 본문은 운영 표본에서 옮긴 개인정보 없는 문장."""
from scripts.core.relations import change_candidates as cc
from scripts.core.relations import decision_citation as dc


def keys(text):
    return [r["key"] for r in dc.strict_case_refs(text)]


def test_court_and_docket_are_linked():
    assert keys("있음 (대법원 2008. 10. 9. 선고 2008도5984 판결)") == ["casenum:대법원|2008도5984"]
    assert keys("판시(대구지방법원 2001.2.7. 선고 2000나15782 판결, 대전지방법원 2004.5.4. 2004가소2879)") == \
        ["casenum:대구지방법원|2000나15782", "casenum:대전지방법원|2004가소2879"]
    assert keys("1992년 대법원판결 92다11824") == ["casenum:대법원|92다11824"]


def test_constitutional_court_without_court_word():
    assert keys("헌재결 1997.11.27. 96헌바 12") == ["casenum:헌법재판소|96헌바12"]


def test_serial_list_inherits_court():
    assert keys("대법원 2010다1, 2011다2 판결") == ["casenum:대법원|2010다1", "casenum:대법원|2011다2"]


def test_numbers_in_plain_sentences_are_not_cases():
    for text in ("임금 30만 1천원 및 20만 2", "2024년 4월부터 13명이고 85", "45경 1,200", "12주간 1회 11시경 20"):
        assert keys(text) == []


def test_missing_or_fake_court_is_skipped():
    assert keys("같은 취지 95다20348") == []                       # 법원 없음
    assert keys("청탁금지방법원 2019부해123") == []                  # 법원도 사건부호도 아님
    assert keys("피고는 대법원에 상고했다. 그 뒤 한참 지나 2005다24646 이다") == []  # 법원과 번호가 멀고 문장이 끊김


def test_doc_collects_unique_edges_and_owner_shape():
    rows = [{"doc_type": "판정요지", "article_number": "1", "content": "대법원 2002. 6. 14. 선고 99다61378 판결",
             "content_hash": "a", "metadata": {"effective": "2020-01-02"}},
            {"doc_type": "판정사항", "article_number": "1", "content": "대법원 2002. 6. 14. 선고 99다61378 판결 참조",
             "content_hash": "b"}]
    found = dc.build_decision_doc("nlrc_decision", "nlrc_1", rows, now="2026-12-17T00:00:00+09:00")
    assert found["_id"] == "case_citation:doc:nlrc_decision:nlrc_1"
    assert found["kind"] == "case_citation" and found["to_keys"] == ["casenum:대법원|99다61378"]
    assert found["owner"] == {"key": "doc:nlrc_decision:nlrc_1", "collection": "nlrc_decision", "doc_id": "nlrc_1",
                              "case_key": None, "decided_at": "2020-01-02"}
    assert found["edges"] == [{"type": "판례", "to": {"key": "casenum:대법원|99다61378"}, "text": found["edges"][0]["text"]}]
    assert dc.build_decision_doc("nlrc_decision", "x", [{"doc_type": "판정요지", "content": "인용 없음"}]) is None


def test_is_current_changes_with_text():
    rows = [{"doc_type": "이유", "content": "대법원 2015두41289 판결", "content_hash": "h1"}]
    stored = dc.build_decision_doc("committee_decision", "e1", rows)
    assert dc.is_current(stored, rows)
    assert not dc.is_current(stored, [{**rows[0], "content_hash": "h2"}])
    assert not dc.is_current(None, rows)


# ---- 변경 표시 후보 ----
DECIDER = "대법원 2013. 12. 18. 선고 2012다89399 전원합의체 판결"
BODY = ("2. 판단 … 이 사건에 대한 판단은 다음과 같다. 통상임금에 해당한다고 판단한 대법원 2007. 6. 15. 선고 2006다13070 판결 등을 비롯한 "
        "같은 취지의 판결들은 이 판결의 견해에 배치되는 범위 내에서 이를 모두 변경하기로 한다. 3. 결론")


def test_candidate_from_en_banc_sentence():
    rows = cc.candidates(1, DECIDER, [{"doc_type": "이유", "content": BODY}])
    assert [(r["decider_key"], r["target_key"], r["status"]) for r in rows] == \
        [("casenum:대법원|2012다89399", "casenum:대법원|2006다13070", "pending")]
    assert rows[0]["decider_decided_at"] == "2013-12-18" and rows[0]["sentence"].startswith("통상임금")


def test_lower_court_and_non_en_banc_and_other_meaning_are_ignored():
    lower = "대구고법 2024. 3. 27. 선고 2023나13849 판결 : 확정"
    assert cc.candidates(1, lower, [{"doc_type": "이유", "content": "제1심판결을 위와 같이 변경하기로 하여 주문과 같이 판결한다."}]) == []
    assert cc.candidates(2, "대법원 2011. 3. 24. 선고 2010다92148 판결",
                         [{"doc_type": "이유", "content": "관리방식을 위탁관리로 변경하기로 결의한 후"}]) == []
    assert cc.declaration_sentences("관리방식을 위탁관리로 변경하기로 결의한 후 입주자 동의를 받았다.") == []


def test_self_reference_and_unreadable_number_and_their_court_name():
    body = "당원 1959.12.17. 선고 4292민상814 판결은 이를 변경한다. 또 대법원 2013. 12. 18. 선고 2012다89399 전원합의체 판결 중 이 부분은 변경하기로 한다."
    rows = cc.candidates(3, DECIDER, [{"doc_type": "이유", "content": body}])
    assert [r["target_key"] for r in rows] == [""]
    assert rows[0]["note"] == "사건번호를 읽지 못함"  # 자기 자신은 대상에서 빼고, 못 읽은 문장은 사람이 보게 남긴다


def test_csv_round_trip_only_confirmed_with_reviewer():
    rows = cc.candidates(1, DECIDER, [{"doc_type": "이유", "content": BODY}])
    text = cc.to_csv(rows)
    assert cc.confirmed_targets(text) == {}
    reviewed = text.replace("pending", "confirmed").replace(",,,", ",홍길동,2026-12-18,", 1)
    assert cc.confirmed_targets(reviewed) == {"casenum:대법원|2006다13070": ["casenum:대법원|2012다89399"]}

# ---- 1차 리뷰 반영 ----
def test_constitutional_court_is_not_inherited_by_ordinary_docket():
    assert keys("헌재 2004헌바1, 2006다2") == ["casenum:헌법재판소|2004헌바1"]
    assert keys("대법원 2004다1, 2006다2") == ["casenum:대법원|2004다1", "casenum:대법원|2006다2"]

def test_old_and_family_case_codes_are_read():
    assert keys("대법원 1988. 5. 10. 선고 87다카2429 판결") == ["casenum:대법원|87다카2429"]
    for code in ("므", "스", "르", "드", "느", "추", "그", "오", "카", "재다", "모", "다카", "누", "두", "도", "마", "라"):
        assert keys(f"대법원 2010{code}123 판결") == [f"casenum:대법원|2010{code}123"], code
    assert keys("대법원 2010부해123 판결") == []

def test_unknown_collection_fails_before_anything_is_written():
    import pytest
    from scripts.core.relations import cli
    class Boom:
        def __getitem__(self, name):
            raise AssertionError("DB 를 건드리면 안 됨")
    with pytest.raises(ValueError):
        dc.run_decision_sync(Boom(), apply=True, collections=["interpretation", "nope"])
    class Args: apply = False; owner = ""; collection = "interpretation,nope"; force = False; sample = 0
    cli._db = lambda: Boom()
    assert cli.cmd_sync_decisions(Args()) == 2

def test_generic_change_sentence_and_order_are_not_candidates():
    plain = [{"doc_type": "이유", "content": "원심판결 중 피고 패소 부분을 다음과 같이 변경한다."}]
    assert cc.candidates(1, DECIDER, plain) == []
    order = [{"doc_type": "주문", "content": "대법원 2007. 6. 15. 선고 2006다13070 판결 중 이 부분을 변경한다."}]
    assert cc.candidates(1, DECIDER, order) == []
    assert cc.declaration_sentences("제1심판결을 변경한다. 피고는 지급하라.") == []
    assert len(cc.declaration_sentences("대법원 2007. 6. 15. 선고 2006다13070 판결은 이를 변경한다.")) == 1

def test_cited_precedent_before_paren_period_is_not_a_target():
    body = ("임금이 아니다(대법원 2005. 9. 9. 선고 2004다41217 판결 참조). 그러나 대법원 2007. 6. 15. 선고 2006다13070 판결은 "
            "이 판결의 견해에 배치되는 범위 내에서 변경하기로 한다.")
    rows = cc.candidates(1, DECIDER, [{"doc_type": "이유", "content": body}])
    assert [r["target_key"] for r in rows] == ["casenum:대법원|2006다13070"]

def test_decided_at_of_uses_effective_or_none():
    assert dc.decided_at_of([{"metadata": {}}, {"metadata": {"effective": "2020-01-02"}}]) == "2020-01-02"
    assert dc.decided_at_of([{"metadata": {}}, {}]) is None


def test_daepan_and_daegyeol_abbreviations_are_courts():
    assert keys("대판 2001.10.23, 2001다25184") == ["casenum:대법원|2001다25184"]
    assert keys("대결 2010.1.1, 2009마12") == ["casenum:대법원|2009마12"]
    assert keys("원대판 2001.10.23, 2001다25184") == []


def test_discard_declaration_is_a_change_declaration():
    assert len(cc.declaration_sentences("대법원 2007. 6. 15. 선고 2006다13070 판결은 폐기한다.")) == 1
    assert len(cc.declaration_sentences("대법원 2007. 6. 15. 선고 2006다13070 판결은 이를 폐기하기로 한다.")) == 1
    assert cc.declaration_sentences("이 사건 서류를 폐기한다.") == []
    rows = cc.candidates(1, DECIDER, [{"doc_type": "이유", "content": "대법원 2007. 6. 15. 선고 2006다13070 판결은 폐기한다."}])
    assert [r["target_key"] for r in rows] == ["casenum:대법원|2006다13070"]


def test_change_sentence_with_party_words_but_case_number_stays_candidate():
    body = "피고의 주장에 부합하는 대법원 2006. 1. 1. 선고 2005다1 판결은 이 판결과 배치되는 범위에서 변경한다."
    rows = cc.candidates(1, DECIDER, [{"doc_type": "이유", "content": body}])
    assert [r["target_key"] for r in rows] == ["casenum:대법원|2005다1"]
    order = "대법원 2006. 1. 1. 선고 2005다1 판결에 따라 원심판결 중 피고 패소 부분을 다음과 같이 변경한다."
    assert cc.declaration_sentences(order) == []


# --- 3차 리뷰: 선언 꼴 한 출처·판례 나열 이어받기 ---
class _FakeCursor(list):
    pass


class _FakeCollection:
    def __init__(self, rows):
        self.rows, self.flt = rows, None

    def find(self, flt, projection=None):
        import re
        self.flt = flt
        pattern = flt["content"]["$regex"]
        return [r for r in self.rows if re.search(pattern, r["content"])]


def _case_row(content):
    return {"doc_id": 1, "doc_type": "이유", "sub_title": "대법원 2020. 1. 1. 선고 2018다1 전원합의체 판결", "content": content}


def test_declaration_not_at_sentence_end_is_not_candidate():
    text = "대법원 1990. 1. 1. 선고 90다1 판결을 변경한다고 하더라도 결론은 같다. 폐기한다면 곤란하다."
    assert cc.declaration_sentences(text) == []


def test_declaration_sentence_is_whole_sentence():
    text = "앞 문장이다. 대법원 1990. 1. 1. 선고 90다1 판결은 이 판결의 견해와 배치되는 범위 내에서 변경하기로 한다. 뒤 문장이다."
    assert cc.declaration_sentences(text) == [
        "대법원 1990. 1. 1. 선고 90다1 판결은 이 판결의 견해와 배치되는 범위 내에서 변경하기로 한다"]


def test_collect_prefilter_finds_sangdang_form():
    row = _case_row("대법원 1990. 1. 1. 선고 90다1 판결을 변경함이 상당하다.")
    collection = _FakeCollection([row])
    rows = cc.collect({"case": collection})
    assert [r["target_key"] for r in rows] == ["casenum:대법원|90다1"]


def test_prefilter_and_sentence_regex_share_one_list():
    import re
    for form in ("변경하기로 한다", "변경한다", "폐기하기로 한다", "폐기한다", "변경함이 상당하다", "변경함이 타당하다", "변경함이 상당하다"):
        text = f"대법원 1990. 1. 1. 선고 90다1 판결을 {form}."
        assert cc._DECLARE.search(text) and re.search(cc.MONGO_PATTERN, text), form
    assert cc._DECLARE.pattern == cc.MONGO_PATTERN


def test_four_case_list_all_linked():
    text = ("대법원 1990. 1. 1. 선고 90다1 판결, 대법원 1991. 2. 2. 선고 91다2 판결, 1992. 3. 3. 선고 92다3 판결, "
            "같은 날 선고 92다4 판결 등")
    assert keys(text) == ["casenum:대법원|90다1", "casenum:대법원|91다2", "casenum:대법원|92다3", "casenum:대법원|92다4"]


def test_round4_sentence_stops_at_declaration_and_gap_and_nbsp():
    from scripts.core.relations import change_candidates as cc
    from scripts.core.relations.decision_citation import scan_case_refs
    import re as _re
    text = "대법원 1990. 1. 1. 선고 90다1 판결은 이를 변경하기로 한다”는 취지이고, 이 사건 대법원 2000. 1. 1. 선고 99다5 판결이 그렇다."
    sentences = cc.declaration_sentences(text)
    assert sentences and "99다5" not in sentences[0]
    keys = [r for r in scan_case_refs("대법원 2010. 1. 1. 선고 2010다1 판결은 2011다2 판결과 같은 취지")[0]]
    assert not any("2011다2" in str(k) for k in keys)
    assert _re.search(cc.MONGO_PATTERN, "판결은 이를 변경하기로\u00a0한다.")
    assert _re.search(cc.MONGO_PATTERN, "판결은 이를 변경함이\u3000상당하다.")
