"""수집·정비 도구가 응답에서 읽지 못한 것을 가르는 분류 표 하나(순수 함수).

각 판정 지점은 판정하지 않고 사유 코드(`REASONS` 의 키)만 넘겨 결과(`outcome`)를 받는다. 표는 docs/failure-classification.md 와
같고 tests/test_failure_class.py 가 둘을 맞춰 본다.

- A 다시 받으면 고쳐질 수 있다(네트워크·일부 응답 누락 등) → "fail": 실패로 남겨 다음 실행이 다시 받는다.
- B 정상으로 없다(빈 값·삭제 자리·추출 안 하는 형식·개정 이력 없음) → "skip": 건수만 센다.
- C 다시 받아도 안 고쳐지는 원자료 모양(파서가 모르는 모양·해석 예외·본체 키 없음) → "warn": 기록·건수만 남기고 진행한다.
"""
from typing import Any, NamedTuple

A, B, C = "A", "B", "C"
OUTCOMES = {A: "fail", B: "skip", C: "warn"}

# 사유 코드 → (분류, 설명)
REASONS = {
    # A: 다시 받으면 고쳐질 수 있다
    "fetch_failed": (A, "상세·목록 조회 실패"),
    "unit_unreadable": (A, "`별표단위`·조문·항·호·목 원소가 객체가 아님(응답 일부 누락)"),
    "annex_block_unreadable": (A, "`별표` 칸이 객체가 아님"),
    "annex_link_unreadable": (A, "저장 대상 별표의 파일 링크 값이 글자가 아님"),
    "history_row_unreadable": (A, "연혁 목록 행에서 시행일·일련번호를 못 읽음"),
    "law_id_unresolved": (A, "이름으로 법령ID를 정하지 못함"),
    "attachment_body_missing": (A, "본문이 첨부에 있는데 첨부 칸을 못 읽어 본문을 만들 수 없음"),
    # B: 정상으로 없다
    "empty_value": (B, "None·\"\"·{}·[] 빈 값"),
    "deleted_slot": (B, "파일·본문 없는 삭제 자리 별표"),
    "unsupported_format": (B, "추출하지 않는 형식의 첨부"),
    "no_history": (B, "개정 이력이 없는 법령(연혁 목록에 이 법령 행 0)"),
    # C: 다시 받아도 안 고쳐지는 원자료 모양
    "no_body": (C, "상세 응답에 본체 키(`법령`·`AdmRulService`)가 없음"),
    "meta_shape": (C, "메타 칸(부칙·연락부서·제개정이유·기본정보 등)의 알 수 없는 모양"),
    "meta_exception": (C, "메타 칸 해석 중 예외"),
    "attachment_field_shape": (C, "행정규칙 `첨부파일` 칸이 객체가 아님"),
    "no_source": (C, "삭제 표시도 없는데 파일·본문이 없는 별표"),
    "attachment_mismatch": (C, "첨부 링크 수와 이름 수가 다름"),
}


class Finding(NamedTuple):
    """판정 지점이 넘기는 것: 사유 코드(REASONS 의 키)와 사람이 읽는 설명."""
    reason: str
    detail: str


def classify(reason: str) -> str:
    """사유 코드 → A·B·C. 표에 없는 코드는 오류다(판정 지점이 표를 우회하지 못하게)."""
    return REASONS[reason][0]


def outcome(reason: str) -> str:
    """사유 코드 → "fail"(실패로 남김) · "skip"(건수만) · "warn"(경고 기록 후 진행)."""
    return OUTCOMES[classify(reason)]


def is_empty(value: Any) -> bool:
    """빈 값 판정 하나: None·""(공백만 포함)·{}·[] 모두 빈 값이다. 0·False 는 값이다."""
    if value is None:
        return True
    if isinstance(value, str):
        return not value.strip()
    return isinstance(value, (dict, list, tuple)) and not value


def details(findings, *outcomes: str) -> list:
    """findings 중 결과가 outcomes 인 것의 설명 목록. 아무것도 안 주면 실패("fail")만."""
    wanted = outcomes or ("fail",)
    return [f.detail for f in findings if outcome(f.reason) in wanted]
