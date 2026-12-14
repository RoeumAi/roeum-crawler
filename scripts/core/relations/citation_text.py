"""판례의 `참조조문`·`참조판례` 글을 인용 간선 재료로 읽는다(설계 5-4 D). 모두 순수 함수다.

읽지 못한 조각은 버리지 않고 "unparsed" 로 돌려준다. 법령 이름을 법령ID 로 바꾸는 일은 여기서 하지 않는다.
"""
import re
from typing import List, Optional, Tuple

from scripts.core.relations import keys

_ARTICLE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
# 조 번호 뒤의 항·호. "제1항 제4호", "제1호"
_PARAGRAPH = re.compile(r"\s*제\s*(\d+)\s*항")
_ITEM = re.compile(r"\s*제\s*(\d+)\s*호(?:\s*의\s*(\d+))?")
# 앞 조를 이어받는 "제2항", "제4호"(조 번호 없이)
_MORE = re.compile(r"\s*(?:,|및|또는|ㆍ|·)\s*(?=제\s*\d+\s*[항호])")
_MARKER = re.compile(r"[\[［〔]\s*(?:별표\s*)?\d*\s*[\]］〕]|(?<![가-힣])[가나다라마바사아자차카타파하](?:\s*\.)+|(?<!\d)\d\s*\.\s*(?=[^\d\s])|\s/\s|/\s*(?=\[)")
# 이름 앞에 남은 목록 표시·앞 인용의 꼬리("목,", "[행정처분일반]", "이 사건 …")를 끊는 자리
_NAME_BREAK = re.compile(r"[,\]］〕\[\"“”‘’「」～①-⑮]|(?<=[가-힣])\.\s|생략\s")
_NAME_LEAD = re.compile(r"^(?:(?:부분|등|중|목|항|호|및|또는|내지|와|과|이 사건(?: \S*법률)?)\s+)+")
_SEPARATORS = " \t\r\n,.;/ㆍ·∼~()"
_LEADING_WORDS = re.compile(r"^(?:(?:및|또는|내지|와|과|,)\s*)+")
_LAW_SUFFIX = re.compile(r"(?:법|법률|령|규칙|규정|헌법|조례|협정|협약|요령|지침|정관)$")
_SAME = re.compile(r"^(?:같은|동)\s*(법률|법|령|시행령|시행규칙|규칙)\s*(시행령|시행규칙|시행세칙)?$")
# 법령 이름 뒤의 공포 주석: (2007. 4. 11. 법률 제8373호로 전부 개정되기 전의 것)
_PROMULGATION = re.compile(r"\((?=[^()]*(?:호로|것\)))([^()]*(?:\([^()]*\))?[^()]*)\)")
_CURRENT = re.compile(r"\(\s*현행\s*([^()]*(?:\([^()]*\))?[^()]*?)\s*(?:참조)?\s*\)")
_MAX_NAME = 60
_MAX_RANGE = 30

_DOCKET = re.compile(r"(?<![\d가-힣])(\d{2}|(?:19|20|42)\d{2})\s*(헌[가나다라마바사아]|[가-힣]{1,3})\s*(\d{1,7})(?!\d)"
                     r"(?![시분초명개일회원번층년월조항호])")
_MORE_SERIAL = re.compile(r"\s*[,ㆍ·]\s*(\d{1,7})(?![\d가-힣]|\s*\.)")
_COURT = re.compile(r"대법원|대법(?![관원])|헌법재판소|헌재|[가-힣]*(?:고등법원|지방법원|행정법원|가정법원|특허법원|고법|지법|행법|가법)")
_COURT_ABBR = (("고법", "고등법원"), ("지법", "지방법원"), ("행법", "행정법원"), ("가법", "가정법원"))
_DATE = re.compile(r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})")


def canonical_court(name: str) -> str:
    text = re.sub(r"\s+", "", name or "")
    if text == "대법":
        return "대법원"
    if text == "헌재":
        return "헌법재판소"
    for short, full in _COURT_ABBR:
        if text.endswith(short):
            return text[:-len(short)] + full
    return text


def docket(year: str, code: str, serial: str) -> str:
    """사건번호 표기. 1900년대는 DB 와 같이 두 자리 연도."""
    return f"{year[2:] if len(year) == 4 and year.startswith('19') else year}{code}{serial}"


def case_key(court: str, number: str) -> str:
    return f"casenum:{court}|{number}"


def parse_case_refs(text: str) -> List[dict]:
    """참조판례 글 → [{key, court, number, text}]. 법원이 생략되면 앞에 적힌 법원을 잇는다."""
    plain = " ".join(str(text or "").split())
    found, seen = [], set()
    courts = [(m.start(), canonical_court(m.group(0))) for m in _COURT.finditer(plain)]
    for match in _DOCKET.finditer(plain):
        year, code, serial = match.groups()
        court = next((name for start, name in reversed(courts) if start < match.start()), "")
        if code.startswith("헌"):
            court = "헌법재판소"
        serials, position = [serial], match.end()
        while more := _MORE_SERIAL.match(plain, position):
            serials.append(more.group(1))
            position = more.end()
        for one in serials:
            number = docket(year, code, one)
            key = case_key(court, number)
            if key not in seen:
                seen.add(key)
                found.append({"key": key, "court": court, "number": number, "text": plain[match.start():position]})
    return found


def parse_subtitle(subtitle: str) -> Tuple[Optional[str], Optional[str]]:
    """판례 부제 → (이 문서의 사건 키, 선고일). 읽지 못하면 None."""
    text = " ".join(str(subtitle or "").split())
    refs = parse_case_refs(text)
    constitutional = text.startswith("전원재판부") or text.startswith("지정재판부")
    key = None
    if refs:
        court = "헌법재판소" if constitutional else refs[0]["court"]
        key = case_key(court, refs[0]["number"])
    date = _DATE.search(text)
    decided = f"{date.group(1)}-{int(date.group(2)):02d}-{int(date.group(3)):02d}" if date else None
    return key, decided


def _name_from(prefix: str) -> Optional[str]:
    """조 번호 앞 글 → 법령 이름(또는 "같은 법" 꼴). 이름이 아니면 None."""
    text = _NAME_BREAK.split(prefix.strip(_SEPARATORS))[-1].strip(_SEPARATORS)
    text = _LEADING_WORDS.sub("", text).strip(_SEPARATORS)
    text = _NAME_LEAD.sub("", text)
    text = re.sub(r"^구\s+", "", text)
    if not text or len(text) > _MAX_NAME:
        return None
    if _SAME.match(text) or text in ("법", "영", "령", "규칙", "시행령", "시행규칙"):
        return text
    squeezed = re.sub(r"\s+", "", text)
    return text if _LAW_SUFFIX.search(squeezed) else None


def _resolve_same(name: str, last: Optional[str]) -> Optional[str]:
    """"같은 법 시행령"·"시행령" 을 앞에서 나온 법령 이름으로 바꾼다. 앞 법령이 없으면 None."""
    match = _SAME.match(name)
    if not match and name not in ("시행령", "시행규칙"):
        return None if name in ("법", "영", "령", "규칙") else name
    if not last:
        return None
    base = re.sub(r"\s*(?:시행령|시행규칙)$", "", last).strip()
    if not match:
        return f"{base} {name}"
    head, tail = match.groups()
    if tail:
        return f"{base} {tail}"
    if head in ("법", "법률"):
        return base
    if head in ("령", "시행령"):
        return f"{base} 시행령"
    return f"{base} 시행규칙"


def _numbers(match) -> str:
    return keys.article_number(match.group(1), match.group(2))


def parse_statute_refs(text: str) -> List[dict]:
    """참조조문 글 → [{name, article, paragraph, item, old_law, current_text, text}] 와 {"unparsed": 글}."""
    source = " ".join(str(text or "").split())
    notes: List[str] = []

    def keep(pattern, label, value):
        def repl(match):
            notes.append(match.group(1).strip())
            return f" \x00{label}{len(notes) - 1}\x00 "
        return pattern.sub(repl, value)

    # 괄호 속 조 번호가 본문 인용으로 읽히지 않게 먼저 자리표시자로 바꾼다.
    source = keep(_CURRENT, "c", source)
    source = keep(_PROMULGATION, "p", source)
    source = re.sub(r"\([^()\x00]*(?:\([^()]*\))?[^()\x00]*\)", " ", source)
    source = _MARKER.sub(" , ", source)

    found: List[dict] = []
    last_name: Optional[str] = None
    old_law: Optional[str] = None
    previous_article: Optional[str] = None
    position = 0
    note_mark = re.compile(r"\x00([cp])(\d+)\x00")

    for match in _ARTICLE.finditer(source):
        if match.start() < position:
            continue
        prefix = source[position:match.start()]
        promulgation = None
        for kind, index in note_mark.findall(prefix):
            if kind == "p":
                promulgation = notes[int(index)]
            elif found and "article" in found[-1]:
                found[-1]["current_text"] = notes[int(index)]
        bare = note_mark.sub(" ", prefix)
        article = _numbers(match)
        stripped = bare.strip(_SEPARATORS)
        stripped = _LEADING_WORDS.sub("", stripped).strip(_SEPARATORS)
        if "부칙" in stripped:
            found.append({"unparsed": note_mark.sub(" ", source[position:match.end()]).strip(_SEPARATORS)})
            name = None
            last_name = None
        elif stripped and stripped not in ("구", "내지"):
            name = _name_from(bare)
            name = _resolve_same(name, last_name) if name else None
            if name is None:
                found.append({"unparsed": note_mark.sub(" ", source[position:match.end()]).strip(_SEPARATORS)})
                last_name = None
            else:
                marked = promulgation or ("구" if re.search(r"(?:^|[\s,\]］〕/])구\s", bare) else None)
                if name != last_name or marked:
                    old_law = marked
                last_name = name
        else:
            name = last_name
            if name is None:
                found.append({"unparsed": match.group(0)})
        end = match.end()
        refs = []
        cursor = end
        while True:
            paragraph = _PARAGRAPH.match(source, cursor)
            if paragraph:
                cursor = paragraph.end()
            item = _ITEM.match(source, cursor)
            if item:
                cursor = item.end()
            number = None
            if item:
                number = f"{int(item.group(1))}.{int(item.group(2))}" if item.group(2) else int(item.group(1))
            if paragraph or item:
                value = int(paragraph.group(1)) if paragraph else (refs[-1][0] if refs else None)
                refs.append((value, number))
            more = _MORE.match(source, cursor)
            if not more or not (paragraph or item):
                break
            cursor = more.end()
        position = cursor
        if name is None:
            previous_article = None
            continue
        if previous_article and bare.strip(_SEPARATORS) == "내지":
            low, high = previous_article, article
            if low.isdigit() and high.isdigit() and 0 < int(high) - int(low) <= _MAX_RANGE:
                for between in range(int(low) + 1, int(high)):
                    found.append(_ref(name, str(between), None, None, old_law, source[match.start():position]))
        for paragraph_value, item_value in refs or [(None, None)]:
            found.append(_ref(name, article, paragraph_value, item_value, old_law,
                              f"{name} {source[match.start():position].strip(_SEPARATORS)}"))
        previous_article = article

    for kind, index in note_mark.findall(source[position:]):
        if kind == "c" and found and "article" in found[-1]:
            found[-1]["current_text"] = notes[int(index)]
    if not found and note_mark.sub("", source).strip(_SEPARATORS):
        found.append({"unparsed": note_mark.sub(" ", source).strip(_SEPARATORS)})
    return found


def _ref(name, article, paragraph, item, old_law, text) -> dict:
    return {"name": name, "article": article, "paragraph": paragraph, "item": item, "old_law": old_law,
            "current_text": None, "text": " ".join(text.split())[:200]}
