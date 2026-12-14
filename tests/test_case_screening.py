"""판례 키워드 수집 뒤 거르기(roeum-work#82): 순수 판정 함수와 키워드 경로의 저장 칸."""
import unittest
from unittest.mock import patch

from scripts.case.logic import keywords, list_scraper, screened_out, screening
from tests.test_case_keywords import fake_get, row
from tests.fakes import FakeDB
from tests.test_case_save_characterization import page, run, URL


def body(parties="", order="상고를 기각한다", extra=""):
    return f"<h4>【원고, 상고인】</h4><p>{parties}</p><h4>【주문】</h4><p>{order}</p><h4>【이유】</h4><p>{extra}</p>"


class StripTagsTest(unittest.TestCase):
    def test_removes_tags_and_turns_br_into_line_break(self):
        self.assertEqual(screening.strip_tags("가<br/>나<BR>다<b>라</b>"), "가\n나\n다라")


class PartyRuleTest(unittest.TestCase):
    def test_keeps_when_workers_comp_service_is_a_party_before_the_order(self):
        text = "【판시사항】 요약 【원고】 갑 【피고】 근로복지공단 【주문】 기각 【이유】 본문"
        v = screening.screen("A", text)
        self.assertEqual((v.excluded, v.score, v.reason), (False, 1, None))

    def test_excludes_other_insurers_and_corporations(self):
        v = screening.screen("A", "【원고】 갑 【피고】 국민건강보험공단 【주문】 기각 【이유】 근로복지공단 언급")
        self.assertEqual((v.excluded, v.reason), (True, screening.REASON_NOT_PARTY))

    def test_summary_before_the_party_block_does_not_count(self):
        self.assertTrue(screening.screen("A", "【판시사항】 근로복지공단 【원고】 갑 【피고】 인사혁신처장 【주문】 기각").excluded)

    def test_html_in_party_area_is_removed_first(self):
        self.assertFalse(screening.screen("A", "【피고】 <span>근로복지공단</span> 【주문】 기각").excluded)
        self.assertFalse(screening.screen("A", "【피고】 근로<b>복지</b>공단<br/>【주문】 기각").excluded)

    def test_old_industrial_accident_defendants_are_kept(self):
        for party in ("노동청 영월지방사무소장", "노동부 태백지방사무소장", "노동부태백지방사무소장", "서울노동사무소장"):
            self.assertFalse(screening.screen("A", f"【원고】 갑 【피고】 {party} 【주문】 기각").excluded, party)

    def test_other_ministries_and_pension_offices_stay_excluded(self):
        for party in ("지방고용노동청장", "서울지방고용노동청", "총무처장관", "공무원연금관리공단", "노동부장관", "보건복지부장관"):
            self.assertTrue(screening.screen("A", f"【원고】 갑 【피고】 {party} 【주문】 기각").excluded, party)

    def test_without_an_order_only_the_first_1000_chars_count(self):
        self.assertFalse(screening.screen("A", "가" * 900 + "근로복지공단").excluded)
        self.assertTrue(screening.screen("A", "가" * 1000 + "근로복지공단").excluded)


class BodyWordsRuleTest(unittest.TestCase):
    def test_three_keep_one_or_two_wait_for_review_zero_is_excluded(self):
        self.assertEqual(screening.screen("B", "피고인 갑").status, screening.EXCLUDE)
        for text in ("근로자", "피고인 근로자 입사"):
            v = screening.screen("B", text)
            self.assertEqual((v.status, v.review, v.excluded, v.reason), (screening.REVIEW, True, True, screening.REASON_LABOR_WORDS_FEW))
        v = screening.screen("B", "피고인 근로자 입사 퇴직")
        self.assertEqual((v.status, v.excluded, v.score, v.threshold), (screening.KEEP, False, 3, 3))

    def test_review_record_says_review_and_carries_the_rules_version(self):
        rec = screening.screen("B", "근로자").record()
        self.assertEqual((rec["verdict"], rec["rules_version"]), ("review", screening.RULES_VERSION))
        self.assertEqual(screening.screen("B", "없음").record()["verdict"], "out")

    def test_each_listed_word_counts(self):
        self.assertEqual(screening.count_labor_words(" ".join(screening.LABOR_WORDS)), len(screening.LABOR_WORDS))

    def test_job_change_and_discipline_words_count(self):
        for word in ("이직", "전직", "해고", "징계", "채용"):
            self.assertEqual(screening.count_labor_words(word), 1, word)
        self.assertEqual(screening.screen("B", "전직한 뒤 해고와 징계").status, screening.KEEP)
        self.assertEqual(screening.screen("B", "채용 공고").status, screening.REVIEW)

    def test_adopting_evidence_or_technology_is_not_hiring(self):
        for text in ("원심이 그 채용 증거들을 종합하여", "그 채용증거에 의하여", "제1심이 채용한 증거들에 의하면",
                     "원심이 채용하는 각 증거", "위 증거를 채용하여", "증인 갑의 증언은 믿기 어려워 채용하지 아니한다",
                     "이에 반하는 진술은 선뜻 채용할 수 없고", "증거로 채용할 수 없다", "Direct 방식을 채용하였고",
                     "Direct 방식이 채용되어", "제조 기술을 일부 채용하고"):
            self.assertEqual(screening.count_labor_words(text), 0, text)

    def test_hiring_people_still_counts(self):
        for text in ("직원으로 채용한 점", "연구원 10명을 채용하였다", "공무직 채용 면접", "원고를 채용하지 아니하였다",
                     "인력 채용에 지원하였다", "채용 통지서", "기술 인력을 채용"):
            self.assertEqual(screening.count_labor_words(text), 1, text)

    def test_hiring_next_to_evidence_words_still_counts(self):
        for text in ("원고의 진술은 채용 당시 약속과 다르다", "증인 채용담당자 갑의 증언", "믿지 아니한다. 채용 공고에 따르면",
                     "믿기 어렵다. 채용한 직원"):
            self.assertEqual(screening.count_labor_words(text), 1, text)

    def test_combined_non_compete_clause_is_not_a_job_change(self):
        for text in ("전직 및 경업금지 약정", "전직·경업금지 약정", "전직ㆍ경업 금지", "전직, 경업금지"):
            self.assertEqual(screening.count_labor_words(text), 0, text)

    def test_the_word_inside_another_word_is_not_counted(self):
        for text in ("피해고객에게", "피해고소인", "침해고의", "상해고의", "남해고속도로", "동해고령토광산", "장해고정판정",
                     "버스운전직", "기전직", "안전직영반장", "보안전직", "본인이직접", "베이직"):
            self.assertEqual(screening.count_labor_words(text), 0, text)
        for text in ("통상해고의", "피해고자의", "자동해고", "공동해고", "징계해고", "영업직 이직"):
            self.assertGreaterEqual(screening.count_labor_words(text), 1, text)

    def test_evidence_adoption_forms(self):
        for text in ("원심이 채용한 갑 제1호증", "원심이 채용하고 있는 증거", "원심이 채용한 위 각 증거", "원심이 채용한 감정결과",
                     "원심이 채용한 피의자신문조서", "원심이 채용한 증언", "채용한 제1심 증인", "채용한 1심증인", "채용한 아래의 증거",
                     "피고의 주장은 채용할 수 없다", "진술은 믿기 어렵고 채용하지 아니한다"):
            self.assertEqual(screening.count_labor_words(text), 0, text)
        for text in ("믿기 어렵고 채용한 직원", "진술은 채용한 직원"):
            self.assertEqual(screening.count_labor_words(text), 1, text)

    def test_hiring_that_looks_like_evidence_wording_still_counts(self):
        for text in ("면접 결과 채용하지 아니하였다", "채용된 감정평가사", "채용한 검증된 인력", "채용한 갑 제약회사",
                     "채용한 을 제조회사", "시험 결과로 채용한 직원", "추천 결과로 채용되었다"):
            self.assertEqual(screening.count_labor_words(text), 1, text)
        for text in ("채용한 감정결과를", "채용한 감정서에", "채용한 검증 결과", "감정 결과를 채용하여", "채용한 갑 제1호증"):
            self.assertEqual(screening.count_labor_words(text), 0, text)

    def test_every_non_compete_wording_is_not_a_job_change(self):
        for text in ("전직 또는 경업을 금지", "전직을 금지하는 약정", "전직·겸업금지", "전직제한약정"):
            self.assertEqual(screening.count_labor_words(text), 0, text)

    def test_accepted_limit_hiring_a_person_called_a_witness_is_dropped(self):
        # '증인을 채용한 것'은 사람을 고용했다는 증언일 수 있지만 증거 채택과 모양이 같아 세지 않는다.
        self.assertEqual(screening.count_labor_words("증인을 채용한 것이다"), 0)

    def test_former_officials_and_all_staff_are_not_a_job_change(self):
        for text in ("전직 대통령", "전직 국회의원의", "전직 검찰공무원의 부탁", "전직원을 대상으로"):
            self.assertEqual(screening.count_labor_words(text), 0, text)
        for text in ("경쟁회사로 전직한", "전직 시에는", "전직 직원"):
            self.assertEqual(screening.count_labor_words(text), 1, text)

    def test_the_search_keyword_itself_is_not_a_labor_word(self):
        verdict = screening.screen("B", "【사건명】전직금지가처분 ... 전직금지 의무 전직")
        self.assertEqual((verdict.status, verdict.score), (screening.REVIEW, 1))
        self.assertEqual(screening.screen("B", "전직금지가처분 전직 금지약정 전직금지").status, screening.EXCLUDE)

    def test_no_screened_search_keyword_scores_by_itself(self):
        # 검색어 문구 안에 노동 단어가 있으면 그 검색어로 잡힌 판례는 거르기 점수를 공짜로 얻는다.
        from scripts.case.logic import keywords
        for (word, _), rule in keywords.SCREEN_RULES.items():
            if rule == screening.RULE_B:
                self.assertEqual(screening.count_labor_words(word), 0, word)

    def test_staff_work_and_breach_of_trust_are_not_labor_words(self):
        self.assertEqual(screening.count_labor_words("직원 근무 업무상배임 직원 근무"), 0)
        self.assertEqual(screening.screen("B", "직원 근무 직원 근무").status, screening.EXCLUDE)

    def test_breach_of_trust_sends_a_zero_score_to_review(self):
        for text in ("업무상배임", "업무상 배임", "업무상\n배임", "업무상<br/>배임"):
            v = screening.screen("B", f"피고인의 {text} 죄")
            self.assertEqual((v.status, v.score, v.reason), (screening.REVIEW, 0, screening.REASON_BREACH_OF_TRUST), text)
            self.assertEqual(v.record()["verdict"], "review")
        self.assertEqual(screening.screen("B", "업무상횡령 배임").status, screening.EXCLUDE)

    def test_breach_of_trust_does_not_change_a_scored_verdict(self):
        few = screening.screen("B", "근로자 업무상배임 업무상배임 업무상배임")
        self.assertEqual((few.status, few.score, few.reason), (screening.REVIEW, 1, screening.REASON_LABOR_WORDS_FEW))
        many = screening.screen("B", "근로자 입사 퇴직 업무상배임")
        self.assertEqual((many.status, many.score, many.reason), (screening.KEEP, 3, None))

    def test_hiring_as_a_pretext_is_not_a_labor_word(self):
        for text in ("직원채용을 가장하여 개인정보를 입수", "직원 채용을 가장한 전화",
                     "직원채용과 관련하여 공소외 1의 학적을 조회하는 것처럼 작성한"):
            self.assertEqual(screening.count_labor_words(text), 0, text)

    def test_hiring_disputes_near_the_pretext_wording_still_count(self):
        for text in ("직원 채용을 가장 중요하게 여겼다", "직원채용과 관련하여 금품을 받았다", "직원채용과 관련하여 다투었다. 조회하는 것처럼",
                     "공무직 채용 면접위원", "공무직 채용 면접응시자"):
            self.assertEqual(screening.count_labor_words(text), 1, text)

    def test_threshold_is_a_setting(self):
        with patch.object(screening, "LABOR_WORDS_MIN_TOTAL", 5):
            self.assertEqual(screening.screen("B", "근로자 입사 퇴직").status, screening.REVIEW)

    def test_tags_do_not_split_words(self):
        self.assertFalse(screening.screen("B", "근<b>로</b>자 근로자<br/>입사").excluded)  # 3회


class PhraseRuleTest(unittest.TestCase):
    def test_spaces_are_removed_and_two_mentions_are_needed(self):
        self.assertTrue(screening.screen("phrase", "직장 내 괴롭힘이 있었다", "직장 내 괴롭힘").excluded)
        v = screening.screen("phrase", "직장 내\n괴롭힘 그리고 직 장내괴롭힘", "직장 내 괴롭힘")
        self.assertEqual((v.excluded, v.score, v.rule), (False, 2, "phrase:직장내괴롭힘"))

    def test_harassment_and_sexual_harassment_are_counted_separately(self):
        text = "직장 내 괴롭힘 직장 내 괴롭힘 직장 내 성희롱"
        self.assertFalse(screening.screen("phrase", text, "직장 내 괴롭힘").excluded)
        self.assertTrue(screening.screen("phrase", text, "직장 내 성희롱").excluded)


class VerdictRecordTest(unittest.TestCase):
    def test_record_carries_rule_score_threshold_and_reason(self):
        out = screening.screen("B", "없음").record()
        self.assertEqual(out, {"rule": "B", "score": 0, "threshold": 3, "reason": screening.REASON_LABOR_WORDS,
                               "verdict": "out", "rules_version": screening.RULES_VERSION})
        self.assertIsNone(screening.screen("B", "근로자 입사 퇴직").record()["reason"])

    def test_unknown_rule_is_an_error(self):
        with self.assertRaises(ValueError):
            screening.screen("Z", "x")


class KeywordRulesTest(unittest.TestCase):
    def test_priority_keywords_and_screen_marks(self):
        names = keywords.CASE_NAME_KEYWORDS
        for word in ("해고", "재심판정", "전보", "단체교섭", "요양", "장해", "구직급여", "위치정보"):
            self.assertIn(word, names)
        for word in ("부당해고", "최저임금법위반", "근로자퇴직급여보장법위반"):  # 다른 검색어에 포함됨
            self.assertNotIn(word, names)
        self.assertEqual(keywords.screen_rule("요양", 1), "A")
        self.assertEqual(keywords.screen_rule("영업비밀", 1), "B")
        self.assertEqual(keywords.screen_rule("직장 내 성희롱", 2), "phrase")
        self.assertIsNone(keywords.screen_rule("해고", 1))
        for key in keywords.SCREEN_RULES:
            self.assertIn(key, keywords.keyword_searches())

    def test_public_servant_and_teacher_discipline_is_rejected(self):
        for name in ("해임처분취소", "파면처분취소", "견책처분취소", "감봉처분취소", "교원소청심사위원회결정취소"):
            self.assertEqual(keywords.rejection_reason(row("1", name)), "public_discipline", name)
        self.assertIsNone(keywords.rejection_reason(row("1", "징계해고무효확인")))
        for name in ("감봉징계무효확인", "견책징계무효확인", "해임무효확인", "해임처분 무효확인 등"):  # 사기업 사건은 받는다
            self.assertIsNone(keywords.rejection_reason(row("1", name)), name)

    def test_searches_ask_the_api_for_court_judgments_only(self):
        seen = []

        def get(url, params=None, timeout=None, **_):
            seen.append(params)
            return fake_get({})(url, params=params)

        list_scraper.collect_keyword_items(set(), get=get, pause_seconds=0, should_stop=lambda: len(seen) >= 3)
        self.assertTrue(seen and all(p["datSrcNm"] == "대법원" for p in seen))

    def test_list_items_carry_the_screen_rule(self):
        get = fake_get({("요양", 1): [row("1", "요양불승인처분취소")], ("직장 내 성희롱", 2): [row("2", "손해배상(기)")],
                        ("해고", 1): [row("3")]})
        items = {i["url"].rsplit("=", 1)[1]: i for i in list_scraper.collect_keyword_items(set(), get=get, pause_seconds=0)}
        self.assertEqual(items["1"]["screens"], [{"rule": "A", "phrase": "요양"}])
        self.assertEqual(items["2"]["screens"], [{"rule": "phrase", "phrase": "직장 내 성희롱"}])
        self.assertEqual(items["3"]["screens"], [])

    def test_a_case_found_by_several_searches_keeps_every_screening_alternative(self):
        get = fake_get({("직장 내 괴롭힘", 2): [row("1", "손해배상(기)")], ("직장 내 성희롱", 2): [row("1", "손해배상(기)")],
                        ("영업비밀", 1): [row("2", "영업비밀침해")], ("개인정보", 1): [row("2", "영업비밀침해")],
                        ("해고", 1): [row("3", "해고무효확인")], ("개인정보", 1): [row("2", "영업비밀침해"), row("3", "해고무효확인")]})
        items = {i["url"].rsplit("=", 1)[1]: i for i in list_scraper.collect_keyword_items(set(), get=get, pause_seconds=0)}
        self.assertEqual([s["phrase"] for s in items["1"]["screens"]], ["직장 내 괴롭힘", "직장 내 성희롱"])
        self.assertEqual(items["3"]["screens"], [])  # 규칙 없는 검색어로도 잡힌 건 거르지 않는다

    def test_workplace_abuse_case_names_are_not_rejected_as_sexual_violence(self):
        self.assertIsNone(keywords.rejection_reason(row("1", "성폭력범죄의처벌등에관한특례법위반(업무상위력등에의한추행)")))
        self.assertEqual(keywords.rejection_reason(row("1", "성폭력범죄의처벌등에관한특례법위반(강간)")), "non_labor")


class SaveTest(unittest.TestCase):
    def hit(self, rule, phrase=""):
        item = {"url": URL, "name": "x", "acquisition_query": "prec:query=x", "data_provider": "대법원"}
        return {**item, "screens": [{"rule": rule, "phrase": phrase}]} if rule else item

    def long(self, parties):
        return body(parties, extra="가" * 600)

    def test_excluded_case_is_not_stored_but_leaves_a_light_record(self):
        result, db = run(page(body=self.long("피고 국민건강보험공단")), url=self.hit("A", "요양"))
        self.assertEqual(db["case"].docs, [])
        self.assertEqual((result["status"], result["action"]), ("success", "no_change"))
        (rec,) = db[screened_out.COLLECTION].docs
        self.assertEqual((rec["doc_id"], rec["keyword"], rec["rule"], rec["score"], rec["threshold"], rec["reason"]),
                         ("900", "요양", "A", 0, 1, "not_workers_comp_party"))
        self.assertEqual(rec["acquisition_query"], "prec:query=x")
        self.assertTrue(rec["screened_at"].endswith("+09:00"))
        self.assertNotIn("content", rec)

    def test_record_is_overwritten_not_duplicated(self):
        _, db = run(page(body=self.long("피고 갑")), url=self.hit("B"))
        _, db = run(page(body=self.long("피고 갑")), db=db, url=self.hit("B"))
        self.assertEqual(len(db[screened_out.COLLECTION].docs), 1)

    def test_kept_case_is_stored_without_any_screening_fields(self):
        result, db = run(page(body=self.long("피고 근로복지공단")), url=self.hit("A", "요양"))
        self.assertEqual(result["action"], "insert")
        self.assertTrue(db["case"].docs and db[screened_out.COLLECTION].docs == [])
        for d in db["case"].docs:
            self.assertFalse({"excluded", "excluded_reason", "screen_rule", "screen_score"} & set(d["metadata"]))
            self.assertNotIn("is_searchable", d["metadata"])

    def test_keywords_without_a_rule_are_stored(self):
        _, db = run(page(body=self.long("피고 갑")), url=self.hit(None))
        self.assertTrue(db["case"].docs and db[screened_out.COLLECTION].docs == [])

    def test_any_passing_alternative_keeps_the_case(self):
        text = "직장 내 괴롭힘 직장 내 성희롱 직장 내 성희롱"
        hit = {**self.hit(None), "screens": [{"rule": "phrase", "phrase": "직장 내 괴롭힘"},
                                             {"rule": "phrase", "phrase": "직장 내 성희롱"}]}
        _, db = run(page(body=body(text, extra="가" * 600)), url=hit)
        self.assertTrue(db["case"].docs and db[screened_out.COLLECTION].docs == [])

    def test_metadata_only_result_is_not_screened_or_recorded(self):
        result, db = run(page(body="<p>본문 없음</p>"), url=self.hit("B"))
        self.assertEqual(db[screened_out.COLLECTION].docs, [])

    def test_a_case_already_in_case_is_refilled_without_screening_or_a_record(self):
        # 저장된 판례(save_incomplete 재수집 포함)는 거르기 규칙이 지금 제외라고 해도 채우기만 하고 기록을 쓰지 않는다
        db = FakeDB()
        db["case"].docs.append({"doc_id": "900", "metadata": {"is_active": True, "save_incomplete": True}})
        result, db = run(page(body=self.long("피고 국민건강보험공단")), db=db, url=self.hit("A", "요양"))
        self.assertEqual((result["status"], result["action"]), ("success", "insert"))
        self.assertTrue(result["skipped_screening"])
        self.assertEqual(db[screened_out.COLLECTION].docs, [])
        self.assertTrue(len(db["case"].docs) > 1)

    def test_case_lookup_happens_only_for_keyword_hits_with_screens(self):
        with patch.object(screened_out, "in_case") as lookup:
            result, db = run(page(body=self.long("피고 갑")), url=self.hit(None))     # 거르기 규칙 없음
        lookup.assert_not_called()
        self.assertNotIn("skipped_screening", result)

    def test_load_ids_leaves_out_ids_that_already_have_an_active_case_row(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([{"doc_id": "1", "verdict": "out"}, {"doc_id": "2", "verdict": "review"},
                                                 {"doc_id": "3", "verdict": "out"}])
        db["case"].docs.extend([{"doc_id": "1", "metadata": {"is_active": True, "save_incomplete": True}},
                                {"doc_id": "3", "metadata": {"is_active": False}}])
        self.assertEqual(screened_out.load_ids(db), {"2", "3"})

    def test_a_missing_or_inactive_case_row_is_still_screened(self):
        db = FakeDB()
        db["case"].docs.append({"doc_id": "900", "metadata": {"is_active": False}})
        result, db = run(page(body=self.long("피고 국민건강보험공단")), db=db, url=self.hit("A", "요양"))
        self.assertEqual(result["action"], "no_change")
        self.assertEqual(len(db[screened_out.COLLECTION].docs), 1)

    def test_unreadable_case_row_fails_the_document(self):
        with patch.object(screened_out, "in_case", side_effect=RuntimeError("down")):
            result, db = run(page(body=self.long("피고 갑")), url=self.hit("B"))
        self.assertEqual((result["status"], db["case"].docs, db[screened_out.COLLECTION].docs), ("failed", [], []))

    def test_failed_record_save_is_a_failure(self):
        with patch.object(screened_out, "save", return_value=False):
            result, db = run(page(body=self.long("피고 갑")), url=self.hit("B"))
        self.assertEqual(result["status"], "failed")
        self.assertEqual(db["case"].docs, [])


class ScreenedOutStoreTest(unittest.TestCase):
    def test_load_ids_returns_recorded_ids_and_survives_a_read_failure(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append({"doc_id": "5"})
        self.assertEqual(screened_out.load_ids(db), {"5"})
        with patch("scripts.core.database.mongo_client.get_mongo_db", side_effect=RuntimeError("down")):
            self.assertEqual(screened_out.load_ids(), set())

    def test_listing_skips_recorded_ids_and_counts_them_as_known(self):
        get = fake_get({("해고", 1): [row("1"), row("2")]})
        items = list_scraper.collect_keyword_items(set(), get=get, pause_seconds=0, skip_ids={"1"})
        self.assertEqual([i["url"].rsplit("=", 1)[1] for i in items], ["2"])


if __name__ == "__main__":
    unittest.main()


class ReviewSaveTest(unittest.TestCase):
    def test_review_case_is_not_stored_and_leaves_a_review_record(self):
        hit = {"url": URL, "name": "x", "acquisition_query": "prec:query=영업비밀", "data_provider": "대법원",
               "screens": [{"rule": "B", "phrase": "영업비밀"}]}
        result, db = run(page(body=body("피고인 갑", extra="근로자 " + "가" * 600)), url=hit)
        self.assertEqual(db["case"].docs, [])
        self.assertEqual((result["status"], result["action"]), ("success", "no_change"))
        (rec,) = db[screened_out.COLLECTION].docs
        self.assertEqual((rec["verdict"], rec["score"], rec["rules_version"]), ("review", 1, screening.RULES_VERSION))

    def test_several_alternatives_prefer_keep_over_review_over_exclude(self):
        from scripts.case.logic.scraper import screen_keyword_hit
        chunks = [{"title": "이유", "text": "근로자 입사 직장 내 괴롭힘", "metadata": {}}]
        hit = {"screens": [{"rule": "phrase", "phrase": "직장 내 성희롱"}, {"rule": "B", "phrase": "x"}]}
        self.assertEqual(screen_keyword_hit(hit, chunks).status, screening.REVIEW)
