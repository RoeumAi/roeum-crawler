"""벌칙·과태료 조문 글과 시행령 과태료 부과기준 별표 표를 읽는다(설계 5-4 C, 2026-12-21 계획 3-5). 모두 순수 함수다.

확정하지 못하는 연결은 만들지 않는다. 조문 대상을 읽지 못한 호는 `to: None` + `target_text`, 글을 읽지 못하면
`type: "unparsed"` 로 남긴다. 판례 인용용 `citation_text` 는 쓰지 않는다(같은 조 항 나열을 읽지 못하고, 고치면 판례 문서를 다시 계산한다).
읽는 규칙이 바뀌면 `PENALTY_PARSER_VERSION` 을 올린다(공용 `doc.PARSER_VERSION` 은 올리지 않는다).
"""
import re
from typing import Dict, List, Optional, Tuple

from scripts.core.relations import keys

PENALTY_PARSER_VERSION = 2   # 2: 괄호·마지막 위반·절차 항·시행일 줄(P1~P4)
PENALTY_TITLES = ("벌칙", "과태료")   # "양벌규정"은 위반 조문을 가리키므로 뺀다
_MAX_RANGE = 30

_HEADING_NUMBER = re.compile(r"^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*\(")
_HEADING = re.compile(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\(([^)]*)\)\s*")
_ANNOTATION = re.compile(r"[<＜][^<>＜＞]*(?:개정|신설|삭제|본조신설|전문개정|제목개정|종전)[^<>＜＞]*[>＞]|\[[^\[\]]*(?:전문개정|본조신설|신설)[^\[\]]*\]")
_ITEM_LINE = re.compile(r"^(\d+)(?:\s*의\s*(\d+))?\s*\.\s*(.*)$")
_CIRCLED = re.compile(r"[①-⑳㉑-㉟㊱-㊿]")
_SANCTION_START = re.compile(r"(?:\d+\s*(?:년|개월)|\d+(?:\s*(?:천|백))?\s*(?:만|억)?\s*원)\s*(?:이하|이상)")
_SANCTION_END = re.compile(r"(?:에\s*처한다|에\s*처함|을\s*부과한다|를\s*부과한다|을\s*부과함|를\s*부과함)")
_SANCTION_KINDS = ("징역", "벌금", "구류", "과태료")
_PUNISH = ("징역", "벌금", "구류")
_PAREN = re.compile(r"[(（][^()（）]*[)）]")
_PROCEDURE = re.compile(r"부과ㆍ징수|징수한다|이의를\s*제기|법원에\s*[^.]*통보|공소를\s*제기")   # P3: 벌칙이 아닌 절차 항
_EFFECTIVE_LINE = re.compile(r"^\s*\[\s*시행일\s*[:：]\s*([^\]]*)\]\s*(.*)$")                   # P4
_DATE = re.compile(r"^\s*(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*$")
_UNSAFE = re.compile(r"준용|「|」|같은\s*법|시행령|대통령령|부령|조례")

_TOKEN = re.compile(r"""
  (?P<art>제\s*(?P<an>\d+)\s*조(?:\s*의\s*(?P<ab>\d+))?)
 |(?P<para>제\s*(?P<pn>\d+)\s*항)
 |(?P<item>제\s*(?P<in>\d+)\s*호(?:\s*의\s*(?P<ib>\d+))?)
 |(?P<mok>제?\s*[가-하]\s*목)
 |(?P<same>(?:같은|동)\s*조)
 |(?P<part>본문|단서)
 |(?P<range>부터|내지|~|∼|～)
""", re.X)


class Unreadable(Exception):
    """글을 확정해 읽지 못했다(호출한 쪽이 unparsed 로 남긴다)."""


# ------------------------------------------------------------------ 조문 대상 읽기
def _tokens(text: str) -> List[tuple]:
    out = []
    for match in _TOKEN.finditer(text):
        if match.group("art"):
            out.append(("art", (int(match.group("an")), match.group("ab") and int(match.group("ab")))))
        elif match.group("para"):
            out.append(("para", int(match.group("pn"))))
        elif match.group("item"):
            branch = match.group("ib")
            out.append(("item", f"{int(match.group('in'))}.{int(branch)}" if branch else int(match.group("in"))))
        elif match.group("same"):
            out.append(("same", None))
        elif match.group("part"):
            out.append(("part", match.group("part")))
        elif match.group("range"):
            out.append(("range", None))
    return out


def _order(article: str) -> tuple:
    main, _, branch = str(article).partition(".")
    return (int(main), int(branch) if branch else 0)


def _expand(tokens: List[tuple], known: Optional[set] = None) -> List[tuple]:
    """`X 부터 Y` 범위를 낱개로 푼다. 풀 수 없으면 Unreadable.

    `known`(그 법의 현행 조 번호 집합)을 주면 조 범위는 그 목록으로 편다: 시작 조와 그 가지 조(제43조의2 …)를 포함하고 끝 조의
    가지 조(제45조의2)는 넣지 않는다. 시작·끝 조가 목록에 없으면 풀지 않는다."""
    out: List[tuple] = []
    index = 0
    while index < len(tokens):
        kind, value = tokens[index]
        if kind != "range":
            out.append(tokens[index])
            index += 1
            continue
        if not out or index + 1 >= len(tokens):
            raise Unreadable("범위의 앞뒤가 없다")
        (a_kind, a), (b_kind, b) = out[-1], tokens[index + 1]
        if a_kind != b_kind or a_kind not in ("art", "para"):
            raise Unreadable("항·조가 아닌 범위")
        if a_kind == "art" and known is not None:
            low, high = keys.article_number(a[0], a[1]), keys.article_number(b[0], b[1])
            if low not in known or high not in known or _order(high) <= _order(low):
                raise Unreadable("범위의 시작·끝 조가 현행 조문에 없다")
            span = sorted((n for n in known if _order(low) < _order(n) <= _order(high)), key=_order)
            if len(span) > _MAX_RANGE:
                raise Unreadable("큰 범위")
            out += [("art", (_order(n)[0], _order(n)[1] or None)) for n in span]
        elif a_kind == "art":
            if a[1] or b[1] or b[0] <= a[0] or b[0] - a[0] > _MAX_RANGE:
                raise Unreadable("가지 조·큰 범위")
            out += [("art", (n, None)) for n in range(a[0] + 1, b[0] + 1)]
        else:
            if b <= a or b - a > _MAX_RANGE:
                raise Unreadable("항 범위")
            out += [("para", n) for n in range(a + 1, b + 1)]
        index += 2
    return out


def parse_targets(text: str, known: Optional[set] = None) -> List[dict]:
    """"제53조제1항ㆍ제2항, 같은 조 제4항 본문ㆍ제7항" → [{article, paragraph, item, part}]. 하나도 못 읽으면 빈 목록.

    범위("제78조부터 제80조까지"·"제74조제1항부터 제5항까지")·"ㆍ"·"및"·"같은 조"·본문/단서를 푼다."""
    refs: List[dict] = []
    article: Optional[str] = None
    entries: Optional[List[dict]] = None

    def close() -> None:
        if article is not None:
            for entry in entries or [{"paragraph": None, "item": None, "part": None}]:
                refs.append({"article": article, **entry})

    for kind, value in _expand(_tokens(text), known):
        if kind in ("art", "same"):
            close()
            if kind == "art":
                article = keys.article_number(value[0], value[1])
            elif article is None:
                raise Unreadable("같은 조의 앞 조가 없다")
            entries = []
        elif article is None:
            continue
        elif kind == "para":
            entries.append({"paragraph": value, "item": None, "part": None})
        elif kind == "item":
            if entries and entries[-1]["item"] is None:
                entries[-1]["item"] = value
            else:
                entries.append({"paragraph": entries[-1]["paragraph"] if entries else None, "item": value, "part": None})
        elif kind == "part":
            if entries:
                entries[-1]["part"] = value
            else:
                entries.append({"paragraph": None, "item": None, "part": value})
    close()
    return refs


# ------------------------------------------------------------------ 조문 → 항·호
def _clean(text: str) -> str:
    return " ".join(_ANNOTATION.sub(" ", text or "").split())


def _circled_number(char: str) -> int:
    code = ord(char)
    if 0x2460 <= code <= 0x2473:
        return code - 0x245F
    if 0x3251 <= code <= 0x325F:
        return code - 0x3251 + 21
    return code - 0x32B1 + 36


def split_provisions(content: str) -> List[dict]:
    """조문 본문 → [{paragraph, item, text, head}]. 삭제된 항·호는 건너뛴다.

    `head` 는 그 항의 글(호가 딸린 항이면 형량이 적힌 머리글). 호가 없는 항은 자기 글이 대상이자 머리글이다."""
    paragraphs: List[dict] = []
    for raw in str(content or "").splitlines():
        line = _HEADING.sub("", raw, count=1) if not paragraphs else raw
        line = line.strip()
        if not line:
            continue
        item = _ITEM_LINE.match(line)
        if item and paragraphs and not _CIRCLED.match(line):
            number = f"{int(item.group(1))}.{int(item.group(2))}" if item.group(2) else int(item.group(1))
            paragraphs[-1]["items"].append({"item": number, "text": item.group(3)})
            continue
        if _CIRCLED.match(line) or not paragraphs:
            parts = [p for p in re.split(r"(?=[①-⑳㉑-㉟㊱-㊿])", line) if p.strip()]
            for part in parts:
                number = _circled_number(part[0]) if _CIRCLED.match(part) else None
                paragraphs.append({"paragraph": number, "text": part[1:] if number else part, "items": []})
            continue
        target = paragraphs[-1]["items"][-1] if paragraphs[-1]["items"] else paragraphs[-1]   # 목(가. 나.)·이어진 줄
        target["text"] = f"{target['text']} {line}"
    out = []
    for paragraph in paragraphs:
        head = _clean(paragraph["text"])
        if _is_deleted(head) and not paragraph["items"]:
            continue
        items = [{"item": i["item"], "text": _clean(i["text"])} for i in paragraph["items"]]
        items = [i for i in items if not _is_deleted(i["text"])]
        if paragraph["items"] and items:
            out += [{"paragraph": paragraph["paragraph"], "item": i["item"], "text": i["text"], "head": head} for i in items]
        elif not paragraph["items"]:
            out.append({"paragraph": paragraph["paragraph"], "item": None, "text": head, "head": head})
    return out


def _is_deleted(text: str) -> bool:
    return bool(re.match(r"^삭제(?![가-힣])", text.strip())) or not text.strip()


def _sanction(text: str) -> Optional[Tuple[str, int]]:
    """형량·과태료 글과 그 시작 위치. 읽지 못하면 None."""
    start = _SANCTION_START.search(text)
    if not start:
        return None
    end = _SANCTION_END.search(text, start.start())
    found = text[start.start():end.start() if end else len(text)].strip(" ,.")
    return (found, start.start()) if any(kind in found for kind in _SANCTION_KINDS) else None


def kst_today() -> str:
    from scripts.core.relations import doc
    return doc.now_iso()[:10]


def strip_parentheses(text: str) -> str:
    """P1: 괄호 안 글을 뺀다(중첩 포함). 괄호 속 "준용"은 호출한 쪽이 먼저 따로 본다."""
    previous = None
    while previous != text:
        previous, text = text, _PAREN.sub(" ", text)
    return " ".join(text.split())


def before_last_violation(text: str) -> str:
    """P2: 글에 "위반"이 있으면 마지막 "위반" 앞만(뒤는 위반의 내용·부수 조문이다)."""
    index = text.rfind("위반")
    return text if index < 0 else text[:index]


def _split_effective_lines(content: str, today: str) -> Tuple[str, List[dict], bool, Optional[str]]:
    """P4: `[시행일: 날짜] 조문` 줄을 본문에서 떼고 (본문, 아직 시행 전인 줄이 가리키는 곳들, 읽지 못함 여부, 그중 가장 이른 시행일)."""
    kept, pending, unreadable, earliest = [], [], False, None
    heading = _HEADING_NUMBER.match(content.lstrip())
    article = f"{int(heading.group(1))}" + (f".{int(heading.group(2))}" if heading.group(2) else "") if heading else None
    for line in str(content or "").splitlines():
        match = _EFFECTIVE_LINE.match(line)
        if not match:
            kept.append(line)
            continue
        date = _DATE.match(match.group(1))
        if not date:
            unreadable = True
            continue
        day = f"{int(date.group(1)):04d}-{int(date.group(2)):02d}-{int(date.group(3)):02d}"
        if day <= today:
            continue   # 이미 시행: 줄만 뗀다
        try:
            refs = parse_targets(match.group(2))
        except Unreadable:
            refs = []
        if not refs or (article is not None and any(r["article"] != article for r in refs)):
            unreadable = True
        pending += refs
        earliest = day if earliest is None or day < earliest else earliest
    return "\n".join(kept), pending, unreadable, earliest


def _covered(origin: dict, refs: List[dict]) -> bool:
    return any((ref["paragraph"] is None or ref["paragraph"] == origin["paragraph"])
               and (ref["item"] is None or ref["item"] == origin["item"]) for ref in refs)


def parse_penalties(content: str, today: Optional[str] = None, known: Optional[set] = None) -> List[dict]:
    """`parse_penalties_dated` 의 간선만."""
    return parse_penalties_dated(content, today, known)[0]


def parse_penalties_dated(content: str, today: Optional[str] = None, known: Optional[set] = None) -> Tuple[List[dict], Optional[str]]:
    """벌칙·과태료 조문 본문 → 간선(`from`·`to`·`sanction`). 조문 키(`to.key`)는 호출한 쪽이 붙인다(`to.article` 만 둔다).

    `today`(YYYY-MM-DD, 기본 오늘 KST)는 `[시행일: …]` 줄이 아직 시행 전인지 가리는 기준이다.
    규칙: P1 괄호 속 글은 대상 판정에서 뺀다(괄호 속 "준용"은 unparsed). P2 "위반"이 있으면 마지막 "위반" 앞의 조문만 대상.
    P3 호가 없고 형량이 없는 절차 항(부과·징수·이의·법원 통보·공소 제기)은 결과에 없다. P4 시행 전 `[시행일]` 줄이 가리키는 곳은 간선이 없다."""
    today = today or kst_today()
    body, pending, unreadable, earliest = _split_effective_lines(content, today)
    if unreadable:
        return [{"type": "unparsed", "from": {"article": None, "paragraph": None, "item": None},
                 "text": "시행일 줄이 가리키는 곳을 읽지 못함"}], earliest
    edges: List[dict] = []
    for provision in split_provisions(body):
        origin = {"article": None, "paragraph": provision["paragraph"], "item": provision["item"]}
        if pending and _covered(origin, pending):
            continue
        text = provision["text"]
        sanction = _sanction(provision["head"] if provision["item"] is not None else text)
        if not sanction:
            if provision["item"] is None and _PROCEDURE.search(text):
                continue
            edges.append({"type": "unparsed", "from": origin, "text": text[:200]})
            continue
        found, start = sanction
        kind = "형벌" if any(word in found for word in _PUNISH) else "과태료"
        target_text = text if provision["item"] is not None else text[:start]
        if any("준용" in inner for inner in _PAREN.findall(target_text)) or _UNSAFE.search(strip_parentheses(target_text)):
            edges.append({"type": "unparsed", "from": origin, "text": text[:200]})
            continue
        try:
            refs = parse_targets(before_last_violation(strip_parentheses(target_text)), known)
        except Unreadable:
            edges.append({"type": "unparsed", "from": origin, "text": text[:200]})
            continue
        if not refs:   # 명령 위반·"~한 자"처럼 조문을 가리키지 않는 호
            edges.append({"type": kind, "from": origin, "to": None, "target_text": target_text[:200].strip(), "sanction": found})
            continue
        seen = set()
        for ref in refs:
            ident = (ref["article"], ref["paragraph"], ref["item"], ref["part"])
            if ident in seen:
                continue
            seen.add(ident)
            edges.append({"type": kind, "from": origin, "to": {"key": None, **ref}, "sanction": found})
    return edges, earliest


# ------------------------------------------------------------------ 시행령 과태료 별표 표
_AMOUNT = re.compile(r"^\d[\d,]*$")
_GROUP_HEAD = re.compile(r"^[가-하]\s*\.\s")
_SUB_HEAD = re.compile(r"^\d+\s*\)\s")
_ORDINAL = re.compile(r"(\d)\s*차")
_LAW_REF = re.compile(r"(?<![가-힣])법\s*((?:제\s*\d+\s*조(?:\s*의\s*\d+)?(?:\s*제\s*\d+\s*[항호](?:\s*의\s*\d+)?)*\s*(?:[ㆍ·,]|및|또는)?\s*)+)")
_UNIT = re.compile(r"단위\s*[:：]\s*([^)）\s]+)")


def _grid(cells: List[dict]) -> Dict[tuple, dict]:
    """칸이 덮는 모든 (행, 열) → 칸. 합친 칸은 덮는 자리마다 같은 칸이다."""
    grid = {}
    for cell in cells:
        for row in range(cell["row"], cell["row"] + max(int(cell.get("row_span") or 1), 1)):
            for col in range(cell["column"], cell["column"] + max(int(cell.get("column_span") or 1), 1)):
                grid[row, col] = cell
    return grid


def _text(cell: Optional[dict]) -> str:
    return " ".join(str((cell or {}).get("text") or "").split())


def parse_fine_schedule(blocks: List[dict]) -> Dict[str, object]:
    """과태료 부과기준 별표의 `document_blocks` → {"rows": [...], "tables": 읽은 표 수, "skipped_tables": 못 읽은 표 수}.

    행(`row`)마다 위반행위·근거 법조문(basis)·대상 조문(targets)·차수별 금액. 금액 칸이 숫자가 아니면 그 행은 `amounts: None`
    (호출한 쪽이 unparsed 로 남긴다). 표를 읽지 못하면 행을 만들지 않는다."""
    rows: List[dict] = []
    tables = skipped = 0
    header: Optional[dict] = None
    for block in blocks or []:
        if block.get("kind") != "table" or not block.get("cells"):
            continue
        grid = _grid(block["cells"])
        found = _find_header(block["cells"], grid)
        if found:
            header = found
        elif header is None:
            skipped += 1
            continue
        tables += 1
        rows += _table_rows(grid, header, first=found["last_row"] + 1 if found else 0)
    return {"rows": rows, "tables": tables, "skipped_tables": skipped}


def _find_header(cells: List[dict], grid: Dict[tuple, dict]) -> Optional[dict]:
    violation = next((c for c in cells if "위반행위" in _text(c) and "횟수" not in _text(c)), None)
    basis = next((c for c in cells if "근거" in _text(c)), None)
    if not violation or not basis:
        return None
    amounts: Dict[int, int] = {}
    unit = "만원"
    last = max(violation["row"] + int(violation.get("row_span") or 1), basis["row"] + int(basis.get("row_span") or 1)) - 1
    for cell in cells:
        if cell["row"] > last + 1:
            continue
        text = _text(cell)
        ordinal = _ORDINAL.search(text)
        if ordinal and cell["row"] <= last + 1 and "위반행위" not in text:
            amounts.setdefault(int(ordinal.group(1)), cell["column"])
            last = max(last, cell["row"] + int(cell.get("row_span") or 1) - 1)
        match = _UNIT.search(text)
        if match:
            unit = match.group(1)
    if sorted(amounts) != [1, 2, 3]:
        return None
    return {"violation": violation["column"], "basis": basis["column"], "amounts": amounts, "unit": unit, "last_row": last}


def _table_rows(grid: Dict[tuple, dict], header: dict, first: int) -> List[dict]:
    last_row = max(row for row, _ in grid)
    lines = []
    for row in range(first, last_row + 1):
        cell = grid.get((row, header["violation"]))
        if cell is None or cell["row"] != row:
            continue   # 윗 행에서 이어진 칸
        amounts = [_text(grid.get((row, header["amounts"][n]))) for n in (1, 2, 3)]
        lines.append({"row": row, "violation": _text(cell), "basis": _text(grid.get((row, header["basis"]))), "amounts": amounts})
    out: List[dict] = []
    group: Optional[dict] = None
    for position, line in enumerate(lines):
        if _GROUP_HEAD.match(line["violation"]):
            group = line
            following = [x for x in lines[position + 1:position + 1 + 20]]
            subs = []
            for nxt in following:
                if _GROUP_HEAD.match(nxt["violation"]):
                    break
                if _SUB_HEAD.match(nxt["violation"]):
                    subs.append(nxt)
            has_amounts = any(a for a in line["amounts"])
            if has_amounts or not subs:
                out.append(_row(line, line["violation"], line["basis"], header))
        elif _SUB_HEAD.match(line["violation"]) and group:
            out.append(_row(line, f"{group['violation']} {line['violation']}", group["basis"], header, group["violation"]))
        elif line["violation"] or any(line["amounts"]):
            out.append(_row(line, line["violation"], line["basis"], header))
    return out


def _row(line: dict, violation: str, basis_text: str, header: dict, target_source: Optional[str] = None) -> dict:
    amounts = line["amounts"]
    readable = all(_AMOUNT.match(a) for a in amounts)
    basis = None
    if basis_text:
        try:
            refs = parse_targets(basis_text)
        except Unreadable:
            refs = []
        basis = refs[0] if len(refs) == 1 else None
    targets: List[dict] = []
    unreadable_target = False
    # P1·P2: 괄호 속 글을 빼고 마지막 "위반" 앞의 법 조문만 대상으로 한다. 대상은 그룹 머리글에서만 읽는다(하위 행 글의 "위반"이 앞 조문을 자르지 않게).
    scope = before_last_violation(strip_parentheses(target_source if target_source is not None else violation))
    law_refs = _LAW_REF.findall(scope)
    if re.search(r"(?<![가-힣])영\s*제|시행령|규칙", scope):
        unreadable_target = True   # 법이 아닌 하위 법령을 가리키는 행은 법률 조문에 잇지 않는다
    for chunk in law_refs:
        try:
            targets += parse_targets(chunk)
        except Unreadable:
            unreadable_target = True
    unique = {(t["article"], t["paragraph"], t["item"], t["part"]): t for t in targets}
    return {"row": line["row"], "violation": violation, "basis_text": basis_text, "basis": basis,
            "targets": [] if unreadable_target else list(unique.values()),
            "amounts": [a.replace(",", "") for a in amounts] if readable else None, "raw_amounts": amounts,
            "unit": header["unit"]}
