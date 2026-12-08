"""관계 문서의 키 규칙(설계 5-2). 순수 함수만 둔다.

| 대상 | 키 | 예 |
|---|---|---|
| 법령 | law:{법령ID} | law:001872 |
| 법령 조문 | law:{법령ID}:{조 번호} (가지 조는 76.3, 별표는 별표7) | law:001872:76.3 |
| 우리 DB에 없는 법령의 조문 | lawname:{정규화 이름}:{조 번호} | lawname:민법:750 |
| 행정규칙 | adrule:{행정규칙ID} | adrule:22131 |
"""
import re
from typing import Optional, Tuple

# 공백과 가운뎃점 자리에 섞여 쓰이는 글자: . · (U+00B7) ㆍ(U+318D) ‧(U+2027) ・(U+30FB)
# 가운뎃점으로 쓰이는 글자들: . · ㆍ ‧ ・ ． ･ ∙
_DOTS = re.compile(r"[.\u00b7\u318d\u2027\u30fb\uff0e\uff65\u2219]")
_NAME_NOISE = re.compile(r"(?<!\d)\.(?!\d)")
_CLAUSE = re.compile(r"제(\d+)조(?:의(\d+))?(?:제(\d+)항)?(?:제(\d+)호(?:의(\d+))?)?")


def normalize_name(name: str) -> str:
    """법령 이름 비교·키용(띄어쓰기·가운뎃점 모양 차이 무시, 마침표를 가운뎃점으로 쓴 인용 포함). 이름 비교는 이 함수만 쓴다.

    숫자에 붙은 점은 '.' 하나로 남긴다('5.18'·'5ㆍ18' → '5.18'. 지우면 '518' 이 되어 다른 수와 섞인다).
    """
    spaced_out = re.sub(r"\s", "", _DOTS.sub(".", name or ""))
    return _NAME_NOISE.sub("", spaced_out)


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
