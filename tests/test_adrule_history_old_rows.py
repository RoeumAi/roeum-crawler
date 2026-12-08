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

    def test_array_fields_match_like_mongo(self):
        db = MemoryDB()
        db["adrule"].insert_one({"keys": ["a", "b"]})
        for flt, found in (({"keys": "a"}, 1), ({"keys": {"$in": ["b", "z"]}}, 1), ({"keys": {"$ne": "a"}}, 0),
                           ({"keys": {"$nin": ["z"]}}, 1)):
            self.assertEqual(found, len(db["adrule"].find(flt)), flt)
        with self.assertRaises(NotImplementedError):
            db["adrule"].find_one({"keys.name": "a"})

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


class FormTableTest(unittest.TestCase):
    """본문이 "별지(N)와 같다"면 그 번호의 별지가 저장 행에 있어야 한다. 별표는 별지를 대신하지 못한다."""

    CASES = (
        ("보상기준 금액은 다음과 같다.", [], []),
        ("요율은 별지와 같다.", [], ["별지"]),
        ("요율은 별지와 같다.", [("별표", "[별표 1] 요율", True)], ["별지"]),
        ("요율은 별지와 같다.", [("", "[별지] 사업종류별 요율\n광업 57", False)], []),
        ("요율은 별지 1과 같다.", [("", "[별지 2] 다른 표", False)], ["별지 1"]),
        ("요율은 [별지 제1호]와 같다.", [("", "<별지 제1호>\n광업 57", False)], []),
        ("가는 별지 1과 같고, 나는 별지 2와 같다.", [("", "[별지 1]\n표", False)], ["별지 2"]),
        ("[별지]와 같다.", [], ["별지"]),
        ("신청서는 별지 제1호 서식과 같다.", [], []),
        ("요율은 별지 제1호와 같다.", [("", "[별지]\n광업 57", False)], []),
        ("요율은 별지 2와 같다.", [("", "[별지]\n광업 57", False)], ["별지 2"]),
        ("요율은 별지 1과 같다.", [("별지 제1호", "광업 57", True)], []),
    )

    def test_missing_form_tables(self):
        for body, others, expected in self.CASES:
            rows = [{"article_number": "1", "content": body, "metadata": {}}]
            rows += [{"article_number": number, "content": content, "metadata": {"is_annex": annex}}
                     for number, content, annex in others]
            with self.subTest(body=body, others=others):
                self.assertEqual(expected, hi.missing_form_tables(rows))

    def test_rejected_with_the_missing_number(self):
        rows = saved_rows("A", "2024-01-01")
        rows[0]["content"] = "요율은 별지와 같다."
        self.assertIn("별지", hi.reject_reason("success", rows, version("A", "2024-01-01"), "22271"))


class VersionPlanTableTest(unittest.TestCase):
    """(연혁 검색 결과, 이미 있는 doc_id) → 읽을 판본 / 시행일이 같아 밀려난 판본."""

    ROWS = (("A", "20230101"), ("B", "20240101"), ("C", "20240101"), ("D", "20250101"))

    def rows(self):
        return [row(doc_id, "고시", f"2022120{i}", effective, str(i), adrule_id="22271")
                for i, (doc_id, effective) in enumerate(self.ROWS, 1)]

    def test_plan(self):
        for existing, expected in ((set(), [("A", "C"), ("C", "D")]), ({"A"}, [("C", "D")]), ({"A", "C"}, [])):
            with self.subTest(existing=existing):
                planned = hi.plan_history(self.rows(), "22271", existing)
                self.assertEqual(expected, [(v["doc_id"], v["superseded_by"]) for v in planned])

    def test_same_day_earlier_notices(self):
        self.assertEqual({"B": "C"}, hi.same_day_replaced(self.rows(), "22271"))

    def test_stored_same_day_earlier_notice_is_listed_for_cleanup(self):
        db = MemoryDB()
        db["adrule"].insert_many([stored("B", "2024-01-01", 1, None)])
        with patch.object(hi, "search_versions", return_value=self.rows()), \
             patch("scripts.core.database.mongo_client.get_mongo_db", return_value=db), \
             patch("sys.stdout", io.StringIO()) as out:
            hi.main(["--adrule-id", "22271", "--query", "q"])
        self.assertIn("정리 대상(같은 시행일의 뒤 발령본 있음): B(뒤 C)", out.getvalue())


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


class ReplaceSwitchedOffTest(unittest.TestCase):
    """일일 수집이 끈 판본은 원문에서 다시 읽어, 저장된 꺼진 행을 백업한 뒤 새 연혁 행으로 바꾼다."""

    def db(self, **meta):
        db = MemoryDB()
        current = saved_rows("NOW", "2026-01-01")[0]
        del current["metadata"]["history"]
        old = {**switched_off("OFF", "2025-01-01", **meta), "_id": "old-1", "embedding": [0.1]}
        older = {**switched_off("OFF", "2025-01-01"), "_id": "old-2", "chunk_id": "gone"}
        db["adrule"].insert_many([current, old, older, stored("A", "2024-01-01", 1, None)])
        return db

    def read(self, _version):
        part = {**saved_rows("OFF", "2025-01-01")[0], "_id": "part", "chunk_id": "part"}
        part["metadata"]["search_only"] = True
        return "success", [saved_rows("OFF", "2025-01-01")[0], part]

    def run_rule(self, db, extract, apply, backup=None):
        planned = [version("OFF", "2025-01-01", "2025-12-31", "NOW")]
        return hi.import_rule(db, "22271", planned, extract, run_id="r", apply=apply, backup=backup, out=lambda *_: None)

    def test_only_fully_switched_off_unquarantined_documents_are_replaceable(self):
        self.assertEqual({"OFF": 2}, hi.switched_off_versions(self.db(), "22271"))
        self.assertEqual({}, hi.switched_off_versions(self.db(quarantine={"reason": "x"}), "22271"))

    def test_preview_counts_rows_to_replace_without_writing(self):
        db = self.db()
        report = self.run_rule(db, self.read, apply=False)
        self.assertEqual((1, 2, 1), (report["replace_docs"], report["replace_rows"], report["rows"]))
        self.assertEqual(4, len(db["adrule"].find({})))

    def test_apply_backs_up_then_replaces_with_a_new_history_row(self):
        db, backup = self.db(), io.StringIO()
        self.run_rule(db, self.read, apply=True, backup=backup)
        rows = db["adrule"].find({"doc_id": "OFF"})
        self.assertEqual(["OFF-1"], [r["_id"] for r in rows])                  # 검색 조각은 넣지 않는다
        meta = rows[0]["metadata"]
        self.assertEqual((True, False, 2, "A-1"),
                         (meta["history"], meta["is_active"], meta["version"], meta["previous_version_id"]))
        self.assertNotIn("is_searchable", rows[0])
        lines = [json.loads(line) for line in backup.getvalue().splitlines()]
        self.assertEqual({"old-1", "old-2"}, {line["row"]["_id"] for line in lines if line.get("replaced")})
        self.assertEqual([0.1], next(line["row"]["embedding"] for line in lines if line.get("replaced")))
        self.assertTrue(lines[0].get("replaced"))                              # 지우기 전에 백업

    def pointing_current_row(self, db, target="old-1"):
        db["adrule"].find_one({"doc_id": "NOW"})["metadata"]["previous_version_id"] = target

    def test_row_pointed_at_by_the_current_row_keeps_its_id(self):
        db = self.db()
        db["adrule"].find_one({"_id": "old-1"})["chunk_id"] = "adrule:OFF:article:1"
        self.pointing_current_row(db)
        self.run_rule(db, self.read, apply=True, backup=io.StringIO())
        self.assertEqual(["old-1"], [r["_id"] for r in db["adrule"].find({"doc_id": "OFF"})])
        self.assertTrue(db["adrule"].find_one({"_id": "old-1"})["metadata"]["history"])

    def test_version_is_not_replaced_when_a_pointed_row_has_no_heir(self):
        db = self.db()
        self.pointing_current_row(db, "old-2")                                 # chunk_id "gone": 새 행에 같은 칸이 없다
        report = self.run_rule(db, self.read, apply=True, backup=io.StringIO())
        self.assertIn("이을 새 행이 없어", report["failed"][0]["reason"])
        self.assertEqual({"OFF": 2}, hi.switched_off_versions(db, "22271"))

    def test_interrupted_save_is_not_published_and_is_redone(self):
        db = MemoryDB()
        rows = saved_rows("A", "2024-01-01", n=2)
        planned = [version("A", "2024-01-01")]

        def run():
            return hi.import_rule(db, "22271", planned, lambda _v: ("success", rows), run_id="r", apply=True,
                                  backup=io.StringIO(), out=lambda *_: None)

        def half(docs, ordered=True):
            db["adrule"].insert_one(docs[0])
            raise RuntimeError("down")

        db["adrule"].insert_many = half
        with self.assertRaises(RuntimeError):
            run()
        self.assertEqual([], db["adrule"].find({"metadata.history": True}))
        self.assertEqual({"A": 1}, hi.switched_off_versions(db, "22271"))
        del db["adrule"].insert_many
        run()
        published = db["adrule"].find({"metadata.history": True})
        self.assertEqual(2, len(published))
        self.assertTrue(all("history_pending" not in r["metadata"] for r in published))
        self.assertEqual({}, hi.switched_off_versions(db, "22271"))

    def test_unreadable_version_keeps_the_stored_rows_and_is_retried(self):
        db = self.db()
        report = self.run_rule(db, lambda _v: ("failed", []), apply=True, backup=io.StringIO())
        self.assertEqual(1, len(report["failed"]))
        self.assertEqual({"OFF": 2}, hi.switched_off_versions(db, "22271"))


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
