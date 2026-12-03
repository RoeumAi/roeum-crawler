"""깨진 기호·못 읽은 쪽 별표 다시 추출: 판정·목록·미리 보기·저장."""
import json
import os
import tempfile
import unittest
from argparse import Namespace
from unittest import mock

from scripts.core import annex_reextract as core
from scripts.migrations import annex_reextract as m

BAD = "3. *는 해당 기관이 " + "가" * 30
GOOD = "3. “*”는 해당 기관이 " + "가" * 30


def stored_row(**over):
    row = {"_id": 1, "doc_id": "100", "chunk_id": "100:별표3", "article_number": "별표3", "title": "법",
           "content": BAD,
           "metadata": {"is_annex": True, "is_active": True, "is_searchable": True,
                        "source_url": "https://www.law.go.kr/DRF/lawService.do?target=law&MST=100",
                        "unread_page_numbers": [], "pdf_extraction_status": "complete",
                        "extraction_quality": {"paragraph_projection": {"status": "needs_review"}}}}
    row.update(over)
    return row


def article(content=GOOD, failed=(), review="complete"):
    return {"article_number": "별표3", "article_title": "[별표 3]", "content": content,
            "annex": {"source_file": "a.pdf", "pdf_extraction_status": "complete",
                      "document_blocks": [{"kind": "text", "text": content}], "failed_pages": list(failed),
                      "extraction_quality": {"paragraph_projection": {"status": review}}}}


class JudgeTest(unittest.TestCase):
    def test_reasons_and_pages(self):
        self.assertEqual(core.reasons(stored_row()), ["깨진 기호"])
        row = stored_row(content="정상", metadata={"extraction_quality": {"page_recovery": [
            {"page": 2, "coverage": "unreadable"}, {"page": 3, "coverage": "read"}]}, "unread_page_numbers": [2]})
        self.assertEqual(core.reasons(row), ["못 읽은 쪽"])
        self.assertEqual(core.estimated_pages(row), 1)
        self.assertEqual(core.reasons(stored_row(content="정상")), [])

    def test_improvement_is_accepted(self):
        verdict = core.judge(stored_row(), article())
        self.assertTrue(verdict.ok, verdict.reason)
        self.assertEqual((verdict.old_private, verdict.new_private, verdict.old_review, verdict.new_review),
                         (2, 0, True, False))

    def test_no_improvement_or_regression_is_held(self):
        self.assertFalse(core.judge(stored_row(), article(content=BAD, review="needs_review")).ok)
        self.assertIn("늘어남", core.judge(stored_row(content="정상 " * 20, metadata={"unread_page_numbers": [1]}),
                                         article(content="정상 " * 20 + "")).reason)
        self.assertIn("절반", core.judge(stored_row(), article(content="짧")).reason)
        self.assertFalse(core.judge(stored_row(), article(content="")).ok)

    def test_unread_page_regression_is_held(self):
        row = stored_row(content="정상 " * 20, metadata={"unread_page_numbers": [1]})
        self.assertEqual(core.judge(row, article(content="정상 " * 20, failed=[1, 2])).reason, "못 읽은 쪽이 늘어남")


    def test_recovery_reported_unreadable_page_is_counted_in_new_result(self):
        row = stored_row(content="정상 " * 20, metadata={"extraction_quality": {"page_recovery": [
            {"page": 2, "coverage": "unreadable"}]}, "unread_page_numbers": []})
        same = article(content="정상 " * 20)
        same["annex"]["extraction_quality"]["page_recovery"] = [{"page": 2, "coverage": "unreadable"}]
        verdict = core.judge(row, same)
        self.assertEqual((verdict.old_unread, verdict.new_unread, verdict.ok), (1, 1, False))
        worse = article(content="정상 " * 20)
        worse["annex"]["extraction_quality"]["page_recovery"] = [
            {"page": 2, "coverage": "unreadable"}, {"page": 3, "coverage": "unreadable"}]
        self.assertEqual(core.judge(row, worse).reason, "못 읽은 쪽이 늘어남")

    def test_existing_children_get_refreshed_extraction_status(self):
        class Repo(FakeRepo):
            def __init__(self):
                self.collection = FakeCollection([])
                self.collection.find_one = lambda q: {"_id": 9, "content": "옛"}
        parent = stored_row(content="가" * 3600 + "\uf000")
        repo = Repo()
        long_article = article(content="가" * 3600 + "\n\n" + "나" * 3600)
        core.apply_reextract(repo, parent, long_article)
        child_updates = [u for f, u in repo.collection.updates if f.get("_id") == 9]
        self.assertTrue(child_updates)
        self.assertIn("metadata.unread_page_numbers", child_updates[0]["$set"])
        self.assertIn("metadata.pdf_extraction_status", child_updates[0]["$set"])


class FakeCollection:
    def __init__(self, rows):
        self.rows, self.updates = rows, []

    def find(self, query, projection=None):
        return [r for r in self.rows if r["metadata"].get("is_annex") and r["metadata"].get("is_active") is not False]

    def find_one(self, query):
        return None

    def update_one(self, flt, update):
        self.updates.append((flt, update))


class FakeRepo:
    collection_name = "law"

    def __init__(self, db, collection_name=None):
        self.collection = db["law"]

    def retire_annex_search_parts(self, parent, active):
        pass


FAKE_RECORD = {"법령": {"별표": {"별표단위": [{"별표번호": "0003", "별표제목": "표", "별표서식PDF파일링크": "/x.pdf",
                                                "별표PDF파일명": "a.pdf"}]}}}


def extraction(content=GOOD):
    return {"structured_text": content, "document_blocks": [{"kind": "text", "text": content, "source_pages": [1]}],
            "extraction_status": "complete", "is_success": True, "cost_usd": 0.01,
            "extraction_metadata": {"paragraph_projection": {"status": "complete"}}}


def run(rows, **flags):
    args = Namespace(collections=["law"], doc_id=[], extract=False, apply=False, backup=None, **flags)
    lines, db = [], {"law": FakeCollection(rows)}
    with mock.patch("scripts.core.lawgokr_annex.download_and_extract",
                    lambda url, name, extract=None: __import__(
                        "scripts.utils.document_extraction", fromlist=["x"]).usable_document(extract(b"", name))):
        totals = m.run(db, args, fetch=lambda target, seq: FAKE_RECORD,
                       extract=lambda data, name: extraction(), interval=0, out=lines.append)
    return totals["law"], lines, db["law"]


class RunTest(unittest.TestCase):
    def test_list_mode_reads_nothing_and_writes_nothing(self):
        rows = [stored_row(), stored_row(_id=2, doc_id="200", content="정상")]
        stat, lines, collection = run(rows)
        self.assertEqual((stat["annexes"], stat["docs"], stat["review_rows"]), (1, 1, 2))
        self.assertEqual(collection.updates, [])
        self.assertTrue(any("목록만 봤다" in line for line in lines))

    def test_extract_preview_counts_without_writing(self):
        args_rows = [stored_row()]
        args = Namespace(collections=["law"], doc_id=[], extract=True, apply=False, backup=None)
        out = []
        db = {"law": FakeCollection(args_rows)}
        with mock.patch("scripts.core.lawgokr_annex.download_and_extract",
                        lambda url, name, extract=None: __import__(
                            "scripts.utils.document_extraction", fromlist=["x"]).usable_document(extract(b"", name))):
            totals = m.run(db, args, fetch=lambda t, s: FAKE_RECORD, extract=lambda d, n: extraction(),
                           interval=0, out=out.append)["law"]
        self.assertEqual((totals["ok"], totals["held"], totals["review_rows_fixed"]), (1, 0, 1))
        self.assertAlmostEqual(totals["cost_usd"], 0.01)
        self.assertEqual(db["law"].updates, [])

    def test_glyph_repair_runs_on_broken_symbols_and_reader_uses_extract_server(self):
        seen = {}

        def fake_repair(article, pdf, reader):
            seen["text"] = reader(b"png")
            return dict(article, content=article["content"].replace("\uf000", "“")), mock.Mock(mapping={"\uf000": "“"}, skipped={})

        def fake_extract(data, name):
            if name == "glyph.png":
                return {"structured_text": "읽은 글", "cost_usd": 0.001}
            return extraction(GOOD + " \uf000")

        db = {"law": FakeCollection([stored_row()])}
        out = []
        args = Namespace(collections=["law"], doc_id=[], extract=True, apply=False, backup=None)
        with mock.patch("scripts.core.lawgokr_annex.download_and_extract",
                        lambda url, name, extract=None: __import__(
                            "scripts.utils.document_extraction", fromlist=["x"]).usable_document(extract(b"pdf", name))), \
                mock.patch.object(m, "repair_article", fake_repair):
            totals = m.run(db, args, fetch=lambda t, s: FAKE_RECORD, extract=fake_extract, interval=0, out=out.append)["law"]
        self.assertEqual(seen["text"], "읽은 글")
        self.assertAlmostEqual(totals["cost_usd"], 0.011)
        self.assertTrue(any("깨진 기호 글자 읽기 1종" in line for line in out))

    def test_apply_writes_parent_and_backup(self):
        db = {"law": FakeCollection([stored_row()])}
        args = Namespace(collections=["law"], doc_id=[], extract=False, apply=True, backup=None)
        with tempfile.TemporaryDirectory() as tmp:
            args.backup = os.path.join(tmp, "b.jsonl")
            with mock.patch("scripts.core.lawgokr_annex.download_and_extract",
                            lambda url, name, extract=None: __import__(
                                "scripts.utils.document_extraction", fromlist=["x"]).usable_document(extract(b"", name))), \
                    mock.patch("scripts.core.database.unified_repository.UnifiedDocumentRepository", FakeRepo), \
                    mock.patch.object(m, "write_backup", lambda h, c, n, row: h.write(json.dumps({"id": row["_id"]}) + "\n")):
                totals = m.run(db, args, fetch=lambda t, s: FAKE_RECORD, extract=lambda d, n: extraction(),
                               interval=0, out=lambda line: None)["law"]
            self.assertEqual(open(args.backup).read().strip(), '{"id": 1}')
        self.assertEqual((totals["written"], totals["failed"]), (1, 0))
        (flt, update), = db["law"].updates
        self.assertEqual(update["$set"]["content"], GOOD)
        self.assertEqual(update["$set"]["metadata.unread_page_numbers"], [])
        self.assertNotIn("", update["$set"]["content"])
        self.assertTrue(update["$set"]["metadata.is_searchable"])  # 저장된 값 그대로

    def test_unchanged_text_keeps_parent_hash(self):
        parent = stored_row(content=GOOD, content_hash="legacy-hash")
        coll = FakeCollection([parent])
        core.apply_reextract(FakeRepo({"law": coll}), parent, article(GOOD))
        (flt, update), = coll.updates
        for key in ("content", "content_hash", "source_version_id"):
            self.assertNotIn(key, update["$set"])
        self.assertIn("metadata.extraction_quality", update["$set"])

    def test_stdout_backup_prefixes_lines(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        with redirect_stdout(buf):
            h = m.StdoutBackup()
            h.write('{"a": 1}\n')
            h.write('{"b": 2}\n')
            h.flush()
        self.assertEqual(buf.getvalue(), 'BACKUP_JSONL {"a": 1}\nBACKUP_JSONL {"b": 2}\n')

    def test_stdout_backup_keeps_unicode_line_separator(self):
        import io
        from contextlib import redirect_stdout
        buf = io.StringIO()
        row = json.dumps({"c": "앞\u2028뒤\u2029끝"}, ensure_ascii=False)
        with redirect_stdout(buf):
            m.StdoutBackup().write(row + "\n")
        (line,) = buf.getvalue().split("\n")[:-1]
        self.assertEqual(json.loads(line[len(m.BACKUP_LINE_PREFIX):])["c"], "앞\u2028뒤\u2029끝")

    def test_dash_backup_is_accepted(self):
        self.assertEqual(m.parse_args(["--apply", "--backup", "-"]).backup, "-")

    def test_apply_requires_backup(self):
        with self.assertRaises(SystemExit):
            m.parse_args(["--apply"])


if __name__ == "__main__":
    unittest.main()
