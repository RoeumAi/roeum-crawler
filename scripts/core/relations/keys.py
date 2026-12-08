"""관계 문서의 키 규칙(설계 5-2). 순수 함수만 둔다.

| 대상 | 키 | 예 |
|---|---|---|
| 법령 | law:{법령ID} | law:001872 |
| 법령 조문 | law:{법령ID}:{조 번호} (가지 조는 76.3, 별표는 별표7) | law:001872:76.3 |
| 우리 DB에 없는 법령의 조문 | lawname:{정규화 이름}:{조 번호} | lawname:민법:750 |
| 행정규칙 | adrule:{행정규칙ID} | adrule:22131 |
"""
import re
import unicodedata
from typing import Optional, Tuple

# 가운뎃점으로 쓰이는 글자들: . · ㆍ ‧ ・ ． ･ ∙ ᆞ • ⋅
# 가운뎃점으로 쓰이는 글자의 유니코드 이름 끝말. ㆍ는 NFKC 뒤 'HANGUL JUNGSEONG ARAEA' 가 된다
_DOT_NAME_ENDINGS = ("MIDDLE DOT", "RAISED DOT", "SINOLOGICAL DOT", "DOT OPERATOR", "BULLET", "BULLET OPERATOR",
                     "HYPHENATION POINT", "ARAEA")
_NAME_NOISE = re.compile(r"(?<!\d)\.(?!\d)")
_CLAUSE = re.compile(r"제(\d+)조(?:의(\d+))?(?:제(\d+)항)?(?:제(\d+)호(?:의(\d+))?)?")


def _is_dot(char: str) -> bool:
    name = unicodedata.name(char, "")
    return char == "." or (" WITH " not in name and name.endswith(_DOT_NAME_ENDINGS))


def normalize_name(name: str) -> str:
    """법령 이름 비교·키용(띄어쓰기·가운뎃점 모양 차이 무시, 마침표를 가운뎃점으로 쓴 인용 포함). 이름 비교는 이 함수만 쓴다.

    전각·호환 글자는 먼저 NFKC 로 맞춘다. 숫자에 붙은 점은 '.' 하나로 남긴다('5.18'·'5ㆍ18'·'5..18' → '5.18'.
    지우면 '518' 이 되어 다른 수와 섞인다). 이 규칙을 바꾸면 `doc.PARSER_VERSION` 을 올린다.
    """
    text = unicodedata.normalize("NFKC", name or "")
    dotted = "".join("." if _is_dot(c) else c for c in text if not c.isspace())
    return _NAME_NOISE.sub("", re.sub(r"\.{2,}", ".", dotted))


def article_number(number, branch=None) -> Optional[str]:
    """API 조 번호("0011", "7")와 가지 번호("00", "2")를 크롤러 article_number 모양("11", "7.2")으로.

    별표("별표7")와 이미 정규화된 값("76.3")은 그대로 둔다. 읽을 수 없으면 None.
    """
    text = str(number if number is not None else "").strip()
    if not text:
        return None
    if text.startswith("별표"):
        return text
    if "." in text:
        head, _, tail = text.partition(".")
        branch = tail
        text = head
    if not text.isdigit():
        return None
    main = str(int(text))
    tail = str(branch if branch is not None else "").strip()
    if tail.isdigit() and int(tail) > 0:
        return f"{main}.{int(tail)}"
    return main


def law_key(law_id: str) -> str:
    return f"law:{law_id}"


def article_key(law_id: str, article: Optional[str]) -> str:
    return f"law:{law_id}:{article}" if article else law_key(law_id)


def lawname_key(name: str, article: Optional[str] = None) -> str:
    return f"lawname:{normalize_name(name)}:{article}" if article else f"lawname:{normalize_name(name)}"


def adrule_key(adrule_id: str) -> str:
    return f"adrule:{adrule_id}"


def parse_clause(text: str) -> Tuple[Optional[str], Optional[int], Optional[object]]:
    """조항호목 글("제17조제1항제5호", "제43조의2제1항")을 (조 번호, 항, 호)로.

    조 번호는 article_number 모양("17", "43.2"). 항·호가 없으면 None. 호의 가지("제5호의2")는 "5.2" 글로 둔다.
    조를 읽지 못하면 (None, None, None).
    """
    match = _CLAUSE.search(text or "")
    if not match:
        return None, None, None
    article, branch, paragraph, item, item_branch = match.groups()
    number = article_number(article, branch)
    item_value = None
    if item is not None:
        item_value = f"{int(item)}.{int(item_branch)}" if item_branch else int(item)
    return number, int(paragraph) if paragraph else None, item_value


def as_list(value) -> list:
    """법제처 JSON 은 같은 칸이 객체일 때도 배열일 때도 있다. 항상 배열로."""
    if value in (None, "", {}):
        return []
    return value if isinstance(value, list) else [value]
