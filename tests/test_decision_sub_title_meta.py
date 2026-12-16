"""재결·헌재·법제처 해석례 부제 읽기: 규칙·저장 칸·백필(본문·해시 불변)."""
import unittest
from types import SimpleNamespace
from unittest import mock

from scripts.core import section_document_scraper as shared
from scripts.migrations import decision_sub_title_meta as tool
from scripts.utils.decision_sub_title import parse_decision_meta as parse
from tests.fakes import FakeDB


class ParseTest(unittest.TestCase):
    def test_admin_decc(self):
        self.assertEqual(parse("admin_decc", "국민권익위원회 2000-01715, 2000. 9. 13., 기각"),
                         {"case_number": "2000-01715", "effective": "2000-09-13", "result": "기각"})
        self.assertEqual(parse("admin_decc", "경기도행정심판위원회 2017-982, 2017. 7. 31."),
                         {"case_number": "2017-982", "effective": "2017-07-31"})

    def test_admin_non_result_cell_is_not_result(self):
        self.assertNotIn("result", parse("admin_decc", "법제처 24-0605, 2024. 9. 13., 민원인"))

    def test_full_width_hyphen_and_spaces(self):
        self.assertEqual(parse("admin_decc", "중앙행정심판위원회 2020－13097, 2020. 9. 5.")["case_number"], "2020-13097")
        self.assertEqual(parse("legislation_expc", "법제처 24 - 0605, 2024. 9. 13.")["case_number"], "24-0605")

    def test_constitutional(self):
        self.assertEqual(parse("constitutional_decc", "전원재판부 2019헌바454, 2022. 10. 27."),
                         {"case_number": "2019헌바454", "effective": "2022-10-27"})
        self.assertEqual(parse("constitutional_decc", "전원재판부 93헌마45, 1993. 9. 27., 각하"),
                         {"case_number": "93헌마45", "effective": "1993-09-27", "result": "각하"})

    def test_legislation_expc_has_no_result(self):
        self.assertEqual(parse("legislation_expc", "법제처 24-0605, 2024. 9. 13., 민원인"),
                         {"case_number": "24-0605", "effective": "2024-09-13"})

    def test_effective_is_zero_padded_and_broken_dates_skipped(self):
        self.assertEqual(parse("admin_decc", "A 1-1, 2023. 7. 1.")["effective"], "2023-07-01")
        self.assertNotIn("effective", parse("constitutional_decc", "전원재판부 2019헌바454, 2022 . . ."))
        self.assertNotIn("effective", parse("admin_decc", "A 1-1, 2023. 2. 30."))

    def test_unreadable(self):
        self.assertEqual(parse("admin_decc", ""), {})
        self.assertEqual(parse("case", "대법원 2020다1, 2020. 1. 1."), {})


class SaveMetaTest(unittest.TestCase):
    def test_save_passes_parsed_meta_alongside_dept_name(self):
        spec = shared.SectionScraperSpec(collection="admin_decc", id_param="deccSeq", section_keys={},
                                         logger=mock.Mock(), dept_name=shared.first_word)
        with mock.patch.object(shared, "save_section_chunks", return_value=True) as save:
            shared.save_to_mongodb(spec, "1", "제목", "국민권익위원회 2000-01715, 2000. 9. 13., 인용", "u", [])
        self.assertEqual(save.call_args.kwargs["extra_chunk_meta"],
                         {"case_number": "2000-01715", "effective": "2000-09-13", "result": "인용",
                          "dept_name": "국민권익위원회"})


class BackfillTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDBBulk()
        base = {"content": "본문", "content_hash": "h", "metadata": {"updated_at": "t"}}
        self.db["admin_decc"].docs += [
            {**base, "doc_id": "1", "sub_title": "국민권익위원회 2000-01715, 2000. 9. 13., 기각", "title": "a",
             "metadata": {"updated_at": "t"}},
            {**base, "doc_id": "2", "sub_title": "이상한 부제", "title": "b", "metadata": {"updated_at": "t"}}]
        self.db["constitutional_decc"].docs += [
            {**base, "doc_id": "3", "sub_title": "전원재판부 2019헌바454, 2022. 10. 27.", "title": "c",
             "metadata": {"updated_at": "t", "effective": "keep"}}]

    def run_tool(self, apply):
        return tool.run(SimpleNamespace(apply=apply, samples=5), self.db, out=lambda *a: None)

    def test_preview_writes_nothing_and_reports_rates(self):
        stat = self.run_tool(False)
        self.assertEqual(stat["admin_decc"]["case_number"], 1)
        self.assertEqual(stat["admin_decc"]["번호·날짜 못 읽은 문서"], 1)
        self.assertNotIn("case_number", self.db["admin_decc"].docs[0]["metadata"])

    def test_apply_fills_only_missing_and_leaves_body_untouched(self):
        self.run_tool(True)
        m = self.db["admin_decc"].docs[0]["metadata"]
        self.assertEqual((m["case_number"], m["effective"], m["result"]), ("2000-01715", "2000-09-13", "기각"))
        self.assertEqual(self.db["admin_decc"].docs[0]["content_hash"], "h")
        self.assertEqual(self.db["admin_decc"].docs[0]["metadata"]["updated_at"], "t")
        self.assertEqual(self.db["admin_decc"].docs[1]["metadata"], {"updated_at": "t"})
        c = self.db["constitutional_decc"].docs[0]["metadata"]
        self.assertEqual((c["effective"], c["case_number"]), ("keep", "2019헌바454"))


class FakeDBBulk(FakeDB):
    def __missing__(self, name):
        coll = super().__missing__(name)

        def bulk_write(ops, ordered=False):
            n = sum(coll.update_many(op._filter, op._doc).modified_count for op in ops)
            return SimpleNamespace(modified_count=n)
        coll.bulk_write = bulk_write
        return coll


if __name__ == "__main__":
    unittest.main()
