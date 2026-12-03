"""별표 본문 <br> 정리: 순수 함수·새 저장 경로·백필 미리 보기/저장."""
import json
import os
import tempfile
import unittest
from argparse import Namespace

from scripts.core.database.source_versioning import sha256_content
from scripts.core.lawgokr_annex import Annex, annex_articles
from scripts.migrations import annex_text_cleanup as m
from scripts.utils.annex_text import clean_annex_text, private_use_count


class CleanAnnexTextTest(unittest.TestCase):
    def test_table_cell_br_becomes_space_and_table_stays_valid(self):
        self.assertEqual(clean_annex_text("| 1 | 가. 흉부방사선 <br> 나. 결핵균 |"), "| 1 | 가. 흉부방사선 나. 결핵균 |")
        self.assertEqual(clean_annex_text("| 1 | 가<br/>나<BR>다 |"), "| 1 | 가 나 다 |")

    def test_br_outside_table_becomes_newline(self):
        self.assertEqual(clean_annex_text("비고 1.<br>2. 가<br />3. 나"), "비고 1.\n2. 가\n3. 나")

    def test_idempotent_and_letters_kept(self):
        text = "가<br>나\n| a <br> b |\n|---|---|"
        once = clean_annex_text(text)
        self.assertEqual(clean_annex_text(once), once)
        self.assertNotIn("<br", once.lower())
        self.assertEqual("".join(text.replace("<br>", "").split()), "".join(once.split()))

    def test_no_br_untouched(self):
        self.assertEqual(clean_annex_text("그대로 | 표"), "그대로 | 표")
        self.assertEqual(clean_annex_text(""), "")

    def test_private_use_is_counted_not_removed(self):
        text = "농도   이하"
        self.assertEqual(private_use_count(text), 2)
        self.assertEqual(clean_annex_text(text), text)


class NewSavePathTest(unittest.TestCase):
    def test_annex_articles_cleans_content_but_keeps_blocks(self):
        blocks = [{"kind": "text", "text": "가"}]
        extract = lambda data, name: {"structured_text": "| 1 | 가 <br> 나 |\n\n비고<br>끝", "document_blocks": blocks,
                                      "extraction_status": "success", "is_success": True, "extraction_metadata": {}}
        import scripts.core.lawgokr_annex as mod
        original = mod.download_and_extract
        mod.download_and_extract = lambda url, name, extract=None: extract_result(extract)
        try:
            annex = Annex("별표1", "제목", "http://x/a.pdf", "a.pdf", "", "")
            article = annex_articles([annex], extract=extract)[0]
        finally:
            mod.download_and_extract = original
        self.assertEqual(article["content"], "| 1 | 가 나 |\n\n비고\n끝")
        self.assertEqual(article["annex"]["document_blocks"], blocks)


def extract_result(extract):
    return extract(b"", "a.pdf")


class SearchChunksTest(unittest.TestCase):
    def test_long_annex_with_cell_br_keeps_typed_blocks_in_children(self):
        from scripts.core.annex_search_chunks import search_documents
        cells = [{"row": 0, "column": 0, "text": "가\n나"}, {"row": 0, "column": 1, "text": "다"}]
        blocks = [{"kind": "table", "cells": cells, "source_pages": [1]}]
        from scripts.utils.document_blocks import blocks_markdown
        content = clean_annex_text(blocks_markdown(blocks)) + "\n\n" + "가" * 3600
        blocks.append({"kind": "text", "text": "가" * 3600, "source_pages": [2]})
        rows = search_documents({"chunk_id": "x:1", "content": content,
                                 "metadata": {"is_annex": True, "document_blocks": blocks}})
        self.assertGreater(len(rows), 1)
        self.assertEqual(rows[1]["metadata"]["document_blocks"][0]["kind"], "table")
        self.assertTrue(all("<br" not in r["content"] for r in rows))


    def test_uncleaned_content_still_keeps_typed_blocks(self):
        from scripts.core.annex_search_chunks import search_documents
        from scripts.utils.document_blocks import blocks_markdown
        cells = [{"row": 0, "column": 0, "text": "가\n나"}, {"row": 0, "column": 1, "text": "다"}]
        blocks = [{"kind": "table", "cells": cells, "source_pages": [1]},
                  {"kind": "text", "text": "가" * 3600, "source_pages": [2]}]
        content = blocks_markdown(blocks)  # 복원 경로처럼 <br> 이 남은 본문
        rows = search_documents({"chunk_id": "x:1", "content": content,
                                 "metadata": {"is_annex": True, "document_blocks": blocks}})
        self.assertEqual(rows[1]["metadata"]["document_blocks"][0]["kind"], "table")


class FakeCollection:
    def __init__(self, rows):
        self.rows, self.written = rows, []

    def find(self, query, projection=None):
        return [r for r in self.rows if r["metadata"].get("is_annex") and r["metadata"].get("is_active") is not False]

    def bulk_write(self, ops, ordered=False):
        for op in ops:
            row = next(r for r in self.rows if r["_id"] == op._filter["_id"] and r["content"] == op._filter["content"])
            for key, value in op._doc["$set"].items():
                if key.startswith("metadata."):
                    row["metadata"][key[9:]] = value
                else:
                    row[key] = value
            self.written.append(op)
        return Namespace(modified_count=len(ops))


def make_db():
    rows = [
        {"_id": 1, "doc_id": "a", "chunk_id": "a:1", "content": "| 1 | 가 <br> 나 |",
         "metadata": {"is_annex": True, "is_active": True, "is_searchable": True}},
        {"_id": 2, "doc_id": "b", "chunk_id": "b:1", "content": "수식 ",
         "metadata": {"is_annex": True, "is_active": True, "unread_page_numbers": [3],
                      "extraction_quality": {"paragraph_projection": {"status": "needs_review"}}}},
        {"_id": 3, "doc_id": "c", "chunk_id": "c:1", "content": "가<br>나",
         "metadata": {"is_annex": True, "is_active": True, "search_parent": True, "is_searchable": False}},
    ]
    return {"law": FakeCollection(rows), "adrule": FakeCollection([])}


class BackfillTest(unittest.TestCase):
    def args(self, **kw):
        return Namespace(collections=["law", "adrule"], samples=1, apply=False, backup=None, **kw)

    def test_preview_counts_and_writes_nothing(self):
        db = make_db()
        lines = []
        totals = m.run(self.args(), db, out=lines.append)
        stat = totals["law"]
        self.assertEqual((stat["changed"], stat["reembed"], stat["written"]), (2, 1, 0))
        self.assertEqual((stat["private_use_rows"], stat["needs_review_rows"], stat["unread_page_rows"]), (1, 1, 1))
        self.assertEqual(db["law"].rows[0]["content"], "| 1 | 가 <br> 나 |")
        self.assertTrue(any("미리 보기" in line for line in lines))

    def test_apply_updates_hash_updated_at_and_writes_backup(self):
        db = make_db()
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "backup.jsonl")
            m.run(Namespace(collections=["law"], samples=0, apply=True, backup=path),
                  db, out=lambda *_: None)
            saved = [json.loads(line) for line in open(path, encoding="utf-8")]
        row = db["law"].rows[0]
        self.assertEqual(row["content"], "| 1 | 가 나 |")
        self.assertEqual(row["content_hash"], sha256_content("| 1 | 가 나 |"))
        self.assertTrue(row["source_version_id"].startswith("law:a:1:"))
        self.assertIn("updated_at", row["metadata"])
        self.assertEqual(db["law"].rows[1]["content"], "수식 ")  # 못 고치는 것은 그대로
        self.assertEqual(len(saved), 2)
        self.assertEqual(saved[0]["content"], "| 1 | 가 <br> 나 |")

    def test_backup_projection_includes_content_hash(self):
        self.assertEqual(m.PROJECTION.get("content_hash"), 1)

    def test_apply_requires_backup(self):
        with self.assertRaises(SystemExit):
            m.parse_args(["--apply"])


if __name__ == "__main__":
    unittest.main()
