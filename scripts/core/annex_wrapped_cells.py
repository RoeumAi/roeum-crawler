"""PDF 추출이 흩어 놓은 '칸 안 줄바꿈'을 법령 API 선 그림으로 다시 잇는다. 모두 순수 함수다.

두 단 요율표에서 한 칸만 두 줄이면 PDF 는 그 행의 다른 칸을 두 줄 사이 높이에 두고, 추출 결과가
"전문·보건·교육·여가관련 서비스 / 금속제련업 10 6 / 업" 처럼 된다(2024년도 산재보험료율). 선 그림은 칸 경계가
남아 있으므로, 선 그림의 칸 줄바꿈과 저장 글의 줄이 정확히 맞을 때만 고친다. 그 밖의 글은 건드리지 않는다.
낱말 끝만 다음 줄로 넘어간 칸(두 줄, 둘째 줄 4자 이하)만 본다. 여러 줄짜리 설명 칸까지 이으면 항목 줄바꿈이
사라지고 낱말이 붙는다(2026-12-14 보호구 안전인증 고시 미리 보기).
"""
import re
from typing import Optional

from scripts.core.annex_box_table import HANGUL_ORDER, joint, marker_of, spacing_corpus
from scripts.utils.annex_text import clean_annex_text

_BR = re.compile(r"(<br\s*/?>)", re.IGNORECASE)

_RULE = re.compile(r"[─━┄┅┈┉╌╍═]")
_SEPARATOR = re.compile(r"[│┃║]")
_MAX_TAIL = 4  # 다음 줄로 넘어간 낱말 끝의 글자 수 상한("업")


def _squash_spaces(text: str) -> str:
    return " ".join(str(text or "").split())


# `marker_of` 가 보지 않는 글머리표와, 뒤를 띄우지 않고 붙여 쓴 번호("2.가산").
_BULLET = re.compile(rf"(?:[-–—·ㆍ•○●◦▪□■※*(（<〈\[【]|(?:\d{{1,2}}|[{HANGUL_ORDER}])[.)](?!\d))")


def _starts_item(piece: str) -> bool:
    """둘째 줄이 항목 머리표로 시작하면 넘어간 낱말 꼬리가 아니라 새 항목이다."""
    return bool(marker_of(piece) or _BULLET.match(piece.lstrip()))


def _rows(layout: str) -> list:
    """선 그림의 가로선 사이 줄 묶음 → [[줄의 칸 글, ...], ...]."""
    rows, current = [], []
    for line in str(layout or "").splitlines():
        if _RULE.search(line) or not _SEPARATOR.search(line):
            if current:
                rows.append(current)
            current = []
        else:
            current.append([_squash_spaces(cell) for cell in _SEPARATOR.split(line)])
    if current:
        rows.append(current)
    return rows


def wrapped_cells(layout: str) -> list:
    """한 칸만 두 줄 이상인 행 → [(그 칸의 줄들, 앞 칸 글, 뒤 칸 글, 줄 끝 남은 칸)]."""
    found = []
    for row in _rows(layout):
        if len(row) < 2 or len({len(cells) for cells in row}) != 1:
            continue
        continued = {i for cells in row[1:] for i, text in enumerate(cells) if text}
        if len(continued) != 1:
            continue
        column = continued.pop()
        pieces = [cells[column] for cells in row if cells[column]]
        before = [text for text in row[0][:column] if text]
        after = [text for text in row[0][column + 1:] if text]
        if len(row) == 2 and len(pieces) == 2 and len(pieces[1].replace(" ", "")) <= _MAX_TAIL and (before or after) \
                and not _starts_item(pieces[1]):
            found.append((pieces, before, after))
    return found


def _joined(pieces: list, corpus: str) -> Optional[str]:
    """칸의 두 줄을 이은 글. 붙일지 띄울지를 글에서 확인하지 못하면 None(그 행은 건드리지 않는다).

    줄 끝에 남은 칸(pad)은 근거로 쓰지 않는다 — 2024년 요율표는 3칸이 남았는데도 낱말 중간("서비스/업")이고,
    낱말 사이("도매 및/소매업")도 같은 모양이다. `joint` 가 pad 에 따라 답을 바꾸면 글에 근거가 없는 것이다.
    """
    whole = pieces[0]
    for piece in pieces[1:]:
        tight, loose = joint(whole, piece, 0, corpus), joint(whole, piece, 99, corpus)
        if tight != loose:
            return None
        whole += tight + piece
    return whole


def _matches(lines: list, expected: list) -> list:
    """[(자리, 글)] 에서 `expected` 와 이어서 같은 구간의 시작 번호들(겹치지 않게)."""
    found, index, size = [], 0, len(expected)
    while index + size <= len(lines):
        if [text for _, text in lines[index:index + size]] == expected:
            found.append(index)
            index += size
        else:
            index += 1
    return found


def _content_lines(content: list) -> list:
    return [(number, _squash_spaces(line)) for number, line in enumerate(content) if line.strip()]


def _units(text: str) -> list:
    """원문 블록 글 → [[앞 구분자, 글]]. 구분자는 줄바꿈 또는 `<br>` 이다(`|` 로 시작하는 표 줄은 나누지 않는다)."""
    units = []
    for number, line in enumerate(text.split("\n")):
        parts = [line] if line.lstrip(" \t").startswith("|") else _BR.split(line)
        for at in range(0, len(parts), 2):
            units.append([parts[at - 1] if at else ("\n" if number else ""), parts[at]])
    return units


def _text_of(units: list) -> str:
    return "".join(separator + text for separator, text in units)


def _block_lines(blocks: list, texts: dict) -> list:
    """이어진 글 블록의 줄을 한 줄기로. 표·그림 블록 자리에는 어떤 글과도 맞지 않는 표시를 둔다.

    정리(`clean_annex_text`)는 찾기에만 쓴다. 자리는 원문 글의 조각 번호라 맞은 조각만 바꿀 수 있다.
    """
    lines = []
    for index in range(len(blocks)):
        if index in texts:
            lines += [((index, number), _squash_spaces(clean_annex_text(text)))
                      for number, (_, text) in enumerate(texts[index]) if text.strip()]
        else:
            lines.append((None, None))
    return lines


def rejoin(content: str, blocks: list, layout: str) -> tuple[str, list]:
    """'칸 줄 … 다른 칸 … 칸 줄' 꼴로 흩어진 행을 `content` 와 `document_blocks` 에서 함께 잇는다.

    화면은 blocks 를 쓰므로 한쪽만 고치지 않는다: blocks 가 있는데 content 와 같은 수만큼 맞지 않으면 그 행은 둘 다
    그대로 둔다. blocks 는 content 와 같은 정리(`clean_annex_text`)를 거친 줄로 찾고, 원문의 맞은 조각만 바꾼다.
    """
    original, blocks = str(content or ""), list(blocks or [])
    wrapped = wrapped_cells(layout)
    if not wrapped:
        return original, blocks
    corpus = spacing_corpus(_SEPARATOR.sub("\n", str(layout or "")), original)
    lines = original.split("\n")
    for pieces, before, after in wrapped:
        whole = _joined(pieces, corpus)
        if whole is None:
            continue
        expected = [pieces[0], " ".join(before + after), pieces[1]]
        merged = " ".join([*before, whole, *after])
        in_content = _content_lines(lines)
        found = _matches(in_content, expected)
        if not found:
            continue
        texts = {index: _units(block.get("text") or "")
                 for index, block in enumerate(blocks) if block.get("kind") == "text"}
        in_blocks = _block_lines(blocks, texts)
        found_in_blocks = _matches(in_blocks, expected)
        if blocks and len(found_in_blocks) != len(found):
            continue
        for start in reversed(found):
            first, last = in_content[start][0], in_content[start + 2][0]
            lines[first:last + 1] = [merged]
        joined_blocks = []
        for start in reversed(found_in_blocks):
            spots = [spot for spot, _ in in_blocks[start:start + 3]]
            _merge_in_blocks(texts, spots, merged)
            joined_blocks.append(sorted({index for index, _ in spots}))
        blocks = _rebuilt(blocks, texts, joined_blocks)
    return "\n".join(lines), blocks


def _rebuilt(blocks: list, texts: dict, joined_blocks: list) -> list:
    """바뀐 글을 블록에 넣는다. 여러 블록을 이었으면 첫 블록이 쪽 번호 등을 모두 갖고, 빈 블록은 뺀다."""
    result, emptied = list(blocks), set()
    for indexes in joined_blocks:
        first, *rest = indexes
        for index in indexes:
            result[index] = {**result[index], "text": _text_of(texts[index])}
            if not any(text.strip() for _, text in texts[index]):
                emptied.add(index)
        for index in rest:
            kept, other = result[first], result[index]
            kept = {**other, **kept}
            if "source_pages" in kept:
                kept["source_pages"] = sorted({*(result[first].get("source_pages") or []),
                                               *(other.get("source_pages") or [])})
            result[first] = kept
    return [block for index, block in enumerate(result) if index not in emptied]


def _merge_in_blocks(texts: dict, spots: list, merged: str) -> None:
    """맞은 조각들(블록 번호, 조각 번호)을 지우고 첫 조각 자리에 이은 글을 둔다."""
    first_block = spots[0][0]
    for index in sorted({block for block, _ in spots}, reverse=True):
        numbers = [number for block, number in spots if block == index]
        units, low = texts[index], min(numbers)
        units[low:max(numbers) + 1] = [[units[low][0], merged]] if index == first_block else []
        if units:
            units[0][0] = ""
