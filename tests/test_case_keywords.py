"""판례 키워드 보강(#61): 제공처·비노동 제외, 참조 법령 목록과 중복 제거, 보강분의 출처·검색 제외 표시."""
import asyncio
import time
import unittest
from unittest.mock import patch

from tests.fakes import FakeDB
from scripts.case.logic import screened_out, keywords, list_scraper
from scripts.core.run_report import start_run_report
from tests.test_case_save_characterization import URL, page, run


def row(seq, name="부당해고구제재심판정취소", provider="대법원"):
    return {"판례일련번호": seq, "사건명": name, "데이터출처명": provider}


class Response:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


def fake_get(by_query, calls=None):
    def get(url, params=None, timeout=None, **_):
        if calls is not None:
            calls.append((params["query"], params["search"]))
        rows = by_query.get((params["query"], params["search"]), [])
        return Response({"PrecSearch": {"totalCnt": str(len(rows)), "prec": rows}})
    return get


class RuleTest(unittest.TestCase):
    def test_only_court_judgments_are_accepted(self):
        self.assertIsNone(keywords.rejection_reason(row("1")))
        for provider in ("근로복지공단산재판례", "국세법령정보시스템", "지방세법령정보시스템", ""):
            self.assertEqual(keywords.rejection_reason(row("1", provider=provider)), "provider", provider)

    def test_non_labor_case_names_are_rejected(self):
        for name in ("요양급여비용환수처분취소", "국민건강보험 부당이득", "사실혼파기 손해배상(산)", "변호사징계취소",
                     "법인세부과처분취소", "임대차보증금", "대여금"):
            self.assertEqual(keywords.rejection_reason(row("1", name)), "non_labor", name)
        for name in ("요양급여불승인처분취소", "임금", "손해배상(산)", "퇴직금", "해고무효확인", "영업양도 고용승계"):
            self.assertIsNone(keywords.rejection_reason(row("1", name)), name)

    def test_searches_cover_case_names_and_body_terms(self):
        searches = keywords.keyword_searches()
        self.assertIn(("해고", keywords.SEARCH_BY_NAME), searches)
        self.assertIn(("근로복지공단", keywords.SEARCH_BY_BODY), searches)
        self.assertEqual(len(searches), len(set(searches)))
        names = keywords.CASE_NAME_KEYWORDS
        self.assertEqual([(a, b) for a in names for b in names if a != b and a in b], [])
        self.assertEqual(keywords.search_label("임금", 1), "prec:query=임금")
        self.assertEqual(keywords.search_label("근로복지공단", 2), "prec:body=근로복지공단")


class InventionKeywordTest(unittest.TestCase):
    """'직무발명' 사건명으로 온 판례는 거르지 않는다(12-10 예은 님, roeum-work#82)."""

    def items(self, by_query):
        got = list_scraper.collect_keyword_items(set(), get=fake_get(by_query), pause_seconds=0)
        return {i["url"].rsplit("=", 1)[1]: i for i in got}

    def test_searched_by_case_name_without_a_screen_rule(self):
        self.assertIn(("직무발명", keywords.SEARCH_BY_NAME), keywords.keyword_searches())
        self.assertIsNone(keywords.screen_rule("직무발명", keywords.SEARCH_BY_NAME))
        item = self.items({("직무발명", 1): [row("1", "직무발명보상금")]})["1"]
        self.assertEqual((item["screens"], item["acquisition_query"]), ([], "prec:query=직무발명"))

    def test_a_hit_also_found_by_a_screened_word_is_not_screened(self):
        # 영업비밀([B])로 먼저 잡혀도 직무발명으로도 잡히면 거르기 대안을 비운다.
        hit = row("1", "직무발명보상금 및 영업비밀침해금지")
        item = self.items({("영업비밀", 1): [hit], ("직무발명", 1): [hit]})["1"]
        self.assertEqual(item["screens"], [])
        self.assertEqual(item["acquisition_query"], "prec:query=영업비밀")

    def test_an_excluded_record_does_not_block_the_no_screen_search(self):
        # 영업비밀([B])로 제외 기록이 남아 건너뛰어도 직무발명 검색에서는 거르기 없이 다시 받는다(검색 순서와 무관).
        hit = row("1", "직무발명보상금 및 영업비밀침해금지")
        other = row("2", "영업비밀침해금지")
        got = list_scraper.collect_keyword_items(
            set(), get=fake_get({("영업비밀", 1): [hit, other], ("직무발명", 1): [hit]}), pause_seconds=0,
            skip_ids={"1", "2"})
        self.assertEqual([(i["url"].rsplit("=", 1)[1], i["screens"], i["acquisition_query"]) for i in got],
                         [("1", [], "prec:query=직무발명")])

    def test_a_case_a_person_rejected_stays_skipped(self):
        got = list_scraper.collect_keyword_items(
            set(), get=fake_get({("직무발명", 1): [row("1", "직무발명보상금")]}), pause_seconds=0,
            skip_ids={"1"}, rejected_ids={"1"})
        self.assertEqual(got, [])

    def test_rejected_ids_are_only_manual_out_records(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([{"doc_id": "1", "verdict": "out", "manual_verdict": "out"},
                                                 {"doc_id": "2", "verdict": "out"}])
        self.assertEqual(screened_out.load_rejected_ids(db), {"1"})


class KeywordListTest(unittest.TestCase):
    def test_new_court_judgments_only_with_first_matching_query(self):
        get = fake_get({
            ("해고", 1): [row("1"), row("2"), row("3", provider="국세법령정보시스템")],
            ("임금", 1): [row("2"), row("4", "대여금"), row("5", "임금")],
            ("근로복지공단", 2): [row("6", "구상금", "근로복지공단산재판례"), row("7", "구상금")],
        })
        known = {list_scraper.DETAIL_URL.format(seq="1")}
        items = list_scraper.collect_keyword_items(known, get=get, pause_seconds=0)
        got = {i["url"].rsplit("=", 1)[1]: (i["acquisition_query"], i["data_provider"]) for i in items}
        self.assertEqual(got, {"2": ("prec:query=해고", "대법원"),
                               "5": ("prec:query=임금", "대법원"),
                               "7": ("prec:body=근로복지공단", "대법원")})

    def test_searches_run_one_at_a_time_with_a_pause_between(self):
        calls, slept = [], []
        list_scraper.collect_keyword_items(set(), get=fake_get({}, calls), sleep=slept.append)
        self.assertEqual(calls, keywords.keyword_searches())
        self.assertEqual(slept, [list_scraper.KEYWORD_PAUSE_SECONDS] * (len(calls) - 1))

    def test_one_failing_query_is_recorded_and_others_continue(self):
        report = start_run_report("case")
        base = fake_get({("임금", 1): [row("8", "임금")]})

        def get(url, params=None, timeout=None, **kw):
            if params["query"] == "해고":
                raise ConnectionError("reset")
            return base(url, params=params, timeout=timeout)

        with patch("scripts.core.run_report.time.sleep"):
            items = list_scraper.collect_keyword_items(set(), get=get, pause_seconds=0)
        self.assertEqual(len(items), 1)
        self.assertEqual(report.failed_targets, ["case:list-keyword:1:해고"])

    def test_listing_stops_between_searches_when_the_time_budget_is_spent(self):
        calls, slept = [], []
        items = list_scraper.collect_keyword_items(
            set(), get=fake_get({("해고", 1): [row("1")]}, calls), sleep=slept.append,
            should_stop=lambda: len(calls) >= 2)
        self.assertEqual((len(calls), len(slept), len(items)), (2, 1, 1))

    def test_listing_stops_between_pages_even_when_pages_keep_failing(self):
        report = start_run_report("case")
        pages = []

        def get(url, params=None, timeout=None, **_):
            pages.append(params["page"])
            if params["page"] == 1:
                return Response({"PrecSearch": {"totalCnt": "5000", "prec": [row("1")]}})
            raise ConnectionError("reset")

        with patch("scripts.core.run_report.time.sleep"):
            items = list_scraper.collect_keyword_items(
                set(), get=get, pause_seconds=0, should_stop=lambda: 3 in pages)
        self.assertEqual(sorted(set(pages)), [1, 2, 3])
        self.assertEqual((len(items), len(report.failed_targets)), (1, 2))

    def test_listing_reads_the_deadline_of_the_current_run(self):
        calls = []
        start_run_report("case").deadline = time.time() - 1
        self.assertEqual(asyncio.run(asyncio.to_thread(
            list_scraper.collect_keyword_items, set(), None, fake_get({}, calls), 0)), [])
        self.assertEqual(calls, [])
        start_run_report("case")

    def test_empty_law_listing_is_not_hidden_by_keyword_results(self):
        with patch.object(list_scraper, "collect_items", return_value=[]), \
             patch.object(list_scraper, "collect_keyword_items") as kw:
            self.assertEqual(asyncio.run(list_scraper.fetch_urls("", None)), [])
        kw.assert_not_called()

    def test_fetch_urls_appends_keyword_items(self):
        with patch.object(list_scraper, "collect_items", return_value=[{"url": "a"}]), \
             patch.object(list_scraper, "collect_keyword_items", return_value=[{"url": "b"}]) as kw, \
             patch.object(list_scraper.screened_out, "load_ids", return_value={"9"}), \
             patch.object(list_scraper.screened_out, "load_rejected_ids", return_value={"8"}):
            self.assertEqual(asyncio.run(list_scraper.fetch_urls("", 1)), [{"url": "a"}, {"url": "b"}])
        kw.assert_called_once_with({"a"}, 1, skip_ids={"9"}, rejected_ids={"8"})


HIT = {"url": URL, "name": "임금", "acquisition_query": "prec:query=임금", "data_provider": "대법원"}
LONG = "<h4>【판시사항】</h4><p>" + "가" * 600 + "</p>"


class KeywordSaveTest(unittest.TestCase):
    def test_keyword_hit_rows_carry_provenance(self):
        _, db = run(page(body=LONG), url=HIT)
        meta = db["case"].docs[0]["metadata"]
        self.assertEqual((meta["source_id"], meta["acquisition_method"], meta["acquisition_query"],
                          meta["data_provider"], meta["source_url"]),
                         ("lawgokr-prec", "openapi-list+html-detail", "prec:query=임금", "대법원", URL))
        self.assertTrue(meta["acquired_at"].endswith("+09:00") and meta["license_note"])
        self.assertEqual(meta["dept_name"], "고용노동부")
        self.assertNotIn("body_missing", meta)
        self.assertNotIn("is_searchable", meta)

    def test_reference_lines_do_not_count_as_body(self):
        body = "<h4>【연관판결】</h4><p>" + "서울고등법원 2020누1 " * 80 + "</p><h4>【주문】</h4><p>기각</p>"
        _, db = run(page(body=body), url=HIT)
        self.assertTrue(all(d["metadata"]["body_missing"] and d["metadata"]["is_searchable"] is False
                            for d in db["case"].docs))

    def test_rewrite_keeps_first_acquired_at(self):
        _, db = run(page(body=LONG), url=HIT)
        db["case"].docs[0]["metadata"]["acquired_at"] = "first"
        run(page(body=LONG.replace("가", "나")), db=db, url=HIT)
        self.assertEqual(db["case"].docs[0]["metadata"]["acquired_at"], "first")

    def test_unchanged_rows_follow_the_document_when_body_grows_or_shrinks(self):
        short = "<h4>【판시사항】</h4><p>" + "가" * 100 + "</p>"
        grown = short + "<h4>【판결요지】</h4><p>" + "나" * 600 + "</p>"
        _, db = run(page(body=short), url=HIT)
        first = db["case"].docs[0]["metadata"]
        self.assertEqual((first["body_missing"], first["is_searchable"]), (True, False))
        first.update(acquired_at="first", acquisition_query="old")

        run(page(body=grown), db=db, url=HIT)  # 첫 섹션은 내용이 같아 본문을 다시 쓰지 않는다
        self.assertEqual(len(db["case"].docs), 2)
        for doc in db["case"].docs:
            self.assertNotIn("body_missing", doc["metadata"])
            self.assertNotIn("is_searchable", doc["metadata"])
            self.assertEqual((doc["metadata"]["source_id"], doc["metadata"]["acquisition_query"]),
                             ("lawgokr-prec", "prec:query=임금"))
        self.assertEqual(db["case"].docs[0]["metadata"]["acquired_at"], "first")

        run(page(body=short), db=db, url=HIT)  # 다시 짧아지면 남은 행에도 표시가 붙는다
        active = [d for d in db["case"].docs if d["metadata"]["is_active"]]
        self.assertEqual(len(active), 1)
        self.assertEqual((active[0]["metadata"]["body_missing"], active[0]["metadata"]["is_searchable"]),
                         (True, False))

    def test_law_reference_recollection_with_long_body_clears_the_keyword_exclusion(self):
        short = "<h4>【판시사항】</h4><p>" + "가" * 100 + "</p>"
        _, db = run(page(body=short), url=HIT)
        self.assertTrue(db["case"].docs[0]["metadata"]["body_missing"])

        run(page(body=short + "<h4>【판결요지】</h4><p>" + "나" * 600 + "</p>"), db=db, url={"url": URL, "name": "x"})
        self.assertEqual(len(db["case"].docs), 2)
        for doc in db["case"].docs:
            self.assertNotIn("body_missing", doc["metadata"])
            self.assertNotIn("is_searchable", doc["metadata"])

    def test_resaving_an_embedded_case_keeps_is_searchable(self):
        for url in ({"url": URL, "name": "x"}, HIT):
            _, db = run(page(body=LONG), url=url)
            db["case"].docs[0]["metadata"]["is_searchable"] = True  # 임베딩 작업이 대표 행에 쓴 값
            for body in (LONG, LONG.replace("가", "나")):  # 내용이 같은 행과 바뀐 행
                run(page(body=body), db=db, url=url)
                self.assertIs(db["case"].docs[0]["metadata"].get("is_searchable"), True, (url, body[-20:]))

    def test_short_law_reference_case_is_not_excluded(self):
        _, db = run(page(), url={"url": URL, "name": "x"})
        db["case"].docs[0]["metadata"]["is_searchable"] = True
        run(page(), db=db, url={"url": URL, "name": "x"})
        self.assertIs(db["case"].docs[0]["metadata"]["is_searchable"], True)
        self.assertTrue(all("body_missing" not in d["metadata"] for d in db["case"].docs))

    def test_unchanged_law_reference_rows_are_not_given_new_fields(self):
        item = {"url": URL, "name": "x"}
        _, db = run(page(), url=item)
        db["case"].docs[0]["metadata"].update(dept_name="그대로", is_searchable=True)
        run(page(), db=db, url=item)
        meta = db["case"].docs[0]["metadata"]
        self.assertEqual((meta["dept_name"], meta["is_searchable"]), ("그대로", True))
        self.assertNotIn("source_id", meta)

    def test_law_reference_items_are_saved_as_before(self):
        _, db = run(page(), url={"url": URL, "name": "x"})
        for doc in db["case"].docs:
            for field in ("source_id", "acquired_at", "license_note", "body_missing", "is_searchable"):
                self.assertNotIn(field, doc["metadata"], field)


if __name__ == "__main__":
    unittest.main()
