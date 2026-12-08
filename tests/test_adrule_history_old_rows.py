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
from scripts.migrations import adrule_history_to_adrule as move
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


class SameDayTest(unittest.TestCase):
    def test_predecessor_points_to_the_last_notice_of_a_same_day_group(self):
        rows = [row("A", "고시", "20221201", "20230101", "1"), row("B", "고시", "20231201", "20240101", "2"),
                row("C", "고시", "20231215", "20240101", "3"), row("D", "고시", "20241201", "20250101", "4")]
        planned = hi.plan_history(rows, "2002374", set())
        self.assertEqual([("A", "C", "2023-12-31"), ("C", "D", "2024-12-31")],
                         [(v["doc_id"], v["superseded_by"], v["effective_to"]) for v in planned])


class AnnexTableGuardTest(unittest.TestCase):
    def test_body_pointing_to_a_missing_table_is_rejected(self):
        rows = saved_rows("A", "2024-01-01")
        rows[0]["content"] = '2024년도 "사업종류별 산재보험료율"은 별지와 같다.'
        self.assertIn("별지", hi.reject_reason("success", rows, version("A", "2024-01-01"), "22271"))
        rows.append({**saved_rows("A", "2024-01-01", is_annex=True)[0], "_id": "A-annex"})
        self.assertIsNone(hi.reject_reason("success", rows, version("A", "2024-01-01"), "22271"))


def stored(doc_id, effective, number, previous, **meta):
    r = saved_rows(doc_id, effective)[0]
    r["metadata"].update({"is_active": False, "history": True, "version": number, "current_version": number,
                          "previous_version_id": previous, **meta})
    return r


class SharedChainTest(unittest.TestCase):
    def test_move_rerun_keeps_a_chain_that_includes_imported_rows(self):
        imported = stored("A", "2023-01-01", 1, None, history_source="import:adrule-history")
        moved = stored("B", "2024-01-01", 2, "A-1", moved_from="adrule_history")
        source = saved_rows("B", "2024-01-01")
        db = MemoryDB()
        db["adrule"].insert_many([imported, moved])
        db["adrule_history"].insert_many(source)
        result = move.run(Namespace(samples=0, apply=False, backup=None, run_id="r"), db, out=lambda *_: None)
        self.assertEqual((0, 0), (result["new_rows"], result["relink"]))

    def test_move_adds_an_older_version_to_the_same_chain(self):
        db = MemoryDB()
        db["adrule"].insert_many([stored("B", "2024-01-01", 1, None, history_source="import:adrule-history")])
        db["adrule_history"].insert_many(saved_rows("A", "2023-01-01"))
        move.run(Namespace(samples=0, apply=True, backup="-", run_id="r"), db, out=lambda *_: None)
        by_doc = {r["doc_id"]: r["metadata"] for r in db["adrule"].find({})}
        self.assertEqual((1, None), (by_doc["A"]["version"], by_doc["A"]["previous_version_id"]))
        self.assertEqual((2, "A-1"), (by_doc["B"]["version"], by_doc["B"]["previous_version_id"]))


class RecoverTest(unittest.TestCase):
    def test_apply_with_nothing_to_insert_still_repairs_the_chain(self):
        db = MemoryDB()  # 삽입 뒤 사슬을 잇기 전에 끊긴 상태
        db["adrule"].insert_many([stored("A", "2023-01-01", 1, None), stored("B", "2024-01-01", 1, None)])
        report = hi.import_rule(db, "22271", [], None, run_id="r", apply=True, backup=io.StringIO(), out=lambda *_: None)
        self.assertEqual((0, 1), (report["inserted"], report["relink"]))
        meta = db["adrule"].find_one({"doc_id": "B"})["metadata"]
        self.assertEqual((2, "A-1"), (meta["version"], meta["previous_version_id"]))


class MainTest(unittest.TestCase):
    def run_main(self, db):
        found = [row("B", "고시", "20231201", "20240101", "2", adrule_id="22271")]  # 최신 하나뿐 → 넣을 판본 없음
        with patch.object(hi, "search_versions", return_value=found), \
             patch("scripts.core.database.mongo_client.get_mongo_db", return_value=db), \
             patch("sys.stdout", io.StringIO()) as out:
            code = hi.main(["--adrule-id", "22271", "--query", "q", "--apply", "--backup", "-"])
        return code, out.getvalue()

    def test_rerun_after_an_interrupted_apply_repairs_the_chain(self):
        db = MemoryDB()
        db["adrule"].insert_many([stored("A", "2023-01-01", 1, None), stored("B", "2024-01-01", 1, None)])
        code, _ = self.run_main(db)
        self.assertEqual((0, "A-1"), (code, db["adrule"].find_one({"doc_id": "B"})["metadata"]["previous_version_id"]))

    def test_database_error_is_reported_as_that_rule_failing(self):
        db = MemoryDB()
        db["adrule"].insert_many([stored("A", "2023-01-01", 1, None), stored("B", "2024-01-01", 1, None)])
        db["adrule"].update_one = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down"))
        code, out = self.run_main(db)
        self.assertEqual(1, code)
        self.assertIn("저장 실패: down", out)


def switched_off(doc_id, effective, **meta):
    r = saved_rows(doc_id, effective)[0]
    del r["metadata"]["history"]
    r["metadata"].update({"is_active": False, **meta})
    return r


class AdoptTest(unittest.TestCase):
    """일일 수집이 끈 옛 판본(연혁 표시 없음)은 다시 읽지 않고 표시와 사슬만 더한다."""

    def test_only_fully_switched_off_versions_without_history_are_adoptable(self):
        db = MemoryDB()
        current = saved_rows("NOW", "2026-01-01")[0]
        del current["metadata"]["history"]
        db["adrule"].insert_many([current, switched_off("OFF", "2025-01-01"), stored("H", "2024-01-01", 1, None)])
        self.assertEqual(["OFF"], list(hi.switched_off_versions(db, "22271")))

    def test_adoptable_rows_take_the_latest_content_and_skip_search_parts(self):
        old = switched_off("OFF", "2025-01-01", version=1)
        newer = {**switched_off("OFF", "2025-01-01", version=2), "_id": "newer"}
        part = {**switched_off("OFF", "2025-01-01", search_only=True), "_id": "part", "chunk_id": "p"}
        rows, reason = hi.adoptable_rows([old, newer, part], version("OFF", "2025-01-01"), "22271")
        self.assertEqual((["newer"], None), ([r["_id"] for r in rows], reason))

    def test_incomplete_or_quarantined_versions_are_not_adopted(self):
        for meta in ({"save_incomplete": True}, {"quarantine": {"reason": "x"}}):
            rows, reason = hi.adoptable_rows([switched_off("OFF", "2025-01-01", **meta)], version("OFF", "2025-01-01"), "22271")
            self.assertEqual([], rows)
            self.assertTrue(reason)

    def test_apply_marks_the_old_version_and_keeps_content(self):
        db = MemoryDB()
        db["adrule"].insert_many([stored("A", "2024-01-01", 1, None), switched_off("OFF", "2025-01-01")])
        planned = [version("OFF", "2025-01-01", "2025-12-31", "NOW")]
        backup = io.StringIO()
        preview = hi.import_rule(db, "22271", planned, None, run_id="r", apply=False, backup=None, out=lambda *_: None)
        self.assertEqual((1, 0), (preview["adopted"], preview["rows"]))
        self.assertNotIn("history", db["adrule"].find_one({"doc_id": "OFF"})["metadata"])
        report = hi.import_rule(db, "22271", planned, None, run_id="r", apply=True, backup=backup, out=lambda *_: None)
        found = db["adrule"].find_one({"doc_id": "OFF"})
        meta = found["metadata"]
        self.assertEqual((True, False, "2025-12-31", "NOW", 2, "A-1"),
                         (meta["history"], meta["is_active"], meta["effective_to"], meta["superseded_by"],
                          meta["version"], meta["previous_version_id"]))
        self.assertEqual("2025-01-01 금액 1", found["content"])
        self.assertEqual(1, report["adopted"])
        line = json.loads(backup.getvalue().splitlines()[0])
        self.assertEqual((True, "OFF-1", None), (line["adopt"], line["_id"], line["before"]["history"]))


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
