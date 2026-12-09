"""판례 검토 대기 보관함 도구(roeum-work#82): 이전 계획·목록 표·저장."""
import asyncio
import unittest

from scripts.case import review_queue as rq
from scripts.case.logic import screened_out
from tests.fakes import FakeDB


def rec(doc_id, rule, score, **kw):
    return {"doc_id": doc_id, "rule": rule, "score": score, "keyword": "영업비밀", "acquisition_query": "prec:query=영업비밀",
            "source_url": f"https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={doc_id}", **kw}


class MigrationPlanTest(unittest.TestCase):
    def test_splits_old_records_by_rule_and_score(self):
        records = [rec("1", "B", 0), rec("2", "B", 1), rec("3", "B", 2), rec("4", "A", 0, keyword="요양"),
                   rec("5", "phrase:직장내괴롭힘", 1, keyword="직장 내 괴롭힘"),
                   rec("6", "B", 2, verdict="in", rules_version=2), rec("7", "B", 2, rules_version=2)]
        plan = rq.migration_plan(records)
        self.assertEqual([r["doc_id"] for r in plan["to_review"]], ["2", "3"])
        self.assertEqual([r["doc_id"] for r in plan["rejudge"]], ["4"])
        self.assertEqual(plan["unchanged"], 4)

    def test_mixed_keywords_are_rejudged_because_version_1_kept_only_one_verdict(self):
        records = [rec("1", "B", 0, keyword="요양, 영업비밀"),            # 남은 판정은 B 0회지만 A 검색어도 있었다
                   rec("2", "phrase:직장내괴롭힘", 1, keyword="직장 내 괴롭힘, 영업비밀"),  # B 판정이 가려졌을 수 있다
                   rec("3", "B", 2, keyword="영업비밀, 개인정보"),         # B 검색어만 → 점수로 검토 대기
                   rec("4", "A", 0, keyword="영업비밀, 요양")]
        plan = rq.migration_plan(records)
        self.assertEqual([r["doc_id"] for r in plan["rejudge"]], ["1", "2", "4"])
        self.assertEqual([r["doc_id"] for r in plan["to_review"]], ["3"])

    def test_migrate_marks_only_the_review_group_and_sets_the_reason(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 0), rec("2", "B", 2)])
        rq.migrate_to_review(rq.migration_plan(db[screened_out.COLLECTION].docs), db)
        by = {d["doc_id"]: d for d in db[screened_out.COLLECTION].docs}
        self.assertEqual((by["2"]["verdict"], by["2"]["rules_version"], by["2"]["reason"]),
                         ("review", 2, "labor_terms_few_review"))
        self.assertNotIn("verdict", by["1"])


class TableTest(unittest.TestCase):
    def test_table_has_case_number_name_court_date_count_and_link(self):
        out = rq.review_table([{"doc_id": "167717", "case_no": "2012노170", "name": "업무상배임|영업비밀", "court": "서울중앙지방법원",
                                "date": "2012-05-18", "score": 2}])
        self.assertIn("| 2012노170 | 업무상배임/영업비밀 | 서울중앙지방법원 | 2012-05-18 | 2 | [167717](", out)
        self.assertIn("precSeq=167717)", out)

    def test_rows_use_the_detail_api_and_survive_one_failure(self):
        def service(target, **p):
            if p["ID"] == "2":
                raise RuntimeError("x")
            return {"PrecService": {"사건번호": "2012노170", "사건명": "n", "법원명": "c", "선고일자": "20120518"}}
        rows = rq.fetch_review_rows([rec("1", "B", 2), rec("2", "B", 1)], service=service)
        self.assertEqual((rows[0]["case_no"], rows[0]["date"], rows[1]["case_no"]), ("2012노170", "2012-05-18", None))


class AddTest(unittest.TestCase):
    def test_add_saves_without_screening_and_marks_the_record_in(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("167717", "B", 2, verdict="review", rules_version=2))
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "success", "action": "insert"}
        out = asyncio.run(rq.add_cases(["167717", "999"], scrape, db))
        self.assertEqual(out, {"added": ["167717", "999"], "skipped": [], "failed": []})
        self.assertTrue(all(h["screens"] == [] and h["require_body"] for h in seen))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "in")
        self.assertEqual(len(db[screened_out.COLLECTION].docs), 1)  # 기록 없던 999 는 기록을 새로 만들지 않는다

    def test_failed_scrape_leaves_the_record_and_is_reported(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("1", "B", 2, verdict="review", rules_version=2))

        async def scrape(hit):
            return {"status": "failed"}
        out = asyncio.run(rq.add_cases(["1"], scrape, db))
        self.assertEqual((out["added"], out["failed"]), ([], ["1"]))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "review")

    def test_ids_already_in_case_are_skipped(self):
        db = FakeDB()
        db["case"].docs.append({"doc_id": "5"})
        calls = []

        async def scrape(hit):
            calls.append(hit)
            return {"status": "success"}
        out = asyncio.run(rq.add_cases(["5"], scrape, db))
        self.assertEqual((out["skipped"], out["added"], calls), (["5"], [], []))


class RejudgeTest(unittest.TestCase):
    def test_kept_review_out_and_failed_are_reported_separately(self):
        db = FakeDB()
        coll = db[screened_out.COLLECTION].docs
        coll.extend([rec(i, "A", 0, keyword="요양") for i in "1234"])

        async def scrape(hit):
            i = hit["url"][-1]
            if i == "2":
                coll[1].update(rules_version=2, verdict="out")
            if i == "3":
                coll[2].update(rules_version=2, verdict="review")
            return {"status": "failed" if i == "4" else "success"}
        out = asyncio.run(rq.rejudge([dict(r) for r in coll], scrape, db))
        self.assertEqual(out, {"kept": ["1"], "review": ["3"], "out": ["2"], "failed": ["4"]})
        self.assertEqual(coll[0]["verdict"], "in")
        self.assertNotIn("verdict", coll[3])

    def test_rejudge_uses_every_rule_from_the_keyword_column_and_requires_a_body(self):
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "failed"}
        asyncio.run(rq.rejudge([rec("1", "B", 0, keyword="요양, 영업비밀")], scrape, FakeDB()))
        self.assertEqual([s["rule"] for s in seen[0]["screens"]], ["A", "B"])
        self.assertTrue(seen[0]["require_body"])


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
        self.assertEqual(scope_review.main(["admit", "167717", "--collection", "case"]), 0)


if __name__ == "__main__":
    unittest.main()
