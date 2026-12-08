"""법령·행정규칙 상세 응답 `별표단위` 를 읽는 작은 공용 규칙 — 별표 수집(lawgokr_annex)과 서식 목록(law_meta)이 함께 쓴다.

순수 함수만 둔다(프로젝트의 다른 모듈을 import 하지 않는다).
"""
from typing import Optional

DOWNLOAD_BASE = "https://www.law.go.kr"
LINK_KEYS = ("별표서식PDF파일링크", "별표서식파일링크")


def raw_units(body) -> list:
    """상세 응답 본체(`법령`·`AdmRulService`)의 `별표.별표단위` 원소 그대로. 하나면 목록으로 감싸고 없으면 빈 목록."""
    block = body.get("별표") if isinstance(body, dict) else None
    return as_units(block.get("별표단위") if isinstance(block, dict) else None)


def as_units(value) -> list:
    if value in (None, "", {}):
        return []
    return value if isinstance(value, list) else [value]


def dict_units(value) -> list:
    """`별표단위` 값에서 읽을 수 있는 단위(dict)만. 별표 수집과 서식 목록이 같은 원소를 건너뛴다."""
    return [unit for unit in as_units(value) if isinstance(unit, dict)]


def unreadable_items(value) -> int:
    """단위 목록 값에서 dict 가 아니라 읽지 못하는 원소 수."""
    return len(as_units(value)) - len(dict_units(value))


def unreadable_annex_parts(body, *, forms: bool = False) -> list:
    """`별표` 에서 읽지 못해 건너뛰게 되는 것의 설명 목록. 비어 있지 않으면 부르는 쪽이 실패로 남긴다.

    파일 링크 값은 forms 에 맞는 단위(False=별표, True=서식 계열)만 본다. 읽지 못한 단위 원소와 `별표` 칸 자체는 어느 쪽인지
    알 수 없어 양쪽에서 센다.
    """
    block = body.get("별표") if isinstance(body, dict) else None
    if block not in (None, "", {}) and not isinstance(block, dict):
        return ["별표 칸을 읽을 수 없음"]
    units = raw_units(body)
    problems = []
    if unreadable_items(units):
        problems.append(f"별표단위 중 읽을 수 없는 원소 {unreadable_items(units)}개")
    for unit in dict_units(units):
        if is_annex_unit(unit) == forms:
            continue
        if not forms and not any(file_url(unit.get(key)) for key in LINK_KEYS) and not str(unit.get("별표내용") or "").strip():
            problems.append(f"별표 {unit.get('별표번호') or '?'} 에 파일 링크도 본문도 없음")
        for key in LINK_KEYS:
            values = unit.get(key) if isinstance(unit.get(key), list) else [unit.get(key)]
            if any(value not in (None, "", {}) and not isinstance(value, str) for value in values):
                problems.append(f"{unit.get('별표구분') or '별표'} {unit.get('별표번호') or '?'} 의 {key} 값을 읽을 수 없음")
    return problems


def is_annex_kind(value) -> bool:
    """구분 값(상세 `별표구분`, 목록 `별표종류`)이 별표(본문을 읽는 표)인가. 빈 값은 별표로 본다."""
    return str(value or "").strip() in ("", "별표")


def is_annex_unit(unit: dict) -> bool:
    """상세 응답의 별표 단위인가. 아니면 서식 계열(`서식`·`부록`(서식집) 등)이다."""
    return is_annex_kind(unit.get("별표구분"))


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
