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
        records = [rec("1", "B", 0), rec("2", "B", 1), rec("3", "B", 2), rec("4", "A", 0), rec("5", "phrase:직장내괴롭힘", 1),
                   rec("6", "B", 2, verdict="in", rules_version=2), rec("7", "B", 2, rules_version=2)]
        plan = rq.migration_plan(records)
        self.assertEqual([r["doc_id"] for r in plan["to_review"]], ["2", "3"])
        self.assertEqual([r["doc_id"] for r in plan["rejudge_a"]], ["4"])
        self.assertEqual(plan["unchanged"], 4)

    def test_migrate_marks_only_the_review_group(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "B", 0), rec("2", "B", 2)])
        rq.migrate_to_review(rq.migration_plan(db[screened_out.COLLECTION].docs), db)
        by = {d["doc_id"]: d for d in db[screened_out.COLLECTION].docs}
        self.assertEqual((by["2"]["verdict"], by["2"]["rules_version"]), ("review", 2))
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
    def test_add_saves_without_screening_and_marks_the_record_added(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("167717", "B", 2, verdict="review", rules_version=2))
        seen = []

        async def scrape(hit):
            seen.append(hit)
            return {"status": "success", "action": "insert"}
        out = asyncio.run(rq.add_cases(["167717", "999"], scrape, db))
        self.assertEqual(out, {"added": ["167717", "999"], "failed": []})
        self.assertTrue(all(h["screens"] == [] for h in seen))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "in")
        self.assertEqual(len(db[screened_out.COLLECTION].docs), 1)  # 기록 없던 999 는 기록을 새로 만들지 않는다

    def test_failed_scrape_leaves_the_record(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.append(rec("1", "B", 2, verdict="review", rules_version=2))

        async def scrape(hit):
            return {"status": "failed"}
        out = asyncio.run(rq.add_cases(["1"], scrape, db))
        self.assertEqual((out["added"], out["failed"]), ([], ["1"]))
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "review")


class RejudgeATest(unittest.TestCase):
    def test_kept_case_is_marked_added_and_still_excluded_is_left_overwritten(self):
        db = FakeDB()
        db[screened_out.COLLECTION].docs.extend([rec("1", "A", 0), rec("2", "A", 0)])

        async def scrape(hit):
            if hit["url"].endswith("=2"):  # 제외 → 실제 경로가 기록을 새 판으로 덮는다
                db[screened_out.COLLECTION].docs[1].update(rules_version=2, verdict="out")
            return {"status": "success"}
        out = asyncio.run(rq.rejudge_a([rec("1", "A", 0), rec("2", "A", 0)], scrape, db))
        self.assertEqual(out, {"kept": ["1"], "still_excluded": ["2"]})
        self.assertEqual(db[screened_out.COLLECTION].docs[0]["verdict"], "in")


if __name__ == "__main__":
    unittest.main()


class ScopeReviewCliTest(unittest.TestCase):
    def test_collection_is_required_and_admit_needs_ids(self):
        from scripts.tools import scope_review
        for argv in (["list"], ["admit", "--collection", "case"], ["list", "--collection", "nope"]):
            with self.assertRaises(SystemExit):
                scope_review.main(argv)

    def test_admit_preview_writes_nothing(self):
        from scripts.tools import scope_review
        self.assertEqual(scope_review.main(["admit", "167717", "--collection", "case"]), 0)
