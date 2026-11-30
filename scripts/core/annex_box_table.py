"""법령 API `별표내용`의 선 그림 표(┌│┼)를 document_blocks 의 칸 구조로 바꾼다. 모두 순수 함수다.

PDF 추출은 과태료 부과기준처럼 가로선이 없는 긴 표를 머리글만 표로 만들고 본문은 칸이 섞인 문단으로 푼다
(근로기준법 시행령 별표7, 산업안전보건법 시행령 별표35). API 의 선 그림은 칸 경계가 글자 위치로 남아 있어
열을 정확히 나눌 수 있다. 선 그림이 어긋난 곳(깨진 글자가 섞인 흐름도 등)은 BoxTableError 로 포기한다.

폭 규칙: unicodedata.east_asian_width 가 W·F·A 이면 2칸, 그 밖은 1칸. 원본 선 그림은 모호 폭(A: 선 문자·`·`·`○`·`①`·`※`)을
2칸으로 그린다(2026-12-01 선 그림 표 별표 698개 대조: A 를 1칸으로 하면 읽던 432개 중 402개를 못 읽는다).
(restore_broken_table 만 예상 밖 오류를 로그에 남긴다.)
"""
import logging
import re
import unicodedata
from collections import Counter
from dataclasses import dataclass
from typing import Optional

from scripts.utils.document_blocks import blocks_markdown

logger = logging.getLogger(__name__)

BOX_FIRST, BOX_LAST = "─", "╿"
HORIZONTAL = set("─━┄┅┈┉╌╍═")
TOP_LEFT = "┌┏┎┍"
BOTTOM_LEFT = "└┗┖┕"

HANGUL_ORDER = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허고노도로모보소오조초코토포호구누두루무부수우주추쿠투푸후"
CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳"
# 금액·기간처럼 값 하나만 있는 줄. 한 칸에 이런 줄이 둘 이상 겹치면 행을 잘못 합친 것이다.
VALUE_LINE = re.compile(r"\d[\d,]*(?:\s*(?:만원|원|%))?")
# 가지 항목(가의2., 3의2.) — 바로 앞 본 항목 뒤에서만 인정한다.
_BRANCH = re.compile(rf"([{HANGUL_ORDER}]|\d{{1,2}})의\d{{1,2}}([.)])(?=\s|$)")
# (이름, 정규식, 순서값) — 순서값은 같은 단계의 앞 항목 다음인지 확인하는 데 쓴다.
_MARKERS = (
    ("hangul_dot", re.compile(rf"([{HANGUL_ORDER}])\.(?=\s|$)"), lambda t: HANGUL_ORDER.index(t) + 1),
    ("number_paren", re.compile(r"(\d{1,2})\)(?=\s|$)"), int),
    ("hangul_paren", re.compile(rf"([{HANGUL_ORDER}])\)(?=\s|$)"), lambda t: HANGUL_ORDER.index(t) + 1),
    ("paren_number", re.compile(r"\((\d{1,2})\)(?=\s|$)"), int),
    ("paren_hangul", re.compile(rf"\(([{HANGUL_ORDER}])\)(?=\s|$)"), lambda t: HANGUL_ORDER.index(t) + 1),
    ("circled", re.compile(rf"([{CIRCLED}])"), lambda t: CIRCLED.index(t) + 1),
    ("number_dot", re.compile(r"(\d{1,2})\.(?=\s)(?!\s*\d)"), int),
)


class BoxTableError(ValueError):
    """선 그림이 어긋나 칸을 확정할 수 없다."""


def char_width(char: str) -> int:
    return 2 if unicodedata.east_asian_width(char) in ("W", "F", "A") else 1


def is_box(char: str) -> bool:
    return BOX_FIRST <= char <= BOX_LAST


def marker_of(text: str) -> Optional[tuple]:
    """글 앞머리의 항목 번호 (단계, 순서). 가지 항목(가의2.)은 단계 이름 앞에 "branch:" 를 붙인다. 없으면 None."""
    stripped = text.lstrip()
    branch = _BRANCH.match(stripped)
    if branch:
        base, mark = branch.group(1), branch.group(2)
        if base.isdigit():
            return "branch:" + ("number_dot" if mark == "." else "number_paren"), int(base)
        return "branch:" + ("hangul_dot" if mark == "." else "hangul_paren"), HANGUL_ORDER.index(base) + 1
    for name, pattern, order in _MARKERS:
        match = pattern.match(stripped)
        if match:
            return name, order(match.group(1))
    return None


class _Sequence:
    """항목 번호가 순서에 맞는지 본다. 줄바꿈된 문장이 우연히 '다. '로 시작하는 것을 항목으로 읽지 않기 위함."""

    def __init__(self):
        self.last: dict = {}

    def accept(self, text: str) -> bool:
        marker = marker_of(text)
        if not marker:
            return False
        level, order = marker
        if level.startswith("branch:"):
            return self.last.get(level[len("branch:"):]) == order
        if order == 1 or order == self.last.get(level, -9) + 1:
            self.last[level] = order
            return True
        return False


# ---------------------------------------------------------------------------
# 줄바꿈 잇기
# ---------------------------------------------------------------------------

def spacing_corpus(*texts: str) -> str:
    """줄 끝에서 잘린 낱말을 붙일지 띄울지 판단할 때 보는 글(조문 본문 + 별표의 줄 안쪽 글)."""
    return "\n".join(re.sub(r"[ \t]+", " ", line.strip()) for text in texts for line in str(text or "").splitlines())


def joint(left: str, right: str, pad: int, corpus: str) -> str:
    """앞줄 끝(left)과 다음 줄 처음(right) 사이에 넣을 것: "" 또는 " ".

    원문은 낱말 중간에서도 줄을 바꾼다. 같은 글에서 두 글자씩 붙여 쓴 횟수와 띄어 쓴 횟수를 비교하고,
    판단할 수 없으면 앞줄의 남은 칸(pad)을 본다 — 남은 칸이 1칸 이하면 낱말 중간에서 잘린 것으로 본다.
    """
    if not left or not right:
        return ""
    tail, head = left.split()[-1], right.split()[0]
    if tail.endswith(",") and head[:1].isdigit():
        # 천 단위 쉼표(1, + 000)만 붙이고 목록의 쉼표(91-08-7, + 584-84-9)는 띄운다.
        return "" if re.fullmatch(r"\d[\d,]*,", tail) and re.match(r"\d{3}(?!\d)", head) else " "
    for size in (3, 2, 1):
        a, b = tail[-size:], head[:size]
        joined, spaced = corpus.count(a + b), corpus.count(f"{a} {b}")
        # 한 글자씩의 비교는 약한 근거라 한쪽이 확실히 많을 때만 쓴다. 숫자로 시작하면(제2조의2) 쓰지 않는다.
        if joined != spaced and (size > 1 or (not head[:1].isdigit() and min(joined, spaced) * 3 < max(joined, spaced))):
            return "" if joined > spaced else " "
    return "" if pad <= 1 else " "


def join_lines(lines: list, corpus: str) -> str:
    """[(글, 남은 칸)] 을 한 덩어리로 잇는다. 항목 번호로 시작하는 줄은 줄바꿈을 남긴다."""
    result, previous_pad, sequence = "", 0, _Sequence()
    for text, pad in lines:
        piece = text.strip()
        if not piece:
            continue
        piece = re.sub(r"[ \t]+", " ", piece)
        if not result:
            sequence.accept(piece)
            result = piece
        elif sequence.accept(piece) or (VALUE_LINE.fullmatch(piece) and VALUE_LINE.fullmatch(result.split("\n")[-1])):
            result += "\n" + piece
        else:
            result += joint(result, piece, previous_pad, corpus) + piece
        previous_pad = pad
    return result


# ---------------------------------------------------------------------------
# 표 하나
# ---------------------------------------------------------------------------

def _scan(line: str):
    """[(시작 위치, 글자)] 와 줄 폭."""
    position, cells = 0, []
    for char in line:
        cells.append((position, char))
        position += char_width(char)
    return cells, position


def _segments(cells: list, boundaries: list) -> list:
    """한 줄을 세로선에서 나눈다 → [(첫 열, 끝 열(포함), 글, 폭)]."""
    index = {position: i for i, position in enumerate(boundaries)}
    separators = [(i, index[pos]) for i, (pos, char) in enumerate(cells)
                  if is_box(char) and char not in HORIZONTAL]
    result = []
    for (start, left), (end, right) in zip(separators, separators[1:]):
        body = "".join(char for _, char in cells[start + 1:end])
        width = cells[end][0] - cells[start][0] - char_width(cells[start][1])
        result.append((left, right - 1, body, width))
    return result


class _Groups:
    def __init__(self):
        self.parent: dict = {}

    def find(self, key):
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def union(self, a, b):
        self.parent[self.find(a)] = self.find(b)


def _grid(lines: list):
    """선 그림 줄들 → (칸 목록, 열 수). 칸: {"bands": (처음, 끝), "cols": (처음, 끝), "lines": [(줄번호, 띠, 글, 남은 칸)]}."""
    lines = [line.strip() for line in lines]
    scanned = [_scan(line) for line in lines]
    if len({width for _, width in scanned}) != 1:
        raise BoxTableError("줄 폭이 서로 다름")
    boundaries = sorted({pos for cells, _ in scanned for pos, char in cells
                         if is_box(char) and char not in HORIZONTAL})
    columns = len(boundaries) - 1
    if columns < 1:
        raise BoxTableError("열이 없음")

    groups, pieces = _Groups(), []
    band = 0
    seen_content: set = set()
    for number, (cells, _) in enumerate(scanned[1:-1], 1):
        if not cells or not is_box(cells[0][1]) or not is_box(cells[-1][1]):
            raise BoxTableError("줄이 세로선으로 닫히지 않음")
        segments = _segments(cells, boundaries)
        covered = [k for left, right, _, _ in segments for k in range(left, right + 1)]
        if covered != list(range(columns)):
            raise BoxTableError("세로선이 바깥 테두리와 어긋남")
        ruled = {k for left, right, body, _ in segments if body and set(body) <= HORIZONTAL
                 for k in range(left, right + 1)}
        if ruled:
            open_columns = set(range(columns)) - ruled
            for left, right, body, width in segments:
                if left in ruled:
                    continue
                if set(body) & HORIZONTAL:
                    raise BoxTableError("가로선과 글이 한 칸에 섞임")
                for k in range(left, right):
                    groups.union((band, k), (band, k + 1))
                pieces.append((number, band, left, right, body, width))
            for k in range(columns):
                groups.find((band, k))
            for k in open_columns:
                groups.union((band, k), (band + 1, k))
            band += 1
            continue
        for left, right, body, width in segments:
            for k in range(left, right):
                groups.union((band, k), (band, k + 1))
            for k in range(left, right + 1):
                groups.find((band, k))
            pieces.append((number, band, left, right, body, width))
        seen_content.add(band)
    if band not in seen_content:
        raise BoxTableError("마지막 칸에 글줄이 없음")

    # 줄마다 나뉘는 모양이 같아야 한다: 한 띠 안에서 어떤 줄에는 있고 다른 줄에는 없는 세로선은 인정하지 않는다.
    for number, piece_band, left, right, _, _ in pieces:
        for k in (left - 1, right):
            if 0 <= k < columns - 1 and groups.find((piece_band, k)) == groups.find((piece_band, k + 1)):
                raise BoxTableError("한 칸 안에서 세로선이 줄마다 다름")

    members: dict = {}
    for key in list(groups.parent):
        members.setdefault(groups.find(key), []).append(key)
    cells = []
    for root, keys in members.items():
        bands, cols = [b for b, _ in keys], [k for _, k in keys]
        box = (max(bands) - min(bands) + 1) * (max(cols) - min(cols) + 1)
        if box != len(set(keys)):
            raise BoxTableError("칸이 직사각형이 아님")
        own = [(number, piece_band, body.strip(), width - sum(map(char_width, body.rstrip())))
               for number, piece_band, left, _, body, width in pieces if groups.find((piece_band, left)) == root]
        cells.append({"bands": (min(bands), max(bands)), "cols": (min(cols), max(cols)), "lines": sorted(own)})
    return sorted(cells, key=lambda c: (c["bands"][0], c["cols"][0])), columns


def _starts(cell: dict) -> list:
    """칸에서 순서에 맞는 항목 번호로 시작하는 줄 번호."""
    sequence = _Sequence()
    return [number for number, _, text, _ in cell["lines"] if sequence.accept(text)]


def _split_points(confined: list) -> list:
    """가로선 없이 이어지는 띠에서 새 항목이 시작하는 줄 번호(1단계).

    기준은 가장 왼쪽 칸이다. 순서에 맞는 항목 번호로 시작하는 줄, 또는 모든 칸이 빈 줄 다음에
    기준 칸이 다시 시작하는 줄에서 나눈다.
    """
    driver = confined[0]
    # 코드표·계수표처럼 기준 칸이 값만 있는 줄들이면 한 줄이 한 행이다.
    own = [(number, text) for number, _, text, _ in driver["lines"] if text]
    if len(own) >= 2 and all(VALUE_LINE.fullmatch(text) for _, text in own):
        return [number for number, _ in own[1:]]
    filled = {number for cell in confined for number, _, text, _ in cell["lines"] if text}
    sequence, points, previous, started = _Sequence(), [], None, False
    for number, _, text, _ in driver["lines"]:
        if text:
            accepted = sequence.accept(text)
            blank_before = previous is not None and previous not in filled
            if started and (accepted or blank_before):
                points.append(number)
            started = True
        previous = number
    return points


def _sub_split(confined: list, low: int, high: int) -> tuple:
    """1단계 행(줄 번호 low 이상 high 미만) 안의 하위 항목(2단계) → (나눌 첫 열, 하위 행이 시작하는 줄 번호).

    위반행위·근거 칸은 합쳐 두고 옆 칸(세부내용)에서만 1) 2) 로 나뉘어 금액이 따로 붙는 표가 있다
    (산업안전보건법 시행령 별표35). 항목 번호가 둘 이상인 가장 왼쪽 칸부터 오른쪽만 나누고 왼쪽은 합친 칸으로 둔다.
    """
    for cell in confined[1:]:
        starts = [number for number in _starts(cell) if low <= number < high]
        if len(starts) >= 2:
            return cell["cols"][0], starts[1:]
    return None, []


def parse_box_table(lines: list, corpus: str = "") -> list:
    """선 그림 표 → document_blocks 칸 목록 [{row, column, row_span, column_span, text}]."""
    grid, columns = _grid(lines)
    bands = max(c["bands"][1] for c in grid) + 1
    # 띠마다 1단계 행 목록 [(시작 줄, 끝 줄, 하위 첫 열, [하위 시작 줄])]
    plan: list = []
    for band in range(bands):
        confined = [c for c in grid if c["bands"] == (band, band)]
        splittable = len(confined) >= 2 and columns >= 2
        points = _split_points(confined) if splittable else []
        edges = [0, *points, len(lines)]
        rows = []
        for low, high in zip(edges, edges[1:]):
            column, subs = _sub_split(confined, low, high) if splittable else (None, [])
            rows.append((low, high, column, subs))
        plan.append(rows)
    offsets, total = [], 0
    for rows in plan:
        offsets.append(total)
        total += sum(len(subs) + 1 for *_, subs in rows)

    result = []

    def emit(row: int, row_span: int, cell: dict, picked: list) -> None:
        values = [text for text, _ in picked if text]
        # 칸의 모든 줄이 값이면 여러 행의 금액이 합쳐진 것이다. 좁은 칸에서 줄바꿈된 문장 속 숫자는 해당하지 않는다.
        if len(values) > 1 and all(VALUE_LINE.fullmatch(text) for text in values):
            raise BoxTableError("값이 두 개 이상 한 칸에 겹침(행을 나누지 못함)")
        result.append({"row": row, "column": cell["cols"][0], "row_span": row_span,
                       "column_span": cell["cols"][1] - cell["cols"][0] + 1, "text": join_lines(picked, corpus)})

    for cell in grid:
        first, last = cell["bands"]
        if first != last:
            height = offsets[last] + sum(len(subs) + 1 for *_, subs in plan[last]) - offsets[first]
            emit(offsets[first], height, cell, [(text, pad) for _, _, text, pad in cell["lines"]])
            continue
        row = offsets[first]
        for low, high, column, subs in plan[first]:
            own = [(number, text, pad) for number, _, text, pad in cell["lines"] if low <= number < high]
            height = len(subs) + 1
            if column is None or cell["cols"][0] < column:
                emit(row, height, cell, [(text, pad) for _, text, pad in own])
            else:
                edges = [low, *subs, high]
                for index, (a, b) in enumerate(zip(edges, edges[1:])):
                    emit(row + index, 1, cell, [(text, pad) for number, text, pad in own if a <= number < b])
            row += height
    return sorted(result, key=lambda c: (c["row"], c["column"]))


# ---------------------------------------------------------------------------
# 별표 글 전체
# ---------------------------------------------------------------------------

def split_layout(text: str) -> list:
    """별표 글을 [("text", [줄]), ("table", [줄])] 로 나눈다. 닫히지 않은 표는 BoxTableError."""
    segments, current, table = [], [], None
    for line in str(text or "").splitlines():
        stripped = line.strip()
        if table is None:
            if stripped[:1] and stripped[0] in TOP_LEFT:
                if current:
                    segments.append(("text", current))
                    current = []
                table = [line]
            else:
                current.append(line)
            continue
        table.append(line)
        if stripped[:1] and stripped[0] in BOTTOM_LEFT:
            segments.append(("table", table))
            table = None
    if table is not None:
        raise BoxTableError("닫히지 않은 표")
    if current:
        segments.append(("text", current))
    return segments


def _paragraphs(lines: list, corpus: str) -> list:
    """표 밖의 글 → 문단 블록. 빈 줄·항목 번호·들여쓰기(3칸 이상)에서 새 문단, 그 밖은 앞 문단에 잇는다."""
    groups: list = []
    open_paragraph = False
    for raw in lines:
        stripped = raw.strip()
        if not stripped:
            open_paragraph = False
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        starts_new = (not open_paragraph or marker_of(stripped) is not None or indent >= 3
                      or stripped.startswith(("■", "※", "[", "<")))
        width = sum(map(char_width, raw.rstrip()))
        if starts_new:
            groups.append([(stripped, width)])
        else:
            groups[-1].append((stripped, width))
        open_paragraph = True
    longest = max((width for group in groups for _, width in group), default=0)
    blocks = []
    for group in groups:
        text = ""
        previous_width = 0
        for piece, width in group:
            piece = re.sub(r"[ \t]+", " ", piece)
            text = piece if not text else text + joint(text, piece, longest - previous_width, corpus) + piece
            previous_width = width
        marker = marker_of(text)
        if text.startswith("■") or (marker and marker[0] == "number_dot" and len(text) <= 20):
            role = "heading"
        else:
            role = "list_item" if marker else "paragraph"
        blocks.append({"kind": "text", "text": text, "role": role, "source_pages": []})
    return blocks


def layout_blocks(layout_text: str, reference_text: str = "") -> list:
    """API `별표내용` 전체를 document_blocks 로 바꾼다. 표 하나라도 확정할 수 없으면 BoxTableError.

    reference_text: 낱말 띄어쓰기를 판단할 때 함께 보는 글(같은 법령의 조문 등).
    """
    inner = [segment.strip() for line in str(layout_text or "").splitlines()
             for segment in re.split(r"[─-╿]", line)]
    corpus = spacing_corpus("\n".join(inner), reference_text)
    blocks = []
    for kind, lines in split_layout(layout_text):
        if kind == "table":
            blocks.append({"kind": "table", "cells": parse_box_table(lines, corpus), "source_pages": []})
        else:
            blocks.extend(_paragraphs(lines, corpus))
    return blocks


def squeeze(text: str) -> str:
    """선 문자·공백을 뺀 글자만. 글자가 빠지거나 늘었는지 대조할 때 쓴다."""
    return re.sub(r"[\s─-╿]+", "", str(text or ""))


def lost_characters(layout_text: str, blocks: list) -> bool:
    """원문 선 그림의 글자와 블록의 글자가 하나라도 다르면 True(칸 순서는 보지 않는다)."""
    pieces = []
    for block in blocks:
        if block.get("kind") == "table":
            pieces += [cell["text"] for cell in block["cells"]]
        else:
            pieces.append(block.get("text", ""))
    return Counter(squeeze("".join(pieces))) != Counter(squeeze(layout_text))


# ---------------------------------------------------------------------------
# 깨진 표 판정
# ---------------------------------------------------------------------------

def _table_rows(cells: list) -> int:
    return max((c["row"] + max(int(c.get("row_span") or 1), 1) for c in cells), default=0)


def headeronly_tables(blocks: list, min_paragraphs: int = 2) -> list:
    """머리글만 있는 표(2행 이하) 뒤에 문단이 min_paragraphs 개 이상 이어지는 표의 블록 순번."""
    found = []
    for index, block in enumerate(blocks or []):
        if block.get("kind") != "table" or _table_rows(block.get("cells") or []) > 2:
            continue
        following = 0
        for after in blocks[index + 1:]:
            if after.get("kind") == "table":
                break
            following += 1
        if following >= min_paragraphs:
            found.append(index)
    return found


def _table_chars(blocks: list) -> int:
    return sum(len(squeeze(cell.get("text", ""))) for block in blocks or [] if block.get("kind") == "table"
               for cell in block.get("cells") or [])


BROKEN_COVERAGE = 0.8
MIN_LAYOUT_ROWS = 3


def is_broken_table(stored_blocks: list, layout: list) -> bool:
    """PDF 추출 결과의 표가 깨졌는가.

    세 조건을 모두 만족해야 한다.
    1. 머리글만 있는 표 뒤에 문단이 이어진다.
    2. 같은 별표의 선 그림에는 본문 행이 있는 표(3행 이상)가 있다.
    3. 저장된 표에 담긴 글자가 선 그림 표 글자의 80%에 못 미친다.
    """
    if not headeronly_tables(stored_blocks):
        return False
    if not any(b.get("kind") == "table" and _table_rows(b["cells"]) >= MIN_LAYOUT_ROWS for b in layout or []):
        return False
    expected = _table_chars(layout)
    return expected > 0 and _table_chars(stored_blocks) < expected * BROKEN_COVERAGE


def invented_numbers(layout_text: str, blocks: list) -> Counter:
    """원문 선 그림의 어느 줄·칸에도 없던 숫자. 서로 다른 줄의 숫자가 붙으면(300·300 → 300300) 여기에 걸린다."""
    source = "\n".join(re.split(r"[\u2500-\u257f]|\n", str(layout_text or "")))
    pieces = []
    for block in blocks:
        pieces += [cell["text"] for cell in block["cells"]] if block.get("kind") == "table" else [block.get("text", "")]
    return numbers_of("\n".join(pieces)) - numbers_of(source)


def numbers_of(text: str) -> Counter:
    """글에 나온 숫자(천 단위 쉼표 제거). 금액이 빠지거나 바뀌었는지 대조한다."""
    return Counter(re.findall(r"\d+", re.sub(r"(?<=\d),(?=\d{3})", "", str(text or ""))))


def _without_repeated_headers(text: str) -> str:
    """쪽마다 되풀이된 표 머리 줄을 뺀다. 칸이 모두 머리 칸 이름이고 '근거' 칸이 있는 행만이다."""
    def drop(match):
        cells = [squeeze(cell) for cell in match.group("cells").split("|") if cell.strip()]
        header = any("근거" in cell for cell in cells) and all(_HEADER_LABEL.fullmatch(cell) for cell in cells)
        return "" if header else match.group(0)
    return _MARKDOWN_HEADER.sub(drop, str(text or ""))


def _signature(text: str) -> str:
    """Markdown 표 기호·공백·선 문자를 뺀 글자(순서 그대로)."""
    plain = _MARKDOWN_SYNTAX.sub("", str(text or ""))
    return squeeze(unicodedata.normalize("NFC", plain)).translate(_MIDDLE_DOTS)


def _comparable(text: str) -> Counter:
    """글자 서명의 글자와 그 수(순서는 보지 않는다)."""
    return Counter(_signature(text))


def _block_text(blocks: list) -> str:
    pieces = []
    for block in blocks or []:
        if block.get("kind") == "table":
            pieces += [str(cell.get("text") or "") for cell in block.get("cells") or []]
        else:
            pieces.append(str(block.get("text") or ""))
    return "\n".join(pieces)


def dropped_pdf_text(content: str, blocks: list, restored: list) -> Counter:
    """PDF 추출 결과(본문·블록)에는 있는데 복원본에는 없는 글자.

    복원은 별표 본문 전체를 바꾸므로, 선 그림에 없는 PDF 글(머리 줄·'비고'·각주)이 있으면 사라진다. 깨진 표의
    PDF 문단은 여러 칸의 글이 줄마다 섞여 있어 표가 어디서 끝나는지 블록만으로는 정할 수 없다(그 부분만 바꿔
    끼울 수 없다). 그래서 순서와 상관없이 PDF 의 모든 글자가 복원본에 같은 수 이상 있는지 본다. 선 그림이
    글자를 깨뜨린 것(가운뎃점이 '?' 가 됨, 한자가 한글이 됨)도 여기에 걸린다.
    """
    pdf = (_comparable(_without_repeated_headers(content))
           | _comparable(_without_repeated_headers(_block_text(blocks))))
    return pdf - _comparable(_block_text(restored))


def same_annex_text(old: str, new: str, *, one_side_restored: bool) -> bool:
    """두 판본의 별표 본문이 서식만 다른가(신구 대비의 '변경 없음' 판정).

    기본은 글자 서명을 순서대로 견준다. one_side_restored(한쪽만 선 그림으로 되살린 표)일 때는 글자와 그 수만
    견준다 — 깨진 PDF 표는 여러 칸의 글이 줄마다 섞여 순서가 다르고, 쪽마다 표 머리가 되풀이된다
    (2026-12-01 운영 복원 후보 53건: 순서까지 같은 것 7건, 글자와 수가 같은 것 52건. 나머지 1건은 PDF 표에
    '지정 취소' 4자가 빠져 있었다). 숫자 단위 대조는 함께 걸지 않는다 — PDF 가 '500' 을 두 줄로 나눈 별표가
    '개정'이 된다. 한계: 서식이 다른 두 판본 사이에서 글자 위치만 바뀐 개정(두 금액을 맞바꿈)은 알 수 없다.
    """
    if _signature(old) == _signature(new):
        return True
    return one_side_restored and (_comparable(_without_repeated_headers(old))
                                  == _comparable(_without_repeated_headers(new)))


def _head_line_first(layout: list, blocks: list) -> list:
    """API 선 그림이 머리 줄('■ … [별표 N] <개정 …>')을 맨 뒤에 둔 별표는 PDF 처럼 맨 앞에 둔다."""
    def is_head(block) -> bool:
        return block.get("kind") == "text" and str(block.get("text") or "").startswith("■")
    if len(layout) > 1 and is_head(layout[-1]) and blocks and is_head(blocks[0]):
        return [layout[-1], *layout[:-1]]
    return layout


def drawing_table_chars(layout_text: str) -> int:
    """선 그림을 칸으로 읽지 않고 센 표 안 글자 수(여는 모서리부터 닫는 모서리까지의 줄)."""
    total, inside = 0, False
    for line in str(layout_text or "").splitlines():
        first = line.strip()[:1]
        inside = inside or bool(first and first in TOP_LEFT)
        if inside:
            total += len(squeeze(line))
            inside = not (first and first in BOTTOM_LEFT)
    return total


def _held_if_text_is_missing(blocks: list, layout_text: str, reason: str) -> "TableRestore":
    """선 그림을 읽지 못했을 때: PDF 표에 선 그림 표 글자가 대부분 있으면 깨진 표가 아니다(보류로 세지 않는다)."""
    expected = drawing_table_chars(layout_text)
    if expected == 0 or _table_chars(blocks) >= expected * BROKEN_COVERAGE:
        return TableRestore(NOT_BROKEN)
    return TableRestore(HELD, reason)


# ---------------------------------------------------------------------------
# 복원 판단
# ---------------------------------------------------------------------------

NOT_BROKEN = "not_broken"   # 고칠 것이 없다(선 그림 표가 없거나 PDF 표가 정상)
RESTORED = "restored"       # 선 그림으로 바꿔도 되는 것을 확인했다
HELD = "held"               # 깨졌거나 깨진 것 같지만 확인이 안 돼 PDF 결과를 그대로 둔다

# PDF 와 선 그림이 서로 다르게 쓰는 가운뎃점. 대조할 때만 하나로 본다.
_MIDDLE_DOTS = str.maketrans({dot: "ㆍ" for dot in "ᆞ·・‧∙•ᆢ․･"})
_MARKDOWN_SYNTAX = re.compile(r"<br>|-{3,}|\\?\|")
# 표가 다음 쪽으로 넘어갈 때 PDF 에 되풀이되는 머리 줄(Markdown 머리 행 + 구분 행)과 그 칸 이름.
_MARKDOWN_HEADER = re.compile(r"^\|(?P<cells>[^\n]*)\|[ \t]*\n\|(?:---\|)+[ \t]*$", re.MULTILINE)
_HEADER_LABEL = re.compile(r"위반(?:행위|내용)|구분|(?:근거)(?:법)?(?:조문)?|과태료(?:금액)?(?:\(단위:만원\)|\(만원\))?"
                           r"|[1-4]차(?:이상)?(?:위반|처분)?(?:시)?")


@dataclass(frozen=True)
class TableRestore:
    status: str
    reason: str = ""
    content: str = ""
    blocks: Optional[list] = None


def restore_broken_table(content: str, blocks: list, layout_text: str, reference_text: str = "") -> TableRestore:
    """PDF 추출 결과(content·blocks)의 표가 깨졌으면 API 선 그림(layout_text)으로 다시 만든다.

    PDF 표가 깨진 모양(머리글만 있는 표 뒤에 문단)이 아니면 선 그림을 읽지 않고 NOT_BROKEN 이다.
    복원은 덤이라 여기서 난 예외는 올리지 않는다 — 올리면 잘 읽힌 별표까지 수집 실패가 된다. HELD 로 돌려주고
    원인을 로그에 남긴다.

    다음을 모두 확인해야 복원한다. 하나라도 어긋나면 HELD(PDF 결과 유지)다.
    - 선 그림을 칸으로 확정했고, 원문 글자가 하나도 빠지거나 늘지 않았다.
    - 줄을 이으며 새로 생긴 숫자는 따로 읽은 PDF 본문에도 있다(금액이 서로 붙지 않았다).
    - PDF 의 글(머리 줄·표 앞뒤 문단·'비고'·각주 포함)이 한 글자도 빠지지 않고(dropped_pdf_text),
      PDF 에만 있는 그림 설명을 버리지 않는다.
    """
    if not any(line.strip()[:1] in TOP_LEFT for line in str(layout_text or "").splitlines() if line.strip()):
        return TableRestore(NOT_BROKEN)
    try:
        if not headeronly_tables(blocks):
            return TableRestore(NOT_BROKEN)
        return _restore_suspicious_table(content, blocks, layout_text, reference_text)
    except Exception as error:  # noqa: BLE001 - 복원 실패가 별표 수집을 실패시키지 않게
        logger.exception("깨진 표 복원 중 예상 밖 오류 — PDF 결과를 둔다")
        return _held_if_text_is_missing(blocks, layout_text, f"복원 중 오류: {type(error).__name__}: {error}")


def _restore_suspicious_table(content: str, blocks: list, layout_text: str, reference_text: str) -> TableRestore:
    try:
        layout = layout_blocks(layout_text, f"{reference_text}\n{content}")
    except BoxTableError as error:
        return _held_if_text_is_missing(blocks, layout_text, f"선 그림을 읽지 못함: {error}")
    if not is_broken_table(blocks, layout):
        return TableRestore(NOT_BROKEN)
    if lost_characters(layout_text, layout):
        return TableRestore(HELD, "원문과 글자가 다름")
    unconfirmed = [number for number in invented_numbers(layout_text, layout) if number not in numbers_of(content)]
    if unconfirmed:
        return TableRestore(HELD, f"PDF 본문에 없는 숫자: {', '.join(sorted(unconfirmed)[:5])}")
    if any(block.get("kind") == "image" for block in blocks):
        return TableRestore(HELD, "PDF 결과에 그림 설명이 있음")
    layout = _head_line_first(layout, blocks)
    dropped = sum(dropped_pdf_text(content, blocks, layout).values())
    if dropped:
        return TableRestore(HELD, f"PDF 글 {dropped:,}자가 복원본에 없음(표 밖 글·각주·깨진 글자)")
    return TableRestore(RESTORED, content=blocks_markdown(layout), blocks=layout)
