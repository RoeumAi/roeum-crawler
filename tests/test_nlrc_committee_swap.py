"""fix:nlrc-committee — 위원회 이름 칸과 사건번호 칸이 뒤바뀐 nlrc_decision 행 바로잡기."""
import copy
import io
import tempfile
import unittest
from pathlib import Path

from bson import ObjectId, json_util

from scripts.migrations import nlrc_committee_swap as mig


def row(committee, masked, sub_title=None, title="교섭단위 분리 결정 신청", **meta):
    metadata = {"committee": committee, "dept_name": committee, "masked_case_number": masked, "chapter": title,
                "registered_at": "2026-11-03", "category": "단위", "result": "기각",
                "updated_at": "2026-11-30T00:00:00", **meta}
    return {"_id": ObjectId(), "doc_id": "nlrc_1", "title": title,
            "sub_title": sub_title if sub_title is not None else f"{committee} 2026-11-03 등록 · 단위 · 기각",
            "metadata": {k: v for k, v in metadata.items() if v is not None}}


class Collection:
    def __init__(self, rows):
        self.rows = rows
        self.updates = []
        self.modified = 1

    def find(self, query, projection):
        return [copy.deepcopy(r) for r in self.rows]

    def update_one(self, query, update):
        self.updates.append((query, update))
        return type("R", (), {"modified_count": self.modified})()


class PlanTest(unittest.TestCase):
    def test_swapped_row_is_restored_including_sub_title(self):
        change = mig.planned(row("2026단위○○○", "경북지방노동위원회"))
        self.assertEqual(change["set"], {
            "metadata.committee": "경북지방노동위원회", "metadata.dept_name": "경북지방노동위원회",
            "metadata.masked_case_number": "2026단위○○○",
            "sub_title": "경북지방노동위원회 2026-11-03 등록 · 단위 · 기각"})
        self.assertEqual(change["unset"], [])

    def test_row_without_a_recoverable_name_loses_the_committee_only(self):
        change = mig.planned(row("2026단위○○○", "2026단위OOO"))
        self.assertEqual(change["unset"], ["metadata.committee"])
        self.assertEqual(change["set"], {"metadata.dept_name": "노동위원회",
                                         "sub_title": "노동위원회 2026-11-03 등록 · 단위 · 기각"})

    def test_emptied_sub_title_has_no_leading_separator_without_a_registration_date(self):
        change = mig.planned(row("2026단위○○○", "2026단위OOO", registered_at=None))
        self.assertEqual(change["set"]["sub_title"], "노동위원회 · 단위 · 기각")

    def test_generic_committee_with_a_name_in_the_number_field_is_restored(self):
        change = mig.planned(row("노동위원회", "서울지방노동위원회"))
        self.assertEqual(change["set"], {
            "metadata.committee": "서울지방노동위원회", "metadata.dept_name": "서울지방노동위원회",
            "sub_title": "서울지방노동위원회 2026-11-03 등록 · 단위 · 기각"})
        self.assertEqual(change["unset"], ["metadata.masked_case_number"])

    def test_title_and_chapter_made_from_the_old_value_are_rebuilt(self):
        for old, masked, title in (("2026교섭○○○", "중앙노동위원회", "중앙노동위원회 결정 1"),
                                   ("2026교섭○○○", "2026교섭OOO", "결정 1")):
            with self.subTest(masked=masked):
                change = mig.planned(row(old, masked, title=f"{old} 결정 1"))
                self.assertEqual((change["set"]["title"], change["set"]["metadata.chapter"]), (title, title))

    def test_row_without_a_stored_committee_is_judged_too(self):
        change = mig.planned(row(None, "중앙노동위원회", sub_title="2026-11-03 등록 · 단위 · 기각", title="결정 1"))
        self.assertEqual(change["set"], {
            "metadata.committee": "중앙노동위원회", "metadata.dept_name": "중앙노동위원회",
            "sub_title": "중앙노동위원회 2026-11-03 등록 · 단위 · 기각",
            "title": "중앙노동위원회 결정 1", "metadata.chapter": "중앙노동위원회 결정 1"})
        self.assertEqual(change["unset"], ["metadata.masked_case_number"])

    def test_correct_and_already_emptied_rows_are_left_alone(self):
        self.assertIsNone(mig.planned(row("서울지방노동위원회", "2024부해OOO")))
        emptied = row("x", "2026단위OOO")
        del emptied["metadata"]["committee"], emptied["metadata"]["dept_name"]
        self.assertIsNone(mig.planned(emptied))


class RunTest(unittest.TestCase):
    def test_preview_writes_nothing(self):
        collection = Collection([row("2026교섭○○○", "중앙노동위원회")])
        totals = mig.run(collection, out=io.StringIO().write)
        self.assertEqual(collection.updates, [])
        self.assertEqual(totals, {"rows": 1, "docs": 1, "restored": 1, "emptied": 0, "written": 0})

    def test_apply_backs_up_previous_values_per_id_and_guards_the_update(self):
        original = row("2026교섭○○○", "중앙노동위원회")
        collection = Collection([original, row("서울지방노동위원회", "2024부해OOO")])
        with tempfile.TemporaryDirectory() as folder:
            backup = Path(folder) / "b.jsonl"
            totals = mig.run(collection, apply=True, backup=str(backup), out=io.StringIO().write)
            saved = [json_util.loads(line) for line in backup.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(totals["written"], 1)
        self.assertEqual(saved, [{"_id": original["_id"], "before": {
            "sub_title": original["sub_title"], "title": original["title"], "metadata.chapter": original["title"],
            "metadata.committee": "2026교섭○○○",
            "metadata.dept_name": "2026교섭○○○", "metadata.masked_case_number": "중앙노동위원회",
            "metadata.updated_at": "2026-11-30T00:00:00"}}])
        query, update = collection.updates[0]
        self.assertEqual(query, {"_id": original["_id"], "metadata.committee": "2026교섭○○○",
                                 "sub_title": original["sub_title"]})
        self.assertIn("metadata.updated_at", update["$set"])

    def test_row_changed_in_between_is_marked_not_applied_in_the_backup(self):
        original = row("2026교섭○○○", "중앙노동위원회")
        collection = Collection([original])
        collection.modified = 0
        with tempfile.TemporaryDirectory() as folder:
            backup = Path(folder) / "b.jsonl"
            totals = mig.run(collection, apply=True, backup=str(backup), out=io.StringIO().write)
            saved = [json_util.loads(line) for line in backup.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(totals["written"], 0)
        self.assertEqual(saved[1:], [{"_id": original["_id"], "not_applied": True}])

    def test_apply_refuses_to_overwrite_a_backup(self):
        with tempfile.NamedTemporaryFile() as existing:
            collection = Collection([row("2026교섭○○○", "중앙노동위원회")])
            with self.assertRaises(FileExistsError):
                mig.run(collection, apply=True, backup=existing.name, out=io.StringIO().write)
        self.assertEqual(collection.updates, [])


if __name__ == "__main__":
    unittest.main()
