"""행정규칙 본문을 첨부 원문으로 읽어야 하는지 판정하고, 읽을 첨부를 고른다(순수 함수).

law.go.kr 상세 화면은 표를 그림(<img>)으로 싣거나 "자세한 내용은 상단 메뉴 … 버튼을 이용하십시오" 한 줄만 보여 주는
행정규칙이 있다. 화면 글만 저장하면 금액·기준표가 빠진 채 "성공"으로 남는다(2008~2023 최저임금 고시 16건,
대지급금 상한액·장애인 고용부담금 기초액 등 현행 30여 건, 11-09 조사). 이때는 첨부파일 가운데 고시 원문을 읽는다.

- 조문 형식(조문형식여부=Y)이고 그림이 섞인 문서는 조문 단위 화면 파서를 그대로 쓴다(조문 일부의 그림일 뿐이고, 첨부는
  개정안·이유서가 섞여 있어 원문을 고르기 어렵다). 본문 자체가 "첨부를 보라"는 문구뿐이면 형식과 관계없이 첨부를 읽는다.
- 첨부 가운데 별표(별표 수집이 따로 읽는다)·이유서·신구조문 대비표·검토 의견서 같은 부속 문서는 뺀다.
  "개정안"·"고시안"·"(안)" 이름은 다른 후보가 있으면 뺀다. 원문을 안(案) 이름으로만 올린 문서도 있어서다
  ("…일부개정안_개정본문.hwp", 2009년 최저임금 "최저임금_결정_고시안.hwp").
  같은 파일을 PDF·HWP 로 함께 올렸으면 PDF 하나만 읽는다(별표 수집과 같은 규칙).
"""
from __future__ import annotations

import re
from datetime import date
from typing import Optional

from scripts.core.annex_units import annex_number, attachment_kind, dict_units, raw_units
from scripts.core.lawgokr_annex import adrule_attachment_files

POINTER_TO_ATTACHMENT = re.compile(r"자세한\s*내용은.{0,40}버튼을\s*이용")
EMBEDDED_IMAGE = re.compile(r"<img\b", re.IGNORECASE)
# 고시 원문이 아닌 부속 첨부.
SUPPLEMENT_NAME = re.compile(r"별표|이유서|신구|대비표|대조표|의견서|검토|확인증|설명자료|참고자료|양식")
# 파일 이름의 붙임·별첨 표시와 번호("[붙임 1]", "(별첨)", "붙임3_", "붙임 1의2"). 묶음: 구분·번호·가지 번호
ATTACHMENT_MARK = re.compile(r"(붙\s*임|별\s*첨)\s*(?:(?:제\s*)?(\d+)(?:\s*호)?(?:\s*의\s*(\d+))?)?")
# 확정 전 안(案) 이름. 다른 후보가 없을 때만 원문으로 쓴다.
DRAFT_NAME = re.compile(r"개정안|고시안|\(안\)")


def _letters(value) -> str:
    return re.sub(r"[\W_]+", "", str(value or ""))


def _attachment_key(mark: re.Match) -> tuple[str, str]:
    """파일 이름의 표시 → (구분, 번호). 번호는 저장 번호와 같은 모양("1", "1의2", 없으면 "")."""
    return re.sub(r"\s", "", mark.group(1)), annex_number(mark.group(2) or "", mark.group(3) or "")


def _service(record: Optional[dict]) -> dict:
    return (record or {}).get("AdmRulService") or {}


def _body_html(record: Optional[dict]) -> str:
    body = _service(record).get("조문내용") or ""
    return " ".join(map(str, body)) if isinstance(body, list) else str(body)


POINTER = "pointer"   # 화면 본문이 "첨부를 보라"는 문구뿐 — 첨부 원문 말고는 본문이 없다
IMAGE = "image"       # 조문 형식이 아닌 화면 본문에 그림(표)이 있다 — 화면 글은 있으나 표가 빠진다


def attachment_need(record: Optional[dict]) -> Optional[str]:
    """첨부 원문을 읽어야 하는 이유(POINTER·IMAGE). 화면 본문으로 충분하면 None."""
    body = _body_html(record)
    if POINTER_TO_ATTACHMENT.search(body):
        return POINTER
    structured = (_service(record).get("행정규칙기본정보") or {}).get("조문형식여부") == "Y"
    return IMAGE if not structured and EMBEDDED_IMAGE.search(body) else None


def needs_attachment_body(record: Optional[dict]) -> bool:
    return attachment_need(record) is not None


def notice_files(record: Optional[dict]) -> list[tuple[str, str]]:
    """고시 원문 첨부 [(https 주소, 파일 이름)]. 첨부 순서를 지키고, 같은 이름의 PDF·HWP 는 PDF 하나로 줄인다."""
    units = {(kind, annex_number(unit.get("별표번호", ""), unit.get("별표가지번호", "")), _letters(unit.get("별표제목")))
             for unit in dict_units(raw_units(_service(record))) if (kind := attachment_kind(unit))}

    def is_unit_file(stem: str) -> bool:
        """붙임·별첨 단위의 파일인가(별표 행으로 따로 저장한다). 구분·번호와 남은 이름이 모두 단위와 같아야 한다 —
        "붙임3_…전문" 처럼 고시 전문을 붙임 이름으로 올렸거나 "…전문(붙임 … 포함)" 인 본문 파일은 빼지 않는다."""
        mark = ATTACHMENT_MARK.search(stem)
        if not mark:
            return False
        rest = _letters(stem[:mark.start()] + stem[mark.end():])
        return (*_attachment_key(mark), rest) in units

    by_stem = adrule_attachment_files(record, lambda stem: not SUPPLEMENT_NAME.search(stem))
    # 빼고 나서 본문 파일이 하나도 없으면 빼지 않는다
    by_stem = {stem: file for stem, file in by_stem.items() if not is_unit_file(stem)} or by_stem
    final = {stem: file for stem, file in by_stem.items() if not DRAFT_NAME.search(stem)}
    return list((final or by_stem).values())


_DATE = r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})\s*\.?"
STATED_PERIOD = re.compile(rf"적용\s*기간\s*[:：]?\s*{_DATE}\s*[~～∼\-–]\s*{_DATE}")


def stated_period(text: str) -> Optional[tuple[str, str]]:
    """본문에 적힌 적용 기간("적용 기간 : 2027. 1. 1. ~ 2027. 12. 31.") → ("2027-01-01", "2027-12-31"). 없거나 날짜가 틀리면 None."""
    match = STATED_PERIOD.search(text or "")
    if not match:
        return None
    try:
        start = date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
        end = date(int(match.group(4)), int(match.group(5)), int(match.group(6)))
    except ValueError:
        return None
    return (start.isoformat(), end.isoformat()) if start <= end else None
