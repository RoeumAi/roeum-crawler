"""법령 API 선 그림 표 파서·깨진 표 판정·복원 조건. 고정 자료는 법령 API `별표내용`을 일부 자른 것이다."""
from pathlib import Path
from unittest.mock import Mock

import pytest

from scripts.core import annex_box_table as box
from scripts.core import lawgokr_annex
from scripts.core.run_report import start_run_report
from scripts.utils.document_blocks import blocks_markdown
from scripts.utils.document_extraction import usable_document

FIXTURES = Path(__file__).parent / "fixtures" / "annex"
LSA7 = (FIXTURES / "lsa_annex7_excerpt.txt").read_text(encoding="utf-8")
OSH35 = (FIXTURES / "osh_annex35_excerpt.txt").read_text(encoding="utf-8")


def table_rows(layout_text):
    """첫 표를 [[칸 글(합친 칸은 첫 자리에만)]] 로."""
    cells = next(b for b in box.layout_blocks(layout_text) if b["kind"] == "table")["cells"]
    rows = max(c["row"] + c["row_span"] for c in cells)
    columns = max(c["column"] + c["column_span"] for c in cells)
    grid = [[""] * columns for _ in range(rows)]
    for cell in cells:
        grid[cell["row"]][cell["column"]] = cell["text"]
    return grid, cells


def row_starting(grid, prefix, column=0):
    return next(row for row in grid if row[column].startswith(prefix))


# 줄 폭이 어긋나 칸으로 읽을 수 없는 선 그림(글은 LSA7 전체)
UNREADABLE = LSA7.replace("│", "│ ", 1)


class TestCharWidth:
    @pytest.mark.parametrize("char, width", [
        ("a", 1), (" ", 1), ("가", 2), ("（", 2),                    # ASCII · W · F
        ("│", 2), ("─", 2), ("·", 2), ("○", 2), ("①", 2), ("※", 2),  # 모호 폭(A) — 원본 선 그림은 2칸이다
        ("¢", 1), ("¥", 1), ("ｱ", 1),                                # 좁은 글자(Na·H)
    ])
    def test_width_follows_east_asian_width(self, char, width):
        assert box.char_width(char) == width


class TestBoxTable:
    def test_header_cells_keep_spans(self):
        grid, cells = table_rows(LSA7)
        header = {(c["row"], c["column"]): (c["row_span"], c["column_span"], c["text"]) for c in cells if c["row"] < 2}
        assert header[(0, 0)] == (2, 1, "위반행위")
        assert header[(0, 2)] == (1, 3, "과태료 금액(단위: 만원)")
        assert grid[1][2:] == ["1차위반", "2차위반", "3차 이상 위반"]

    @pytest.mark.parametrize("prefix, amounts", [
        ("1) 보고 또는 출석을", ["50", "100", "200"]),
        ("2) 거짓된 보고를", ["300", "300", "300"]),
        ("나. 법 제14조에", ["30", "50", "100"]),
        ("1) 사용자가 한 사람에게", ["500", "1000", "1000"]),
        ("3) 사용자의 친족인", ["200", "500", "1000"]),
    ])
    def test_penalty_amounts_stay_with_their_item(self, prefix, amounts):
        grid, _ = table_rows(LSA7)
        assert row_starting(grid, prefix)[2:] == amounts

    def test_item_without_amount_keeps_empty_cells_and_basis(self):
        grid, _ = table_rows(LSA7)
        parent = row_starting(grid, "가. 법 제13조")
        assert parent[1].replace(" ", "") == "법제116조제2항제1호"
        assert parent[2:] == ["", "", ""]

    def test_sub_items_in_a_detail_column_split_only_that_side(self):
        grid, cells = table_rows(OSH35)
        parent = next(c for c in cells if c["text"].startswith("마. 법 제17조"))
        assert parent["row_span"] == 6  # 위반행위 칸은 합친 채로 둔다
        details = {row[2][:2]: row[3:] for row in grid[parent["row"]:parent["row"] + 6]}
        assert details == {"1)": ["500"] * 3, "2)": ["300", "400", "500"], "3)": ["500"] * 3,
                           "4)": ["300", "400", "500"], "5)": ["500"] * 3, "6)": ["300", "400", "500"]}

    def test_no_character_is_lost_and_no_number_is_glued(self):
        for text in (LSA7, OSH35):
            blocks = box.layout_blocks(text)
            assert not box.lost_characters(text, blocks)
            assert not box.invented_numbers(text, blocks)

    def test_wrapped_word_uses_reference_spacing(self):
        assert box.joint("출석을 하지 않은 경", "우", 1, "그런 경우에는 경우") == ""
        assert box.joint("요구가 있는", "경우에", 2, "있는 경우 있는 경우") == " "
        assert box.joint("91-08-7,", "584-84-9", 8, "") == " "
        assert box.joint("1,", "000만원", 3, "") == ""

    def test_code_table_is_one_row_per_line(self):
        grid, _ = table_rows("┌───┬────┐\n│코드  │직종    │\n├───┼────┤\n"
                             "│111   │임원    │\n│112   │관리자  │\n│      │(소계)  │\n└───┴────┘")
        assert [row[0] for row in grid[1:]] == ["111", "112"]
        assert grid[2][1].replace(" ", "") == "관리자(소계)"

    def test_amounts_that_cannot_be_separated_are_refused(self):
        text = ("┌────┬───┐\n│행위    │금액  │\n├────┼───┤\n"
                "│어떤    │100   │\n│행위    │200   │\n└────┴───┘")
        with pytest.raises(box.BoxTableError, match="겹침"):
            box.layout_blocks(text)

    def test_misaligned_drawing_is_refused(self):
        with pytest.raises(box.BoxTableError):
            box.layout_blocks("┌───┬───┐\n│접수  │?│결재│\n└───┴───┘")

    def test_unclosed_table_is_refused(self):
        with pytest.raises(box.BoxTableError):
            box.layout_blocks("┌───┐\n│가    │")


def cell(row, column, text, row_span=1, column_span=1):
    return {"row": row, "column": column, "row_span": row_span, "column_span": column_span, "text": text}


HEADER_ONLY = {"kind": "table", "source_pages": [2], "cells": [
    cell(0, 0, "위반행위", 2), cell(0, 1, "근거 법조문", 2), cell(0, 2, "과태료 금액(단위: 만원)", 1, 3),
    cell(1, 2, "1차 위반"), cell(1, 3, "2차 위반"), cell(1, 4, "3차 이상 위반")]}


def paragraph(text):
    return {"kind": "text", "text": text, "role": "paragraph", "source_pages": [2]}


def broken_pdf():
    """PDF 추출이 머리글만 표로 만들고 본문 칸을 섞은 모양."""
    blocks = [HEADER_ONLY,
              paragraph("가. 법 제13조에 따른 요구가 있는 법 제116조 경우에 1) 보고 50 100 200 2) 거짓 300 300 300"),
              paragraph("나. 법 제14조에 따른 게시 법 제116조 30 50 100 타. 500 1000 1000 300 200 500")]
    numbers = " ".join(sorted(box.numbers_of(LSA7).elements()))
    return blocks_markdown(blocks), blocks


class TestBrokenDetection:
    def test_header_only_table_followed_by_paragraphs_is_broken(self):
        assert box.is_broken_table(broken_pdf()[1], box.layout_blocks(LSA7))

    def test_complete_table_is_not_broken(self):
        layout = box.layout_blocks(LSA7)
        assert not box.is_broken_table(layout, layout)

    def test_header_only_table_without_following_paragraphs_is_not_broken(self):
        assert not box.is_broken_table([HEADER_ONLY, paragraph("비고")], box.layout_blocks(LSA7))

    def test_header_only_table_is_fine_when_other_tables_hold_the_content(self):
        layout = box.layout_blocks(LSA7)
        blocks = [HEADER_ONLY, paragraph("가"), paragraph("나"), *[b for b in layout if b["kind"] == "table"]]
        assert not box.is_broken_table(blocks, layout)


class TestRestore:
    def test_broken_table_is_restored_from_layout(self):
        content, blocks = broken_pdf()
        result = box.restore_broken_table(content, blocks, LSA7)
        assert result.status == box.RESTORED, result.reason
        assert "| 1) 보고 또는 출석을 하지 않은 경우 |  | 50 | 100 | 200 |" in result.content
        assert any(b["kind"] == "table" and len(b["cells"]) > 20 for b in result.blocks)

    def test_good_pdf_table_is_left_alone(self):
        layout = box.layout_blocks(LSA7)
        assert box.restore_broken_table(blocks_markdown(layout), layout, LSA7).status == box.NOT_BROKEN

    def test_no_drawing_is_not_broken(self):
        assert box.restore_broken_table("본문", broken_pdf()[1], "표 없는 글").status == box.NOT_BROKEN

    def test_unreadable_drawing_with_suspicious_blocks_is_held(self):
        content, blocks = broken_pdf()
        assert box.restore_broken_table(content, blocks, UNREADABLE).status == box.HELD

    @pytest.mark.parametrize("layout", [UNREADABLE, "┌────┐\n│접수│\n└────┘"])
    def test_unreadable_drawing_is_not_held_when_the_pdf_table_has_the_text(self, layout):
        """머리글 표 뒤에 문단이 있어도 PDF 표가 선 그림 글자를 담고 있으면 깨진 것이 아니다(보류 수에 넣지 않는다)."""
        text = box.squeeze(layout)
        full = {"kind": "table", "source_pages": [], "cells": [
            {"row": 0, "column": 0, "row_span": 1, "column_span": 1, "text": text}]}
        blocks = [full, paragraph("설명 하나"), paragraph("설명 둘")]
        assert box.restore_broken_table("본문", blocks, layout).status == box.NOT_BROKEN

    def test_good_pdf_table_does_not_even_parse_the_drawing(self, monkeypatch):
        layout = box.layout_blocks(LSA7)
        monkeypatch.setattr(box, "layout_blocks", lambda *a: pytest.fail("깨지지 않은 표는 파싱하지 않는다"))
        assert box.restore_broken_table(blocks_markdown(layout), layout, LSA7).status == box.NOT_BROKEN
        assert box.restore_broken_table("본문", [], "┌────┐\n└────┘").status == box.NOT_BROKEN

    def test_drawing_without_cells_does_not_raise(self):
        """칸이 하나도 안 나오는 선 그림(max() of empty) — 되살릴 글이 없으니 깨진 표로 세지 않는다."""
        content, blocks = broken_pdf()
        assert box.restore_broken_table(content, blocks, "┌────┐\n└────┘").status == box.NOT_BROKEN

    @pytest.mark.parametrize("error", [ValueError("empty"), IndexError("range"), KeyError("row")])
    def test_unexpected_parser_error_is_held_and_logged(self, monkeypatch, caplog, error):
        content, blocks = broken_pdf()
        monkeypatch.setattr(box, "layout_blocks", Mock(side_effect=error))
        result = box.restore_broken_table(content, blocks, LSA7)
        assert result.status == box.HELD and type(error).__name__ in result.reason
        assert any(record.exc_info for record in caplog.records)

    def test_parser_error_does_not_fail_annex_collection(self, monkeypatch):
        content, blocks = broken_pdf()
        monkeypatch.setattr(box, "layout_blocks", Mock(side_effect=IndexError("range")))
        monkeypatch.setattr(lawgokr_annex.requests, "get",
                            lambda *a, **k: Mock(content=b"%PDF", raise_for_status=Mock()))
        report = start_run_report("law")
        record = {"법령": {"별표": {"별표단위": [{"별표번호": "0007", "별표구분": "별표", "별표제목": "과태료",
                                            "별표서식PDF파일링크": "/a.pdf", "별표내용": LSA7}]}}}
        extracted = {"is_success": True, "extraction_status": "complete", "full_text": content,
                     "structured_text": content, "document_blocks": blocks}
        articles, failures = lawgokr_annex.collect_annex_articles(
            "law", record, Mock(), extract=lambda data, name: extracted)
        assert failures == 0 and articles[0]["content"] == usable_document(extracted)["structured_text"].strip()
        assert articles[0]["annex"]["document_blocks"] == blocks
        assert report.annex_counts["table_held"] == 1

    def test_image_description_is_not_thrown_away(self):
        content, blocks = broken_pdf()
        image = {"kind": "image", "text": "그림", "source_pages": [3]}
        assert box.restore_broken_table(content, [*blocks, image], LSA7).status == box.HELD

    def test_much_shorter_layout_is_held(self):
        content, blocks = broken_pdf()
        result = box.restore_broken_table(content + "이유 " * 3000, blocks, LSA7)
        assert (result.status, "복원본에 없음" in result.reason) == (box.HELD, True)


NOTE = "비고: 위 표의 금액은 사업장 규모에 따라 달리 정할 수 있다."


def with_text_after_table(text):
    content, blocks = broken_pdf()
    return content + "\n\n" + text, [*blocks, paragraph(text)]


class TestTextOutsideTheTable:
    def test_note_after_the_table_stays_when_the_drawing_has_it(self):
        content, blocks = with_text_after_table(NOTE)
        result = box.restore_broken_table(content, blocks, LSA7 + "\n\n" + NOTE + "\n")
        assert result.status == box.RESTORED, result.reason
        assert result.content.endswith(NOTE) and result.blocks[-1]["text"] == NOTE

    @pytest.mark.parametrize("lost", [
        NOTE,
        "주) C : 유해ㆍ위험물질별 규정량과 비교하여 하루 동안 취급할 수 있는 최대치",
        "■ 시험법 시행령 [별표 99] <개정 2030. 1. 1.>",
        "law00534820250620_000200E.hwp 2023. 6. 19 오후 5:35 3쪽 중 3쪽",
    ])
    def test_pdf_text_missing_from_the_drawing_holds_the_restore(self, lost):
        content, blocks = with_text_after_table(lost)
        result = box.restore_broken_table(content, blocks, LSA7)
        assert (result.status, result.content) == (box.HELD, "") and "복원본에 없음" in result.reason

    def test_pdf_block_that_is_not_in_the_content_also_counts(self):
        content, blocks = broken_pdf()
        assert box.restore_broken_table(content, [*blocks, paragraph(NOTE)], LSA7).status == box.HELD

    def test_one_missing_character_is_enough(self):
        content, blocks = broken_pdf()
        assert box.restore_broken_table(content + "뷁", blocks, LSA7).status == box.HELD

    def test_header_repeated_on_the_next_page_is_not_lost_text(self):
        header = "| 위반행위 | 근거 법조문 | 1차 | 2차 | 3차 |\n|---|---|---|---|---|"
        content, blocks = with_text_after_table(header)
        result = box.restore_broken_table(content, blocks, LSA7)
        assert result.status == box.RESTORED, result.reason

    def test_a_header_like_row_with_other_text_is_not_ignored(self):
        row = "| 근거 법조문 | 뷁 서식 |\n|---|---|"
        content, blocks = with_text_after_table(row)
        assert box.restore_broken_table(content, blocks, LSA7).status == box.HELD

    def test_middle_dot_variants_are_the_same_character_but_a_question_mark_is_not(self):
        assert not box.dropped_pdf_text("가ᆞ나·다․라", [], [paragraph("가ㆍ나ㆍ다ㆍ라")])
        assert box.dropped_pdf_text("제16조ㆍ제19조", [], [paragraph("제16조?제19조")]) == {"ㆍ": 1}

    def test_head_line_that_the_drawing_puts_last_moves_to_the_front(self):
        head = "■ 시험법 시행령 [별표 7] <개정 2030. 1. 1.>"
        content, blocks = broken_pdf()
        layout = "\n".join(line for line in LSA7.splitlines() if not line.startswith("■"))
        pdf_head = {**paragraph(head), "role": "heading"}
        result = box.restore_broken_table(head + "\n\n" + content, [pdf_head, *blocks], layout + "\n\n" + head)
        assert result.status == box.RESTORED, result.reason
        assert result.content.startswith(head) and result.content.count(head) == 1
