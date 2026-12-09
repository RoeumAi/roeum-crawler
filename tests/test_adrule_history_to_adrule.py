"""고시 연혁(adrule_history) → adrule 옛 판본 행(crawler#69 P1-2): 고르기·행 모양·사슬·저장·일일 흐름 보호."""
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

from scripts.core.database.refresh_promotion import group_active_documents_by_stable_id, plan_group_transitions
from scripts.core.database.upcoming_diff_sync import plan_upcoming_diff_pairs
from scripts.migrations import adrule_history_to_adrule as move


def hrow(doc_id, effective, n="1", adrule_id="2002374", **meta):
    return {"_id": f"{doc_id}-{n}", "doc_id": doc_id, "chunk_id": f"adrule:{doc_id}:article:{n}", "article_number": n,
            "title": "최저임금 고시", "content": f"{effective} 본문 {n}", "content_hash": "h", "embedding": [0.1], "embedding_hash": "x",
            "metadata": {"adrule_id": adrule_id, "effective": effective, "is_active": True, "is_upcoming": False, "history": True,
                         "effective_to": "2099-12-31", "superseded_by": "NEXT", "version": 1, "previous_version_id": None,
                         "is_searchable": True, **meta}}


def _get(doc, path):
    for part in path.split("."):
        doc = doc.get(part) if isinstance(doc, dict) else None
    return doc


class FakeCollection:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.inserted = []

    def find(self, flt, projection=None):
        out = []
        for d in self.docs:
            ok = True
            for k, c in flt.items():
                v = _get(d, k)
                if isinstance(c, dict) and "$in" in c:
                    ok = ok and v in c["$in"]
                else:
                    ok = ok and v == c
            if ok:
                out.append(d)
        return out

    def update_one(self, flt, update):
        for d in self.find(flt):
            for k, v in update["$set"].items():
                d["metadata"][k.split(".", 1)[1]] = v
            return

    def insert_many(self, docs, ordered=True):
        self.docs.extend(docs)
        self.inserted.extend(docs)


def args(**kw):
    base = dict(samples=3, apply=False, backup=None, run_id="run-1")
    base.update(kw)
    return Namespace(**base)


class SplitTest(unittest.TestCase):
    def test_incomplete_and_inactive_documents_are_skipped_with_reason(self):
        rows = [hrow("A", "2024-01-01"), hrow("B", "2025-01-01", save_incomplete=True),
                hrow("C", "2025-06-01", pdf_extraction_status="partial"), hrow("D", "2025-07-01", is_active=False),
                hrow("E", "2025-08-01", adrule_id="")]
        docs, reasons = move.split_documents(rows)
        self.assertEqual(["A"], sorted(docs))
        self.assertEqual({"B", "C", "D", "E"}, set(reasons))


class PointerOnlyTest(unittest.TestCase):
    def test_version_with_only_the_attachment_notice_is_not_moved(self):
        pointer = {**hrow("P", "2024-01-01"), "content": "자세한 내용은 상단 메뉴의 첨부파일 버튼을 이용하십시오."}
        docs, reasons = move.split_documents([pointer, hrow("A", "2023-01-01")])
        self.assertEqual(["A"], list(docs))
        self.assertIn("본문 없음 보류", reasons["P"])


class ChainTest(unittest.TestCase):
    def planned(self):
        docs, _ = move.split_documents([hrow("B", "2025-01-01"), hrow("B", "2025-01-01", n="2"), hrow("A", "2024-01-01"),
                                        hrow("C", "2026-01-01", adrule_id="9")])
        return {r["_id"]: r for r in move.plan_chain(docs, "run-1")}

    def test_row_shape(self):
        meta = self.planned()["A-1"]["metadata"]
        self.assertIs(meta["is_active"], False)
        self.assertIs(meta["history"], True)
        self.assertIs(meta["is_upcoming"], False)
        self.assertEqual(("adrule_history", "run-1"), (meta["moved_from"], meta["history_run_id"]))
        self.assertEqual(("NEXT", "2099-12-31"), (meta["superseded_by"], meta["effective_to"]))
        for key in move.EMBEDDING_FIELDS:
            self.assertNotIn(key, self.planned()["A-1"])
            self.assertNotIn(key, meta)
        self.assertEqual("adrule:A:article:1", self.planned()["A-1"]["chunk_id"])   # doc_id·chunk_id·본문은 그대로

    def test_chain_links_same_slot_by_effective_within_adrule_id(self):
        planned = self.planned()
        self.assertEqual((1, None), (planned["A-1"]["metadata"]["version"], planned["A-1"]["metadata"]["previous_version_id"]))
        self.assertEqual((2, "A-1"), (planned["B-1"]["metadata"]["version"], planned["B-1"]["metadata"]["previous_version_id"]))
        self.assertEqual((1, None), (planned["B-2"]["metadata"]["version"], planned["B-2"]["metadata"]["previous_version_id"]))
        self.assertEqual((1, None), (planned["C-1"]["metadata"]["version"], planned["C-1"]["metadata"]["previous_version_id"]))


class RunTest(unittest.TestCase):
    def db(self, adrule=None):
        history = [hrow("A", "2024-01-01"), hrow("B", "2025-01-01"), hrow("X", "2025-02-01", save_incomplete=True)]
        return {"adrule_history": FakeCollection(history), "adrule": FakeCollection(adrule)}

    def test_preview_writes_nothing(self):
        db, lines = self.db(), []
        result = move.run(args(), db, out=lines.append)
        self.assertEqual((2, 2, 2), (result["docs"], result["rows"], result["new_rows"]))
        self.assertEqual([], db["adrule"].inserted)
        self.assertEqual(3, len(db["adrule_history"].docs))
        self.assertTrue(any("X: 일부만 읽은 행" in line for line in lines))
        self.assertIn("미리 보기만", lines[-1])

    def test_apply_inserts_and_rerun_adds_nothing(self):
        db = self.db()
        with tempfile.TemporaryDirectory() as tmp:
            move.run(args(apply=True, backup=str(Path(tmp) / "b.jsonl")), db, out=lambda *_: None)
            self.assertEqual(2, len(db["adrule"].inserted))
            self.assertTrue((Path(tmp) / "b.jsonl").read_text().count("\n") >= 3)
            again = move.run(args(apply=True, backup=str(Path(tmp) / "b2.jsonl")), db, out=lambda *_: None)
        self.assertEqual(0, again["new_rows"])
        self.assertEqual(2, len(db["adrule"].docs))
        self.assertEqual(3, len(db["adrule_history"].docs))   # 원본은 그대로

    def test_later_moved_earlier_version_relinks_previous_rows_only(self):
        history = [hrow("A", "2024-01-01", is_active=False), hrow("B", "2025-01-01")]
        db = {"adrule_history": FakeCollection(history), "adrule": FakeCollection()}
        move.run(args(apply=True, backup="-"), db, out=lambda *_: None)
        self.assertEqual((1, None), (db["adrule"].docs[0]["metadata"]["version"], db["adrule"].docs[0]["metadata"]["previous_version_id"]))
        history[0]["metadata"]["is_active"] = True   # A 의 추출을 고쳐 켬
        again = move.run(args(apply=True, backup="-"), db, out=lambda *_: None)
        self.assertEqual((1, 1), (again["new_rows"], again["relink"]))
        by_doc = {d["doc_id"]: d["metadata"] for d in db["adrule"].docs}
        self.assertEqual((2, "A-1"), (by_doc["B"]["version"], by_doc["B"]["previous_version_id"]))
        self.assertEqual(0, move.run(args(), db, out=lambda *_: None)["relink"])

    def test_existing_current_row_is_not_touched_and_overlap_is_skipped(self):
        current = {"_id": "cur", "doc_id": "CUR", "metadata": {"adrule_id": "2002374", "is_active": True}}
        clash = {"_id": "other", "doc_id": "B", "metadata": {"is_active": True}}
        db = self.db([current, clash])
        result = move.run(args(apply=True, backup="-"), db, out=lambda *_: None)
        self.assertEqual(["A"], [r["doc_id"] for r in db["adrule"].inserted])
        self.assertIn("B", result["skipped"])
        self.assertEqual({"adrule_id": "2002374", "is_active": True}, current["metadata"])

    def test_apply_requires_backup(self):
        with self.assertRaises(SystemExit):
            move.parse_args(["--apply"])


class DailyFlowProtectionTest(unittest.TestCase):
    """옮긴 행(is_active=false)은 매일 현행 판정·시행예정 비교가 읽지 않는다."""

    def test_history_rows_are_not_grouped_or_planned(self):
        docs, _ = move.split_documents([hrow("A", "2024-01-01"), hrow("B", "2025-01-01")])
        moved = move.plan_chain(docs, "run-1")
        active_only = [r for r in moved if r["metadata"]["is_active"]]   # refresh 의 조회 조건 {"metadata.is_active": True}
        self.assertEqual({}, group_active_documents_by_stable_id(active_only, "adrule_id"))
        current = {"doc_id": "CUR", "metadata": {"adrule_id": "2002374", "effective": "2026-01-01", "is_upcoming": False}}
        groups = group_active_documents_by_stable_id([current], "adrule_id")
        plan = plan_group_transitions(groups["2002374"], "2026-12-04")
        self.assertEqual([], plan["deactivate"])
        self.assertFalse(plan["promoted"])
        self.assertEqual([], plan_upcoming_diff_pairs(groups["2002374"]))
