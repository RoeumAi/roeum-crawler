"""법령 상세 응답 `별표단위` 를 읽는 작은 공용 규칙 — 별표 수집(lawgokr_annex)과 서식 목록(law_meta)이 함께 쓴다.

순수 함수만 둔다(다른 모듈을 import 하지 않는다).
"""

DOWNLOAD_BASE = "https://www.law.go.kr"


def is_annex_unit(unit: dict) -> bool:
    """별표(본문을 읽는 표)인가. 아니면 서식 계열(`서식`·`부록`(서식집) 등)이다."""
    return str(unit.get("별표구분") or "").strip() in ("", "별표")


def annex_number(number: str, branch: str = "") -> str:
    """API 의 별표번호 '0001'·가지번호 '02' → '1'·'1의2'. 번호 없음('0000')은 ''."""
    main = int(number) if str(number).strip().isdecimal() else 0
    sub = int(branch) if str(branch).strip().isdecimal() else 0
    if not main:
        return ""
    return f"{main}의{sub}" if sub else str(main)
