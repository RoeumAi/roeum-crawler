"""벌칙·과태료 조문 글과 시행령 과태료 부과기준 별표 표를 읽는다(설계 5-4 C, 2026-12-22 벌칙 파서 규칙). 모두 순수 함수다.

**항·호의 글 전체가 아는 문장 모양에 처음부터 끝까지 맞을 때만 연결을 만든다.** 남는 글이 있으면 그 항·호는 `unparsed` 하나다.
조문 번호를 문장에서 골라내지 않는다. 조문과 별표는 같은 함수(`read_sentence`)로 대상을 읽는다.

문장 모양(대상 = 조문 표기만 이어진 것: ㆍ·쉼표·및·또는·부터~까지·같은 조·같은 항, 표기마다 붙은 괄호 하나):
  M1  `대상`을/를 위반하여·위반한 + 뒷글      → `violation`
  M2  M1 + (거나·또는) + M1                   → 각각 `violation`
  M3  `대상`에 따른·에 따라 + 조문 번호·자격 말 없는 글 + 하지 아니한·이행하지 아니한·거부·방해·기피·위반한 → `basis`
그 밖(자격 설명 "…로서·위탁받은·선임된", 제N장, 호 범위, 가중 규정, 대통령령·부령이 `대상` 안에 있음)은 연결하지 않는다.

읽는 규칙이 바뀌면 `PENALTY_PARSER_VERSION` 을 올린다(공용 `doc.PARSER_VERSION` 은 올리지 않는다).
"""
import re
from typing import Dict, List, Optional, Tuple

from scripts.core.relations import keys

PENALTY_PARSER_VERSION = 3   # 3: 전체 일치(M1~M3)·relation·condition·별표 B1~B8
PENALTY_TITLES = ("벌칙", "과태료")   # "양벌규정"은 위반 조문을 가리키므로 뺀다
_MAX_RANGE = 30


class Unreadable(Exception):
    """글이 아는 모양에 전부 맞지 않는다(호출한 쪽이 unparsed 로 남긴다)."""


# ------------------------------------------------------------------ 글 다듬기 (T1)
_HEADING_NUMBER = re.compile(r"^제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*\(")
_HEADING = re.compile(r"^\s*제\s*\d+\s*조(?:\s*의\s*\d+)?\s*\(([^)]*)\)\s*")
_BRACKET = re.compile(r"\[(?!\s*시행일)[^\[\]]*\]")                 # 시행일 줄만 남기고 대괄호 주석은 모두 뗀다
_ANGLE = re.compile(r"[<＜][^<>＜＞]*[>＞]")
_EFFECTIVE_LINE = re.compile(r"^\s*\[\s*시행일\s*[:：]\s*([^\]]*)\]\s*(.*)$")
_DATE = re.compile(r"^\s*(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?\s*$")
_ITEM_LINE = re.compile(r"^(\d+)(?:\s*의\s*(\d+))?\s*\.\s*(.*)$")
_CIRCLED = re.compile(r"[①-⑳㉑-㉟㊱-㊿]")
_PROCEDURE = re.compile(r"부과ㆍ징수|징수한다|이의를\s*제기|법원에\s*[^.]*통보|공소를\s*제기")   # P3: 벌칙이 아닌 절차 항


def clean_text(text: str) -> str:
    """T1: `<…>`·`＜…＞` 개정 표시와 `[…]` 주석(시행일 줄 제외)을 모두 떼고 공백을 하나로 모은다."""
    previous = None
    text = text or ""
    while previous != text:
        previous = text
        text = _ANGLE.sub(" ", _BRACKET.sub(" ", text))
    return " ".join(text.split())


# ------------------------------------------------------------------ 대상(조문 표기) 읽기
_TOKEN = re.compile(r"""
  (?P<law>(?<![가-힣])법\s*(?=제))
 |(?P<art>제\s*(?P<an>\d+)\s*조(?:\s*의\s*(?P<ab>\d+))?)
 |(?P<para>제\s*(?P<pn>\d+)\s*항)
 |(?P<item>제\s*(?P<in>\d+)\s*호(?:\s*의\s*(?P<ib>\d+))?)
 |(?P<part>각\s*호\s*외의\s*부분|본문|단서|전단|후단)
 |(?P<same>같은\s*(?P<sk>조|항))
 |(?P<range>부터|내지)
 |(?P<end>까지(?:\s*의\s*규정)?)
 |(?P<sep>[ㆍ·,]|및|또는)
""", re.X)
_FIRST_REF = re.compile(r"제\s*\d+\s*(?P<unit>조|항|호|장|편|절)|같은\s*(?:조|항)")
_ARTICLE_MENTION = re.compile(r"제\s*\d+\s*(?:조|항|호)|같은\s*(?:조|항)")
_QUALIFIER = re.compile(r"로서|위탁받은|선임된|지정받은|지정된|임명된")        # 자격 설명
_VIOLATE = re.compile(r"^\s*(?:을|를)\s*위반(?:하여|한|하는|하였)")
_FOLLOW = re.compile(r"^\s*에\s*따(?:른|라)")
_BASIS_END = re.compile(r"하지\s*(?:아니|않)|이행하지|따르지\s*(?:아니|않)|거부|방해|기피|위반")
_CONTINUATION = re.compile(r"(?:또는|거나)\s+(?=같은\s*(?:조|항)|(?:법\s*)?제\s*\d+\s*조)")
_NAMES = ("law", "art", "para", "item", "part", "same", "range", "end", "sep")


def _match_paren(text: str, start: int) -> int:
    """`(` 의 짝 `)` 바로 뒤 위치. 짝이 없으면 -1."""
    depth = 0
    for index in range(start, len(text)):
        if text[index] in "(（":
            depth += 1
        elif text[index] in ")）":
            depth -= 1
            if depth == 0:
                return index + 1
    return -1


def article_order(article: str) -> tuple:
    main, _, branch = str(article).partition(".")
    return (int(main), int(branch) if branch else 0)


def scan_refs(text: str, pos: int = 0, known: Optional[set] = None, allow_law: bool = False,
              prior: Optional[List[dict]] = None) -> Tuple[List[dict], int]:
    """`text[pos:]` 에서 조문 표기만 이어진 만큼 읽어 (낱개 표기들, 끝 위치).

    표기 = {article, paragraph, item, part[, condition]}. 표기 뒤 괄호 글은 그 조(제N조… 한 덩어리) 표기들에 `condition` 으로
    붙는다(해석하지 않고 그대로). 조 범위("제43조부터 제45조까지")는 그 법의 현행 조문 목록(`known`)으로 펼친다(시작 조의 가지 조 포함,
    끝 조의 가지 조 제외). 항 범위는 숫자로 펼친다. 호 범위·알 수 없는 범위는 Unreadable. "같은 조/같은 항"은 앞 표기(없으면 `prior`)를 따른다."""
    toks: List[tuple] = []
    last = pos
    index = pos
    length = len(text)
    while index < length:
        j = index
        while j < length and text[j].isspace():
            j += 1
        if j >= length:
            break
        if text[j] in "(（":
            close = _match_paren(text, j)
            if close < 0 or not any(t[0] not in ("sep", "law") for t in toks):
                break
            toks.append(("cond", " ".join(text[j + 1:close - 1].split()), close))
            last = close
            index = close
            continue
        match = _TOKEN.match(text, j)
        if not match:
            break
        kind = next(name for name in _NAMES if match.group(name) is not None)
        if kind == "law" and not allow_law:
            break
        if kind == "art":
            value = (int(match.group("an")), int(match.group("ab")) if match.group("ab") else None)
        elif kind == "para":
            value = int(match.group("pn"))
        elif kind == "item":
            branch = match.group("ib")
            value = f"{int(match.group('in'))}.{int(branch)}" if branch else int(match.group("in"))
        elif kind == "part":
            value = " ".join(match.group("part").split())
        elif kind == "same":
            value = match.group("sk")
        else:
            value = None
        toks.append((kind, value, match.end()))
        if kind not in ("sep", "law"):
            last = match.end()
        index = match.end()
    toks = [t for t in toks if t[2] <= last]
    while toks and toks[-1][0] in ("sep", "law"):
        toks.pop()
    return _build_refs(toks, known, prior), last


def _build_refs(toks: List[tuple], known: Optional[set], prior: Optional[List[dict]]) -> List[dict]:
    refs: List[dict] = []
    state = {"article": None, "entries": [], "emitted": False, "cond_start": 0}

    def flush() -> None:
        if state["article"] is None:
            return
        if state["entries"]:
            for entry in state["entries"]:
                refs.append({"article": state["article"], **entry})
        elif not state["emitted"]:
            refs.append({"article": state["article"], "paragraph": None, "item": None, "part": None})
        state["emitted"] = True
        state["entries"] = []

    def begin(article: str, entries: Optional[list] = None) -> None:
        flush()
        state.update(article=article, entries=entries or [], emitted=False, cond_start=len(refs))

    def previous_ref() -> dict:
        if state["entries"]:
            return {"article": state["article"], **state["entries"][-1]}
        if state["article"] is not None and refs:
            return refs[-1]
        if prior:
            return prior[-1]
        raise Unreadable("같은 조·항의 앞 표기가 없다")

    def is_open() -> bool:
        """아직 내보내지 않은 조(R4): 이 조가 "같은 조"다."""
        return state["article"] is not None and bool(state["entries"] or not state["emitted"])

    index = 0
    while index < len(toks):
        kind, value = toks[index][0], toks[index][1]
        if kind in ("law", "sep"):
            index += 1
            continue
        if kind == "art":
            begin(keys.article_number(value[0], value[1]))
        elif kind == "same":
            if value == "조":
                begin(state["article"] if is_open() else previous_ref()["article"])
            else:
                if state["entries"]:
                    ref = {"article": state["article"], **state["entries"][-1]}
                elif is_open():
                    raise Unreadable("같은 항의 앞 표기에 항이 없다")
                else:
                    ref = previous_ref()
                if ref["paragraph"] is None:
                    raise Unreadable("같은 항의 앞 표기에 항이 없다")
                begin(ref["article"], [{"paragraph": ref["paragraph"], "item": None, "part": None}])
        elif kind == "cond":
            flush()
            applied = refs[state["cond_start"]:]
            if not applied:
                raise Unreadable("괄호가 붙을 표기가 없다")
            for ref in applied:
                ref["condition"] = value
            state["cond_start"] = len(refs)
        elif state["article"] is None:
            raise Unreadable("조 없이 항·호·부분이 나온다")
        elif kind == "para":
            state["entries"].append({"paragraph": value, "item": None, "part": None})
        elif kind == "item":
            entries = state["entries"]
            if entries and entries[-1]["item"] is None and entries[-1]["part"] is None:
                entries[-1]["item"] = value
            else:
                entries.append({"paragraph": entries[-1]["paragraph"] if entries else None, "item": value, "part": None})
        elif kind == "part":
            entries = state["entries"]
            if not entries:
                entries.append({"paragraph": None, "item": None, "part": value})
            elif entries[-1]["part"] is None:
                entries[-1]["part"] = value
            elif entries[-1]["part"] == "각 호 외의 부분":
                entries[-1]["part"] = f"각 호 외의 부분 {value}"
            else:
                entries.append({**entries[-1], "part": value})
        elif kind == "range":
            index = _expand_range(toks, index, state, begin, known, refs)
            continue
        elif kind == "end":
            raise Unreadable("범위 없는 '까지'")
        index += 1
    flush()
    return refs


def _expand_range(toks: List[tuple], index: int, state: dict, begin, known: Optional[set], refs: List[dict]) -> int:
    """`X 부터 Y 까지` 를 푼다. 풀 수 없으면 Unreadable. 다음에 읽을 토큰 위치를 돌려준다."""
    if index + 2 >= len(toks) or toks[index + 2][0] != "end":
        raise Unreadable("범위의 끝('까지')이 없다")
    nxt = toks[index + 1]
    entries = state["entries"]
    if nxt[0] == "art":
        if entries or state["emitted"]:
            raise Unreadable("조 범위의 시작이 조가 아니다")
        low = state["article"]
        high = keys.article_number(nxt[1][0], nxt[1][1])
        if known is not None:
            if low not in known or high not in known or article_order(high) <= article_order(low):
                raise Unreadable("범위의 시작·끝 조가 현행 조문에 없다")
            span = sorted((n for n in known if article_order(low) < article_order(n) <= article_order(high)), key=article_order)
        else:
            if "." in low or "." in high or article_order(high) <= article_order(low):
                raise Unreadable("가지 조가 낀 범위를 조문 목록 없이 풀 수 없다")
            span = [str(n) for n in range(article_order(low)[0] + 1, article_order(high)[0] + 1)]
        if len(span) > _MAX_RANGE:
            raise Unreadable("큰 범위")
        start = state["cond_start"]
        for number in span:
            begin(number)
        state["cond_start"] = start
        return index + 3
    if nxt[0] == "para":
        if not entries or entries[-1]["item"] is not None or entries[-1]["part"] is not None or entries[-1]["paragraph"] is None:
            raise Unreadable("항 범위의 시작이 항이 아니다")
        low, high = entries[-1]["paragraph"], nxt[1]
        if high <= low or high - low > _MAX_RANGE:
            raise Unreadable("항 범위")
        entries += [{"paragraph": n, "item": None, "part": None} for n in range(low + 1, high + 1)]
        return index + 3
    raise Unreadable("호 범위 등 풀지 않는 범위")


def parse_targets(text: str, known: Optional[set] = None, allow_law: bool = False,
                  prior: Optional[List[dict]] = None) -> List[dict]:
    """글 전체가 조문 표기일 때만 읽는다("제116조제1항제2호"·"법 제116조제2항제1호"). 남는 글이 있으면 Unreadable."""
    text = " ".join((text or "").split())
    refs, end = scan_refs(text, 0, known, allow_law, prior)
    if not refs or text[end:].strip():
        raise Unreadable("조문 표기가 아닌 글이 남는다")
    return _dedupe(refs)


def _dedupe(refs: List[dict]) -> List[dict]:
    seen, out = set(), []
    for ref in refs:
        ident = (ref["article"], ref["paragraph"], ref["item"], ref["part"], ref.get("condition"))
        if ident not in seen:
            seen.add(ident)
            out.append(ref)
    return out


# ------------------------------------------------------------------ 문장 한 개 읽기 (M1~M3)
def text_without_parens(text: str) -> str:
    previous = None
    while previous != text:
        previous = text
        text = re.sub(r"[(（][^()（）]*[)）]", " ", text)
    return " ".join(text.split())


def _prefix_ok(prefix: str) -> bool:
    """대상 앞 글: 숫자도 자격 설명도 없는 주어·상황 말만 허용(괄호 속 글은 주어 설명이라 본다)."""
    bare = text_without_parens(prefix)
    return not re.search(r"\d", bare) and not _QUALIFIER.search(bare)


_OTHER_LAW_WORD = re.compile(r"(?:법|법률|영|령|규칙|조례)$")
_MOK = re.compile(r"(?:^|\s)[가-힣]\s*\.\s")                                  # 호 안의 목(가. 나.)
_MODIFIER = re.compile(r"^\s*(?:에\s*따른|에\s*따라|에서\s*정한|에서\s*정하는|에서\s*규정한|에서\s*규정하는)")
_QUALIFIER_PHRASE = re.compile(r"(?:한|받은|된|있는|하는)\s*(?:자|사람|기관|사업주)\s*(?:가|이|는|은|로서)\s*\S")   # R5


def _mask_parens(text: str) -> str:
    """괄호(중첩 포함)와 그 안의 글을 같은 길이의 공백으로 가려 첫 조문 번호를 괄호 밖에서만 찾게 한다."""
    out, depth = [], 0
    for ch in text:
        if ch in "(（":
            depth += 1
        out.append(" " if depth else ch)
        if ch in ")）" and depth:
            depth -= 1
    return "".join(out)


def _prefix_other_law(prefix: str) -> bool:
    """R1: 대상 앞이 다른 법령 이름인가("「…」"·"…법/법률/영/령/규칙/조례"). 예외는 "이 법"."""
    outside = text_without_parens(prefix)
    if "「" in outside or "『" in outside:
        return True
    words = outside.split()
    if not words:
        return False
    last = words[-1]
    if not _OTHER_LAW_WORD.search(last):
        return False
    return not (last == "법" and len(words) >= 2 and words[-2] == "이")


def _tail_articles_only_modify(tail: str, known: Optional[set], allow_law: bool, prior: Optional[List[dict]] = None) -> bool:
    """R2: 위반 뒷글의 조문 번호는 "…에 따른·에 따라·에서 정한·에서 규정한"으로 이어져 꾸밀 때만 허용."""
    position = 0
    while True:
        found = _ARTICLE_MENTION.search(tail, position)
        if not found:
            return True
        start = found.start()
        if allow_law:
            before = tail[:start].rstrip()
            start = len(before) - 1 if before.endswith("법") else start
        try:
            _, end = scan_refs(tail, found.start(), known, allow_law, prior)
        except Unreadable:
            return False
        if not _MODIFIER.match(tail[end:]) or end <= found.start():
            return False
        position = end


def read_sentence(text: str, known: Optional[set] = None, allow_law: bool = False,
                  prior: Optional[List[dict]] = None) -> List[Tuple[str, dict]]:
    """문장 한 개 → [(relation, 표기)]. 아는 모양에 전부 맞지 않으면 Unreadable."""
    text = " ".join((text or "").split())
    if _MOK.search(text):
        raise Unreadable("호 안에 목(가. 나.)이 있다")
    first = _FIRST_REF.search(_mask_parens(text))
    if not first:
        raise Unreadable("조문 번호가 없다")
    if first.group("unit") not in ("조", None):
        raise Unreadable(f"조가 아닌 표기(제N{first.group('unit')})가 먼저 나온다")
    prefix = text[:first.start()]
    if allow_law:
        prefix = re.sub(r"(?:^|\s)법\s*$", " ", prefix)
    if _prefix_other_law(prefix):
        raise Unreadable("대상 앞이 다른 법령 이름이다")
    if not _prefix_ok(prefix):
        raise Unreadable("대상 앞에 숫자나 자격 설명이 있다")
    refs, end = scan_refs(text, first.start(), known, allow_law, prior)
    if not refs:
        raise Unreadable("대상을 읽지 못했다")
    refs = _dedupe(refs)
    rest = text[end:]
    violate = _VIOLATE.match(rest)
    if violate:
        tail = rest[violate.end():]
        found = [("violation", ref) for ref in refs]
        cut = _CONTINUATION.search(tail)
        if cut:
            head = tail[:cut.start()]
            if _ARTICLE_MENTION.search(head) or "위반" in head:
                raise Unreadable("위반 뒷글에 조문 번호나 또 다른 위반이 있다")
            more = read_sentence(tail[cut.end():], known, allow_law, prior=refs)
            if any(relation != "violation" for relation, _ in more):
                raise Unreadable("위반 뒤에 위반이 아닌 문장이 이어진다")
            return found + more
        if "위반" in tail:
            raise Unreadable("위반 뒷글에 또 다른 위반이 있다")
        if _ARTICLE_MENTION.search(tail):
            if re.search(r"거나|또는", tail) or not _tail_articles_only_modify(tail, known, allow_law, refs):
                raise Unreadable("위반 뒷글의 조문 번호가 꾸밈이 아니다")
        modifier = re.search(r"에\s*따(?:른|라)", tail)
        if modifier and _QUALIFIER_PHRASE.search(tail[modifier.end():]):
            raise Unreadable("뒷글에 자격 설명이 있다")
        return found
    follow = _FOLLOW.match(rest)
    if follow:
        phrase = rest[follow.end():]
        if _ARTICLE_MENTION.search(phrase) or _QUALIFIER.search(phrase) or _QUALIFIER_PHRASE.search(phrase) or not _BASIS_END.search(phrase):
            raise Unreadable("'에 따른' 뒷글이 의무 불이행 모양이 아니다")
        return [("basis", ref) for ref in refs]
    raise Unreadable("대상 뒤가 '을/를 위반' 또는 '에 따른' 이 아니다")


# ------------------------------------------------------------------ 형량 (T2)
_AMOUNT = r"(?:\d[\d,]*\s*(?:억|천|백|만)*\s*)+원"
_TERM = r"\d+\s*(?:년|개월)"
_SANCTION = re.compile(rf"(?<![\d,])(?:{_AMOUNT}|{_TERM})\s*(?:이하|이상)\s*의?\s*(?:징역|금고|벌금|구류|과료|과태료)")
_LEAD = re.compile(r"(?:(?:사형|무기)(?:징역|금고)?\s*(?:ㆍ|·|,|또는|이나)\s*)+$")
_LEFTOVER = re.compile(rf"(?:{_AMOUNT}|{_TERM})(?:\s*(?:이하|이상))?\s*의?[,ㆍ·또는\s]*$|(?:사형|무기)[,ㆍ·또는\s]*$")
_FRAGMENT = re.compile(r"(?:\d+\s*배|\d+\s*분의\s*\d+)\s*(?:이하|이상)?\s*의?\s*(?:징역|금고|벌금|구류|과료|과태료)?\s*(?:또는|이나|ㆍ|·|,|과|와)?\s*$")   # R7: 배·분율 형량
_NOUN_END = re.compile(r"(?:징역|금고|벌금|구류|과료|과태료)\s*(?:또는|이나|ㆍ|·|,)\s*$")                                         # R7: 앞 형량 조각
_SANCTION_END = re.compile(r"(?:에\s*처한다|에\s*처함|을\s*부과한다|를\s*부과한다|을\s*부과함|를\s*부과함)")
_PUNISH = ("징역", "금고", "벌금", "구류", "과료")


def find_sanction(text: str) -> Optional[Tuple[str, int, str]]:
    """형량 전체 글과 시작 위치, 종류(형벌/과태료). 형량 앞에 숫자·단위·무기·사형이 남으면 Unreadable, 형량이 없으면 None."""
    match = _SANCTION.search(text)
    if not match:
        return None
    start = match.start()
    lead = _LEAD.search(text[:start])
    if lead:
        start = lead.start()
    before = text[:start].rstrip()
    if _LEFTOVER.search(before):
        raise Unreadable("형량 앞에 숫자·단위·무기·사형이 남는다")
    if _FRAGMENT.search(before) or _NOUN_END.search(before):
        raise Unreadable("형량 앞에 배·분율이나 앞 형량 조각이 남는다")
    end = _SANCTION_END.search(text, match.start())
    found = text[start:end.start() if end else len(text)].strip(" ,.")
    return found, start, ("형벌" if any(word in found for word in _PUNISH) else "과태료")


def kst_today() -> str:
    from scripts.core.relations import doc
    return doc.now_iso()[:10]


# ------------------------------------------------------------------ 조문 → 항·호
def _circled_number(char: str) -> int:
    code = ord(char)
    if 0x2460 <= code <= 0x2473:
        return code - 0x245F
    if 0x3251 <= code <= 0x325F:
        return code - 0x3251 + 21
    return code - 0x32B1 + 36


def _is_deleted(text: str) -> bool:
    return bool(re.match(r"^삭제(?![가-힣])", text.strip())) or not text.strip()


def split_provisions(content: str) -> List[dict]:
    """조문 본문 → [{paragraph, item, text, head}]. 삭제된 항·호는 건너뛴다. 개정 표시·주석(T1)은 먼저 뗀다.

    `head` 는 그 항의 글(호가 딸린 항이면 형량이 적힌 머리글). 호가 없는 항은 자기 글이 대상이자 머리글이다."""
    paragraphs: List[dict] = []
    for raw in str(content or "").splitlines():
        line = _HEADING.sub("", raw, count=1) if not paragraphs else raw
        line = clean_text(line)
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
                paragraphs.append({"paragraph": number, "text": part[1:].strip() if number else part, "items": []})
            continue
        target = paragraphs[-1]["items"][-1] if paragraphs[-1]["items"] else paragraphs[-1]   # 목(가. 나.)·이어진 줄
        target["text"] = f"{target['text']} {line}"
    out = []
    for paragraph in paragraphs:
        head = " ".join(paragraph["text"].split())
        if _is_deleted(head) and not paragraph["items"]:
            continue
        items = [{"item": i["item"], "text": " ".join(i["text"].split())} for i in paragraph["items"]]
        items = [i for i in items if not _is_deleted(i["text"])]
        if paragraph["items"] and items:
            out += [{"paragraph": paragraph["paragraph"], "item": i["item"], "text": i["text"], "head": head} for i in items]
        elif not paragraph["items"]:
            out.append({"paragraph": paragraph["paragraph"], "item": None, "text": head, "head": head})
    return out


def _split_effective_lines(content: str, today: str) -> Tuple[str, List[dict], bool, Optional[str]]:
    """P4: `[시행일: 날짜] 조문` 줄을 본문에서 떼고 (본문, 아직 시행 전인 줄이 가리키는 곳들, 읽지 못함 여부, 그중 가장 이른 시행일)."""
    kept, pending, unreadable, earliest = [], [], False, None
    heading = _HEADING_NUMBER.match(str(content or "").lstrip())
    article = f"{int(heading.group(1))}" + (f".{int(heading.group(2))}" if heading.group(2) else "") if heading else None
    for line in str(content or "").splitlines():
        match = _EFFECTIVE_LINE.match(" ".join(_ANGLE.sub(" ", line).split()))
        if not match:
            if "[시행일" in line or "[ 시행일" in line:   # R6: 읽지 못한 시행일 글은 그 조문 전체를 unparsed 로
                unreadable = True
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


def _after_sanction(text: str, start: int) -> str:
    """형량이 끝나는 "에 처한다·을 부과한다" 뒤 글(그 말이 없으면 빈 글)."""
    end = _SANCTION_END.search(text, start)
    return text[end.end():] if end else ""


def _unparsed(origin: dict, text: str, reason: str) -> dict:
    return {"type": "unparsed", "from": origin, "text": text[:200], "reason": reason}


def parse_penalties_dated(content: str, today: Optional[str] = None, known: Optional[set] = None) -> Tuple[List[dict], Optional[str]]:
    """벌칙·과태료 조문 본문 → (간선, 시행 전이라 뺀 항·호의 가장 이른 시행일). 조문 키(`to.key`)는 호출한 쪽이 붙인다.

    항·호마다 글 전체가 M1~M3 에 맞으면 `형벌`/`과태료` 간선(`relation`·`to`·`sanction`[·`condition`])을 만들고 아니면 `unparsed` 하나.
    T3: 호가 있는 항의 머리글(형량 앞)에 조문 번호가 있으면 그 항의 모든 호를 unparsed. 절차 항·삭제 항은 결과에 없다.
    `today`(YYYY-MM-DD, 기본 오늘 KST)는 `[시행일: …]` 줄이 아직 시행 전인지 가리는 기준이다."""
    today = today or kst_today()
    body, pending, unreadable, earliest = _split_effective_lines(content, today)
    if unreadable:
        return [_unparsed({"article": None, "paragraph": None, "item": None}, "", "시행일 줄이 가리키는 곳을 읽지 못함")], earliest
    edges: List[dict] = []
    for provision in split_provisions(body):
        origin = {"article": None, "paragraph": provision["paragraph"], "item": provision["item"]}
        if pending and _covered(origin, pending):
            continue
        text = provision["text"]
        is_item = provision["item"] is not None
        try:
            sanction = find_sanction(provision["head"] if is_item else text)
        except Unreadable as exc:
            edges.append(_unparsed(origin, text, str(exc)))
            continue
        if sanction is None:
            if not is_item and _PROCEDURE.search(text):
                continue
            edges.append(_unparsed(origin, text, "형량을 읽지 못함"))
            continue
        found, start, kind = sanction
        if is_item:
            head = provision["head"]
            if _ARTICLE_MENTION.search(head[:start]):
                edges.append(_unparsed(origin, text, "머리글에 조문 번호가 있다"))
                continue
            if _SANCTION.search(_after_sanction(head, start)):
                edges.append(_unparsed(origin, text, "머리글 형량 뒤에 다른 형량이 있다"))
                continue
            sentence = text
        else:
            if _after_sanction(text, start) and (_ARTICLE_MENTION.search(_after_sanction(text, start)) or _SANCTION.search(_after_sanction(text, start))):
                edges.append(_unparsed(origin, text, "형량 뒤에 조문 번호나 다른 형량이 있다"))
                continue
            sentence = text[:start]
        try:
            read = read_sentence(sentence, known)
        except Unreadable as exc:
            edges.append(_unparsed(origin, text, str(exc)))
            continue
        for relation, ref in read:
            edge = {"type": kind, "relation": relation, "from": origin,
                    "to": {"key": None, **{k: ref[k] for k in ("article", "paragraph", "item", "part")}}, "sanction": found, "text": text}
            if ref.get("condition"):
                edge["condition"] = ref["condition"]
            edges.append(edge)
    return edges, earliest


# ------------------------------------------------------------------ 시행령 과태료 별표 표 (B1~B8)
_MARKER = re.compile(r"^\s*(?:[가-힣](?:의\d+)?\s*\.|\d+\s*\))\s*")
_GROUP_HEAD = re.compile(r"^[가-힣](?:의\d+)?\s*\.\s")
_SUB_HEAD = re.compile(r"^\d+\s*\)\s")
_ORDINAL = re.compile(r"(\d)\s*차")
_UNIT_PAREN = re.compile(r"\(\s*(?:단위\s*[:：]\s*)?(만원|천원|억원|원)\s*\)|단위\s*[:：]\s*(만원|천원|억원|원)")
_PLAIN_NUMBER = re.compile(r"^\d[\d,]*$")
_INLINE_AMOUNT = re.compile(rf"^{_AMOUNT}$")
_OWN_ARTICLE = re.compile(r"제\s*\d+\s*(?:조|항|호)")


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


def _unit_of(text: str) -> Optional[str]:
    match = _UNIT_PAREN.search(text or "")
    return (match.group(1) or match.group(2)) if match else None


def inline_won(text: str) -> Optional[int]:
    """"100만원"·"1천만원"·"1억5천만원" → 원 단위 정수. 칸 안에 단위가 든 글이 아니면 None."""
    text = " ".join((text or "").split())
    if not _INLINE_AMOUNT.match(text):
        return None
    scale = {"억": 100000000, "천": 1000, "백": 100, "만": 10000}
    total = section = 0
    current: Optional[int] = None
    for match in re.finditer(r"(\d[\d,]*)|(억|천|백|만)", text.replace("원", "")):
        if match.group(1):
            current = int(match.group(1).replace(",", ""))
        elif match.group(2) in ("천", "백"):
            section += (current or 1) * scale[match.group(2)]
            current = None
        else:
            total += (section + (current or 0)) * scale[match.group(2)]
            section, current = 0, None
    return total + section + (current or 0)


def _parse_amounts(raw: List[str], unit: Optional[str]) -> Tuple[Optional[List[str]], Optional[str]]:
    """1·2·3차 칸이 모두 숫자와 단위로 읽힐 때만 (amounts, unit). 아니면 (None, None)."""
    if len(raw) != 3 or not all(raw):
        return None, None
    if all(_PLAIN_NUMBER.match(a) for a in raw) and unit:
        return [a.replace(",", "") for a in raw], unit
    won = [inline_won(a) for a in raw]
    if all(w is not None for w in won):
        return [str(w) for w in won], "원"
    return None, None


_ORDINAL_CELL = re.compile(r"^\s*(\d)\s*차(?:\s*(?:위반|이상))*\s*(?:\(\s*(?:단위\s*[:：]\s*)?(?:만원|천원|억원|원)\s*\))?\s*$")
_UNIT_CELL = re.compile(r"^\s*\(?\s*(?:단위\s*[:：]\s*)?(?:만원|천원|억원|원)\s*\)?\s*$")


def _find_header(cells: List[dict], before_text: str) -> Optional[dict]:
    """머리글 칸 위치. 둘째 줄(1차·2차·3차)은 그 줄의 칸이 모두 금액 머리글 아래에 있고 "N차(이상)"·단위뿐일 때만 머리글이다(R9)."""
    violation = next((c for c in cells if "위반행위" in _text(c) and "횟수" not in _text(c) and c["row"] <= 2), None)
    basis = next((c for c in cells if "근거" in _text(c) and c["row"] <= 2), None)
    if not violation or not basis:
        return None
    last = max(violation["row"] + int(violation.get("row_span") or 1), basis["row"] + int(basis.get("row_span") or 1)) - 1
    detail = amount_col = amount_cell = None

    def scan(max_row: int):
        nonlocal detail, amount_col, amount_cell
        for cell in cells:
            if cell["row"] > max_row:
                continue
            text = _text(cell)
            if "세부" in text and detail is None:
                detail = cell["column"]
            elif ("금액" in text or text.startswith("과태료")) and "위반행위" not in text and amount_col is None:
                amount_col, amount_cell = cell["column"], cell

    scan(last)
    second = [c for c in cells if c["row"] == last + 1]
    covered = {c["row"] for c in cells if c["row"] <= last and c is not violation and c is not basis
               and c["row"] + int(c.get("row_span") or 1) - 1 > last}
    row_cells = [c for c in second if c["column"] not in {k for cc in cells if cc["row"] <= last and cc["row"] + int(cc.get("row_span") or 1) - 1 > last
                                                           for k in range(cc["column"], cc["column"] + int(cc.get("column_span") or 1))}]
    pure = bool(row_cells) and all(_ORDINAL_CELL.match(_text(c)) or _UNIT_CELL.match(_text(c)) for c in row_cells)
    if pure and amount_cell is not None:
        low, high = amount_cell["column"], amount_cell["column"] + int(amount_cell.get("column_span") or 1)
        pure = all(low <= c["column"] < high for c in row_cells)
    header_rows = last + (1 if pure and (amount_cell is not None or any(_ORDINAL_CELL.match(_text(c)) for c in row_cells)) else 0)
    ordinals: Dict[int, int] = {}
    unit = None
    for cell in cells:
        if cell["row"] > header_rows:
            continue
        text = _text(cell)
        ordinal = _ORDINAL_CELL.match(text)
        if ordinal:
            ordinals.setdefault(int(ordinal.group(1)), cell["column"])
        unit = unit or _unit_of(text)
    unit = unit or _unit_of(before_text)
    if sorted(ordinals) == [1, 2, 3]:
        return {"violation": violation["column"], "basis": basis["column"], "detail": detail,
                "amounts": [ordinals[1], ordinals[2], ordinals[3]], "single": None, "unit": unit, "last_row": header_rows}
    if amount_col is not None:
        return {"violation": violation["column"], "basis": basis["column"], "detail": detail, "amounts": [],
                "single": amount_col, "unit": unit, "last_row": header_rows}
    return None


def _split_packed(violation_raw: str, basis_raw: str, amount_raw: str) -> Optional[List[tuple]]:
    """한 칸에 여러 행이 뭉친 표(B6): 위반행위·근거·금액의 묶음 수가 모두 같을 때만 [(위반행위, 근거, 금액)] 로 나눈다."""
    lines = [line.strip() for line in violation_raw.splitlines() if line.strip()]
    heads = [line for line in lines if _GROUP_HEAD.match(line)]
    if len(heads) < 2 or len(heads) != len(lines):
        return None
    bases = re.findall(r"법\s*제[^법]*?(?=\s*법\s*제|$)", " ".join(basis_raw.split()))
    amounts = re.findall(_AMOUNT, " ".join(amount_raw.split()))
    if not (len(heads) == len(bases) == len(amounts)):
        return None
    return list(zip(heads, [b.strip() for b in bases], amounts))


def parse_fine_schedule(blocks: List[dict], known: Optional[set] = None) -> Dict[str, object]:
    """과태료 부과기준 별표의 `document_blocks` → {"rows": [...], "unread": [...], "tables": 읽은 표 수, "skipped_tables": 못 읽은 표 수}.

    행(`rows`)마다 위반행위·근거 법조문(`basis`)·대상(`refs` = [(relation, 표기)] 또는 None)·금액(`amount_text` 는 칸 글 그대로,
    `amounts` 는 1·2·3차가 모두 숫자와 단위로 읽힐 때만)을 담는다. 못 읽은 표·표 밖으로 나온 행은 `unread` 에 이유와 함께 남는다."""
    rows: List[dict] = []
    unread: List[dict] = []
    tables = skipped = 0
    table_no = -1
    before_text = ""
    for block in blocks or []:
        if block.get("kind") != "table" or not block.get("cells"):
            text = " ".join(str(block.get("text") or "").split())
            if table_no >= 0 and re.match(r"^(?:[가-힣](?:의\d+)?\s*\.|\d+\s*\))\s", text):
                unread.append({"reason": "표 밖으로 나온 행", "text": text[:200]})
            elif "단위" in text:
                before_text = text
            continue
        table_no += 1
        cells = block["cells"]
        header = _find_header(cells, before_text)
        before_text = ""
        if not header:
            skipped += 1
            unread.append({"reason": "머리글 없는 표", "text": _text(min(cells, key=lambda c: (c["row"], c["column"])))[:200]})
            continue
        tables += 1
        rows += _table_rows(_grid(cells), header, table_no, unread, known)
    return {"rows": rows, "unread": unread, "tables": tables, "skipped_tables": skipped}


_OWN_HEAD = re.compile(r"^\s*(?:(\d+)|([가-힣]))\s*\)\s*")   # 세부내용 칸의 1) 2) (1단) / 가) 나) (2단)


def _law_cited(body: str) -> bool:
    """글에서 처음 나오는 `제N조` 앞에 "법"이 붙어 있는가(법이 아닌 시행령 조문을 법 조문으로 읽지 않으려는 확인)."""
    match = re.search(r"제\s*\d+\s*조", text_without_parens(body))
    return bool(match) and re.search(r"법\s*$", text_without_parens(body)[:match.start()]) is not None


def _read_row_target(own: Optional[str], level: int, parent: Optional[str], group: Optional[str],
                     known: Optional[set] = None) -> Tuple[Optional[list], Optional[str]]:
    """별표 행의 대상. B2: 하위 행 자기 글(괄호 밖)에 조문이 있으면 그것을 `read_sentence` 로 읽는다.

    - 자기 조문이 없으면: 2단(가) 나))은 바로 위 1단 글, 아니면 묶음 글.
    - 자기 조문이 있는데 법 조문이 아니거나(시행령 조문 등) 못 읽으면 묶음 글을 쓰지 않고 unparsed(R10, 1단·2단 같음).
    행의 글에서 조문 번호를 골라내지 않는다."""
    def attempt(text: Optional[str]):
        if not text:
            return None, "대상 글이 없다"
        try:
            return read_sentence(_MARKER.sub("", text, count=1), known, allow_law=True), None
        except Unreadable as exc:
            return None, str(exc)

    if own is None:
        return attempt(group)
    body = _OWN_HEAD.sub("", own, count=1)
    if not _OWN_ARTICLE.search(text_without_parens(body)):
        return attempt(parent if level == 2 and parent else group)
    if not _law_cited(body):
        return None, "하위 행의 조문이 법 조문인지 알 수 없다"
    try:
        return read_sentence(body, known, allow_law=True), None
    except Unreadable as exc:
        return None, f"하위 행의 자기 조문을 읽지 못함({exc})"


def _table_rows(grid: Dict[tuple, dict], header: dict, table_no: int, unread: List[dict], known: Optional[set] = None) -> List[dict]:
    out: List[dict] = []
    last_row = max(row for row, _ in grid)
    group: Optional[dict] = None
    parent: Optional[str] = None
    for r in range(header["last_row"] + 1, last_row + 1):
        vcell = grid.get((r, header["violation"]))
        if vcell is None:
            continue
        vtext = _text(vcell)
        bcell = grid.get((r, header["basis"]))
        btext = _text(bcell)
        dtext = _text(grid.get((r, header["detail"]))) if header["detail"] is not None else ""
        if header["single"] is not None:
            raw_amounts = [_text(grid.get((r, c))) for c in (header["single"],)]
        else:
            raw_amounts = [_text(grid.get((r, c))) for c in header["amounts"]]
        if vcell["row"] == r and not _SUB_HEAD.match(vtext):
            group = {"text": vtext, "basis": btext}
            parent = None
        head = _OWN_HEAD.match(dtext)
        if head:
            own, level = dtext, 1 if head.group(1) else 2
        elif _SUB_HEAD.match(vtext):
            own, level = vtext, 1
        else:
            own, level = None, 0
        if level == 1:
            parent = _OWN_HEAD.sub("", own, count=1) if _OWN_ARTICLE.search(text_without_parens(_OWN_HEAD.sub("", own, count=1))) else None
        if not any(raw_amounts):
            continue
        if re.match(r"^(?:[가-힣](?:의\d+)?\s*\.\s*)?삭제(?![가-힣])", vtext):
            continue
        rowid = table_no * 1000 + r
        if "\n" in str(vcell.get("text") or "") and header["single"] is not None:
            packed = _split_packed(str(vcell.get("text") or ""), str((bcell or {}).get("text") or ""),
                                   str(grid.get((r, header["single"]), {}).get("text") or ""))
            if packed is None:
                unread.append({"reason": "한 칸에 여러 행이 뭉쳐 있어 나눌 수 없음", "text": vtext[:200]})
                continue
            for sub, (head_text, basis_text, amount) in enumerate(packed):
                out.append(_build_row(rowid, head_text, read_target(head_text, known), basis_text, [amount], header["unit"], sub))
            continue
        refs_reason = _read_row_target(own if level else None, level, parent, group["text"] if group else None, known) if level else read_target(vtext, known)
        display = f"{group['text']} {vtext}" if (_SUB_HEAD.match(vtext) and group) else vtext
        basis_text = btext or (group["basis"] if (group and level) else "")
        out.append(_build_row(rowid, " ".join(f"{display} {dtext}".split()), refs_reason, basis_text, raw_amounts, header["unit"], None))
    return out


def read_target(text: str, known: Optional[set] = None) -> Tuple[Optional[list], Optional[str]]:
    try:
        return read_sentence(_MARKER.sub("", text, count=1), known, allow_law=True), None
    except Unreadable as exc:
        return None, str(exc)


def _build_row(rowid: int, text: str, refs_reason: Tuple[Optional[list], Optional[str]], basis_text: str, raw_amounts: List[str],
               unit: Optional[str], sub: Optional[int]) -> dict:
    """B3: 대상은 `read_sentence`(M1~M3)로만 읽는다. `text` 는 위반행위 글 전체(합친 칸 글 + 자기 세부내용)."""
    refs, reason = refs_reason
    basis, basis_reason = None, None
    if not basis_text:
        basis_reason = "근거 법조문이 비어 있다"
    else:
        try:
            parsed = parse_targets(basis_text, allow_law=True)
            if len(parsed) == 1:
                basis = {k: parsed[0][k] for k in ("article", "paragraph", "item")}
            else:
                basis_reason = "근거 법조문이 둘 이상이다"
        except Unreadable as exc:
            basis_reason = f"근거 법조문을 읽지 못함({exc})"
    amounts, amount_unit = _parse_amounts(raw_amounts, unit)
    return {"row": rowid, "sub": sub, "text": text, "basis_text": basis_text, "basis": basis, "basis_reason": basis_reason,
            "refs": refs, "reason": reason, "amount_text": raw_amounts, "amounts": amounts, "unit": amount_unit}
