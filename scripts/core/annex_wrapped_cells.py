"""PDF 추출이 흩어 놓은 '칸 안 줄바꿈'을 법령 API 선 그림으로 다시 잇는다. 모두 순수 함수다.

두 단 요율표에서 한 칸만 두 줄이면 PDF 는 그 행의 다른 칸을 두 줄 사이 높이에 두고, 추출 결과가
"전문·보건·교육·여가관련 서비스 / 금속제련업 10 6 / 업" 처럼 된다(2024년도 산재보험료율). 선 그림은 칸 경계가
남아 있으므로, 선 그림의 칸 줄바꿈과 저장 글의 줄이 정확히 맞을 때만 고친다. 그 밖의 글은 건드리지 않는다.
낱말 끝만 다음 줄로 넘어간 칸(두 줄, 둘째 줄 4자 이하)만 본다. 여러 줄짜리 설명 칸까지 이으면 항목 줄바꿈이
사라지고 낱말이 붙는다(2026-12-14 보호구 안전인증 고시 미리 보기).
"""
import re

from scripts.core.annex_box_table import joint, spacing_corpus

_RULE = re.compile(r"[─━┄┅┈┉╌╍═]")
_SEPARATOR = re.compile(r"[│┃║]")
_MAX_TAIL = 4  # 다음 줄로 넘어간 낱말 끝의 글자 수 상한("업")


def _squash_spaces(text: str) -> str:
    return " ".join(str(text or "").split())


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
        if len(row) == 2 and len(pieces) == 2 and len(pieces[1].replace(" ", "")) <= _MAX_TAIL and (before or after):
            found.append((pieces, before, after))
    return found


def rejoin_wrapped_cells(text: str, layout: str) -> str:
    """`text` 에서 '칸 줄 … 다른 칸 … 칸 줄' 꼴로 흩어진 행을 한 줄로 잇는다. 없으면 그대로 돌려준다."""
    wrapped = wrapped_cells(layout)
    if not wrapped:
        return text
    corpus = spacing_corpus(_SEPARATOR.sub("\n", str(layout or "")), text)
    lines = str(text or "").split("\n")
    for pieces, before, after in wrapped:
        others = " ".join(before + after)
        whole = pieces[0]
        for piece in pieces[1:]:
            whole += joint(whole, piece, 0, corpus) + piece
        size = len(pieces) + 1
        for at in range(1, len(pieces)):
            expected = [*pieces[:at], others, *pieces[at:]]
            index = 0
            while index + size <= len(lines):
                if [_squash_spaces(line) for line in lines[index:index + size]] == expected:
                    lines[index:index + size] = [" ".join([*before, whole, *after])]
                index += 1
    return "\n".join(lines)


def rejoin_blocks(blocks: list, layout: str) -> list:
    """document_blocks 의 글 블록에 같은 처리를 한다(표 칸은 이미 칸이 나뉘어 있다)."""
    return [{**block, "text": rejoin_wrapped_cells(block["text"], layout)}
            if block.get("kind") == "text" and block.get("text") else block for block in blocks or []]
