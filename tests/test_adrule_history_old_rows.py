"""행정규칙 과거 버전을 `adrule` 옛 판본 행으로 바로 넣기(crawler#89): 메모리 저장 → 온전한 판본만 → 사슬 → 저장."""
import io
import json
import unittest
from argparse import Namespace
from unittest.mock import patch

from scripts.adrule import history_import as hi
from scripts.adrule.logic import scraper
from scripts.adrule.logic.scraper import SaveTarget
from scripts.core.database.memory_db import MemoryDB
from scripts.core.flows.refresh_current_status_flow import refresh_collection
from tests.test_adrule_history_import import RECORD, row


def saved_rows(doc_id, effective, adrule_id="22271", n=1, **meta):
    return [{"_id": f"{doc_id}-{i}", "doc_id": doc_id, "chunk_id": f"adrule:{doc_id}:article:{i}", "article_number": str(i),
             "title": "최고·최저 보상기준 금액", "content": f"{effective} 금액 {i}", "content_hash": "h", "is_searchable": True,
             "metadata": {"adrule_id": adrule_id, "effective": effective, "is_active": True, "version": 1,
                          "history": True, **meta}} for i in range(1, n + 1)]


def version(doc_id, effective, effective_to="2099-12-31", superseded_by="NEXT"):
    return {"doc_id": doc_id, "title": "최고·최저 보상기준 금액", "effective": effective, "effective_to": effective_to,
            "superseded_by": superseded_by, "promulgation_date": effective, "promulgation_number": "1", "url": "u"}


class PlanTest(unittest.TestCase):
    def test_version_replaced_on_its_own_effective_date_is_not_planned(self):
        rows = [row("A", "고시", "20230101", "20240101", "1"), row("B", "고시", "20230601", "20240101", "2"),
                row("C", "고시", "20240601", "20250101", "3")]
        planned = hi.plan_history(rows, "2002374", set())
        self.assertEqual(["B"], [v["doc_id"] for v in planned])
        self.assertEqual("2024-12-31", planned[0]["effective_to"])


class RejectTest(unittest.TestCase):
    def reason(self, rows, status="success", effective="2024-01-01"):
        return hi.reject_reason(status, rows, version("A", effective), "22271")

    def test_complete_rows_are_accepted(self):
        self.assertIsNone(self.reason(saved_rows("A", "2024-01-01")))

    def test_failed_empty_partial_or_mismatched_versions_are_rejected(self):
        self.assertIn("저장 실패", self.reason(saved_rows("A", "2024-01-01"), status="failed"))
        self.assertIn("읽은 조문이 없음", self.reason([]))
        self.assertIn("일부만", self.reason(saved_rows("A", "2024-01-01", save_incomplete=True)))
        self.assertIn("일부만", self.reason(saved_rows("A", "2024-01-01", pdf_extraction_status="partial")))
        self.assertIn("행정규칙ID", self.reason(saved_rows("A", "2024-01-01", adrule_id=None)))
        self.assertIn("시행일", self.reason(saved_rows("A", "2023-07-01")))


class MemorySaveTest(unittest.TestCase):
    """일일 수집과 같은 저장 함수를 메모리 DB 로 돌린다. 운영 DB 연결은 만들지 않는다."""

    def test_save_path_writes_only_into_the_given_database(self):
        memory = MemoryDB()
        target = SaveTarget("adrule", {"history": True, "effective_to": "2024-12-31"}, database=memory)
        with patch("scripts.core.database.mongo_client.get_mongo_db", side_effect=AssertionError("운영 DB 접근")), \
             patch.object(scraper, "collect_annex_articles", return_value=([], False)):
            action = scraper.save_to_mongodb([{"title": "", "text": "1. 최고보상기준 금액 264,376원"}], "최고·최저 보상기준 금액",
                                             "A", "https://x/A", effective_date="2024-01-01", adrule_id="22271",
                                             lawgokr_record=RECORD, target=target)
        self.assertEqual("new_version", action)
        rows = list(memory["adrule"].find({"doc_id": "A"}))
        self.assertEqual(1, len(rows))
        meta = rows[0]["metadata"]
        self.assertEqual(("22271", "2024-01-01", True), (meta["adrule_id"], meta["effective"], meta["history"]))
        self.assertTrue(rows[0]["content_hash"] and rows[0]["_id"])

    def test_unknown_operator_is_an_error(self):
        db = MemoryDB()
        db["adrule"].insert_one({"a": 1})
        with self.assertRaises(NotImplementedError):
            db["adrule"].find_one({"a": {"$gt": 0}})


class OldRowsTest(unittest.TestCase):
    def test_rows_are_inactive_history_without_search_fields(self):
        new, relink = hi.plan_rows({"A": saved_rows("A", "2024-01-01")}, [], "run-1")
        self.assertEqual([], relink)
        meta = new[0]["metadata"]
        self.assertEqual((False, True, False, 1, None), (meta["is_active"], meta["history"], meta["is_upcoming"],
                                                          meta["version"], meta["previous_version_id"]))
        self.assertEqual("run-1", meta["history_run_id"])
        self.assertNotIn("is_searchable", new[0])
        self.assertNotIn("is_searchable", meta)
        db = MemoryDB()                                                            # 일일 현행 판정이 보지 않는다
        db["adrule"].insert_many(new)
        summary = refresh_collection(db["adrule"], "adrule_id", "2026-12-08")
        self.assertEqual(0, summary["groups_checked"])
        self.assertEqual(False, db["adrule"].docs[0]["metadata"]["is_active"])

    def test_chain_includes_stored_history_and_relinks_it(self):
        stored = hi.plan_rows({"B": saved_rows("B", "2024-01-01")}, [], "run-0")[0]
        new, relink = hi.plan_rows({"A": saved_rows("A", "2023-01-01"), "C": saved_rows("C", "2025-01-01")}, stored, "run-1")
        by_doc = {r["doc_id"]: r["metadata"] for r in new}
        self.assertEqual((1, None), (by_doc["A"]["version"], by_doc["A"]["previous_version_id"]))
        self.assertEqual((3, "B-1"), (by_doc["C"]["version"], by_doc["C"]["previous_version_id"]))
        (planned, before), = relink
        self.assertEqual("B-1", planned["_id"])
        self.assertEqual((2, "A-1"), (planned["metadata"]["version"], planned["metadata"]["previous_version_id"]))
        self.assertEqual({"version": 1, "current_version": 1, "previous_version_id": None}, before)


class ApplyTest(unittest.TestCase):
    def run_rule(self, apply, results, db=None):
        db = db or MemoryDB()
        current = saved_rows("NOW", "2026-01-01")[0]
        current["metadata"].pop("history")
        if not db["adrule"].find_one({"doc_id": "NOW"}):
            db["adrule"].insert_one(current)
        planned = [version(d, e) for d, (e, _, _) in results.items()]
        extract = lambda v: (results[v["doc_id"]][1], results[v["doc_id"]][2])  # noqa: E731
        backup = io.StringIO()
        report = hi.import_rule(db, "22271", planned, extract, run_id="run-1", apply=apply, backup=backup,
                                out=lambda *_: None)
        return db, report, backup.getvalue()

    RESULTS = {"A": ("2024-01-01", "success", saved_rows("A", "2024-01-01", n=2)),
               "B": ("2025-01-01", "success", saved_rows("B", "2025-01-01", save_incomplete=True))}

    def test_preview_writes_nothing_and_reports_sizes(self):
        db, report, backup = self.run_rule(False, self.RESULTS)
        self.assertEqual(1, len(db["adrule"].find({})))
        self.assertEqual((1, 2, ["B"], ""), (report["docs"], report["rows"], [f["doc_id"] for f in report["failed"]], backup))
        self.assertGreater(report["bytes"], 0)

    def test_apply_inserts_only_complete_versions_and_keeps_current_rows(self):
        db, report, backup = self.run_rule(True, self.RESULTS)
        self.assertEqual(["A", "A", "NOW"], sorted(r["doc_id"] for r in db["adrule"].find({})))
        self.assertEqual(True, db["adrule"].find_one({"doc_id": "NOW"})["metadata"]["is_active"])
        self.assertEqual(2, report["inserted"])
        lines = [json.loads(line) for line in backup.splitlines()]
        self.assertEqual({"A-1", "A-2"}, {line["_id"] for line in lines})

    def test_second_run_skips_stored_versions(self):
        db, _, _ = self.run_rule(True, self.RESULTS)
        self.assertEqual({"NOW", "A"}, hi.existing_doc_ids(db, "22271"))


class ArgsTest(unittest.TestCase):
    def test_apply_needs_backup_and_target(self):
        for argv in (["--annual", "--apply"], [], ["--adrule-id", "1"]):
            with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
                hi.parse_args(argv)

    def test_annual_targets_are_unique(self):
        ids = [adrule_id for adrule_id, _, _ in hi.ANNUAL_NOTICES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(15, len(ids))
        self.assertEqual(Namespace, type(hi.parse_args(["--annual"])))


if __name__ == "__main__":
    unittest.main()
