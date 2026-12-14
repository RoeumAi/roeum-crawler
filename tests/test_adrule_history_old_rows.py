"""행정규칙 과거 버전을 `adrule` 옛 판본 행으로 바로 넣기(crawler#89): 메모리 저장 → 온전한 판본만 → 사슬 → 저장."""
import io
import json
import unittest
from argparse import Namespace
from unittest.mock import patch

from bson import ObjectId, json_util

from scripts.adrule import history_import as hi
from scripts.adrule.logic import scraper
from scripts.adrule.logic.scraper import SaveTarget
from scripts.core.annex_units import FORM_REFERENCE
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
        self.assertEqual({"NOW", "A"}, set(hi.stored_versions(db, "22271", ["A", "B"])))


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
        ("별지 제1호와 같은 신청서를 제출하여야 한다.", [], []),
        ("별지 제2호와 같이 지급대장을 갖추어 둔다.", [], []),
        ("요율은 별지 1과 같으며, 신청서는 따로 정한다.", [], ["별지 1"]),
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


class HeldAndBracketTest(unittest.TestCase):
    def test_every_bracket_pair_is_a_reference_and_a_heading(self):
        for opening, closing in zip("[<【〔「", "]>】〕」"):
            with self.subTest(opening):
                self.assertTrue(FORM_REFERENCE.search(f"요율은 {opening}별지 1{closing}과 같다."))
                self.assertTrue(hi.FORM_HEADING.search(f"{opening}별지 1{closing}\n업종 요율"))

    def test_missing_form_table_is_held_not_failed(self):
        rows = saved_rows("A", "2024-01-01")
        rows[0]["content"] = "요율은 별지 1과 같다."
        report = hi.import_rule(MemoryDB(), "22271", [version("A", "2024-01-01")], lambda _v: ("success", rows),
                                run_id="r", apply=True, backup=io.StringIO(), out=lambda *_: None)
        self.assertEqual((0, ["A"]), (len(report["failed"]), [h["doc_id"] for h in report["held"]]))


class ChainHoldTest(unittest.TestCase):
    VERSIONS = [version("A", "2022-01-01", superseded_by="B"), version("B", "2023-01-01", superseded_by="C"),
                version("C", "2024-01-01", superseded_by="D")]

    def run_import(self, extract, db=None, **kwargs):
        db = db or MemoryDB()
        report = hi.import_rule(db, "22271", self.VERSIONS, extract, run_id="r", apply=True, backup=io.StringIO(),
                                out=lambda *_: None, **kwargs)
        return db, report

    def rows(self, v):
        return saved_rows(v["doc_id"], v["effective"])

    def test_earlier_versions_are_held_when_a_later_one_cannot_be_read(self):
        db, report = self.run_import(lambda v: ("failed", []) if v["doc_id"] == "B" else ("success", self.rows(v)))
        self.assertEqual(["C"], [r["doc_id"] for r in db["adrule"].find({})])
        self.assertEqual((["B"], ["A"]), ([f["doc_id"] for f in report["failed"]],
                                          [h["doc_id"] for h in report["held"]]))

    def test_earlier_versions_are_held_when_a_later_write_fails(self):
        real = hi.write_version

        def write(collection, batch):
            if batch[0]["doc_id"] == "C":
                raise RuntimeError("write")
            real(collection, batch)

        with patch.object(hi, "write_version", write):
            db, report = self.run_import(lambda v: ("success", self.rows(v)))
        self.assertEqual([], db["adrule"].find({}))
        self.assertEqual({"A", "B"}, {h["doc_id"] for h in report["held"]})

    def test_chain_is_linked_although_newest_is_written_first(self):
        db, report = self.run_import(lambda v: ("success", self.rows(v)))
        by_doc = {r["doc_id"]: r for r in db["adrule"].find({})}
        self.assertEqual(3, report["inserted"])
        self.assertEqual([None, by_doc["A"]["_id"], by_doc["B"]["_id"]],
                         [by_doc[d]["metadata"]["previous_version_id"] for d in "ABC"])


class InterruptedTest(unittest.TestCase):
    def half_published(self, source=hi.HISTORY_SOURCE):
        db = MemoryDB()
        rows = saved_rows("A", "2024-01-01", n=2, history_source=source, history_run_id="old")
        for r in rows:
            r["metadata"]["is_active"] = False
        rows[1]["metadata"].update(history=False, history_pending=True)
        db["adrule"].insert_many(rows)
        return db

    def test_half_published_version_is_removed_and_written_again(self):
        db = self.half_published()
        stored = hi.stored_versions(db, "22271", ["A"])
        self.assertEqual({"A": ["old"]}, hi.recoverable(stored))
        backup = io.StringIO()
        report = hi.import_rule(db, "22271", [version("A", "2024-01-01")],
                                lambda v: ("success", saved_rows("A", "2024-01-01", n=2)), run_id="new", apply=True,
                                backup=backup, out=lambda *_: None, broken={"A": ["old"]})
        metas = [r["metadata"] for r in db["adrule"].find({})]
        self.assertEqual((2, 2), (report["removed"], report["inserted"]))
        self.assertEqual([(True, "new", False)] * 2,
                         [(m["history"], m["history_run_id"], "history_pending" in m) for m in metas])
        self.assertIn("removed_interrupted", backup.getvalue())

    def test_rows_of_another_source_are_not_removed(self):
        stored = hi.stored_versions(self.half_published("elsewhere"), "22271", ["A"])
        self.assertEqual({}, hi.recoverable(stored))


class MissingSuccessorTest(unittest.TestCase):
    def test_successor_must_be_stored_or_inserted_now(self):
        planned = [version("A", "2023-01-01", superseded_by="B"), version("B", "2024-01-01", superseded_by="C")]
        self.assertEqual({"C"}, hi.missing_successors(planned, {}))
        self.assertEqual(set(), hi.missing_successors(planned, {"C": [{"is_active": False}]}))  # 꺼진 행도 저장된 것
        self.assertEqual({"C"}, hi.missing_successors(planned, {"C": [{"history_pending": True}]}))

    def test_interrupted_rows_stay_when_the_version_cannot_be_read_again(self):
        db = InterruptedTest().half_published()

        def kept():
            return sorted((r["_id"], r["metadata"]["history_run_id"], r["metadata"].get("history"))
                          for r in db["adrule"].find({}))

        before = kept()
        report = hi.import_rule(db, "22271", [version("A", "2024-01-01")], lambda _v: ("failed", []), run_id="new",
                                apply=True, backup=io.StringIO(), out=lambda *_: None, broken={"A": ["old"]})
        self.assertEqual(0, report["removed"])
        self.assertEqual(before, kept())
        self.assertIn("중단된 저장을 그대로 둠", report["failed"][-1]["reason"])


class OverlapAndGroupTest(unittest.TestCase):
    def test_new_version_inside_a_stored_period_is_held_as_a_mismatch(self):
        stored_old = {"V0": [{"history": True, "effective": "2022-01-01", "effective_to": "2023-12-31",
                              "superseded_by": "V2"}]}
        inside = version("V1", "2023-01-01", effective_to="2023-12-31", superseded_by="V2")
        before = version("OLDER", "2021-01-01", effective_to="2021-12-31", superseded_by="V0")
        found = hi.overlapping_stored([inside, before], stored_old)
        self.assertEqual(["V1"], list(found))
        self.assertIn("불일치: 저장된 판본 V0", found["V1"])
        self.assertEqual({}, hi.overlapping_stored([inside], {"V0": [{"history": False, "effective": "2022-01-01",
                                                                      "effective_to": "2023-12-31"}]}))

    def test_chain_of_holds_names_one_root_and_prints_one_line(self):
        planned = [version(d, f"202{i}-01-01", superseded_by=n) for i, (d, n) in enumerate([("A", "B"), ("B", "C")])]
        held = hi.hold_predecessors(planned, {"C"})
        self.assertEqual(1, len({reason for _, reason in held}))
        lines = hi.grouped([{"doc_id": v["doc_id"], "effective": v["effective"], "reason": r} for v, r in held])
        self.assertEqual(1, len(lines))
        self.assertIn("보류 2건", lines[0])

    def test_interrupted_rows_that_cannot_be_recovered_fail_the_run(self):
        db = InterruptedTest().half_published("elsewhere")
        found = [row("A", "고시", "20231201", "20240101", "1", adrule_id="22271"),
                 row("NOW", "고시", "20251201", "20260101", "2", adrule_id="22271")]
        code, printed = InsertOnlyTest().main(db, found=found)
        self.assertEqual(1, code)
        self.assertIn("중단된 저장이 남아 있음", printed)


class MemoryCopyTest(unittest.TestCase):
    def test_stored_rows_do_not_change_with_the_callers_dicts(self):
        db = MemoryDB()
        doc = {"metadata": {"n": 1}}
        db["c"].insert_one(doc)
        doc["metadata"]["n"] = 2
        db["c"].find_one({})["metadata"]["n"] = 3
        db["c"].find({})[0]["metadata"]["n"] = 4
        self.assertEqual(1, db["c"].find_one({})["metadata"]["n"])
        self.assertIn("_id", doc)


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

    def test_move_rerun_does_not_insert_a_row_that_is_already_there(self):
        source = saved_rows("B", "2024-01-01")
        db = MemoryDB()
        already = stored("B", "2024-01-01", 1, None, moved_from="adrule_history")
        del already["metadata"]["history"]  # 연혁 표시가 없어 사슬 조회에 안 잡히는 행
        db["adrule"].insert_many([already])
        db["adrule_history"].insert_many(source)
        result = move.run(Namespace(samples=0, apply=False, backup=None, run_id="r"), db, out=lambda *_: None)
        self.assertEqual(0, result["new_rows"])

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


class InsertOnlyTest(unittest.TestCase):
    """기존 행은 지우거나 바꾸지 않는다. 이미 있는 판본은 건너뛴다."""

    def db(self):
        db = MemoryDB()
        off = saved_rows("OFF", "2025-01-01")[0]
        del off["metadata"]["history"]
        off["metadata"]["is_active"] = False
        no_rule_id = saved_rows("NOID", "2024-01-01", adrule_id=None)[0]
        del no_rule_id["metadata"]["history"]
        db["adrule"].insert_many([off, no_rule_id])
        return db

    def test_stored_versions_are_found_by_rule_id_or_doc_id(self):
        stored = hi.stored_versions(self.db(), "22271", ["NOID", "OFF", "NEW"])
        self.assertEqual({"OFF", "NOID"}, set(stored))
        self.assertEqual(["OFF"], hi.switched_off({"OFF": stored["OFF"]}))

    FOUND = [row("OFF", "고시", "20241201", "20250101", "1", adrule_id="22271"),
             row("NOW", "고시", "20251201", "20260101", "2", adrule_id="22271")]

    def main(self, db, found=None, argv=("--adrule-id", "22271", "--query", "q")):
        with patch.object(hi, "search_versions", return_value=found or self.FOUND), \
             patch("scripts.core.database.mongo_client.get_mongo_db", return_value=db), \
             patch.object(hi, "_scrape", side_effect=AssertionError("다시 읽지 않는다")), \
             patch("sys.stdout", io.StringIO()) as out:
            code = hi.main([*argv, "--apply", "--backup", "-"])
        return code, out.getvalue()

    def test_main_skips_and_reports_switched_off_versions(self):
        db = self.db()
        before = json.dumps(db["adrule"].find({}), sort_keys=True)
        code, printed = self.main(db)
        self.assertEqual(0, code)
        self.assertIn("이미 있음(꺼진 판본 1건, 건드리지 않음): OFF", printed)
        self.assertEqual(before, json.dumps(db["adrule"].find({}), sort_keys=True))

    def test_switched_off_earlier_notice_of_a_day_is_listed(self):
        found = [row("OFF", "고시", "20241201", "20250101", "1", adrule_id="22271"),
                 row("LATE", "고시", "20241220", "20250101", "2", adrule_id="22271")]
        with patch.object(hi, "_scrape", return_value=("failed", [])):
            _, printed = self.main(self.db(), found)
        self.assertIn("정리 대상(같은 시행일의 뒤 발령본 있음): OFF(뒤 LATE)", printed)

    def test_same_day_notices_without_a_promulgation_date_are_not_ordered(self):
        found = [row("PREV", "고시", "20231201", "20240101", "1", adrule_id="22271"),
                 row("X", "고시", "", "20250101", "2", adrule_id="22271"),
                 row("Y", "고시", "20241220", "20250101", "3", adrule_id="22271"),
                 row("NOW", "고시", "20251201", "20260101", "4", adrule_id="22271")]
        db = MemoryDB()
        code, printed = self.main(db, found)
        self.assertEqual(0, code)
        self.assertEqual({"PREV", "X", "Y"}, set(hi.blocked_versions(found, "22271", {})))
        self.assertIn("보류 1건 PREV(2024-01-01): 다음 판본을 정할 수 없음", printed)
        self.assertEqual([], db["adrule"].find({}))

    def test_later_notice_of_a_published_effective_date_is_held(self):
        db = MemoryDB()
        public = saved_rows("EARLY", "2025-01-01")[0]
        public["metadata"]["is_active"] = False
        db["adrule"].insert_many([public])
        found = [row("EARLY", "고시", "20241201", "20250101", "1", adrule_id="22271"),
                 row("LATE", "고시", "20241220", "20250101", "2", adrule_id="22271"),
                 row("NOW", "고시", "20251201", "20260101", "3", adrule_id="22271")]
        code, printed = self.main(db, found)
        self.assertEqual(0, code)
        self.assertIn("보류 1건 LATE(2025-01-01): 같은 시행일의 EARLY", printed)
        self.assertEqual(["EARLY"], [r["doc_id"] for r in db["adrule"].find({})])

    def test_annual_rule_with_a_year_gap_is_failed_as_a_whole(self):
        db = MemoryDB()
        found = [row("A", "고시", "20201201", "20210101", "1", adrule_id="22271"),
                 row("B", "고시", "20221201", "20230101", "2", adrule_id="22271")]
        with patch.object(hi, "ANNUAL_NOTICES", (("22271", "보상", ("q",)),)):
            code, printed = self.main(db, found, argv=("--annual",))
        self.assertEqual(1, code)
        self.assertIn("2021-01-01→2023-01-01", printed)
        self.assertEqual([], db["adrule"].find({}))

    def test_a_late_notice_within_a_month_is_not_a_gap(self):
        found = [row("A", "고시", "20221201", "20230101", "1", adrule_id="22271"),
                 row("B", "고시", "20231229", "20240105", "2", adrule_id="22271")]
        self.assertEqual([], hi.year_gaps(found, "22271", 2015))

    def run_import(self, db, backup=None):
        rows = saved_rows("A", "2024-01-01", n=2)
        for r in rows:
            r["_id"] = ObjectId()
        return hi.import_rule(db, "22271", [version("A", "2024-01-01")], lambda _v: ("success", rows), run_id="r",
                              apply=True, backup=backup or io.StringIO(), out=lambda *_: None)

    def test_failed_insert_removes_only_this_runs_rows(self):
        db = self.db()

        def half(docs, ordered=True):
            db["adrule"].insert_one(docs[0])
            raise RuntimeError("down")

        db["adrule"].insert_many = half
        report = self.run_import(db)
        self.assertEqual((0, ["A"]), (report["inserted"], [f["doc_id"] for f in report["failed"]]))
        self.assertEqual({"OFF", "NOID"}, {r["doc_id"] for r in db["adrule"].find({})})

    def test_rows_left_by_a_killed_run_are_unpublished_and_reported(self):
        db = self.db()
        db["adrule"].update_many = db["adrule"].delete_many = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("x"))
        self.assertEqual(1, len(self.run_import(db)["failed"]))
        self.assertEqual([], db["adrule"].find({"metadata.history": True}))
        self.assertEqual(["A"], hi.interrupted(hi.stored_versions(db, "22271", ["A"])))

    def test_a_failed_version_does_not_stop_the_next_or_leave_a_dangling_link(self):
        db = MemoryDB()
        real = db["adrule"].insert_many

        def insert(docs, ordered=True):
            if docs[0]["doc_id"] == "B":
                raise RuntimeError("down")
            return real(docs, ordered)

        db["adrule"].insert_many = insert
        rows = {d: saved_rows(d, e) for d, e in (("A", "2023-01-01"), ("B", "2024-01-01"), ("C", "2025-01-01"))}
        planned = [version(d, r[0]["metadata"]["effective"]) for d, r in rows.items()]
        report = hi.import_rule(db, "22271", planned, lambda v: ("success", rows[v["doc_id"]]), run_id="r", apply=True,
                                backup=io.StringIO(), out=lambda *_: None)
        self.assertEqual((2, ["B"]), (report["inserted"], [f["doc_id"] for f in report["failed"]]))
        meta = db["adrule"].find_one({"doc_id": "C"})["metadata"]
        self.assertEqual((2, "A-1"), (meta["version"], meta["previous_version_id"]))

    def test_backup_keeps_the_id_type(self):
        db, backup = self.db(), io.StringIO()
        self.run_import(db, backup)
        ids = [json_util.loads(line)["_id"] for line in backup.getvalue().splitlines()]
        self.assertEqual(2, db["adrule"].find({"_id": {"$in": ids}}).__len__())
        self.assertTrue(all(isinstance(i, ObjectId) for i in ids))


class DailyOwnedTest(unittest.TestCase):
    def test_versions_still_in_force_are_left_to_the_daily_crawl(self):
        planned = [version(d, "2024-01-01", effective_to=to) for d, to in
                   (("PAST", "2026-12-08"), ("TODAY", "2026-12-09"), ("LATER", "2027-12-31"))]
        past, owned = hi.split_daily_owned(planned, "2026-12-09")
        self.assertEqual((["PAST"], ["TODAY", "LATER"]), ([v["doc_id"] for v in past], [v["doc_id"] for v in owned]))

    def test_notice_without_promulgation_date_sorts_last_on_the_same_day(self):
        rows = [row("B", "고시", "", "20240101", "2"), row("A", "고시", "20231201", "20240101", "1")]
        self.assertEqual({"A": "B"}, hi.same_day_replaced(rows, "2002374"))

    def test_scrape_error_is_part_of_the_reason(self):
        self.assertIn("MongoDB 저장 실패", hi.reject_reason("failed: MongoDB 저장 실패", [], version("A", "2024-01-01"), "1"))


class MemoryCursorTest(unittest.TestCase):
    def test_cursor_and_write_results_look_like_pymongo(self):
        db = MemoryDB()
        self.assertEqual(2, len(db["c"].insert_many([{"n": 2}, {"n": 1}]).inserted_ids))
        self.assertEqual([1], [d["n"] for d in db["c"].find({}).sort("n", 1).limit(1).max_time_ms(5)])
        self.assertEqual(2, db["c"].update_many({}, {"$set": {"n": 3}}).modified_count)
        self.assertEqual(2, db["c"].delete_many({}).deleted_count)


class ArgsTest(unittest.TestCase):
    def test_apply_needs_backup_and_target(self):
        for argv in (["--annual", "--apply"], [], ["--adrule-id", "1"]):
            with self.assertRaises(SystemExit), patch("sys.stderr", io.StringIO()):
                hi.parse_args(argv)

    def test_annual_targets_are_unique(self):
        ids = [adrule_id for adrule_id, _, _ in hi.ANNUAL_NOTICES]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertEqual(6, len(ids))
        self.assertEqual(Namespace, type(hi.parse_args(["--annual"])))


if __name__ == "__main__":
    unittest.main()
