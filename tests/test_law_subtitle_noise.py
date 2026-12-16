"""법령 부제 수집 잡음 제거·공포일/개정 구분 읽기, 운영 1회 정리 도구."""
import collections
import os
import re
import tempfile
import types
import unittest

from scripts.core.database.change_detector import ChangeDetector
from scripts.core.law_subtitle import parse_subtitle_meta, strip_subtitle_noise
from scripts.law.logic.scraper import parse_law_html
from scripts.migrations import law_subtitle_noise as tool

BODY = ('<div id="conTop"><h2>테스트법</h2></div><div class="ct_sub">{sub}</div>'
        '<div id="contentBody"><div class="pgroup"><span class="bl"><label>제1조(목적)</label></span>'
        '<p>이 법은 목적을 정한다.</p></div></div>')
URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=100"


class StripNoiseTest(unittest.TestCase):
    def test_strips_attached_and_spaced_noise(self):
        self.assertEqual(strip_subtitle_noise("대통령령 제1호, 2026. 1. 2., 일부개정현재시행법령확인"), "대통령령 제1호, 2026. 1. 2., 일부개정")
        self.assertEqual(strip_subtitle_noise("대통령령 제1호, 2026. 1. 2., 타법개정입법예고안"), "대통령령 제1호, 2026. 1. 2., 타법개정")
        self.assertEqual(strip_subtitle_noise("법률 제1호, 2026. 1. 2., 일부개정 현재시행법령확인"), "법률 제1호, 2026. 1. 2., 일부개정")

    def test_strips_repeated_noise_and_keeps_clean_text(self):
        self.assertEqual(strip_subtitle_noise("법률 제1호, 2026. 1. 2., 일부개정입법예고안현재시행법령확인"), "법률 제1호, 2026. 1. 2., 일부개정")
        self.assertEqual(strip_subtitle_noise("법률 제1호, 2026. 1. 2., 타법폐지"), "법률 제1호, 2026. 1. 2., 타법폐지")
        self.assertEqual(strip_subtitle_noise(""), "")
        self.assertEqual(strip_subtitle_noise(None), "")

    def test_does_not_strip_noise_words_in_the_middle(self):
        self.assertEqual(strip_subtitle_noise("입법예고안 관련 법률 제1호"), "입법예고안 관련 법률 제1호")


class ParseMetaTest(unittest.TestCase):
    def test_reads_date_kind_and_number(self):
        self.assertEqual(parse_subtitle_meta("대통령령 제36905호, 2026. 12. 7., 타법폐지"),
                         {"promulgation_date": "2026-12-07", "revision_kind": "타법폐지", "promulgation_number": "36905"})

    def test_number_missing_keeps_other_fields(self):
        self.assertEqual(parse_subtitle_meta("법률, 2026. 1. 2., 일부개정"),
                         {"promulgation_date": "2026-01-02", "revision_kind": "일부개정"})

    def test_noise_is_removed_before_reading_kind(self):
        self.assertEqual(parse_subtitle_meta("고용노동부령 제9호, 2026. 3. 4., 타법개정입법예고안")["revision_kind"], "타법개정")

    def test_impossible_date_gives_nothing(self):
        for sub in ("법률 제1호, 2026. 2. 30., 일부개정", "법률 제1호, 2026. 13. 1., 일부개정", "법률 제1호, 2026. 0. 1., 일부개정"):
            self.assertEqual(parse_subtitle_meta(sub), {}, sub)

    def test_unreadable_shapes_give_nothing(self):
        for sub in ("", "고용노동부령 제1호", "법률 제1호, 2026. 1. 2.", "법률 제1호, 날짜없음, 일부개정",
                    "a, b, 2026. 1. 2., 일부개정", "법률 제1호, 2026. 1. 2., 제3호"):
            self.assertEqual(parse_subtitle_meta(sub), {}, sub)


class ChangeDetectionTest(unittest.TestCase):
    OLD = {"title": "A", "sub_title": "법률 제1호, 2026. 1. 2., 일부개정현재시행법령확인", "content": "본문"}
    NEW = {"title": "A", "sub_title": "법률 제1호, 2026. 1. 2., 일부개정", "content": "본문"}

    def test_noise_in_stored_subtitle_is_not_a_change(self):
        self.assertFalse(ChangeDetector.is_content_changed(self.OLD, self.NEW, True))
        comparison = ChangeDetector.compare_documents(self.OLD, self.NEW, True)
        self.assertFalse(comparison["changed"])
        self.assertEqual(comparison["old_hash"], comparison["new_hash"])

    def test_other_collections_compare_subtitle_as_is(self):
        self.assertTrue(ChangeDetector.is_content_changed(self.OLD, self.NEW))
        self.assertTrue(ChangeDetector.compare_documents(self.OLD, self.NEW)["changed"])

    def test_noise_is_stripped_only_with_the_law_flag(self):
        self.assertFalse(ChangeDetector.needs_new_version(self.OLD, self.NEW, False, True))
        self.assertTrue(ChangeDetector.needs_new_version(self.OLD, self.NEW, False, False))

    def test_real_subtitle_change_is_still_a_change(self):
        new = {**self.NEW, "sub_title": "법률 제2호, 2026. 3. 4., 일부개정"}
        self.assertTrue(ChangeDetector.is_content_changed(self.OLD, new, True))
        self.assertIn("sub_title", ChangeDetector.compare_documents(self.OLD, new, True)["changed_fields"])


class ParseLawHtmlTest(unittest.TestCase):
    def test_noise_removed_and_meta_written(self):
        doc = parse_law_html(BODY.format(sub="[시행 2026. 1. 5.] 고용노동부령 제1호, 2026. 1. 2., 일부개정현재시행법령확인"), URL)
        self.assertEqual(doc["sub_title"], "고용노동부령 제1호, 2026. 1. 2., 일부개정")
        self.assertEqual(doc["metadata"]["effective"], "2026-01-05")
        self.assertEqual(doc["metadata"]["promulgation_date"], "2026-01-02")
        self.assertEqual(doc["metadata"]["revision_kind"], "일부개정")
        self.assertEqual(doc["metadata"]["promulgation_number"], "1")

    def test_unreadable_subtitle_adds_no_meta_keys(self):
        doc = parse_law_html(BODY.format(sub="고용노동부령 제1호"), URL)
        self.assertNotIn("promulgation_date", doc["metadata"])
        self.assertNotIn("revision_kind", doc["metadata"])
        self.assertNotIn("promulgation_number", doc["metadata"])

    def test_empty_subtitle_is_kept_empty(self):
        doc = parse_law_html(BODY.format(sub=""), URL)
        self.assertEqual(doc["sub_title"], "")


class FakeCollection:
    def __init__(self, rows):
        self.rows = rows

    def _get(self, row, key):
        value = row
        for part in key.split("."):
            value = value.get(part) if isinstance(value, dict) else None
        return value

    def _match(self, row, flt):
        for key, cond in flt.items():
            if key == "$or":
                if not any(self._match(row, sub) for sub in cond):
                    return False
                continue
            value = self._get(row, key)
            if isinstance(cond, dict) and "$regex" in cond:
                if not (isinstance(value, str) and re.search(cond["$regex"], value)):
                    return False
            elif isinstance(cond, dict) and "$in" in cond:
                if value not in cond["$in"]:
                    return False
            elif value != cond:
                return False
        return True

    def find(self, flt, projection=None):
        return [r for r in self.rows if self._match(r, flt)]

    def update_one(self, flt, update):
        for row in self.rows:
            if self._match(row, flt):
                row.update(update["$set"])
                return types.SimpleNamespace(modified_count=1)
        return types.SimpleNamespace(modified_count=0)

    def update_many(self, flt, update):
        n = 0
        for row in self.rows:
            if self._match(row, flt):
                for key, value in update["$set"].items():
                    target = row
                    parts = key.split(".")
                    for part in parts[:-1]:
                        target = target.setdefault(part, {})
                    target[parts[-1]] = value
                n += 1
        return types.SimpleNamespace(modified_count=n)


def rows():
    noisy = "대통령령 제2호, 2026. 2. 3., 타법개정현재시행법령확인"
    clean = "법률 제5호, 2026. 5. 6., 일부개정"
    return [
        {"doc_id": "1", "title": "A법", "sub_title": noisy, "metadata": {"effective": "2026-02-04"}},
        {"doc_id": "1", "title": "A법", "sub_title": noisy, "metadata": {"promulgation_date": "2026-02-03", "revision_kind": "타법개정"}},
        {"doc_id": "2", "title": "B법", "sub_title": clean, "metadata": {"promulgation_date": None}},      # (b) null
        {"doc_id": "3", "title": "C법", "sub_title": clean, "metadata": {"promulgation_date": ""}},        # (b) 빈 값
        {"doc_id": "4", "title": "D법", "sub_title": clean, "metadata": {"promulgation_date": "2026-05-06",
                                                                       "revision_kind": "일부개정", "promulgation_number": "5"}},
        {"doc_id": "5", "title": "E법", "sub_title": "고용노동부령 제1호", "metadata": {}},                   # 못 읽음
        {"doc_id": "6", "title": "F법", "sub_title": "현재시행법령확인", "metadata": {}},                     # 정리하면 빈 부제
        {"doc_id": "7", "title": "G법", "sub_title": "", "metadata": {}},                                    # 부제 없음
    ]


def make_db(**colls):
    return collections.defaultdict(lambda: FakeCollection([]), colls)


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.count = 0

    def args(self, apply=False, report=""):
        self.count += 1
        return types.SimpleNamespace(apply=apply, samples=5, report=report,
                                     backup=os.path.join(self.tmp.name, f"b{self.count}.jsonl") if apply else None)

    def test_dry_run_counts_both_sets_and_writes_nothing(self):
        coll = FakeCollection(rows())
        stat = tool.run(self.args(), make_db(law=coll), out=lambda *_: None)
        self.assertEqual((stat["a_docs"], stat["a_rows"], stat["a_skipped_empty_rows"]), (1, 2, 1))
        self.assertEqual((stat["b_rows"], stat["b_readable_rows"], stat["b_unreadable_rows"]), (5, 3, 2))
        self.assertEqual(stat["written"], 0)
        self.assertTrue(coll.rows[0]["sub_title"].endswith("현재시행법령확인"))
        self.assertNotIn("revision_kind", coll.rows[0]["metadata"])

    def test_apply_fills_blank_fields_then_cleans_and_is_idempotent(self):
        coll = FakeCollection(rows())
        tool.run(self.args(apply=True), make_db(law=coll), out=lambda *_: None)
        self.assertEqual({r["sub_title"] for r in coll.rows[:2]}, {"대통령령 제2호, 2026. 2. 3., 타법개정"})
        self.assertEqual(coll.rows[0]["metadata"]["promulgation_date"], "2026-02-03")
        self.assertEqual(coll.rows[0]["metadata"]["revision_kind"], "타법개정")
        self.assertEqual(coll.rows[1]["metadata"]["promulgation_number"], "2")  # 날짜가 있어도 빈 번호 칸은 채운다
        self.assertEqual(coll.rows[2]["metadata"]["promulgation_date"], "2026-05-06")  # null 채움
        self.assertEqual(coll.rows[3]["metadata"]["revision_kind"], "일부개정")         # 빈 값 채움
        self.assertEqual(coll.rows[4]["metadata"]["promulgation_number"], "5")          # 있는 값은 그대로
        self.assertEqual(coll.rows[5]["metadata"], {})                                   # 못 읽는 부제는 그대로
        self.assertEqual(coll.rows[6]["sub_title"], "현재시행법령확인")                   # 빈 부제가 될 행은 건너뜀
        again = tool.run(self.args(apply=True), make_db(law=coll), out=lambda *_: None)
        self.assertEqual(again["written"], 0)

    def test_dry_run_count_matches_what_apply_writes(self):
        coll = FakeCollection(rows())
        preview = tool.run(self.args(), make_db(law=coll), out=lambda *_: None)
        expected = preview["a_rows"] + sum(preview[f"fill_{k}_rows"] for k in tool.KEYS)
        self.assertEqual(tool.run(self.args(apply=True), make_db(law=coll), out=lambda *_: None)["written"], expected)

    def test_apply_requires_backup(self):
        args = types.SimpleNamespace(apply=True, samples=5, report="", backup=None)
        with self.assertRaises(ValueError):
            tool.run(args, make_db(law=FakeCollection(rows())), out=lambda *_: None)

    def test_backup_keeps_previous_subtitle(self):
        coll = FakeCollection(rows())
        args = self.args(apply=True)
        tool.run(args, make_db(law=coll), out=lambda *_: None)
        text = open(args.backup, encoding="utf-8").read()
        self.assertIn("타법개정현재시행법령확인", text)

    def test_report_escapes_pipes_and_newlines(self):
        data = rows()
        data[0]["title"] = "A|법\n제목"
        text = tool.render_report(tool.plan(data), applied=False)
        self.assertIn("| A\\|법 제목 |", text)

    def test_report_has_both_sets(self):
        text = tool.render_report(tool.plan(FakeCollection(rows()).find({})), applied=False)
        self.assertIn("dry-run", text)
        self.assertIn("(a)", text)
        self.assertIn("(b)", text)
        self.assertIn("| A법 | 1 |", text)


class EntityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def db(self):
        return make_db(
            judgment=FakeCollection([{"_id": 1, "doc_id": "j1", "title": "일&#8231;가정 판정", "sub_title": "중앙 2026부해1", "content": "본문&#8231;"},
                                     {"_id": 2, "doc_id": "j2", "title": "깨끗한 제목", "sub_title": ""}]),
            decision=FakeCollection([{"_id": 3, "doc_id": "d1", "title": "A&amp;#8231;B", "sub_title": "", "content": "A&amp;#8231;B"}]),
            adrule=FakeCollection([{"_id": 4, "doc_id": "a1", "title": "고시&#8231;", "sub_title": ""}]),
            mediation_case=FakeCollection([{"_id": 6, "doc_id": "m1", "title": "부당해고 &nbsp;구제 ", "sub_title": ""}]),
            admin_decc=FakeCollection([{"_id": 5, "doc_id": "x1", "title": "일&#8231;가정 재결", "sub_title": ""}]))

    def args(self, apply, name="b.jsonl"):
        return types.SimpleNamespace(apply=apply, samples=5, report="",
                                     backup=os.path.join(self.tmp.name, name) if apply else None)

    def test_dry_run_counts_and_writes_nothing(self):
        db = self.db()
        stat = tool.run(self.args(False), db, out=lambda *_: None)
        self.assertEqual((stat["c_rows"], stat["c_count_only_rows"], stat["written"]), (2, 3, 0))
        self.assertEqual(db["judgment"].rows[0]["title"], "일&#8231;가정 판정")

    def test_apply_decodes_title_only_and_leaves_content_and_count_only_collections(self):
        db = self.db()
        args = self.args(True)
        stat = tool.run(args, db, out=lambda *_: None)
        row = db["judgment"].rows[0]
        self.assertEqual((row["title"], row["content"]), ("일\u2027가정 판정", "본문&#8231;"))
        self.assertEqual(db["decision"].rows[0]["title"], "A&amp;#8231;B")   # 세기만
        self.assertEqual(db["adrule"].rows[0]["title"], "고시&#8231;")         # 세기만
        # 수집기가 제목을 풀지 않는 컬렉션은 고쳐도 다음 수집이 되돌리므로 세기만(리뷰 1차)
        self.assertEqual(db["admin_decc"].rows[0]["title"], "일&#8231;가정 재결")
        # 수집기(nlrc_detail.clean_title)와 바이트까지 같게: 공백 합치기·양끝 정리(리뷰 3차)
        self.assertEqual(db["mediation_case"].rows[0]["title"], "부당해고 구제")
        self.assertEqual(stat["written"], 2)
        self.assertIn("일&#8231;가정 판정", open(args.backup, encoding="utf-8").read())
        self.assertEqual(tool.run(self.args(True, "again.jsonl"), db, out=lambda *_: None)["written"], 0)  # 멱등


if __name__ == "__main__":
    unittest.main()
