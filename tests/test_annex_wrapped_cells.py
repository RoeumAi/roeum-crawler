"""PDF 추출이 흩어 놓은 별표의 칸 안 줄바꿈 잇기."""
from scripts.core.annex_wrapped_cells import rejoin, wrapped_cells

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


def _content(text, layout=LAYOUT):
    return rejoin(text, [], layout)[0]


def _text(value):
    return {"kind": "text", "text": value}


def test_wrapped_cell_row_is_rejoined():
    assert _content(STORED) == FIXED  # 공백까지 그대로
    assert _content(STORED.replace("\n", "\n\n")) == FIXED.replace("\n", "\n\n")


def test_rejoin_is_idempotent_and_keeps_every_character():
    fixed = _content(STORED)
    assert _content(fixed) == fixed
    assert sorted("".join(fixed.split())) == sorted("".join(STORED.split()))


def test_text_that_differs_from_the_drawing_is_left_alone():
    changed = STORED.replace("금속제련업 10 6", "금속제련업 11 6")
    assert _content(changed) == changed
    assert _content(STORED, "") == STORED


def test_second_line_starting_an_item_is_not_a_wrapped_tail():
    for first, second in (("1. 기본 수당", "2. 가산"), ("가. 기본", "나.가산"), ("수당 지급", "- 가산"), ("수당 지급", "(가산)")):
        layout = LAYOUT.replace("전문·보건·교육·여가관련 서비스│6", f"{first}                       │6").replace(
            "│업                          │", f"│{second}                      │")
        assert wrapped_cells(layout) == []


def test_row_without_spacing_evidence_is_left_alone():
    # "도매 및 / 소매업" 은 낱말 사이에서 줄이 나뉜다. 붙일지 띄울지 글에 근거가 없으면 붙이지 않는다.
    layout = LAYOUT.replace("전문·보건·교육·여가관련 서비스│6", "도매 및                       │6").replace(
        "│업                          │", "│소매업                      │")
    stored = "도매 및\n금속제련업 10 6\n소매업"
    assert _content(stored, layout) == stored
    # 같은 글에 띄어 쓴 근거가 있으면 띄어서 잇는다
    evidence = stored + "\n도매 및 소매업 안내"
    assert _content(evidence, layout) == "금속제련업 10 도매 및 소매업 6\n도매 및 소매업 안내"


def test_rows_with_two_wrapped_cells_are_not_touched():
    layout = LAYOUT.replace("                      │    │업                          │",
                            "    및 도금업         │    │업                          │")
    assert wrapped_cells(layout) == []


def test_long_or_multi_line_cells_are_not_joined():
    long_tail = LAYOUT.replace("│업                          │", "│업 및 기타 부대 사업        │")
    three_lines = LAYOUT.replace("│    │업                          │", "│    │업                          │\n                      │    │등                          │")
    assert wrapped_cells(long_tail) == [] and wrapped_cells(three_lines) == []


def test_content_and_blocks_change_together_across_split_blocks():
    lines = STORED.split("\n")
    table = {"kind": "table", "cells": [{"row": 0, "column": 0, "text": STORED}]}
    split = [_text(lines[0]), _text(lines[1]), _text(lines[2] + "\n" + lines[3]), _text(lines[4]), table]
    content, blocks = rejoin(STORED, split, LAYOUT)
    assert content == FIXED
    fixed = FIXED.split("\n")
    assert blocks == [_text(fixed[0]), _text(fixed[1]), _text(fixed[2]), table]


def test_blocks_are_compared_after_the_same_cleanup():
    content, blocks = rejoin(STORED, [_text(STORED.replace("\n", "<br>"))], LAYOUT)
    assert content == FIXED and blocks == [_text(FIXED.replace("\n", "<br>"))]


def test_only_matched_block_lines_are_rewritten():
    other = "| 가<br>나 | 다 |"
    content, blocks = rejoin(STORED, [_text(f"{other}\n{STORED}\n끝<br>줄")], LAYOUT)
    assert content == FIXED and blocks == [_text(f"{other}\n{FIXED}\n끝<br>줄")]
    # 맞은 조각과 같은 원문 줄의 다른 글과 `<br>` 는 그대로다
    assert rejoin(STORED, [_text("앞<br/>" + STORED)], LAYOUT) == (FIXED, [_text("앞<br/>" + FIXED)])


def test_merged_blocks_keep_source_pages():
    rows = STORED.split("\n")
    split = [{**_text("\n".join(rows[:2])), "source_pages": [1]},
             {**_text("\n".join(rows[2:])), "source_pages": [2], "role": "heading"}]
    _, blocks = rejoin(STORED, split, LAYOUT)
    assert blocks[0]["source_pages"] == [1, 2]
    assert [b["source_pages"] for b in blocks[1:]] in ([], [[2]])


def test_nothing_changes_when_blocks_do_not_match():
    lines = STORED.split("\n")
    table = {"kind": "table", "cells": [{"row": 0, "column": 0, "text": "x"}]}
    for blocks in ([_text(lines[1]), table, _text("\n".join(lines[2:4]))], [table], [_text("다른 글")]):
        assert rejoin(STORED, blocks, LAYOUT) == (STORED, blocks)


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
