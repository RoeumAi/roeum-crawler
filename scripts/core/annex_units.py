"""법령 상세 응답 `별표단위` 를 읽는 작은 공용 규칙 — 서식 목록(law_meta)이 쓰고, 구분·번호 판정은 별표 수집(lawgokr_annex)도 함께 쓴다.

순수 함수만 둔다(프로젝트의 다른 모듈을 import 하지 않는다).
"""
import html
import re
import unicodedata
from typing import Optional

DOWNLOAD_BASE = "https://www.law.go.kr"
LINK_KEYS = ("별표서식PDF파일링크", "별표서식파일링크")


# 삭제 자리 제목의 날짜(괄호 없이 붙기도 한다), 괄호로 감싼 주석, 앞에 붙는 '[별지 제3호서식]'·'별표 2' 머리
_DELETED_DATE = re.compile(r"(?<!\d)(?:\d{4}|\d{2})\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}(?!\d)")
_NOTE = re.compile(r"<[^<>]*>|\([^()]*\)|\[[^\[\]]*\]|〈[^〈〉]*〉|《[^《》]*》|【[^【】]*】|〔[^〔〕]*〕")
_LABEL_PREFIX = re.compile(r"^\s*[\[<(〈【]?\s*별\s*(?:지|표)\s*(?:제?\s*\d+\s*(?:호)?(?:\s*의\s*\d+)?)?\s*(?:서식)?\s*[\]>)〉】]?\s*[.:]?")


def _letters(text: str) -> str:
    """기호·공백을 뺀 글자."""
    return "".join(c for c in text if unicodedata.category(c)[0] not in "PSZC")


def is_deleted_title(title: str) -> bool:
    """삭제 자리의 제목인가 — '삭제' 뒤에 날짜나 괄호로 감싼 주석만 남는 경우('삭제', '<삭제>', '삭제 <개정 2017.6.28>',
    '[별지 제3호서식] 삭제'). '삭제신청서'·'삭제 요청서(근로자용)' 처럼 괄호 밖에 글이 더 있으면 실제 서식이다."""
    text = _DELETED_DATE.sub("", unicodedata.normalize("NFKC", html.unescape(str(title or ""))))
    for candidate in (text, _LABEL_PREFIX.sub("", text)):
        letters = _letters(candidate)
        if letters == "삭제" or (letters.startswith("삭제") and _letters(_NOTE.sub("", candidate)) == "삭제"):
            return True
    return False


def raw_units(body) -> list:
    """상세 응답 본체(`법령`)의 `별표.별표단위` 원소 그대로. 하나면 목록으로 감싸고 없으면 빈 목록."""
    block = body.get("별표") if isinstance(body, dict) else None
    return as_units(block.get("별표단위") if isinstance(block, dict) else None)


def as_units(value) -> list:
    if value in (None, "", {}):
        return []
    return value if isinstance(value, list) else [value]


def dict_units(value) -> list:
    """`별표단위` 값에서 읽을 수 있는 단위(dict)만."""
    return [unit for unit in as_units(value) if isinstance(unit, dict)]


def is_annex_unit(unit: dict) -> bool:
    """상세 응답의 별표(본문을 읽는 표) 단위인가. 빈 구분 값은 별표로 본다. 아니면 서식 계열(`서식`·`부록`(서식집) 등)이다."""
    return str(unit.get("별표구분") or "").strip() in ("", "별표")


def annex_number(number: str, branch: str = "") -> str:
    """API 의 별표번호 '0001'·가지번호 '02' → '1'·'1의2'. 번호 없음('0000')은 ''."""
    main = int(number) if str(number).strip().isdecimal() else 0
    sub = int(branch) if str(branch).strip().isdecimal() else 0
    if not main:
        return ""
    return f"{main}의{sub}" if sub else str(main)


def file_url(value) -> Optional[str]:
    """파일 링크 칸(문자열 또는 목록) → 비어 있지 않은 첫 글자 값의 https 전체 주소. 값이 없으면 None."""
    items = value if isinstance(value, list) else [value]
    link = next((text for item in items if isinstance(item, str) and (text := item.strip())), None)
    if not link:
        return None
    if link.startswith("//"):
        return "https:" + link
    if link.startswith("www."):
        return "https://" + link
    if link.startswith("/"):
        return DOWNLOAD_BASE + link
    return "https://" + link[len("http://"):] if link.startswith("http://") else link
