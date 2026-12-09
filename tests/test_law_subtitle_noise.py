"""법령 부제 수집 잡음 제거·공포일/개정 구분 읽기, 운영 1회 정리 도구."""
import re
import types
import unittest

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
    def test_reads_date_and_kind(self):
        self.assertEqual(parse_subtitle_meta("대통령령 제36905호, 2026. 12. 7., 타법폐지"),
                         {"promulgation_date": "2026-12-07", "revision_kind": "타법폐지"})

    def test_noise_is_removed_before_reading_kind(self):
        self.assertEqual(parse_subtitle_meta("고용노동부령 제9호, 2026. 3. 4., 타법개정입법예고안")["revision_kind"], "타법개정")

    def test_unreadable_shapes_give_nothing(self):
        for sub in ("", "고용노동부령 제1호", "법률 제1호, 2026. 1. 2.", "법률 제1호, 날짜없음, 일부개정",
                    "a, b, 2026. 1. 2., 일부개정", "법률 제1호, 2026. 1. 2., 제3호"):
            self.assertEqual(parse_subtitle_meta(sub), {}, sub)


class ParseLawHtmlTest(unittest.TestCase):
    def test_noise_removed_and_meta_written(self):
        doc = parse_law_html(BODY.format(sub="[시행 2026. 1. 5.] 고용노동부령 제1호, 2026. 1. 2., 일부개정현재시행법령확인"), URL)
        self.assertEqual(doc["sub_title"], "고용노동부령 제1호, 2026. 1. 2., 일부개정")
        self.assertEqual(doc["metadata"]["effective"], "2026-01-05")
        self.assertEqual(doc["metadata"]["promulgation_date"], "2026-01-02")
        self.assertEqual(doc["metadata"]["revision_kind"], "일부개정")

    def test_unreadable_subtitle_adds_no_meta_keys(self):
        doc = parse_law_html(BODY.format(sub="고용노동부령 제1호"), URL)
        self.assertNotIn("promulgation_date", doc["metadata"])
        self.assertNotIn("revision_kind", doc["metadata"])

    def test_empty_subtitle_is_kept_empty(self):
        doc = parse_law_html(BODY.format(sub=""), URL)
        self.assertEqual(doc["sub_title"], "")


class FakeCollection:
    def __init__(self, rows):
        self.rows = rows
        self.writes = []

    def _match(self, row, flt):
        for key, cond in flt.items():
            value = row
            for part in key.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            if isinstance(cond, dict) and "$regex" in cond:
                if not re.search(cond["$regex"], value or ""):
                    return False
            elif isinstance(cond, dict) and "$exists" in cond:
                if (value is not None) != cond["$exists"]:
                    return False
            elif value != cond:
                return False
        return True

    def find(self, flt, projection=None):
        return [r for r in self.rows if self._match(r, flt)]

    def update_many(self, flt, update):
        self.writes.append((flt, update))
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
    return [
        {"doc_id": "1", "title": "A법", "sub_title": noisy, "metadata": {"law_id": "L1", "effective": "2026-02-04"}},
        {"doc_id": "1", "title": "A법", "sub_title": noisy, "metadata": {"law_id": "L1", "effective": "2026-02-04",
                                                                         "promulgation_date": "2026-02-03", "revision_kind": "타법개정"}},
        {"doc_id": "2", "title": "B법", "sub_title": "법률 제5호, 2026. 5. 6., 일부개정", "metadata": {}},
    ]


class MigrationTest(unittest.TestCase):
    def args(self, apply=False, report=""):
        return types.SimpleNamespace(apply=apply, samples=5, report=report)

    def test_dry_run_reads_only(self):
        coll = FakeCollection(rows())
        stat = tool.run(self.args(), {"law": coll}, out=lambda *_: None)
        self.assertEqual(stat, {"docs": 1, "rows": 2, "written": 0})
        self.assertEqual(coll.writes, [])
        self.assertTrue(coll.rows[0]["sub_title"].endswith("현재시행법령확인"))

    def test_apply_cleans_and_fills_only_missing_meta_then_is_idempotent(self):
        coll = FakeCollection(rows())
        stat = tool.run(self.args(apply=True), {"law": coll}, out=lambda *_: None)
        self.assertEqual(stat["written"], 2)
        self.assertEqual({r["sub_title"] for r in coll.rows[:2]}, {"대통령령 제2호, 2026. 2. 3., 타법개정"})
        self.assertEqual(coll.rows[0]["metadata"]["revision_kind"], "타법개정")
        self.assertEqual(coll.rows[0]["metadata"]["promulgation_date"], "2026-02-03")
        self.assertEqual(coll.rows[2]["sub_title"], "법률 제5호, 2026. 5. 6., 일부개정")  # 잡음 없는 판본은 그대로
        self.assertNotIn("revision_kind", coll.rows[2]["metadata"])
        again = tool.run(self.args(apply=True), {"law": coll}, out=lambda *_: None)
        self.assertEqual(again, {"docs": 0, "rows": 0, "written": 0})

    def test_report_lists_before_and_after(self):
        text = tool.render_report(tool.plan(FakeCollection(rows()).find(tool.noisy_filter())), applied=False)
        self.assertIn("dry-run", text)
        self.assertIn("타법개정현재시행법령확인", text)
        self.assertIn("| A법 | 1 |", text)


if __name__ == "__main__":
    unittest.main()
