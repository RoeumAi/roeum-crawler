"""법령·행정규칙 상세 응답 `별표단위` 를 읽는 작은 공용 규칙 — 별표 수집(lawgokr_annex)과 서식 목록(law_meta)이 함께 쓴다.

순수 함수만 둔다(프로젝트의 다른 모듈을 import 하지 않는다).
"""
from typing import Optional

DOWNLOAD_BASE = "https://www.law.go.kr"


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
    """파일 링크 칸(문자열 또는 목록) → 비어 있지 않은 첫 값의 https 전체 주소. 값이 없으면 None."""
    items = value if isinstance(value, list) else [value]
    link = next((text for item in items if (text := str(item or "").strip())), None)
    if not link:
        return None
    if link.startswith("//"):
        return "https:" + link
    if link.startswith("www."):
        return "https://" + link
    if link.startswith("/"):
        return DOWNLOAD_BASE + link
    return "https://" + link[len("http://"):] if link.startswith("http://") else link
