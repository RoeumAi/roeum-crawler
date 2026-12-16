"""법령·행정규칙 별표 수집 — 국가법령 Open API 의 별표 원본 파일을 chat_generation 으로 파싱한다.

별표(요율표·기준표·금지 직종 목록 등)는 표가 대부분이라 조문 본문만으로는 빠진다(10-28 기준
별표를 참조하는 법령 64건·행정규칙 150건, 저장된 별표 0건). 원본 PDF 를 받아 다른 첨부와 같은
파서로 읽어 표를 Markdown 표로 남긴다.

- 법령(target=law&MST=)·행정규칙(target=admrul&ID=) 모두 응답의 `별표.별표단위`를 쓴다.
  별표구분이 서식(별지)인 것은 빈 양식이라 뺀다(행정규칙의 `붙임`·`별첨`은 본문 자료라 넣는다). 파일은 PDF → HWP 순, 파일이 없으면 응답의 `별표내용` 글을 쓴다.
- 행정규칙에 `별표` 항목이 없으면 `첨부파일` 중 이름에 '별표'가 있는 파일을 쓴다.

파서 호출 속도 제한·멈춤은 document_extraction.call_extract_text 가 맡는다. 멈춘 동안 못 읽은 별표는
문서를 실패로 세어(save_incomplete) 다음 실행이 다시 받는다.
"""
import logging
import re
from dataclasses import dataclass, replace
from pathlib import PurePosixPath
from typing import Callable, Collection, NamedTuple, Optional

import requests

from scripts.core.annex_box_table import HELD, NOT_BROKEN, RESTORED, TableRestore, restore_broken_table
from scripts.core.annex_wrapped_cells import rejoin
from scripts.core.annex_units import (
    LINK_KEYS, annex_findings, annex_number, deleted_annex_slots, dict_units, file_url, has_fill_in,
    has_text_beyond_title, is_attachment_annex_number, is_blank_form,
    is_form_annex_number, is_unlisted_annex_number, no_source_annexes, raw_units, select_units, table_has_values,
)
from scripts.core.failure_class import Finding, details, is_empty, outcome
from scripts.core.run_report import (
    EXTRACT_SERVER_DOWN, LAWGOKR_API_ERROR, classify_failure, note_annex, note_failed_document, note_reason,
)
from scripts.utils.annex_text import clean_annex_text, private_use_count
from scripts.utils.document_extraction import (
    EmptyDocumentText, ExtractServerUnavailable, call_extract_text, usable_document,
)

logger = logging.getLogger(__name__)

# 표를 API 선 그림으로 되살린 별표의 extraction_quality 표시
TABLE_RESTORED_QUALITY = {"table_source": "lawgokr_box_text"}
EXTRACTABLE = (".pdf", ".hwpx", ".hwp")


@dataclass(frozen=True)
class Annex:
    article_number: str   # "별표1", "별표1의2", 번호 없는 별표는 "별표"
    title: str            # "[별표 1] 과태료의 부과기준(제22조제1항 관련)"
    url: str              # 원본 파일. 없으면 ""(→ text 사용)
    file_name: str
    text: str = ""        # API 가 준 별표 글(파일이 없을 때만 씀)
    layout: str = ""      # API `별표내용`(선 그림 표). PDF 추출의 표가 깨졌을 때 칸을 되살리는 데 쓴다


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def _flatten(value) -> str:
    if isinstance(value, list):
        return "\n".join(_flatten(v) for v in value)
    return str(value or "").rstrip()


def annexes_from_units(units, body: str = "", attachments: bool = False) -> list[Annex]:
    """body(행정규칙의 저장 본문)가 "별지와 같다"로 넘긴 자료 별지도 별표처럼 넣는다. 번호는 별지 번호를 살려
    "별표-별지N"(번호 없으면 "별표-별지")이다. attachments(행정규칙)면 `붙임`·`별첨` 단위도 "별표-붙임N"·"별표-별첨N"
    으로 넣는다."""
    selected = select_units(units, body, attachments)  # 객체가 아닌 원소는 record_findings 가 세어 부르는 쪽이 실패로 남긴다
    annexes = []
    for unit, label, prefix in selected:
        number = annex_number(unit.get("별표번호", ""), unit.get("별표가지번호", ""))
        heading = f"[{label} {number}]".replace(f"[{label} ]", f"[{label}]")
        title = (unit.get("별표제목") or "").strip()
        pdf, hwp = (file_url(unit.get(key)) for key in LINK_KEYS)
        link = pdf or hwp or ""
        layout = _flatten(unit.get("별표내용"))
        text = layout if not link else ""
        if not link and not text.strip():
            continue
        annexes.append(Annex(
            article_number=f"{prefix}{number}",
            title=f"{heading} {title}".strip(),
            url=link,
            file_name=(unit.get("별표PDF파일명") if pdf else unit.get("별표HWP파일명")) or f"{label}{number}.{'pdf' if pdf else 'hwp'}",
            text=text,
            layout=layout,
        ))
    return unique_numbers(annexes)


def unique_numbers(annexes: list[Annex]) -> list[Annex]:
    """같은 번호(번호 없는 별표 여럿 등)는 순서대로 -2, -3 을 붙인다. 겹치면 서로 덮어써 매번 새 버전이 생긴다."""
    seen: dict[str, int] = {}
    result = []
    for annex in annexes:
        count = seen.get(annex.article_number, 0) + 1
        seen[annex.article_number] = count
        if count > 1:
            annex = replace(annex, article_number=f"{annex.article_number}-{count}")
        result.append(annex)
    return result


BODY_KEYS = {"law": "법령", "adrule": "AdmRulService"}


def _attachment_names(body: dict) -> tuple[list, list]:
    files = body.get("첨부파일")
    files = files if isinstance(files, dict) else {}
    return _as_list(files.get("첨부파일링크")), _as_list(files.get("첨부파일명"))


def attachment_field_unreadable(record: Optional[dict]) -> bool:
    """행정규칙 `첨부파일` 칸이 비어 있지 않은데 객체가 아니라 첨부 목록을 읽을 수 없는가."""
    files = ((record or {}).get("AdmRulService") or {}).get("첨부파일")
    return not is_empty(files) and not isinstance(files, dict)


def record_findings(kind: str, record: Optional[dict], *, links: bool = True, body: str = "",
                    attachments: Optional[bool] = None) -> list[Finding]:
    """상세 응답에서 읽지 못한 것(Finding 목록). 실패·경고 여부는 `failure_class.outcome` 이 사유 코드로 가른다. 조회 실패(None)는
    부르는 쪽이 따로 다룬다. 빈 응답({})은 Open API 호출(request_json)이 이미 오류로 올려 여기 오지 않는다.

    links=False 는 파일을 받지 않는 쪽(연혁)이 파일 링크 값 검사를 빼는 것이다. 링크 값은 실제 저장 대상(`select_units`)만
    검사하므로 body(행정규칙 저장 본문)·attachments(기본: 행정규칙만 붙임·별첨 저장)를 저장 경로와 같게 준다."""
    if not record:
        return []
    service = record.get(BODY_KEYS[kind])
    if not isinstance(service, dict):
        return [Finding("no_body", f"상세 응답에 {BODY_KEYS[kind]} 본체가 없음")]
    findings = annex_findings(service, links=links, body_text=body,
                              attachments=(kind == "adrule") if attachments is None else attachments)
    if kind == "adrule" and attachment_field_unreadable(record):
        # 같은 응답 모양이라도 별표를 첨부로만 받는 문서(읽을 별표단위 없음)는 다시 받아야 별표를 고를 수 있어 A,
        # 별표가 별표단위에서 오면 첨부 칸은 별표와 관계없어 C 다(본문이 첨부에 있으면 스크레이퍼가 attachment_body_missing 으로 A)
        reason = "attachment_field_shape" if dict_units(raw_units(service)) else "attachment_annex_unreadable"
        findings.append(Finding(reason, "첨부파일 칸을 읽을 수 없음"))
    return findings


class Assessment(NamedTuple):
    """상세 응답을 읽은 결과: failures = 실패(A)의 설명, warnings = 경고(C)의 Finding."""
    failures: list
    warnings: list

def assess_record(kind: str, record: Optional[dict], **kwargs) -> Assessment:
    """record_findings 를 분류표로 가른다. 정비 도구가 호출처마다 다르게 가르지 않게 하는 입구다."""
    findings = record_findings(kind, record, **kwargs)
    return Assessment(details(findings), [f for f in findings if outcome(f.reason) == "warn"])

def note_warnings(assessment: Assessment, logger, doc_id=None) -> None:
    """경고(C)를 사유 코드 건수로 남기고 기록한다. 다시 받아도 같은 원자료 모양이라 실패로 세지 않는다."""
    for finding in assessment.warnings:
        note_annex(finding.reason)
        logger.warning(f"별표 응답 모양 경고({finding.reason}): {finding.detail} doc_id={doc_id}")

def unreadable_annexes(kind: str, record: Optional[dict], **kwargs) -> list[str]:
    """record_findings 중 실패(A: 다시 받으면 고쳐질 수 있다)로 남길 것의 설명. 비어 있지 않으면 그 문서의 별표는 쓰지 않는다."""
    return details(record_findings(kind, record, **kwargs))


def skipped_annexes(kind: str, record: Optional[dict]) -> dict[str, int]:
    """저장에서 빠지지만 다시 받아도 달라지지 않는 별표 건수(실패가 아니다).

    키는 failure_class.REASONS 의 사유 코드다(B: deleted_slot·unsupported_format, C: no_source·attachment_mismatch).
    모두 법제처에 그렇게 올라간 자료라 실패로 두면 날마다 다시 받는다."""
    body = (record or {}).get(BODY_KEYS[kind])
    if not isinstance(body, dict):
        return {}
    counts = {"deleted_slot": deleted_annex_slots(body), "no_source": no_source_annexes(body), "unsupported_format": 0,
              "attachment_mismatch": 0}
    if kind == "adrule" and not dict_units(raw_units(body)) and not attachment_field_unreadable(record):
        links, names = _attachment_names(body)
        if len(links) != len(names):
            counts["attachment_mismatch"] = 1
        readable = adrule_attachment_files(record, lambda stem: "별표" in stem)
        stems = {str(PurePosixPath(str(name)).with_suffix("")) for name in names if "별표" in str(name)}
        counts["unsupported_format"] = len(stems - set(readable))
    return {key: count for key, count in counts.items() if count}


def law_annexes(record: dict, body: str = "", attachments: bool = True) -> list[Annex]:
    """body·attachments 는 행정규칙 쪽과 호출 모양을 맞추기 위한 것이다(법령 서식·붙임은 넣지 않는다)."""
    return annexes_from_units(raw_units((record or {}).get("법령")))


ANNEX_NAME = re.compile(r"\[?\s*별표\s*(\d+)?(?:\s*의\s*(\d+))?\s*\]?")


def adrule_attachment_files(record: Optional[dict], keep: Callable[[str], bool],
                            drop_link: Callable[[str], bool] = lambda link: False) -> dict[str, tuple[str, str]]:
    """행정규칙 `첨부파일` 중 읽을 수 있는(PDF·HWP·HWPX) 파일 {이름(확장자 뺀) → (https 주소, 파일 이름)}.
    keep(이름) 이 참인 것만, 첨부 순서대로 담는다. 같은 이름을 PDF·HWP 로 같이 올린 경우 PDF 하나만 남긴다.
    drop_link(주소) 가 참인 파일이 하나라도 있는 이름은 PDF·HWP 를 합치기 전에 판단해 통째로 뺀다.
    별표 수집(adrule_annexes)과 본문 원문 고르기(scripts/adrule/logic/attachment_body.notice_files)가 함께 쓴다."""
    files = ((record or {}).get("AdmRulService") or {}).get("첨부파일")
    files = files if isinstance(files, dict) else {}  # 객체가 아닌 칸은 unreadable_annexes 가 실패로 남긴다
    links, names = _as_list(files.get("첨부파일링크")), _as_list(files.get("첨부파일명"))
    by_stem: dict[str, tuple[str, str]] = {}
    dropped: set[str] = set()
    for link, name in zip(links, names):
        name = str(name)
        suffix = PurePosixPath(name).suffix.lower()
        if suffix not in EXTRACTABLE:
            continue
        stem = name[: -len(suffix)]
        if not keep(stem):
            continue
        if drop_link(str(link)):
            dropped.add(stem)
        if stem not in by_stem or suffix == ".pdf":
            by_stem[stem] = (str(link).replace("http://", "https://"), name)
    return {stem: file for stem, file in by_stem.items() if stem not in dropped}


def adrule_annexes(record: dict, body: str, attachments: bool = True) -> list[Annex]:
    """body 는 이 문서의 저장 본문(`annex_units.stored_body`) — 첨부 원문이 본문인 고시는 상세 응답 조문과 다르다.
    attachments=False 는 본문 없는 일일 별표 대조용이다(붙임·별첨은 저장 경로와 fix:annex 만 넣는다)."""
    service = (record or {}).get("AdmRulService") or {}
    units = raw_units(service)
    if dict_units(units):  # 읽을 수 있는 단위가 하나도 없으면 첨부 파일로 대신한다
        return annexes_from_units(units, body, attachments=attachments)
    by_stem = adrule_attachment_files(record, lambda stem: "별표" in stem)
    annexes = []
    for stem, (link, name) in by_stem.items():
        match = ANNEX_NAME.search(stem)
        number = annex_number(match.group(1) or "", match.group(2) or "") if match else ""
        annexes.append(Annex(article_number=f"별표{number}", title=stem, url=link, file_name=name))
    return unique_numbers(sorted(annexes, key=lambda a: a.article_number))


def download_and_extract(url: str, file_name: Optional[str] = None, fallback_name: str = "",
                         extract: Optional[Callable[[bytes, str], dict]] = None) -> dict:
    """원본 파일을 받아 chat_generation 으로 파싱한다(표는 Markdown 표로 남는다). 실패는 예외로 올린다.

    file_name 이 없으면 응답의 Content-Disposition 에서 구하고, 그것도 없으면 fallback_name 을 쓴다."""
    response = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=60)
    response.raise_for_status()
    if file_name is None:
        match = re.search(r'filename="?([^";]+)', response.headers.get("Content-Disposition", ""))
        file_name = requests.utils.unquote(match.group(1)) if match else fallback_name
    return usable_document((extract or call_extract_text)(response.content, file_name))


def _strings(value) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in _strings(item)]
    if isinstance(value, list):
        return [text for item in value for text in _strings(item)]
    return [value] if isinstance(value, str) else []


def record_reference_text(record: Optional[dict]) -> str:
    """같은 문서의 조문 글. 선 그림의 줄바꿈을 이을 때 낱말 띄어쓰기를 판단하는 참조다."""
    law = ((record or {}).get("법령") or {}).get("조문")
    adrule = ((record or {}).get("AdmRulService") or {}).get("조문내용")
    return "\n".join(_strings(law) + _strings(adrule))


def stored_unrestored_annexes(collection, doc_id) -> set[str]:
    """이 판(doc_id)에 표를 되살리지 않은 채 저장돼 있는 별표 번호. 같은 판을 다시 저장할 때 이 번호는 되살리지
    않는다(저장된 표는 수동 fix:annex 만 고친다). 되살려 저장한 별표는 다시 되살려야 저장 글이 그대로다."""
    rows = collection.find({"doc_id": doc_id, "metadata.is_active": True, "metadata.is_annex": True,
                            "metadata.search_only": {"$ne": True}},
                           {"article_number": 1, "metadata.extraction_quality": 1})
    return {str(row.get("article_number")) for row in rows
            if (row["metadata"].get("extraction_quality") or {}).get("table_source")
            != TABLE_RESTORED_QUALITY["table_source"]}


def _form_verdict(annex: Annex, content: str, status: Optional[str]) -> str:
    """자료 별지 판정(content·status 는 파일 추출 결과, 파일이 없으면 API 글). "API 글 있음" = `annex.layout` 에
    `[별지 …]` 머리표와 별지 제목 줄 말고도 글이 있고, 빈 서식(`is_blank_form`)이 아니다. 제목뿐이면 "없음" 이다.

    | 파일 결과                 | API 글 있음     | API 글 없음           |
    |---------------------------|-----------------|-----------------------|
    | 작성 빈칸(서명·귀하 등)    | "rejected"      | "rejected"            |
    | partial·failed 인데 글 0   | "api"           | "failed"(재시도)      |
    | 온전히 읽었는데 글 0       | "api"           | "empty"(`form_empty`) |
    | 표의 데이터 칸이 모두 빔   | "api"           | "rejected"(서식)      |
    | 그 밖                     | "file"          | "file"                |

    "api" 는 API 글을 `api_text` 로, "file" 은 읽힌 글을 저장한다(partial 이면 품질 경고). 내려받기·서버·추출 오류는
    파일 결과가 아니라서 여기 오지 않고 문서 실패다."""
    if has_fill_in(content):
        return "rejected"
    api = has_text_beyond_title(annex.layout, annex.title) and not is_blank_form(annex.layout)
    if not content.strip():
        if api:
            return "api"
        return "failed" if status in {"partial", "failed"} else "empty"
    if table_has_values(content) is False:
        return "api" if api else "rejected"
    return "file"


def _skip_empty_form(annex: Annex) -> None:
    """글이 없는 자료 별지는 그 별지만 뺀다. 문서를 실패로 두면 날마다 다시 받는다."""
    note_annex("form_empty")
    logger.warning("%s %s: 읽은 글이 없는 별지라 넣지 않음", annex.article_number, annex.title)


def annex_articles(annexes: list[Annex], extract: Optional[Callable[[bytes, str], dict]] = None,
                   reference_text: str = "", keep_pdf_tables: Collection[str] = ()) -> list[dict]:
    """별표마다 조문과 같은 모양의 행을 만든다. 하나라도 못 읽으면 예외(호출하는 쪽이 실패로 센다).
    keep_pdf_tables 의 번호는 표를 되살리지 않고 PDF 추출 결과를 그대로 둔다."""
    extract = extract or call_extract_text
    articles = []
    for annex in annexes:
        document, empty_status = None, None
        if annex.url:
            try:
                document = download_and_extract(annex.url, annex.file_name, extract=extract)
            except EmptyDocumentText as e:
                if not is_unlisted_annex_number(annex.article_number):
                    raise
                empty_status = e.status
        if document is not None:
            content, status, source = document["structured_text"].strip(), document.get("extraction_status"), annex.file_name
            blocks = document.get("document_blocks") or []
            metadata = document.get('extraction_metadata') or {}
            failed_pages = metadata.get('failed_page_numbers') or []
            quality = {key: metadata[key] for key in (
                'availability', 'native_text_fallback_page_numbers', 'visual_text_fallback_page_numbers',
                'paragraph_projection', 'page_recovery', 'image_recovery', 'recovery_issues',
                'source_sha256', 'native_warnings') if key in metadata}
            table = (TableRestore(NOT_BROKEN) if annex.article_number in keep_pdf_tables
                     else restore_broken_table(content, blocks, annex.layout, reference_text))
            if table.status == RESTORED:
                content, blocks = table.content, table.blocks
                quality = {**quality, **TABLE_RESTORED_QUALITY}
                note_annex("table_restored")
            elif table.status == HELD:
                logger.warning("%s %s: 표가 깨진 것으로 보이나 복원 보류(%s)", annex.article_number, annex.title, table.reason)
                note_annex("table_held")
            content, blocks = rejoin(clean_annex_text(content), blocks, annex.layout)
            if private_use_count(content):
                logger.warning("%s %s: 깨진 글자(사용자 정의 영역 문자) %d개 — 원본 PDF 의 글꼴 문제라 그대로 저장",
                               annex.article_number, annex.title, private_use_count(content))
        else:
            # 원본 파일이 없는 별표: Open API 가 준 글(선 그림 표)을 그대로 쓴다. 글이 빈 자료 별지 파일도 여기로 온다
            # (`annex.text` 는 파일이 있으면 비어 있다).
            content, status, source, blocks, failed_pages, quality = annex.text.strip(), "api_text", "", [], [], {}
            if is_attachment_annex_number(annex.article_number):
                # 파일에 글이 없는 붙임·별첨은 API 별표 글을 쓴다. 그것도 없으면 파일을 다 읽지 못한 경우는 문서
                # 실패(다음 실행이 다시 받는다), 온전히 읽었는데 비었거나 파일이 없으면 이 단위만 뺀다.
                content = annex.layout.strip() if has_text_beyond_title(annex.layout, annex.title) else ""
                if not content:
                    if empty_status in {"partial", "failed"}:
                        raise ValueError(f"{annex.article_number}: 붙임·별첨 글을 읽지 못함({empty_status})")
                    logger.warning("%s %s: 파일·API 글이 모두 없어 넣지 않음", annex.article_number, annex.title)
                    continue
            else:
                status = empty_status or status
        if is_form_annex_number(annex.article_number):
            verdict = _form_verdict(annex, content, status)
            if verdict == "empty":
                _skip_empty_form(annex)
                continue
            if verdict == "failed":
                raise ValueError(f"{annex.article_number}: 별지 글을 읽지 못함({status})")
            if verdict == "rejected":
                note_annex("form_rejected")
                logger.warning("%s %s: 빈 서식인 별지라 넣지 않음", annex.article_number, annex.title)
                continue
            if verdict == "api":
                logger.warning("%s %s: 파일에서 값을 읽지 못해 API 별표 글을 저장", annex.article_number, annex.title)
                content, status, source, blocks, failed_pages, quality = annex.layout.strip(), "api_text", "", [], [], {}
        articles.append({
            "article_number": annex.article_number,
            "article_number_numeric": None,
            "article_title": annex.title,
            "content": content,
            "annex": {"source_file": source, "pdf_extraction_status": status, "document_blocks": blocks,
                      "failed_pages": failed_pages, "extraction_quality": quality},
        })
    return articles


def record_title(kind: str, record: Optional[dict]) -> str:
    """Open API 응답의 법령명·행정규칙명(실패 문서 목록에 쓴다)."""
    if kind == "law":
        info = ((record or {}).get("법령") or {}).get("기본정보") or {}
        return info.get("법령명_한글") or info.get("법령명한글") or ""
    info = ((record or {}).get("AdmRulService") or {}).get("행정규칙기본정보") or {}
    return info.get("행정규칙명") or ""


def _pages(numbers) -> str:
    return ",".join(str(n) for n in numbers)


def stored_total_articles(collection, doc_id) -> int:
    """이 문서(doc_id)의 켜진 저장 행이 가진 `total_articles` 중 가장 큰 값(없으면 0). 별표를 못 읽어 건너뛰는 실행이 새 행의
    total_articles 를 이 값보다 낮추지 않게 하는 기준이다(저장된 별표 행의 번호·개수와 어긋나지 않게)."""
    try:
        rows = collection.find({"doc_id": doc_id, "metadata.is_active": True}, {"metadata.total_articles": 1})
        return max((int((row.get("metadata") or {}).get("total_articles") or 0) for row in rows), default=0)
    except Exception as e:  # noqa: BLE001 - 저장은 계속한다(값을 못 읽으면 낮출 수 있다는 경고만)
        logger.warning(f"저장된 total_articles 조회 실패: doc_id={doc_id}: {type(e).__name__}: {e}")
        return 0

def collect_annex_articles(kind: str, record: Optional[dict], logger,
                           extract: Optional[Callable[[bytes, str], dict]] = None,
                           doc_id: Optional[str] = None, title: str = "",
                           keep_pdf_tables: Collection[str] = (), body: str = "") -> tuple[list[dict], int]:
    """텍스트가 있는 fallback은 성공, 실제 추출 불가는 실패. 품질 정보는 별도 보존한다."""
    title = title or record_title(kind, record)

    def failed(reason: str, detail: str) -> None:
        note_reason(reason)
        if doc_id:
            note_failed_document(f"doc:{doc_id}", title, reason, detail)

    if record is None:
        logger.error("별표 목록 조회 실패(Open API) — 다음 실행에서 다시 시도")
        failed(LAWGOKR_API_ERROR, "별표 목록 조회 실패")
        return [], 1
    assessment = assess_record(kind, record, body=body)
    note_warnings(assessment, logger, doc_id)  # 다시 받아도 같은 원자료 모양(C): 건수만 남기고 진행한다
    unreadable = assessment.failures
    for detail in unreadable:
        logger.error(f"별표 응답 읽기 실패: {detail}")
    for key, count in skipped_annexes(kind, record).items():
        note_annex(key, count)
        (logger.warning if outcome(key) == "warn" else logger.info)(f"별표 건너뜀({key}) {count}건 doc_id={doc_id}")
    if unreadable:
        # 못 읽은 원소가 하나라도 있으면 이 문서의 별표 행은 쓰지 않는다 — 읽은 것만 저장하면 같은 번호 별표의 -2·-3 접미가
        # 밀려 다른 별표 내용이 그 번호로 저장된다(별표 대조·채우기·fix:annex 도 같은 규칙)
        failed(LAWGOKR_API_ERROR, '; '.join(unreadable))
        return [], 1
    annexes = (law_annexes if kind == "law" else adrule_annexes)(record, body)
    if not annexes:
        return [], 0
    articles, failures = [], []
    reference = record_reference_text(record)
    for item in annexes:
        try:
            articles.extend(annex_articles([item], extract=extract, reference_text=reference,
                                           keep_pdf_tables=keep_pdf_tables))
        except Exception as e:
            reason = EXTRACT_SERVER_DOWN if isinstance(e, ExtractServerUnavailable) else classify_failure(f"{type(e).__name__}: {e}")
            detail = f"{item.article_number}: {type(e).__name__}: {e}"
            failures.append((reason, detail))
            logger.error(f"별표 파싱 실패: {detail}")
    logger.info(f"📎 별표 {len(articles)}건 파싱")
    partial = [a for a in articles if a['annex']['pdf_extraction_status'] in {'partial', 'failed'}]
    if partial:
        detail = '; '.join(f"{a['article_number']}(미판독 쪽 {_pages(a['annex']['failed_pages'])})" for a in partial)
        logger.warning(f"별표 fallback 저장 {len(partial)}건: {detail} — 사용 가능한 본문 저장, 품질 경고 별도 기록")
    note_annex("partial", len(partial))
    note_annex("extract_failed", len(failures))
    if failures:
        # One upper document failure, while every successful annex is retained.
        failed(failures[0][0], '; '.join(detail for _, detail in failures))
    return articles, int(bool(failures))


def annex_metadata(article: dict) -> dict:
    annex = article.get("annex")
    if not annex:
        return {}
    meta = {"is_annex": True, "annex_source_file": annex["source_file"],
            "pdf_extraction_status": annex.get("pdf_extraction_status"),
            "extraction_quality": annex.get("extraction_quality", {}),
            "unread_page_numbers": annex.get("failed_pages", [])}
    if annex.get("document_blocks"):
        # 법률 DB 화면은 행에 document_blocks 가 있으면 표를 표로 그린다(없으면 본문을 평문으로).
        # document_blocks_scope 는 두지 않는다('section'이면 문서 전체를 이 행 하나로 접는다).
        meta["document_blocks"] = annex["document_blocks"]
    return meta
