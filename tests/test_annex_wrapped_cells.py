"""PDF 추출이 흩어 놓은 별표의 칸 안 줄바꿈 잇기."""
from scripts.core.annex_wrapped_cells import (
    rejoin_blocks,
    rejoin_wrapped_cells,
    wrapped_cells,
)

# 2024년도 사업종류별 산재보험료율 별지의 선 그림 일부(법령 API 원문 모양)
LAYOUT = """━━━━━━━━━━━┯━━┯━━━━━━━━━━━━━━┯━━━
   사 업 종 류        │요율│   사 업 종 류              │요율
───────────┼──┼──────────────┼───
    기타의 각종사업   │13  │시설관리 및 사업지원 서비스업 │8
───────────┼──┼──────────────┼───
    금속제련업        │10  │전문·보건·교육·여가관련 서비스│6
                      │    │업                          │
───────────┼──┼──────────────┼───
    선박건조 및 수리업│24  │부동산 및 임대업            │7
━━━━━━━━━━━┷━━┷━━━━━━━━━━━━━━┷━━━"""

STORED = """기타의 각종사업 13 시설관리 및 사업지원 서비스업 8
전문·보건·교육·여가관련 서비스
금속제련업 10 6
업
선박건조 및 수리업 24 부동산 및 임대업 7"""

FIXED = """기타의 각종사업 13 시설관리 및 사업지원 서비스업 8
금속제련업 10 전문·보건·교육·여가관련 서비스업 6
선박건조 및 수리업 24 부동산 및 임대업 7"""


def test_wrapped_cell_row_is_rejoined():
    assert rejoin_wrapped_cells(STORED, LAYOUT) == FIXED


def test_rejoin_is_idempotent_and_keeps_every_character():
    fixed = rejoin_wrapped_cells(STORED, LAYOUT)
    assert rejoin_wrapped_cells(fixed, LAYOUT) == fixed
    assert sorted("".join(fixed.split())) == sorted("".join(STORED.split()))


def test_text_that_differs_from_the_drawing_is_left_alone():
    changed = STORED.replace("금속제련업 10 6", "금속제련업 11 6")
    assert rejoin_wrapped_cells(changed, LAYOUT) == changed
    assert rejoin_wrapped_cells(STORED, "") == STORED


def test_rows_with_two_wrapped_cells_are_not_touched():
    layout = LAYOUT.replace("                      │    │업                          │",
                            "    및 도금업         │    │업                          │")
    assert wrapped_cells(layout) == []


def test_long_or_multi_line_cells_are_not_joined():
    long_tail = LAYOUT.replace("│업                          │", "│업 및 기타 부대 사업        │")
    three_lines = LAYOUT.replace("│    │업                          │", "│    │업                          │\n                      │    │등                          │")
    assert wrapped_cells(long_tail) == [] and wrapped_cells(three_lines) == []


def test_text_blocks_are_rejoined_and_tables_are_left_alone():
    table = {"kind": "table", "cells": [{"row": 0, "column": 0, "text": STORED}]}
    blocks = rejoin_blocks([{"kind": "text", "text": STORED}, table], LAYOUT)
    assert blocks == [{"kind": "text", "text": FIXED}, table]


def test_fix_tool_previews_then_writes_history_row(tmp_path, monkeypatch):
    from scripts.core.lawgokr_annex import Annex
    from scripts.migrations import annex_wrapped_cells as tool

    row = {"_id": 1, "doc_id": "d1", "article_number": "별표-별지", "chunk_id": "adrule:d1:article:별표-별지",
           "title": "요율", "content": STORED,
           "metadata": {"is_annex": True, "is_active": False, "history": True, "source_url": "x?admRulSeq=9",
                        "document_blocks": [{"kind": "text", "text": STORED}]}}

    class Collection:
        def __init__(self):
            self.writes = []

        def find(self, query, projection=None):
            return [row] if query.get("metadata.is_annex") is True else []

        def update_one(self, query, update):
            self.writes.append((query, update))
            return type("Result", (), {"modified_count": 1})()

    annex = Annex.__new__(Annex)
    object.__setattr__(annex, "article_number", "별표-별지")
    object.__setattr__(annex, "layout", LAYOUT)
    kind = tool.KINDS["adrule"]
    monkeypatch.setitem(tool.KINDS, "adrule", type(kind)(**{**kind.__dict__, "annexes": lambda *a, **k: [annex]}))
    collection = Collection()
    db = {"adrule": collection}

    preview = tool.run(db, ["adrule"], fetch=lambda *a: {}, interval=0, out=lambda line: None)
    assert preview["rows"] == 1 and preview["written"] == 0 and not collection.writes

    backup = tmp_path / "backup.jsonl"
    applied = tool.run(db, ["adrule"], apply=True, backup=str(backup), fetch=lambda *a: {}, interval=0,
                       out=lambda line: None)
    assert applied["written"] == 1 and STORED.split("\n")[1] in backup.read_text(encoding="utf-8")
    query, update = collection.writes[0]
    assert query == {"_id": 1, "content": STORED}
    assert update["$set"]["content"] == FIXED
    assert update["$set"]["metadata.document_blocks"] == [{"kind": "text", "text": FIXED}]
    assert update["$set"]["content_hash"] and update["$set"]["source_version_id"]
