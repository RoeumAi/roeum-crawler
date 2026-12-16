"""법령 제2조(정의) 조문에서 용어 정의를 뽑는 순수 함수(crawler#127 1단계, 설계 `2026-11-30 법령 수집 범위 점검` P3).

입력은 `law` 컬렉션 조문 행의 `content`(한 줄이 항·호·목 하나, 앞줄이 `제2조(정의)`) 글 하나다. DB·네트워크를 쓰지 않는다.

뽑는 모양
- `"용어"란 … 말한다` 꼴의 호·목·항 하나가 정의 하나. `"갑", "을" 및 "병"이란 …` 처럼 용어가 여럿이면 용어마다 한 건(`group_terms` 에 같이 정의된 용어).
- 위치는 `제2조제1항제6호가목` 꼴(항 없는 조는 `제2조제3호`). 항·호·목 번호는 따로도 둔다.
- 정의 안 다른 법 인용(`「근로기준법」 제2조제1항제1호에 따른 …`)은 `references` 로 따로 센다. 정의 전체가 그 인용으로 대신하는 정의
  (`"근로자"란 「근로기준법」 제2조제1항제1호에 따른 근로자를 말한다`)는 `delegates_to` 에 인용 하나를 둔다 — 뜻의 원본은 그 조문이다.
- 읽지 못한 호는 `unread` 에 글째 남긴다(정의 조의 용어 목록 항 아래 호인데 정의 꼴이 아닌 것). 삭제 호는 `deleted_items` 로만 센다.

이 모듈은 `이하 "X"라 한다` 같은 약칭(정의 조 밖·정의 안)은 뽑지 않는다.
"""
import re
from dataclasses import dataclass, field
from typing import List, Optional, Tuple

CIRCLED = "①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳㉑㉒㉓㉔㉕㉖㉗㉘㉙㉚㉛㉜㉝㉞㉟㊱㊲㊳㊴㊵㊶㊷㊸㊹㊺㊻㊼㊽㊾㊿"
_MOK_ORDER = "가나다라마바사아자차카타파하거너더러머버서어저처커터퍼허"

_HEAD_RE = re.compile(r"^제\s*(\d+)\s*조(?:의\s*(\d+))?\s*(?:\(([^)]*)\))?\s*")
_PARA_RE = re.compile(rf"^([{CIRCLED}])\s*")
_ITEM_RE = re.compile(r"^(\d+(?:의\d+)?)\.\s*")
_MOK_RE = re.compile(rf"^([{_MOK_ORDER}](?:의\d+)?)\.\s*")
_SUBMOK_RE = re.compile(rf"^(?:\d+|[{_MOK_ORDER}])\)\s*")
_AMEND_TAG_RE = re.compile(r"\s*<(?:개정|신설|삭제|전문개정|본조신설)[^<>]*>\s*")
_BRACKET_TAG_RE = re.compile(r"\s*\[(?:본조신설|전문개정|제목개정|시행일|종전)[^\]]*\]\s*")
_DELETED_RE = re.compile(r"^삭제\s*(?:<[^<>]*>)?\s*$")

_Q = "\"“”"
_TERM = rf"[{_Q}]([^{_Q}]+)[{_Q}]"
_TERMS_RE = re.compile(
    rf"^(?:[^{_Q}]{{0,30}}?에서\s+)?(?P<terms>{_TERM}(?:\s*(?:,|ㆍ|및|또는|과|와)\s*{_TERM})*)\s*"
    r"(?:이란|란|이라\s*함은|라\s*함은|이라\s*할\s*때에는|이라고\s*함은)\s*(?P<body>.*)$", re.S)
_TERM_ONE_RE = re.compile(_TERM)

_MOK_REF = rf"(?:\s*[{_MOK_ORDER}]\s*목)?"   # 실제 목 표지만 — '각 목' 의 '각' 은 표지가 아니다
_LAW_REF_RE = re.compile(r"「([^」]+)」\s*((?:제\s*\d+\s*조(?:의\s*\d+)?(?:\s*제\s*\d+\s*항)?(?:\s*제\s*\d+\s*호(?:의\s*\d+)?)?"
                         + _MOK_REF + r")?)")
_DELEGATE_RE = re.compile(
    r"^「(?P<law>[^」]+)」\s*(?P<art>제\s*\d+\s*조(?:의\s*\d+)?(?:\s*제\s*\d+\s*항)?(?:\s*제\s*\d+\s*호(?:의\s*\d+)?)?" + _MOK_REF + r")?"
    r"\s*(?:에\s*따른|에서\s*정의한|에서\s*정하는|에서\s*말하는)\s*(?P<what>.+?)(?:을|를)\s*(?:말한다|뜻한다)\.?$", re.S)
_PARA_LIST_HEAD_RE = re.compile(r"용어|뜻은|정의는")


@dataclass(frozen=True)
class Reference:
    """정의 안의 다른 법 인용 하나. `article` 은 `제2조제1항제1호` 꼴(조 없이 법 이름만이면 빈 문자열)."""
    law_name: str
    article: str


@dataclass(frozen=True)
class Definition:
    term: str
    definition: str                      # 용어 뒤 `란` 다음부터 호 끝까지(목 아래 줄은 `children` 에)
    location: str                        # 제2조제1항제6호가목
    article_no: int
    paragraph: Optional[int]
    item: Optional[str]                  # '6' · '6의2'
    sub_item: Optional[str]              # '가'
    children: Tuple[str, ...] = ()       # 호 아래 목·세목 줄(글자 그대로)
    group_terms: Tuple[str, ...] = ()    # 같은 정의를 같이 쓰는 용어(자기 포함, 하나면 빈 튜플)
    references: Tuple[Reference, ...] = ()
    delegates_to: Optional[Reference] = None
    law_name: str = ""
    law_id: str = ""


@dataclass
class Result:
    definitions: List[Definition] = field(default_factory=list)
    unread: List[Tuple[str, str]] = field(default_factory=list)   # (위치, 글)
    deleted_items: int = 0
    is_definition_article: bool = False                            # 제목에 '정의' 가 들어 있음
    article_title: str = ""


@dataclass
class _Node:
    kind: str                # 'head' | 'para' | 'item' | 'mok' | 'sub'
    label: str
    text: str
    children: List["_Node"] = field(default_factory=list)


def _clean(text: str) -> str:
    text = _AMEND_TAG_RE.sub(" ", text)
    text = _BRACKET_TAG_RE.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _label_number(label: str) -> Optional[int]:
    return CIRCLED.index(label) + 1 if label in CIRCLED else None


def _build_tree(content: str) -> Tuple[_Node, str, int]:
    """글 → 항·호·목 나무. 반환: (뿌리, 조 제목, 조 번호). 알아볼 수 없는 줄은 앞 노드의 이어진 글로 붙인다."""
    lines = [line.strip() for line in (content or "").splitlines() if line.strip()]
    title, article_no = "", 2
    if lines and lines[0].startswith("[") and lines[0].endswith("]"):   # 일일 수집 청크의 `[제2조(정의)]` 머리줄
        lines[0] = lines[0][1:-1]
    root = _Node("head", "", "")
    if lines:
        m = _HEAD_RE.match(lines[0])
        if m:
            article_no = int(m.group(1))
            title = (m.group(3) or "").strip()
            lines[0] = lines[0][m.end():].strip()
    stack: List[_Node] = [root]
    rank = {"head": 0, "para": 1, "item": 2, "mok": 3, "sub": 4}
    first = True
    for line in lines:
        if re.match(r"^\[\s*(?:시행일|종전)", line):   # 주석 줄(`[시행일 : …] 제2조제1호` 꼴 뒤 조문 표시 포함)은 앞 글에 붙이지 않고 버린다
            continue
        kind, label, text = None, "", line
        if (m := _PARA_RE.match(line)):
            kind, label, text = "para", m.group(1), line[m.end():]
        elif (m := _ITEM_RE.match(line)):
            kind, label, text = "item", m.group(1), line[m.end():]
        elif (m := _MOK_RE.match(line)):
            kind, label, text = "mok", m.group(1), line[m.end():]
        elif (m := _SUBMOK_RE.match(line)):
            kind, label, text = "sub", line[:m.end()].strip(), line[m.end():]
        if first and kind is None:
            first = False
            root.text = text
            continue
        first = False
        if kind is None:
            stack[-1].text = f"{stack[-1].text} {line}".strip()
            continue
        node = _Node(kind, label, text)
        while len(stack) > 1 and rank[stack[-1].kind] >= rank[kind]:
            stack.pop()
        # 목 앞의 부모가 항·호가 아닐 수 있다(호 없이 목이 바로 달림) — 가장 가까운 윗단계에 단다
        stack[-1].children.append(node)
        stack.append(node)
    return root, title, article_no


def _references(text: str) -> Tuple[Reference, ...]:
    seen, refs = set(), []
    for m in _LAW_REF_RE.finditer(text):
        ref = Reference(m.group(1).strip(), re.sub(r"\s+", "", m.group(2) or ""))
        if ref not in seen:
            seen.add(ref)
            refs.append(ref)
    return tuple(refs)


def _delegate(body: str, terms: Tuple[str, ...] = ()) -> Optional[Reference]:
    m = _DELEGATE_RE.match(body.strip())
    if not m:
        return None
    what = re.sub(r"\s+", "", m.group("what"))
    # 허용 목록: 인용한 조문의 용어를 **그대로** 가리킬 때만 위임이다 — 정의하는 용어 하나와 같거나(`"근로자"란 …에 따른 근로자`) 명사 하나이거나,
    # 같이 정의한 용어들을 그대로 나열한 꼴(`"근로자", "사용자" 및 "임금"란 …에 따른 근로자, 사용자 및 임금`). 괄호 제외·관형절·접속·
    # 둘째 인용처럼 뜻을 좁히거나 넓히는 꼴은 모두 위임이 아니다(references 만 남는다).
    normalized = tuple(re.sub(r"\s+", "", x) for x in terms)
    listed = [x for x in re.split(r",|및|또는", what) if x]
    # 조문 인용이 없으면(`「X법」에 따른 근로자`) 어느 조문의 뜻인지 알 수 없어 위임이 아니다.
    if not m.group("art"):
        return None
    if not ((len(normalized) == 1 and what == normalized[0])
            or (len(normalized) > 1 and sorted(listed) == sorted(normalized))):
        return None
    return Reference(m.group("law").strip(), re.sub(r"\s+", "", m.group("art") or ""))


def _flatten(node: _Node) -> List[str]:
    out = []
    for child in node.children:
        mark = {"mok": f"{child.label}. ", "item": f"{child.label}. "}.get(child.kind, f"{child.label} " if child.kind == "sub" else "")
        out.append(f"{mark}{_clean(child.text)}".strip())
        out.extend(_flatten(child))
    return out


def _location(article_no: int, para: Optional[_Node], item: Optional[_Node], mok: Optional[_Node]) -> str:
    out = f"제{article_no}조"
    if para is not None:
        number = _label_number(para.label)
        out += f"제{number}항"
    if item is not None:
        out += f"제{item.label}호"
    if mok is not None:
        out += f"{mok.label}목"
    return out


def _definition_from(node: _Node, *, article_no: int, para, item, mok, law_name: str, law_id: str) -> List[Definition]:
    text = _clean(node.text)
    m = _TERMS_RE.match(text)
    if not m:
        return []
    terms = tuple(t.strip() for t in _TERM_ONE_RE.findall(m.group("terms")) if t.strip())
    if not terms:
        return []
    body = m.group("body").strip()
    if not body:
        return []
    children = tuple(_flatten(node))
    delegates = _delegate(body, terms) if not children else None
    refs = _references(" ".join([body, *children]))
    para_number = _label_number(para.label) if para is not None else None
    location = _location(article_no, para, item, mok)
    return [Definition(term=t, definition=body, location=location, article_no=article_no, paragraph=para_number,
                       item=item.label if item is not None else None, sub_item=mok.label if mok is not None else None,
                       children=children, group_terms=terms if len(terms) > 1 else (), references=refs,
                       delegates_to=delegates, law_name=law_name, law_id=law_id) for t in terms]


def extract_definitions(content: str, *, law_name: str = "", law_id: str = "", article_title: str = "") -> Result:
    """제2조(정의) 글 하나에서 용어 정의를 뽑는다. 제목에 '정의' 가 없는 조(시행령의 적용 범위 등)는 뽑지 않는다.

    그런 조의 `"대통령령으로 정하는 한도"란 …` 은 용어 정의가 아니라 위임 사항의 풀이라서, 뽑으면 용어 사전이 흐려진다."""
    root, title, article_no = _build_tree(content)
    title = title or article_title
    result = Result(is_definition_article="정의" in title, article_title=title)
    if not result.is_definition_article:
        return result

    def read(node: _Node, para, item, mok) -> bool:
        defs = _definition_from(node, article_no=article_no, para=para, item=item, mok=mok, law_name=law_name, law_id=law_id)
        result.definitions.extend(defs)
        return bool(defs)

    def visit_items(parent: _Node, para, is_list: bool) -> None:
        for child in parent.children:
            if child.kind != "item":
                continue
            if _DELETED_RE.match(_clean(child.text)):
                result.deleted_items += 1
                continue
            if read(child, para, child, None):
                for mok in child.children:      # 호가 정의여도 그 아래 목이 `"용어"란` 꼴이면 따로 읽는다
                    if mok.kind == "mok":
                        read(mok, para, child, mok)
                continue
            # 호 자체가 정의가 아니면 그 아래 목에서 정의를 찾는다
            found = False
            for mok in child.children:
                if mok.kind == "mok" and read(mok, para, child, mok):
                    found = True
            if not found and is_list and result.is_definition_article:
                result.unread.append((_location(article_no, para, child, None), _clean(child.text)))

    # 항 없이 머리줄에 정의가 바로 오거나 호가 바로 달린 조
    if root.text and read(root, None, None, None):
        pass
    head_is_list = bool(_PARA_LIST_HEAD_RE.search(root.text))
    if any(c.kind == "item" for c in root.children):
        visit_items(root, None, head_is_list or not root.text)
    for para in (c for c in root.children if c.kind == "para"):
        if read(para, para, None, None):
            continue
        visit_items(para, para, bool(_PARA_LIST_HEAD_RE.search(para.text)))
    return result
