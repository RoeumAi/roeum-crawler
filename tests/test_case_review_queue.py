"""판례 검토 대기 보관함 도구(roeum-work#82): 이전 계획·목록 표·저장."""
import asyncio
import re
import unittest
from unittest.mock import patch

from scripts.case import review_queue as rq
from scripts.case.logic import screened_out, screening
from tests.fakes import FakeDB


NO_PROVIDER = lambda _id: ""


_pause_patch = patch.object(rq, "KEYWORD_PAUSE_SECONDS", 0)  # 시험은 요청 간격을 두지 않는다


def setUpModule():
    _pause_patch.start()


def tearDownModule():
    _pause_patch.stop()


def rec(doc_id, rule, score, **kw):
    return {"doc_id": doc_id, "rule": rule, "score": score, "keyword": "영업비밀", "acquisition_query": "prec:query=영업비밀",
            "source_url": f"https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={doc_id}", **kw}


class MigrationPlanTest(unittest.TestCase):
    def ids(self, records):
        plan = rq.migration_plan(records)
        return [r["doc_id"] for r in plan["rejudge"]], plan["unchanged"]

    def test_every_old_b_record_is_rejudged_because_the_labor_words_changed(self):
        records = [rec("1", "B", 0), rec("2", "B", 2),                      # 판 1
                   rec("3", "B", 0, verdict="out", rules_version=2), rec("4", "B", 2, verdict="review", rules_version=2),
                   rec("5", "B", 0, verdict="out", rules_version=3),        # 이미 새 판
                   rec("6", "B", 2, verdict="in", rules_version=2),         # 통과
                   rec("7", "B", 2, verdict="out", manual_verdict="out", rules_version=2)]
        self.assertEqual(self.ids(records), (["1", "2", "3", "4"], 3))

    def test_a_and_phrase_records_of_version_2_are_left_alone(self):
        records = [rec("1", "A", 0, keyword="요양"), rec("2", "A", 0, keyword="요양", verdict="out", rules_version=2),
                   rec("3", "phrase:직장내괴롭힘", 1, keyword="직장 내 괴롭힘"),
                   rec("4", "phrase:직장내괴롭힘", 1, keyword="직장 내 괴롭힘, 영업비밀", verdict="out", rules_version=2)]
        self.assertEqual(self.ids(records), (["1", "4"], 2))


class TableTest(unittest.TestCase):
    def test_table_has_case_number_name_court_date_count_and_link(self):
        out = rq.review_table([{"doc_id": "167717", "case_no": "2012노170", "name": "업무상배임|영업비밀", "court": "서울중앙지방법원",
                                "date": "2012-05-18", "score": 2}])
        self.assertIn("| 2012노170 | 업무상배임/영업비밀 | 서울중앙지방법원 | 2012-05-18 | 2 |  | [167717](", out)
        self.assertIn("precSeq=167717)", out)

    def test_table_says_why_a_case_is_waiting(self):
        base = {"case_no": "c", "name": "n", "court": "", "date": ""}
        out = rq.review_table([{**base, "doc_id": "1", "score": 0, "reason": screening.REASON_BREACH_OF_TRUST},
                               {**base, "doc_id": "2", "score": 2, "reason": screening.REASON_LABOR_WORDS_FEW},
                               {**base, "doc_id": "3", "score": 1}])
        lines = out.splitlines()
        self.assertIn("| 검토 사유 |", lines[0])
        self.assertIn("| 업무상배임 |", lines[2])
        self.assertIn("| 노동 단어 1~2회 |", lines[3])
        self.assertEqual(lines[4].count("|"), lines[0].count("|"))

    def test_rows_carry_the_record_reason(self):
        rows = rq.fetch_review_rows([rec("1", "B", 0, reason=screening.REASON_BREACH_OF_TRUST)],
                                    service=lambda target, **p: {}, pause_seconds=0)
        self.assertEqual(rows[0]["reason"], screening.REASON_BREACH_OF_TRUST)

    def test_rows_use_the_detail_api_and_survive_one_failure(self):
        def service(target, **p):
            if p["ID"] == "2":
                raise RuntimeError("x")
            return {"PrecService": {"사건번호": "2012노170", "사건명": "n", "법원명": "c", "선고일자": "20120518"}}
        rows = rq.fetch_review_rows([rec("1", "B", 2), rec("2", "B", 1)], service=service, pause_seconds=0)
        self.assertEqual((rows[0]["case_no"], rows[0]["date"], rows[1]["case_no"]), ("2012노170", "2012-05-18", "조회 실패"))


class AddTest(unittest.TestCase):
    def test_add_saves_without_screening_and_marks_the_record_in(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("167717", "B", 2, verdict="review", rules_version=2))
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "success", "action": "insert"}
        out = asyncio.run(rq.add_cases(["167717", "999"], scrape, db, provider=NO_PROVIDER))
        self.assertEqual(out, {"added": ["167717", "999"], "skipped": [], "failed": [], "record_failed": []})
        self.assertTrue(all(h["screens"] == [] and h["require_body"] for h in seen))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "in")
        by = {d["doc_id"]: d for d in db[screened_out.COLLECTION].docs}
        self.assertEqual(by["167717"]["manual_verdict"], "in")
        self.assertEqual(by["999"]["manual_verdict"], "in")  # 기록 없던 판례도 사람 결정은 남긴다
        self.assertTrue(by["999"]["manual_at"].endswith("+09:00"))

    def test_failed_scrape_leaves_the_record_and_is_reported(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("1", "B", 2, verdict="review", rules_version=2))

        async def scrape(hit):
            return {"status": "failed"}
        out = asyncio.run(rq.add_cases(["1"], scrape, db, provider=NO_PROVIDER))
        self.assertEqual((out["added"], out["failed"]), ([], ["1"]))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "review")
        self.assertNotIn("manual_verdict", db[screened_out.COLLECTION].docs[0])

    def test_ids_already_in_case_are_skipped(self):
        db = FakeDB()
        db["case"].docs.append({"doc_id": "5", "metadata": {"is_active": True}})
        db[screened_out.COLLECTION].docs.append(rec("5", "B", 2, verdict="review", rules_version=2))
        calls = []

        async def scrape(hit):
            calls.append(hit)
            return {"status": "success"}
        out = asyncio.run(rq.add_cases(["5"], scrape, db, provider=NO_PROVIDER))
        self.assertEqual((out["skipped"], out["added"], calls), (["5"], [], []))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["manual_verdict"], "in")  # 건너뛰어도 검토 대기에서는 빠진다

    def test_inactive_or_incomplete_rows_do_not_count_as_already_saved(self):
        db = FakeDB()
        db["case"].docs.extend([{"doc_id": "6", "metadata": {"is_active": False}},
                                {"doc_id": "7", "metadata": {"is_active": True, "save_incomplete": True}}])

        async def scrape(hit):
            return {"status": "success"}
        out = asyncio.run(rq.add_cases(["6", "7"], scrape, db, provider=NO_PROVIDER))
        self.assertEqual((out["added"], out["skipped"]), (["6", "7"], []))

    def test_manual_saves_carry_their_own_source_marker(self):
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "success"}
        asyncio.run(rq.add_cases(["8"], scrape, FakeDB(), provider=lambda _id: "대법원"))
        self.assertEqual((seen[0]["acquisition_source"], seen[0]["data_provider"]), ("manual_review", "대법원"))

    def test_rejudge_hits_have_no_manual_marker_and_empty_provider_stays_empty(self):
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "failed"}
        asyncio.run(rq.rejudge([rec("1", "A", 0, keyword="요양")], scrape, FakeDB(), provider=NO_PROVIDER))
        self.assertNotIn("acquisition_source", seen[0])
        self.assertEqual(seen[0]["data_provider"], "")

    def test_provider_comes_from_the_detail_api_or_stays_empty(self):
        self.assertEqual(rq.provider_from_api("1", service=lambda t, **p: {"PrecService": {"데이터출처명": "대법원"}}), "대법원")
        self.assertEqual(rq.provider_from_api("1", service=lambda t, **p: {"PrecService": {}}), "")

        def boom(t, **p):
            raise RuntimeError("x")
        self.assertEqual(rq.provider_from_api("1", service=boom), "")

    def test_old_case_rows_without_is_active_count_as_already_saved(self):
        db = FakeDB()
        db["case"].docs.append({"doc_id": "9", "metadata": {}})
        out = asyncio.run(rq.add_cases(["9"], None, db, provider=NO_PROVIDER))
        self.assertEqual(out["skipped"], ["9"])


class ManualDecisionTest(unittest.TestCase):
    def test_manual_decision_wins_over_the_automatic_verdict_and_survives_a_new_rules_version(self):
        self.assertEqual(rq.effective_verdict({"verdict": "out", "manual_verdict": "in"}), "in")
        self.assertEqual(rq.effective_verdict({"verdict": "review"}), "review")
        old = rec("1", "B", 2, manual_verdict="in")  # 판 1 기록이어도 사람 결정이 있으면 이전 대상이 아니다
        self.assertEqual(rq.migration_plan([old]), {"rejudge": [], "unchanged": 1})

    def test_reject_closes_only_records_still_in_review(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 2, verdict="review", rules_version=2),
                                                 rec("2", "B", 0, verdict="out", rules_version=2),
                                                 rec("3", "B", 2, verdict="review", rules_version=2, manual_verdict="in")])
        out = rq.reject_cases(["1", "2", "3", "4"], db)
        self.assertEqual((out["rejected"], out["skipped"]), (["1"], ["2", "3", "4"]))
        d = db[screened_out.COLLECTION].docs
        self.assertEqual((d[0]["manual_verdict"], d[1].get("manual_verdict"), d[2]["manual_verdict"]), ("out", None, "in"))

    def test_rejudge_of_an_already_stored_case_records_in_without_a_score(self):
        import asyncio
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("1", "B", 2, verdict="out"))

        async def scrape(hit):
            return {"doc_id": "1", "status": "success", "action": "insert", "skipped_screening": True}
        out = asyncio.run(rq.rejudge([db[screened_out.COLLECTION].docs[0]], scrape, db, provider=lambda d: "대법원",
                                     pause_seconds=0))
        self.assertEqual(out["kept"], ["1"])
        stored = db[screened_out.COLLECTION].docs[0]
        self.assertEqual((stored["verdict"], stored["reason"]), ("in", "already_stored"))

    def test_reject_refuses_a_case_already_in_case_even_when_partly_saved(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 2, verdict="review", rules_version=2),
                                                 rec("2", "B", 2, verdict="review", rules_version=2)])
        db["case"].docs.append({"doc_id": "1", "metadata": {"is_active": True, "save_incomplete": True}})
        db["case"].docs.append({"doc_id": "2", "metadata": {"is_active": False}})    # 비활성 행만 있으면 대상
        out = rq.reject_cases(["1", "2"], db)
        self.assertEqual((out["rejected"], out["skipped"]), (["2"], ["1"]))
        self.assertNotIn("manual_verdict", db[screened_out.COLLECTION].docs[0])

    def test_record_write_failure_is_reported_and_makes_the_exit_code_1(self):
        from unittest.mock import patch
        from scripts.tools import scope_review
        db = FakeDB()
        db[screened_out.COLLECTION].fail_update = lambda doc: True
        self.assertEqual(rq.reject_cases(["1"], db)["skipped"], ["1"])  # 기록 없음 → 대상 아님
        db[screened_out.COLLECTION].docs.append(rec("1", "B", 2, verdict="review", rules_version=2))
        self.assertEqual(rq.reject_cases(["1"], db)["record_failed"], ["1"])
        with patch.object(rq, "reject_cases", lambda ids: {"rejected": [], "skipped": [], "record_failed": ["1"]}):
            self.assertEqual(scope_review.main(["reject", "--ids", "1", "--collection", "case", "--apply"]), 1)

    def test_automatic_screening_does_not_drop_a_case_the_person_admitted(self):
        from tests.test_case_screening import page, run, URL, body
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 2, manual_verdict="in", verdict="in"))
        hit = {"url": URL, "name": "x", "acquisition_query": "q", "data_provider": "대법원",
               "screens": [{"rule": "B", "phrase": "영업비밀"}]}
        result, db = run(page(body=body("피고인 갑", extra="가" * 600)), db=db, url=hit)
        self.assertTrue(db["case"].docs)  # 노동 단어 0회라 자동 판정은 제외지만 사람 결정이 우선


class PacingAndWriteFailureTest(unittest.TestCase):
    def test_calls_are_spaced_by_the_listing_interval_except_before_the_first(self):
        sleeps = []

        async def fake_sleep(sec):
            sleeps.append(sec)

        async def scrape(hit):
            return {"status": "failed"}
        asyncio.run(rq.add_cases(["1", "2", "3"], scrape, FakeDB(), provider=NO_PROVIDER, pause_seconds=2.5, sleep=fake_sleep))
        asyncio.run(rq.rejudge([rec("1", "A", 0), rec("2", "A", 0)], scrape, FakeDB(), provider=NO_PROVIDER,
                               pause_seconds=2.5, sleep=fake_sleep))
        self.assertEqual(sleeps, [2.5, 2.5, 2.5])

    def test_one_failed_record_write_does_not_stop_the_batch(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 2), rec("2", "B", 2)])
        db[screened_out.COLLECTION].fail_update = lambda update, filter_: filter_.get("doc_id") == "1"

        async def scrape(hit):
            return {"status": "success", "screen": {"rule": "B", "score": 3, "threshold": 3, "reason": None}}
        out = asyncio.run(rq.rejudge([dict(d) for d in db[screened_out.COLLECTION].docs], scrape, db,
                                     provider=NO_PROVIDER, pause_seconds=0))
        self.assertEqual((out["kept"], out["record_failed"]), (["2"], ["1"]))


class Round5Test(unittest.TestCase):
    def test_load_ids_leaves_out_records_a_person_put_into_case(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 2, verdict="review"), rec("2", "B", 2, verdict="in"),
                                                 rec("3", "B", 0, verdict="out", manual_verdict="in"),
                                                 rec("4", "B", 2, verdict="out", manual_verdict="out")])
        self.assertEqual(screened_out.load_ids(db), {"1", "4"})

    def test_rejudge_pass_clears_the_reason_and_stores_the_new_score(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("1", "A", 0, reason="not_workers_comp_party", threshold=1))

        async def scrape(hit):
            return {"status": "success", "screen": {"rule": "A", "score": 1, "threshold": 1, "reason": None}}
        asyncio.run(rq.rejudge([dict(db[screened_out.COLLECTION].docs[0])], scrape, db, provider=NO_PROVIDER))
        d = db[screened_out.COLLECTION].docs[0]
        self.assertEqual((d["verdict"], d["reason"], d["score"]), ("in", None, 1))

    def test_set_verdict_is_false_when_no_record_matched(self):
        self.assertFalse(rq.set_verdict("404", "review", FakeDB()))

    def test_manual_out_also_skips_the_law_reference_path_and_a_read_failure_fails_the_document(self):
        from tests.test_case_screening import page, run, URL, body
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 2, manual_verdict="out", verdict="out"))
        result, db = run(page(body=body("피고 갑", extra="가" * 600)), db=db, url=URL)  # 참조 법령 경로(키워드 정보 없음)
        self.assertEqual((db["case"].docs, result["action"]), ([], "no_change"))
        with patch.object(screened_out, "manual_verdict", side_effect=RuntimeError("down")):
            result, db = run(page(body=body("피고 갑", extra="가" * 600)), url=URL)
        self.assertEqual((result["status"], db["case"].docs), ("failed", []))

    def test_the_manual_source_marker_is_one_shared_constant(self):
        from scripts.core import provenance
        self.assertEqual(rq.MANUAL_SOURCE, provenance.MANUAL_REVIEW_SOURCE)


class ListSavedTest(unittest.TestCase):
    def test_list_leaves_out_records_already_in_case(self):
        import io
        from contextlib import redirect_stdout
        from unittest.mock import patch
        from scripts.tools import scope_review
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 2, verdict="review"), rec("2", "B", 2, verdict="review")])
        db["case"].docs.append({"doc_id": "1", "metadata": {"is_active": True}})
        buf = io.StringIO()
        with patch.object(rq, "_coll", lambda d=None: screened_out._coll(db)), \
             patch.object(screened_out, "in_case", lambda doc_id, d=None: doc_id == "1"), \
             patch.object(rq, "fetch_review_rows", lambda recs: [{"doc_id": r["doc_id"], "score": r["score"]} for r in recs]), \
             redirect_stdout(buf):
            scope_review.main(["list", "--collection", "case"])
        self.assertIn("검토 대기 1건", buf.getvalue())
        self.assertIn("[2](", buf.getvalue())
        self.assertNotIn("[1](", buf.getvalue())


class ManualOutTest(unittest.TestCase):
    def hit(self, **extra):
        from tests.test_case_screening import URL
        return {"url": URL, "name": "x", "acquisition_query": "q", "data_provider": "대법원",
                "screens": [{"rule": "B", "phrase": "영업비밀"}], **extra}

    def test_rejected_case_is_not_saved_or_rejudged_even_when_the_rules_now_pass(self):
        from tests.test_case_screening import page, run, body
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 2, manual_verdict="out", verdict="out"))
        before = dict(db[screened_out.COLLECTION].docs[0])
        result, db = run(page(body=body("피고인 갑", extra="근로자 입사 퇴직 " + "가" * 600)), db=db, url=self.hit())
        self.assertEqual((db["case"].docs, result["action"]), ([], "no_change"))
        self.assertEqual(db[screened_out.COLLECTION].docs[0], before)  # 기록도 다시 쓰지 않는다

    def test_admit_can_override_an_earlier_reject(self):
        from tests.test_case_screening import page, run, body
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 2, manual_verdict="out", verdict="out"))
        _, db = run(page(body=body("피고인 갑", extra="가" * 600)), db=db,
                    url=self.hit(screens=[], acquisition_source="manual_review"))
        self.assertTrue(db["case"].docs)


class RejudgeTest(unittest.TestCase):
    def test_kept_review_out_and_failed_are_reported_separately(self):
        db = FakeDB()
        coll = db[screened_out.COLLECTION].docs
        coll.extend([rec(i, "A", 0, keyword="요양") for i in "1234"])

        async def scrape(hit):
            i = hit["url"][-1]
            if i == "2":
                coll[1].update(rules_version=screening.RULES_VERSION, verdict="out")
            if i == "3":
                coll[2].update(rules_version=screening.RULES_VERSION, verdict="review")
            return {"status": "failed" if i == "4" else "success"}
        out = asyncio.run(rq.rejudge([dict(r) for r in coll], scrape, db, provider=NO_PROVIDER))
        self.assertEqual(out, {"kept": ["1"], "review": ["3"], "out": ["2"], "failed": ["4"], "fallback_review": [],
                               "record_failed": []})
        self.assertEqual(coll[0]["verdict"], "in")
        self.assertNotIn("verdict", coll[3])

    def test_a_version_2_b_record_is_rejudged_by_the_real_screen_with_the_new_words(self):
        from tests.test_case_screening import page, run, body
        url = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq=900"
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 0, verdict="out", rules_version=2, source_url=url))
        plan = rq.migration_plan(db[screened_out.COLLECTION].docs)

        async def scrape(hit):
            result, _ = await asyncio.to_thread(run, page(body=body("피고인 갑", extra="해고 " * 3 + "가" * 600)), db=db, url=hit)
            return result
        out = asyncio.run(rq.rejudge(plan["rejudge"], scrape, db, provider=NO_PROVIDER))
        self.assertEqual(out["kept"], ["900"])
        self.assertTrue(db["case"].docs)

    def test_old_b_records_with_few_words_go_to_review_when_the_body_cannot_be_read(self):
        db = FakeDB()
        coll = db[screened_out.COLLECTION].docs
        coll.extend([rec("1", "B", 2), rec("2", "B", 0), rec("3", "B", 1, keyword="영업비밀, 요양"),
                     rec("4", "B", 2, verdict="out", rules_version=2)])

        async def scrape(hit):
            return {"status": "failed", "error": "No body parsed"}
        out = asyncio.run(rq.rejudge([dict(r) for r in coll], scrape, db, provider=NO_PROVIDER))
        self.assertEqual((out["failed"], out["fallback_review"]), (["1", "2", "3", "4"], ["1"]))
        self.assertEqual((coll[0]["verdict"], coll[0]["rules_version"], coll[0]["reason"]),
                         ("review", 2, "labor_terms_few_review"))
        self.assertEqual([r.get("verdict") for r in coll[1:]], [None, None, "out"])
        # 판을 낮게 둬서 다음 migrate 가 본문을 다시 읽는다.
        self.assertIn("1", [r["doc_id"] for r in rq.migration_plan(coll)["rejudge"]])

    def rejudge_real(self, html, **patches):
        """실제 scrape_and_save 로 판 1 B 2회 기록 하나를 재판정한다."""
        from tests.test_case_screening import run
        url = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq=900"
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("900", "B", 2, source_url=url))
        before = dict(db[screened_out.COLLECTION].docs[0])

        async def scrape(hit):
            result, _ = await asyncio.to_thread(run, html, db=db, url=hit)
            return result
        out = asyncio.run(rq.rejudge([dict(before)], scrape, db, provider=NO_PROVIDER))
        return out, before, db[screened_out.COLLECTION].docs[0]

    def test_a_page_without_a_body_falls_back_to_the_stored_score(self):
        from tests.test_case_screening import page
        out, _, after = self.rejudge_real(page(body=""))
        self.assertEqual((out["failed"], out["fallback_review"]), (["900"], ["900"]))
        self.assertEqual(after["verdict"], "review")

    def test_a_failed_save_leaves_the_record_for_the_next_migrate(self):
        from unittest.mock import AsyncMock
        from scripts.case.logic import scraper
        from tests.test_case_screening import page, body
        html = page(body=body("피고인 갑", extra="해고 " * 3 + "가" * 600))
        with patch.object(scraper, "save_case_chunks_to_mongodb_async", AsyncMock(return_value=False)):
            out, before, after = self.rejudge_real(html)
        self.assertEqual((out["failed"], out["fallback_review"]), (["900"], []))
        self.assertEqual(after, before)
        self.assertEqual([r["doc_id"] for r in rq.migration_plan([after])["rejudge"]], ["900"])

    def test_other_failures_do_not_fall_back(self):
        for res in ({"status": "failed", "error": "manual verdict read failed"},
                    {"status": "failed", "error": "ConnectionError: x"}, {"status": "failed"}):
            db = FakeDB()
            db[screened_out.COLLECTION].docs.append(rec("1", "B", 2))

            async def scrape(hit, res=res):
                return res
            out = asyncio.run(rq.rejudge([rec("1", "B", 2)], scrape, db, provider=NO_PROVIDER))
            self.assertEqual((out["failed"], out["fallback_review"]), (["1"], []))
            self.assertNotIn("verdict", db[screened_out.COLLECTION].docs[0])

    def test_rejudge_uses_every_rule_from_the_keyword_column_and_requires_a_body(self):
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "failed"}
        asyncio.run(rq.rejudge([rec("1", "B", 0, keyword="요양, 영업비밀")], scrape, FakeDB(), provider=NO_PROVIDER))
        self.assertEqual([s["rule"] for s in seen[0]["screens"]], ["A", "B"])
        self.assertTrue(seen[0]["require_body"])


class ListFailureTest(unittest.TestCase):
    def test_detail_failure_is_marked_in_the_table(self):
        def service(target, **p):
            raise RuntimeError("x")
        rows = rq.fetch_review_rows([rec("1", "B", 2)], service=service, pause_seconds=0)
        self.assertIn("조회 실패", rq.review_table(rows))


class ExitCodeTest(unittest.TestCase):
    def test_failures_make_the_exit_code_1(self):
        import contextlib
        from unittest.mock import patch
        from scripts.tools import scope_review

        @contextlib.contextmanager
        def fake_scraper():
            yield None

        async def add(ids, scrape):
            return {"added": [], "skipped": [], "failed": ["1"], "record_failed": []}
        with patch.object(rq, "scraper", fake_scraper), patch.object(rq, "add_cases", add):
            self.assertEqual(scope_review.main(["admit", "--ids", "1", "--collection", "case", "--apply"]), 1)


class SourceMarkerTest(unittest.TestCase):
    def test_marker_is_saved_in_metadata_only_for_manual_saves(self):
        from tests.test_case_screening import page, run, URL
        long = "<h4>【주문】</h4><p>기각</p><h4>【이유】</h4><p>" + "가" * 600 + "</p>"
        hit = {"url": URL, "name": "x", "acquisition_query": "q", "data_provider": "대법원", "screens": [],
               "acquisition_source": "manual_review"}
        _, db = run(page(body=long), url=hit)
        self.assertTrue(db["case"].docs and all(d["metadata"].get("acquisition_source") == "manual_review" for d in db["case"].docs))
        _, db = run(page(body=long), url={k: v for k, v in hit.items() if k != "acquisition_source"})
        self.assertTrue(all("acquisition_source" not in d["metadata"] for d in db["case"].docs))


class RequireBodyTest(unittest.TestCase):
    def test_a_page_without_a_readable_body_fails_instead_of_saving_metadata(self):
        from tests.test_case_screening import page, run, URL
        hit = {"url": URL, "name": "x", "acquisition_query": "q", "data_provider": "대법원", "screens": [], "require_body": True}
        result, db = run(page(body="<p>본문 없음</p>"), url=hit)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(db["case"].docs, [])


class ScopeReviewCliTest(unittest.TestCase):
    def test_collection_is_required_and_admit_needs_ids(self):
        from scripts.tools import scope_review
        for argv in (["list"], ["admit", "--collection", "case"], ["list", "--collection", "nope"]):
            with self.assertRaises(SystemExit):
                scope_review.main(argv)

    def test_admit_preview_writes_nothing(self):
        from scripts.tools import scope_review
        self.assertEqual(scope_review.main(["admit", "--ids", "167717", "--collection", "case"]), 0)


if __name__ == "__main__":
    unittest.main()
