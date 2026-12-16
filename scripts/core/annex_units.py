"""법령·행정규칙 상세 응답 `별표단위` 를 읽는 작은 공용 규칙 — 별표 수집(lawgokr_annex)과 서식 목록(law_meta)이 함께 쓴다.

읽지 못하는 것은 셋으로 나눈다(PR #92 분류표).
- 읽기 실패: 다시 받으면 고쳐질 수 있다. `unreadable_*` 가 설명을 돌려주고 부르는 쪽이 실패로 남긴다.
- 정상 생략: 삭제 자리, 추출하지 않는 첨부 형식, 파서가 처리하는 다른 모양. 실패로 세지 않고 건수만 센다.
- 경고: 어느 문서인지 알 수 없는 목록 행처럼 다시 시도할 대상이 없는 것. 기록하고 진행한다.

순수 함수만 둔다(프로젝트의 다른 모듈을 import 하지 않는다).
"""
import html
import re
import unicodedata
from typing import Optional

from scripts.core.failure_class import Finding, is_empty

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
    """상세 응답 본체(`법령`·`AdmRulService`)의 `별표.별표단위` 원소 그대로. 하나면 목록으로 감싸고 없으면 빈 목록."""
    block = body.get("별표") if isinstance(body, dict) else None
    return as_units(block.get("별표단위") if isinstance(block, dict) else None)


def as_units(value) -> list:
    if is_empty(value):
        return []
    return value if isinstance(value, list) else [value]


def dict_units(value) -> list:
    """`별표단위` 값에서 읽을 수 있는 단위(dict)만. 별표 수집과 서식 목록이 같은 원소를 건너뛴다."""
    return [unit for unit in as_units(value) if isinstance(unit, dict)]


def unreadable_items(value) -> int:
    """단위 목록 값에서 dict 가 아니라 읽지 못하는 원소 수."""
    return len(as_units(value)) - len(dict_units(value))


def _has_no_source(unit: dict) -> bool:
    """파일 링크도 API 본문도 없어 행을 만들 수 없는 별표 단위."""
    return (not any(file_url(unit.get(key)) for key in LINK_KEYS)
            and not any(str(line).strip() for line in _leaves(unit.get("별표내용"))))


def _leaves(value) -> list:
    if isinstance(value, list):
        return [leaf for item in value for leaf in _leaves(item)]
    return [] if value in (None, {}) else [value]


def deleted_annex_slots(body) -> int:
    """파일도 본문도 없는 삭제 자리 별표 수(정상 생략)."""
    return sum(1 for unit in dict_units(raw_units(body))
               if is_annex_unit(unit) and _has_no_source(unit) and is_deleted_title(unit.get("별표제목")))


def no_source_annexes(body) -> int:
    """삭제 표시도 없는데 파일도 본문도 없는 별표 수(경고). 법제처에 그렇게 올라간 자료라 다시 받아도 같다."""
    return sum(1 for unit in dict_units(raw_units(body))
               if is_annex_unit(unit) and _has_no_source(unit) and not is_deleted_title(unit.get("별표제목")))


def select_units(units, body: str = "", attachments: bool = False) -> list:
    """저장 대상으로 고르는 단위 [(단위, 제목 머리말, 저장 번호 머리)] — 별표 행을 만드는 유일한 선택(`annexes_from_units`).

    별표는 항상, body(행정규칙 저장 본문)가 "별지와 같다"로 넘긴 자료 별지는 "별표-별지N" 으로, attachments(행정규칙)면 `붙임`·`별첨`
    단위는 "별표-붙임N"·"별표-별첨N" 으로 넣는다. 그 밖의 서식은 빈 양식이라 넣지 않는다."""
    units = dict_units(units)
    forms = sum(str(u.get("별표구분") or "").strip() == "별지" and not is_deleted_title(u.get("별표제목")) for u in units)
    selected = [(u, "별표", "별표") for u in units if is_annex_unit(u)]
    selected += [(u, "별지", FORM_ANNEX_PREFIX) for u in units if is_data_form_unit(u, body, forms)]
    if attachments:
        selected += [(u, kind, f"별표-{kind}") for u in units if (kind := attachment_kind(u))]
    return selected

def form_list_units(units) -> list:
    """서식 목록(`forms`)에 담는 단위 — 별표가 아닌 서식 계열."""
    return [unit for unit in dict_units(units) if not is_annex_unit(unit)]

def _link_findings(selected: list) -> list:
    findings = []
    for unit in selected:
        for key in LINK_KEYS:
            values = unit.get(key) if isinstance(unit.get(key), list) else [unit.get(key)]
            if any(not is_empty(value) and not isinstance(value, str) for value in values):
                findings.append(Finding("annex_link_unreadable",
                                        f"{unit.get('별표구분') or '별표'} {unit.get('별표번호') or '?'} 의 {key} 값을 읽을 수 없음"))
    return findings

def annex_findings(body, *, forms: bool = False, links: bool = True, body_text: str = "", attachments: bool = False) -> list:
    """`별표` 에서 읽지 못해 건너뛰게 되는 것(Finding 목록). 실패로 남길지는 `failure_class.outcome` 이 가른다.

    파일 링크 값은 실제로 쓰는 단위만 본다 — forms=False 면 `select_units` 의 결과(별표 + body_text 가 넘긴 별지
    + attachments 면 붙임·별첨), forms=True 면 서식 목록 단위(`form_list_units`). 읽지 못한 단위 원소와 `별표` 칸 자체는
    어느 쪽인지 알 수 없어 양쪽에서 센다. 파일·본문이 없는 별표는 법제처 자료 그대로라 여기서 세지 않는다(`no_source_annexes`).
    links=False 는 파일을 받지 않는 쪽(연혁의 별표)이 링크 값 검사를 빼는 것이다.
    """
    block = body.get("별표") if isinstance(body, dict) else None
    if not is_empty(block) and not isinstance(block, dict):
        return [Finding("annex_block_unreadable", "별표 칸을 읽을 수 없음")]
    units = raw_units(body)
    findings = []
    if unreadable_items(units):
        findings.append(Finding("unit_unreadable", f"별표단위 중 읽을 수 없는 원소 {unreadable_items(units)}개"))
    if links:
        picked = form_list_units(units) if forms else [unit for unit, _, _ in select_units(units, body_text, attachments)]
        findings += _link_findings(picked)
    return findings

def is_annex_kind(value) -> bool:
    """구분 값(상세 `별표구분`, 목록 `별표종류`)이 별표(본문을 읽는 표)인가. 빈 값은 별표로 본다."""
    return str(value or "").strip() in ("", "별표")


def is_annex_unit(unit: dict) -> bool:
    """상세 응답의 별표 단위인가. 아니면 서식 계열(`서식`·`부록`(서식집) 등)이다."""
    return is_annex_kind(unit.get("별표구분"))


FORM_OPEN, FORM_CLOSE = r"\[<【〔「", r"\]>】〕」"  # 별지를 감싸는 괄호
# 자료 별지 행의 번호 머리("별표-별지", "별표-별지2"). "별표" 접두어라 별표로 읽히고, 진짜 별표 번호와 겹치지 않는다.
FORM_ANNEX_PREFIX = "별표-별지"
# 행정규칙의 `붙임`·`별첨` 단위(가이드라인·기관 목록 같은 본문 자료). 저장 번호는 "별표-붙임1"·"별표-별첨1"이다.
ATTACHMENT_KINDS = ("붙임", "별첨")
# 별표 목록 API(`knd=1`)에 없는 저장 번호의 머리. 목록과의 개수 대조에서는 뺀다.
ATTACHMENT_ANNEX_PREFIXES = tuple(f"별표-{kind}" for kind in ATTACHMENT_KINDS)
UNLISTED_ANNEX_PREFIXES = (FORM_ANNEX_PREFIX, *ATTACHMENT_ANNEX_PREFIXES)
# "별지" 뒤의 번호("1", "제1호", "제1호의2", "1의2"). 묶음 1 = 번호, 묶음 2 = 가지 번호
FORM_NUMBER = r"(?:\s*(?:제\s*)?(\d+)(?:\s*호)?(?:\s*의\s*(\d+))?(?:\s*호)?)?"
# 빈 양식을 부르는 말
_FORM_MARK = re.compile(rf"^\s*[{FORM_OPEN}]\s*별지{FORM_NUMBER}[^{FORM_CLOSE}\n]{{0,10}}[{FORM_CLOSE}]")
_FORM_WORD = (r"(?:서식|양식|대장|명부|위촉장|확인증|"
              r"(?:신청|청구|신고|보고|확인|통지|통보|증명|계획|동의|명세|결정|확약|위임)서)")
# 글 첫머리의 단위 머리표("[별지 1]"·"(붙임 1)"·"<별첨>", 괄호 없는 "붙임 1."·"별첨")
_ATTACHMENT_HEAD = r"(?:붙\s*임|별\s*첨)"
_UNIT_MARK = re.compile(
    rf"^\s*(?:[{FORM_OPEN}(（]\s*(?:별지|{_ATTACHMENT_HEAD}){FORM_NUMBER}[^{FORM_CLOSE})）\n]{{0,10}}[{FORM_CLOSE})）]"
    rf"|{_ATTACHMENT_HEAD}{FORM_NUMBER}(?:\s*[.:]|(?=\s*$))"
    rf"|{_ATTACHMENT_HEAD}\s*\d+(?:\s*의\s*\d+)?(?=\s))")
# 본문이 표를 별지로 넘기는 말("별지와 같다"·"별지 제1호와 같다"). "…호 서식과 같다", "…와 같은 신청서"는 빈 양식을 가리키므로
# 해당하지 않는다.
FORM_REFERENCE = re.compile(
    r"별지" + FORM_NUMBER + r"\s*[)" + FORM_CLOSE + r"]?\s*[와과]\s*같"
    r"(?![은이][^.,\n]{0,20}?" + _FORM_WORD + ")")
# "…서식은 별지와 같다"처럼 별지 앞의 주어가 빈 양식인 경우
_FORM_SUBJECT = re.compile(_FORM_WORD + r"[은는이가]\s*[(" + FORM_OPEN + r"]?\s*$")
# 작성자가 채우는 빈칸 — 자료 표에는 없다
# 작성 빈칸 말. 앞뒤가 한글이 아닌 독립 토큰만 보고('복귀하는'·'귀중품'은 아니다), 빈칸은 줄을 넘지 않는다.
_WS = r"[^\S\r\n]"  # 줄바꿈을 뺀 공백(전각·고정 폭 공백 포함)
_FILL_IN = re.compile("|".join(rf"(?<![가-힣]){token}(?![가-힣])" for token in (
    rf"서명{_WS}{{0,3}}또는{_WS}{{0,3}}(?:날{_WS}{{0,3}})?인", rf"귀{_WS}{{0,3}}하", rf"귀{_WS}{{0,3}}중",
    rf"접수{_WS}{{0,3}}번호", rf"년{_WS}{{2,}}월{_WS}{{2,}}일",
)) + rf"|\({_WS}{{0,3}}서명(?![가-힣])|\({_WS}{{0,3}}인{_WS}{{0,3}}\)")


def is_form_annex_number(article_number) -> bool:
    """저장 번호가 자료 별지 행인가."""
    return str(article_number or "").startswith(FORM_ANNEX_PREFIX)


def is_unlisted_annex_number(article_number) -> bool:
    """별표 목록에 없는 행(자료 별지·붙임·별첨)의 저장 번호인가. 개수 대조에서는 뺀다(목록은 진짜 별표만 센다)."""
    return str(article_number or "").startswith(UNLISTED_ANNEX_PREFIXES)


def is_attachment_annex_number(article_number) -> bool:
    """저장 번호가 붙임·별첨 행인가."""
    return str(article_number or "").startswith(ATTACHMENT_ANNEX_PREFIXES)


def attachment_kind(unit: dict) -> str:
    """`붙임`·`별첨` 단위면 그 구분, 아니면 "". 삭제 자리는 넣지 않는다.

    별표처럼 항상 넣고 별지의 빈 서식 판정(`is_blank_form`·`_form_verdict`)은 쓰지 않는다. 본문이 가리키는 자료이고,
    긴 자료는 안에 섞인 작성 빈칸 말 하나로 전체가 빠질 수 있다."""
    kind = str(unit.get("별표구분") or "").strip()
    return kind if kind in ATTACHMENT_KINDS and not is_deleted_title(unit.get("별표제목")) else ""


_BOX = re.compile(r"[\u2500-\u257F]")
_BOX_RULE = re.compile(r"^[\u2500-\u257F]+$")               # 칸 글 없이 선만 있는 가로줄(행의 경계)
_BOX_CELL = re.compile(r"[│┃|├┤┣┫┠┨]")
_MD_SEPARATOR = re.compile(r"^\|(?:\s*:?-+:?\s*\|)+$")
_SERIAL = re.compile(r"^(?:\d{1,3}\.?|…|⋮|:)$")              # 빈 서식 첫 칸의 연번


def _filled(cells: list) -> bool:
    """행에 값이 있는가. 첫 칸의 연번만 있는 행은 비어 있다."""
    values = [_BOX.sub("", c).replace("<br>", "").strip() for c in cells]
    if values and _SERIAL.match(values[0]):
        values = values[1:]
    return any(values)


def _box_data(lines: list) -> Optional[bool]:
    """선 그림 표의 머리 구간 뒤에 값이 있는가. 가로줄로 나뉜 구간이 둘 이상이 아니면 판단하지 않는다(None)."""
    segments, rows = [], []
    for line in lines + ["─"]:
        if _BOX_RULE.match(line):
            if rows:
                segments.append(rows)
            rows = []
        elif _BOX.search(line) and _BOX_CELL.search(line):
            cells = _BOX_CELL.split(line)
            if not cells[0].strip():  # 바깥 테두리
                cells = cells[1:]
            rows.append(cells)
    if len(segments) < 2:
        return None
    return any(_filled(cells) for segment in segments[1:] for cells in segment)


def _markdown_data(lines: list) -> Optional[bool]:
    """Markdown 표들의 구분 줄 뒤에 값이 있는가. 표가 없으면 None."""
    found, in_data, data = False, False, False
    for line in lines:
        if not line.startswith("|"):
            in_data = False
        elif _MD_SEPARATOR.match(line):
            found = in_data = True
        elif in_data:
            data = data or _filled(line.strip("|").split("|"))
    return data if found else None


def has_fill_in(text: str) -> bool:
    """작성자가 채우는 빈칸(서명·귀하 등)이 있는가."""
    return bool(_FILL_IN.search(str(text or "")))


def has_text_beyond_title(text: str, title: str) -> bool:
    """`[별지 …]`·`[붙임 …]`·`[별첨]` 머리표와 단위 제목을 빼고도 글이 남는가. title 은 단위 제목(머리표가 붙어 있어도
    된다). 제목이 여러 줄로 나뉘어 있어도 제목뿐이면 글이 없는 것이다."""
    def bare(line: str) -> str:
        return re.sub(r"\s", "", _UNIT_MARK.sub("", line))
    name = bare(title)
    lines = [line for line in map(bare, str(text or "").splitlines()) if line not in ("", name)]
    return bool(lines) and "".join(lines) != name


def table_has_values(text: str) -> Optional[bool]:
    """글의 표(선 그림·Markdown) 데이터 칸에 값이 있는가. 판단할 표가 없으면 None."""
    lines = [line.strip() for line in str(text or "").splitlines()]
    results = [r for r in (_box_data(lines), _markdown_data(lines)) if r is not None]
    return any(results) if results else None


def is_blank_form(text: str) -> bool:
    """작성용 빈 서식의 글인가: 작성자 빈칸(서명·귀하 등)이 있거나, 표는 있는데 데이터 칸이 모두 비었다."""
    return has_fill_in(text) or table_has_values(text) is False


def stored_body(rows) -> str:
    """저장하는(저장된) 본문 글 — 별표 행을 뺀 행의 content. 별지 참조는 이 글로만 판단한다."""
    return "\n".join(str(r.get("content") or "") for r in rows
                     if not str(r.get("article_number") or "").startswith("별표"))


def data_form_references(body: str) -> set[str]:
    """본문이 "…와 같다"로 내용을 넘긴 별지 번호(번호 없으면 "", 가지 번호는 "1의2"). 서식을 가리키는 문장은 뺀다."""
    text = str(body or "")
    return {annex_number(m.group(1) or "", m.group(2) or "") for m in FORM_REFERENCE.finditer(text)
            if not _FORM_SUBJECT.search(text[max(0, m.start() - 20):m.start()])}


def is_data_form_unit(unit: dict, body: str, form_count: int) -> bool:
    """`별지` 단위가 빈 서식이 아니라 본문 자료(요율표 등)인가: 저장 본문이 그 별지로 내용을 넘기고, 제목이 서식·삭제가
    아니며, `별표내용` 이 빈 서식(`is_blank_form`)이 아니다(저장 전에 파일 글로 다시 본다). form_count 는 같은 문서의
    삭제되지 않은 별지 단위 수다."""
    if str(unit.get("별표구분") or "").strip() != "별지":
        return False
    referred = data_form_references(body)
    number = annex_number(unit.get("별표번호", ""), unit.get("별표가지번호", ""))
    if not (number in referred or ("" in referred and (not number or form_count == 1))
            or (not number and referred == {"1"})):
        return False
    title = str(unit.get("별표제목") or "")
    if is_deleted_title(title) or re.search(_FORM_WORD, title):
        return False
    content = unit.get("별표내용")
    lines = content if isinstance(content, list) else [content]
    return not is_blank_form("\n".join(
        str(line) for part in lines for line in (part if isinstance(part, list) else [part]) if line))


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
