"""법령 상세 API(`target=law`) 응답에서 문서 단위 정보를 꺼낸다 — 대표 행 `metadata` 에 넣을 칸.

순수 함수만 둔다(네트워크·DB 없음). 저장 쪽은 일일 수집(`scripts/law/logic/scraper.py`)과 백필
(`scripts/migrations/law_meta_backfill.py`, `manual.py fix:law-meta`)이 이 모듈을 함께 쓴다.

대표 행: 문서(doc_id)마다 켜진 조문 행 중 `article_index` 가 가장 앞선 행 하나(검색 조각·별표 제외).
부칙 같은 긴 글을 조문마다 되풀이해 넣지 않으려는 것이다. 본문·content_hash·embedding_hash 는 건드리지 않는다.

넣는 칸(없는 값은 칸을 만들지 않는다. `deleted_articles` 만 조문 단위를 읽었으면 빈 목록이어도 넣는다):
- `addenda`: [{key, promulgated_on, text}] 부칙(공포본마다 한 덩어리)
- `revision_reason`: 제개정이유 글
- `abbreviation`: 법령명약칭
- `contact_departments`: [{name, phone}] 연락부서(조직개편 때 낡을 수 있다)
- `article_effective_dates`: [{effective, articles}] 문서 시행일과 다르게 시행되는 조문(조문시행일자문자열)
- `deleted_articles`: [{article_number, deleted_on, effective?}] 삭제된 조. article_number 는 저장 행과 같은 모양('35', '102.2'),
  deleted_on 은 꺾쇠 안 날짜(읽지 못하면 null), effective 는 그 조가 문서 시행일보다 늦게 시행될 때만(공포본 응답이라 시행 전
  삭제가 섞인다)
- `forms`: [{number?, title, pdf_url?, hwp_url?, deleted?}](`title` 은 늘 있고 빈 문자열일 수 있다) 별지 서식 목록(응답 `별표단위` 중 `별표구분` 이 별표가 아닌 것: '서식', 서식집인 '부록' 등). 응답의 서식
  단위를 빼지 않는다(제목·번호·링크가 모두 빈 단위만 제외). 제목이 '삭제' 와 그 뒤의 날짜·괄호 주석뿐인 자리는 `deleted: true`. 파일 본문은 받지 않는다(임베딩 없음).
  number 는 별표 행과 같은 모양('1', '3의2'), 파일 링크는 판본마다 바뀐다
"""
import html
import re
import unicodedata
from typing import Any, Dict, List, Optional, Set

from scripts.core.annex_units import (
    LINK_KEYS, annex_number, dict_units, file_url, is_annex_unit, raw_units, unreadable_annex_parts, unreadable_items,
)

META_KEYS = ("addenda", "revision_reason", "abbreviation", "contact_departments",
             "article_effective_dates", "deleted_articles", "forms")

_DELETED = re.compile(r"^제(\d+)조(?:의(\d+))?\s*삭제\s*(?:<([^>]*)>)?\s*$")
_DATE = re.compile(r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})")
_EFFECTIVE_SPLIT = re.compile(r"(\d{8}):")
# 삭제 자리 제목의 날짜(괄호 없이 붙기도 한다)와 괄호로 감싼 주석
_FORM_DATE = re.compile(r"(?<!\d)(?:\d{4}|\d{2})\s*\.\s*\d{1,2}\s*\.\s*\d{1,2}(?!\d)")
_NOTE = re.compile(r"<[^<>]*>|\([^()]*\)|\[[^\[\]]*\]|〈[^〈〉]*〉|《[^《》]*》|【[^【】]*】|〔[^〔〕]*〕")


def _as_list(value: Any) -> list:
    if value in (None, "", {}):
        return []
    return value if isinstance(value, list) else [value]


def _lines(value: Any) -> List[str]:
    """중첩 배열(부칙내용·제개정이유내용)을 줄 목록으로 편다. 줄 끝 공백은 지우고 앞 들여쓰기는 둔다."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value.rstrip()] if value.strip() else []
    if isinstance(value, (list, tuple)):
        return [line for item in value for line in _lines(item)]
    if isinstance(value, dict):
        return [line for item in value.values() for line in _lines(item)]
    return [str(value)]


def iso_day(value: Any) -> Optional[str]:
    """'20250805' → '2025-08-05'. 형식이 다르면 None."""
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit():
        return f"{text[:4]}-{text[4:6]}-{text[6:]}"
    return None


def _dotted_day(text: str) -> Optional[str]:
    """'2019.1.15' 꼴 마지막 날짜를 YYYY-MM-DD 로. 읽을 수 없으면 None."""
    found = _DATE.findall(text or "")
    if not found:
        return None
    y, m, d = found[-1]
    return f"{y}-{int(m):02d}-{int(d):02d}"


def article_label(number: str, branch: Optional[str]) -> str:
    return f"제{number}조의{branch}" if branch else f"제{number}조"


def parse_article_effective_dates(raw: Any) -> List[dict]:
    """'20261208:제13조,제101조20270101:제44조의4' → [{effective, articles}]."""
    parts = _EFFECTIVE_SPLIT.split(str(raw or "").strip())
    result = []
    for i in range(1, len(parts) - 1, 2):
        day = iso_day(parts[i])
        articles = [a.strip() for a in parts[i + 1].split(",") if a.strip()]
        if day and articles:
            result.append({"effective": day, "articles": articles})
    return result


def parse_deleted_articles(units: Any, effective_map: Dict[str, str]) -> List[dict]:
    seen = {}
    for unit in _as_list(units):
        if not isinstance(unit, dict) or unit.get("조문여부") != "조문":
            continue
        text = re.sub(r"\s+", " ", str(unit.get("조문내용") or "")).strip()
        match = _DELETED.match(text)
        if not match:
            continue
        number, branch, tail = match.groups()
        key = f"{int(number)}.{int(branch)}" if branch else str(int(number))
        entry = {"article_number": key, "deleted_on": _dotted_day(tail or "")}
        later = effective_map.get(article_label(number, branch))
        if later:
            entry["effective"] = later
        seen.setdefault(key, entry)
    return sorted(seen.values(), key=lambda e: float(e["article_number"]))


def parse_addenda(value: Any) -> List[dict]:
    result = []
    for unit in _as_list((value or {}).get("부칙단위") if isinstance(value, dict) else value):
        if not isinstance(unit, dict):
            continue
        text = "\n".join(_lines(unit.get("부칙내용"))).strip()
        if not text:
            continue
        item = {"key": str(unit.get("부칙키") or "") or None,
                "promulgated_on": iso_day(unit.get("부칙공포일자")), "text": text}
        result.append({k: v for k, v in item.items() if v})
    return result


def parse_departments(value: Any) -> List[dict]:
    result = []
    for unit in _as_list((value or {}).get("부서단위") if isinstance(value, dict) else None):
        if not isinstance(unit, dict):
            continue
        item = {"name": str(unit.get("부서명") or "").strip(), "phone": str(unit.get("부서연락처") or "").strip()}
        if item["name"]:
            result.append({k: v for k, v in item.items() if v})
    return result


def _letters(text: str) -> str:
    """기호·공백을 뺀 글자."""
    return "".join(c for c in text if unicodedata.category(c)[0] not in "PSZC")


def is_deleted_title(title: str) -> bool:
    """삭제 자리의 제목인가 — '삭제' 뒤에 날짜나 괄호로 감싼 주석만 남는 경우('삭제', '<삭제>', '삭제 <개정 2017.6.28>').
    '삭제신청서'·'삭제 요청서(근로자용)' 처럼 괄호 밖에 글이 더 있으면 실제 서식이다."""
    text = _FORM_DATE.sub("", unicodedata.normalize("NFKC", title))
    letters = _letters(text)
    return letters == "삭제" or (letters.startswith("삭제") and _letters(_NOTE.sub("", text)) == "삭제")


def parse_forms(units: Any) -> List[dict]:
    result = []
    for unit in dict_units(units):
        if is_annex_unit(unit):
            continue
        title = " ".join(html.unescape(str(unit.get("별표제목") or "")).split())
        item = {"number": annex_number(unit.get("별표번호", ""), unit.get("별표가지번호", "")), "title": title,
                "pdf_url": file_url(unit.get(LINK_KEYS[0])), "hwp_url": file_url(unit.get(LINK_KEYS[1])),
                "deleted": is_deleted_title(title)}
        if not (title or item["number"] or item["pdf_url"] or item["hwp_url"]):
            continue  # 가리킬 것이 하나도 없는 빈 단위
        result.append({k: v for k, v in item.items() if v or k == "title"})
    return result


def unreadable_meta_parts(record: Optional[dict]) -> List[str]:
    """law_document_meta 가 읽지 못해 건너뛰는 것의 설명. 비어 있지 않으면 칸이 일부 빠진 것이라 부르는 쪽이 실패로 남긴다.

    법령 본체가 없는 응답은 부르는 쪽이 따로 다룬다(칸을 만들지 않는다).
    """
    law = (record or {}).get("법령")
    if not isinstance(law, dict):
        return []
    basic = law.get("기본정보") if isinstance(law.get("기본정보"), dict) else {}
    problems = unreadable_annex_parts(law, forms=True)
    for label, outer in (("부칙단위", law.get("부칙")), ("부서단위", basic.get("연락부서")), ("조문단위", law.get("조문"))):
        if outer in (None, "", {}):
            continue
        count = unreadable_items(outer.get(label)) if isinstance(outer, dict) else 1
        if count:
            problems.append(f"{label} 중 읽을 수 없는 원소 {count}개")
    return problems


def law_document_meta(record: Optional[dict]) -> Dict[str, Any]:
    """상세 API 응답 전체 → 대표 행 metadata 에 넣을 칸. 법령 본체가 없으면 빈 dict(아무것도 쓰지 않는다)."""
    law = (record or {}).get("법령")
    if not isinstance(law, dict):
        return {}
    basic = law.get("기본정보") if isinstance(law.get("기본정보"), dict) else {}
    meta: Dict[str, Any] = {}

    addenda = parse_addenda(law.get("부칙"))
    if addenda:
        meta["addenda"] = addenda
    reason = "\n".join(_lines((law.get("제개정이유") or {}).get("제개정이유내용") if isinstance(law.get("제개정이유"), dict) else None)).strip()
    if reason:
        meta["revision_reason"] = reason
    abbreviation = str(basic.get("법령명약칭") or "").strip()
    if abbreviation:
        meta["abbreviation"] = abbreviation
    departments = parse_departments(basic.get("연락부서"))
    if departments:
        meta["contact_departments"] = departments
    effective_dates = parse_article_effective_dates(basic.get("조문시행일자문자열"))
    if effective_dates:
        meta["article_effective_dates"] = effective_dates
    articles = law.get("조문")
    if isinstance(articles, dict) and _as_list(articles.get("조문단위")):  # 조문이 빠진 응답으로 저장 목록을 비우지 않는다
        effective_map = {a: e["effective"] for e in effective_dates for a in e["articles"]}
        meta["deleted_articles"] = parse_deleted_articles(articles.get("조문단위"), effective_map)
    forms = parse_forms(raw_units(law))
    if forms:
        meta["forms"] = forms
    return meta


def removable_keys(record: Optional[dict]) -> Set[str]:
    """저장돼 있는데 이번 응답에서 안 나온 칸 중 지워도 되는 것 — 그 칸을 만드는 응답 부분이 와 있고 '없음'이 읽힐 때만.

    여기 없는 칸(부칙·제개정이유·담당부서·삭제 조문)은 안 나온 까닭이 응답 누락인지 가를 수 없어 지우지 않는다.
    """
    law = (record or {}).get("법령")
    basic = law.get("기본정보") if isinstance(law, dict) else None
    if not isinstance(basic, dict) or not basic.get("법령명_한글"):
        return set()
    keys: Set[str] = set()
    # 약칭이 없는 법령도 칸은 빈 값으로 온다. 시행일 문자열은 해당이 없으면 칸째 없다(2026-12-08 145건 응답)
    if "법령명약칭" in basic and not str(basic["법령명약칭"] or "").strip():
        keys.add("abbreviation")
    if not str(basic.get("조문시행일자문자열") or "").strip():
        keys.add("article_effective_dates")
    # 서식: 별표 덩어리가 와 있고 단위가 모두 별표일 때만(덩어리째 없으면 누락과 구별할 수 없다)
    units = raw_units(law)
    # 읽을 수 없는 원소가 섞였으면 서식이 없다고 단정하지 않는다
    if units and len(dict_units(units)) == len(units) and all(is_annex_unit(u) for u in units):
        keys.add("forms")
    return keys
