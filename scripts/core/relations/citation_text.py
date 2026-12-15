"""판례의 `참조조문`·`참조판례` 글을 인용 간선 재료로 읽는다(설계 5-4 D). 모두 순수 함수다.

읽지 못한 조각은 버리지 않고 "unparsed" 로 돌려준다. 법령 이름을 법령ID 로 바꾸는 일은 여기서 하지 않는다.
"""
import re
from typing import List, Optional, Tuple

from scripts.case.logic.scraper import extract_judgment_date
from scripts.core.relations import keys

# 읽는 규칙이 바뀌면 올린다(저장된 판례 인용 문서를 다시 계산한다).
CITATION_PARSER_VERSION = 8

_ARTICLE = re.compile(r"제\s*(\d+)\s*조(?:\s*의\s*(\d+))?")
# 조 번호 뒤의 항·호. "제1항 제4호", "제1호"
_PARAGRAPH = re.compile(r"\s*제\s*(\d+)\s*항")
_ITEM = re.compile(r"\s*제\s*(\d+)\s*호(?:\s*의\s*(\d+))?")
# 앞 조를 이어받는 "제2항", "제4호"(조 번호 없이)
_MORE = re.compile(r"\s*(?:,|및|또는|ㆍ|·)\s*(?=제\s*\d+\s*[항호])")
_MARKER = re.compile(r"[\[［〔]\s*\d*\s*[\]］〕]|(?<![가-힣])[가나다라마바사아자차카타파하](?:\s*\.)+|(?<!\d)\d\s*\.\s*(?=[^\d\s])|\s/\s|/\s*(?=\[)")
# 이름 앞에 남은 목록 표시·앞 인용의 꼬리("목,", "[행정처분일반]", "이 사건 …")를 끊는 자리
# `_MARKER` 중 앞 쟁점이 끝났다고 볼 수 있는 것: `[n]`, 둘째부터의 `나.`·`2.`. `/`·`가.`·`1.` 은 같은 쟁점 안의 구분·목일 수 있다.
_NEW_ISSUE = re.compile(r"\s*(?:[\[［〔]|[나다라마바사아자차카타파하2-9])")
_NAME_BREAK = re.compile(r"[,\]］〕\[\"“”‘’「」～①-⑮]|(?<=[가-힣])\.\s|생략\s")
_NAME_LEAD = re.compile(r"^(?:(?:부분|등|중|목|항|호|및|또는|내지|와|과|이 사건(?: \S*법률)?)\s+)+")
_SEPARATORS = " \t\r\n,.;/ㆍ·∼~～()"
_AROUND_RANGE = " \t\r\n,.;/ㆍ·()"
_RANGE_WORDS = ("내지", "부터", "~", "∼", "～")
_LEADING_WORDS = re.compile(r"^(?:(?:및|또는|내지|와|과|,)\s*)+")
_LAW_SUFFIX = re.compile(r"(?:법|법률|령|규칙|규정|헌법|조례|협정|협약|요령|지침|정관)$")
_SAME = re.compile(r"^(?:같은|동)\s*(법률|법|령|시행령|시행규칙|규칙)\s*(시행령|시행규칙|시행세칙)?$")
# 법령 이름 뒤의 공포 주석: (2007. 4. 11. 법률 제8373호로 전부 개정되기 전의 것)
_PROMULGATION = re.compile(r"\((?=[^()]*(?:호로|것\)))([^()]*(?:\([^()]*\))?[^()]*)\)")
_CURRENT = re.compile(r"\(\s*현행\s*([^()]*(?:\([^()]*\))?[^()]*?)\s*(?:참조)?\s*\)")
_MAX_NAME = 60
# 공포 주석 가운데 옛 법을 가리키는 것. "…호로 개정된 것"은 그 판본이라는 메모일 뿐 옛 법 표시가 아니다.
_OLD_NOTE = re.compile(r"되기\s*전|폐지|시행되던")
_GU = re.compile(r"(?:^|[\s,\]］〕/])구\s")
# 법령 이름 앞에 남은 항·호·"같은 조"·"단서" 꼬리. 조 번호 없이는 무엇을 가리키는지 확정하지 않는다.
_LEFTOVER = re.compile(
    r"^(?:[\s,.;/·ㆍ∼~～()]|부터(?![가-힣])|까지(?:의(?:\s*규정)?)?(?![가-힣])|(?:같은|동)\s*조(?![가-힣])|(?:단서|본문|전단|후단|각\s*호)(?![가-힣])"
    r"|제\s*\d+\s*[항호목](?:\s*의\s*\d+)?|(?<![가-힣])[가-하]\s*목(?![가-힣])|(?:및|또는|내지|의)(?![가-힣]))*")
_CLAUSE_WORD = re.compile(r"제\s*\d+\s*[항호목]|(?<![가-힣])[가-하]\s*목(?![가-힣])|(?:같은|동)\s*조(?![가-힣])")
_PARENTHESIZED = re.compile(r"[(（][^()（）]*[)）]")
_MAX_RANGE = 30
# 조문 뒤의 별표 표기. 법령 이름 자리에 남으면 뒤 조문이 법 이름을 잃는다.
_ANNEX = re.compile(r"[\[［〔]\s*별표[^\[\]［］〔〕]*[\]］〕]|(?<![가-힣])별표\s*\d+(?:\s*의\s*\d+)?")
# '제17조 내지 19조' 처럼 끝 조에 "제"가 없는 범위.
_BARE_END = re.compile(r"(제\s*\d+\s*조(?:\s*의\s*\d+)?(?:\s*제\s*\d+\s*[항호])*\s*(?:내지|부터|~|∼|～)\s*)(?=\d+\s*조)")
# 읽지 않아도 잃는 것이 없는 말(연결어·단서/본문 따위). 이 말과 문장부호를 빼고 남는 글은 unparsed 로 남긴다.
_FILLER = re.compile(r"(?<![가-힣])(?:구|및|또는|와|과|내지|부터|까지(?:의(?:\s*규정)?)?|의|중|등|부분|이 사건(?: \S*법률)?|단서|본문|전단|후단|각\s*호)(?![가-힣])")
_CONTENT = re.compile(r"[가-힣A-Za-z0-9]")
_DERIVED = re.compile(r"\s*(?:시행령|시행규칙|시행세칙)$")

# 사건 부호 자리의 낱말("9. 24. 선고 85누…"의 24+선고+85)은 번호가 아니다. 읽으면 뒤의 진짜 번호를 놓친다.
_NOT_CODE = r"(?!(?:선고|대법원?|헌재|고법|지법|판결|결정|공)(?![가-힣]))"
_DOCKET = re.compile(r"(?:(?<![\d가-힣])|(?<=선고))(\d{2}|(?:19|20|42)\d{2})\s*" + _NOT_CODE +
                     r"(헌[가나다라마바사아]|[가-힣]{1,3})\s*(\d{1,7})(?!\d)"
                     r"(?![시분초명개일회원번층년월조항호])")
_PRONOUNCED = re.compile(r"선고[\s,.]*")
_MORE_SERIAL = re.compile(r"\s*[,ㆍ·]\s*(\d{1,7})(?![\d가-힣]|\s*\.)")
# 지원 이름은 본원에 붙여 읽는다. 본원 없이 지원만 적혀 있으면 법원을 확정하지 않는다(앞 법원도 잇지 않는다).
_COURT = re.compile(r"대법원|대법(?![관원])|헌법재판소|헌재|[가-힣]*(?:고등법원|지방법원|행정법원|가정법원|특허법원|고법|지법|행법|가법)"
                    r"(?:\s*[가-힣]{1,5}지원(?![가-힣]))?|(?<![가-힣])[가-힣]{2,5}지원(?![가-힣])")
_COURT_ABBR = (("고법", "고등법원"), ("지법", "지방법원"), ("행법", "행정법원"), ("가법", "가정법원"))
_DATE = re.compile(r"(\d{4})\s*\.\s*(\d{1,2})\s*\.\s*(\d{1,2})")


def canonical_court(name: str) -> str:
    text = re.sub(r"\s+", "", name or "")
    branch = re.fullmatch(r"(.*(?:법원|고법|지법|행법|가법))(.+지원)", text)
    if branch:
        return canonical_court(branch.group(1)) + branch.group(2)
    if text.endswith("지원"):
        return ""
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
    """참조판례 글 → [{key, court, number, text}]. 법원이 생략되면 앞에 적힌 법원을 잇고, 끝내 없으면 key 가 None."""
    plain = " ".join(str(text or "").split())
    found, seen = [], set()
    courts = [(m.start(), canonical_court(m.group(0))) for m in _COURT.finditer(plain)]
    for match in _DOCKET.finditer(plain):
        year, code, serial = match.groups()
        court = next((name for start, name in reversed(courts) if start < match.start()), "")
        if code.startswith("헌"):
            court = "헌법재판소"
        elif court == "헌법재판소":
            court = ""  # 헌재 사건이 아닌 번호에 헌재를 잇지 않는다
        serials, position = [serial], match.end()
        while more := _MORE_SERIAL.match(plain, position):
            serials.append(more.group(1))
            position = more.end()
        for one in serials:
            number = docket(year, code, one)
            key = case_key(court, number) if court else None
            if (court, number) not in seen:
                seen.add((court, number))
                found.append({"key": key, "court": court, "number": number, "text": plain[match.start():position]})
    return found


def unread_case_refs(text: str) -> List[str]:
    """"선고" 뒤에 사건번호를 읽지 못한 조각들. 버리지 않고 unparsed 간선으로 남긴다."""
    plain = " ".join(str(text or "").split())
    return [plain[max(0, m.start() - 30):m.end() + 30] for m in _PRONOUNCED.finditer(plain)
            if not _DOCKET.match(plain, m.end())]


def parse_subtitle(subtitle: str) -> Tuple[Optional[str], Optional[str]]:
    """판례 부제 → (이 문서의 사건 키, 선고일). 확실하지 않으면 None.

    `extract_judgment_date` 와 같은 규칙이다: 괄호 속(원심·재결)은 보지 않고, "][" 로 여러 심급이 이어지면 둘 다 None.
    헌법재판소 부제는 날짜가 번호 뒤에 와서 날짜가 하나뿐일 때 읽는다.
    """
    text = " ".join(str(subtitle or "").split())
    constitutional = text.startswith(("전원재판부", "지정재판부"))
    removed = 1
    while removed:
        text, removed = _PARENTHESIZED.subn(" ", text)
    if "][" in text:
        return None, None
    refs = parse_case_refs(text)
    court = "헌법재판소" if constitutional else (refs[0]["court"] if refs else "")
    key = case_key(court, refs[0]["number"]) if refs and court else None
    if not constitutional:
        return key, extract_judgment_date(subtitle)
    dates = {tuple(map(int, found)) for found in _DATE.findall(text)}
    if len(dates) != 1:
        return key, None
    year, month, day = dates.pop()
    return key, f"{year}-{month:02d}-{day:02d}"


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


def _meaningful(text: str) -> bool:
    return bool(_CONTENT.search(_FILLER.sub(" ", text)))


def _expand(low: str, high: str) -> Optional[List[str]]:
    """범위 두 끝 사이의 조 번호. 본번호끼리, 또는 같은 본번호의 가지번호끼리만 펼친다. 확정할 수 없으면 None."""
    (low_base, _, low_branch), (high_base, _, high_branch) = low.partition("."), high.partition(".")
    if not low_branch and not high_branch and low_base.isdigit() and high_base.isdigit():
        if 0 < int(high_base) - int(low_base) <= _MAX_RANGE:
            return [str(n) for n in range(int(low_base) + 1, int(high_base))]
    if low_base == high_base and low_branch.isdigit() and high_branch.isdigit():
        if 0 < int(high_branch) - int(low_branch) <= _MAX_RANGE:
            return [f"{low_base}.{n}" for n in range(int(low_branch) + 1, int(high_branch))]
    return None


def _split_issues(source: str) -> Tuple[str, List[int]]:
    """쟁점 표시(`나.`, `[2]`, `/`)를 쉼표로 바꾸고, 바꾼 글에서 새 쟁점(`_NEW_ISSUE`)이 시작하는 자리를 함께 돌려준다."""
    parts, starts, end, length = [], [], 0, 0
    for match in _MARKER.finditer(source):
        before = source[end:match.start()]
        parts += [before, " , "]
        if _NEW_ISSUE.match(match.group(0)):
            starts.append(length + len(before))
        length += len(before) + 3
        end = match.end()
    return "".join(parts) + source[end:], starts


def parse_statute_refs(text: str) -> List[dict]:
    """참조조문 글 → [{name, article, paragraph, item, old_law, current_text, text}] 와 {"unparsed": 글}."""
    original = " ".join(str(text or "").split())
    source = _BARE_END.sub(r"\1제", original)
    notes: List[str] = []

    def keep(pattern, label, value):
        def repl(match):
            notes.append(match.group(1).strip())
            return f" \x00{label}{len(notes) - 1}\x00 "
        return pattern.sub(repl, value)

    # 괄호 속 조 번호가 본문 인용으로 읽히지 않게 먼저 자리표시자로 바꾼다.
    source = keep(_CURRENT, "c", source)
    source = keep(_PROMULGATION, "p", source)
    dropped: List[str] = []

    def drop(match):
        if "별표" in match.group(0):
            dropped.append(match.group(0))
        return " "
    source = re.sub(r"\([^()\x00]*(?:\([^()]*\))?[^()\x00]*\)", drop, source)

    def annex(match):
        dropped.append(match.group(0))
        return " "
    source = _ANNEX.sub(annex, source)
    source, issue_starts = _split_issues(source)

    found: List[dict] = []
    last_name: Optional[str] = None
    unsure = False  # 쟁점이 바뀌어 이름 없는 조의 법을 모른다. last_name 은 "같은 법"의 기준으로 남긴다.
    old_law: Optional[str] = None
    version_note: Optional[str] = None
    marks: dict = {}  # 법령 이름 → 마지막으로 이름을 적어 인용했을 때의 (옛 법 표시, 판본 메모)
    base_name, base_mark = None, (None, None)  # 바로 앞에 적힌 기본 법과 그 표시("같은 법"이 가리키는 것)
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
        whole = note_mark.sub(" ", prefix)
        ranged = whole.strip(_AROUND_RANGE) in _RANGE_WORDS
        lead = _LEFTOVER.match(whole).group(0)
        if _CLAUSE_WORD.search(lead):
            found.append({"unparsed": lead.strip(_SEPARATORS)})
        bare = whole[len(lead):]
        article = _numbers(match)
        stripped = bare.strip(_SEPARATORS)
        stripped = _LEADING_WORDS.sub("", stripped).strip(_SEPARATORS)
        if "부칙" in stripped:
            found.append({"unparsed": note_mark.sub(" ", source[position:match.end()]).strip(_SEPARATORS)})
            name = None
            last_name = None
            unsure = False
        elif stripped and stripped not in ("구", "내지"):
            written = _name_from(bare)
            name = _resolve_same(written, last_name) if written else None
            if name is None:
                found.append({"unparsed": note_mark.sub(" ", source[position:match.end()]).strip(_SEPARATORS)})
                last_name = None
            else:
                gu = bool(_GU.search(whole))
                marked = promulgation if promulgation and (gu or _OLD_NOTE.search(promulgation)) else \
                    ("구" if gu else None)
                note = promulgation if promulgation and not marked else None
                before = bare[:max(bare.rfind(written), 0)]
                if _meaningful(before):
                    found.append({"unparsed": before.strip(_SEPARATORS)})
                base = _DERIVED.sub("", name)
                # 이름을 적은 인용은 앞의 옛 법 표시를 잇지 않는다. "같은 법"·"같은 법 시행령"은 바로 앞 기본 법의 것을 잇는다.
                if written == name or marked or note:
                    old_law, version_note = marked, note
                elif name == base:
                    old_law, version_note = base_mark
                else:  # 시행령: 기본 법이나 앞서 적은 그 시행령이 옛 것이면 옛 것(공포 번호는 옮기지 않는다)
                    old = base_mark[0] or marks.get(name, (None, None))[0]
                    old_law, version_note = ("구" if old else None), None
                marks[name] = (old_law, version_note)
                if written == name and name == base:
                    base_name, base_mark = base, (old_law, version_note)
                elif written == name and base != base_name:  # 다른 법의 시행령만 적음: "구"만 옮기고 공포·판본 글은 옮기지 않는다
                    base_name, base_mark = base, ("구" if old_law else None, None)
                last_name = name
            unsure = False
        else:
            name = last_name
            # 앞 쟁점이 하위 법령(시행령·시행규칙)으로 끝났으면 새 쟁점의 이름 없는 조가 어느 법인지 확정하지 않는다.
            # 모법으로도 읽지 않는다: "근로기준법 …, 산업안전보건법 …, 같은법시행규칙 … 나. 제71조"의 제71조는 근로기준법이다.
            if name and _DERIVED.search(name) and any(position <= start < match.start() for start in issue_starts):
                unsure = True
            if unsure:
                name = None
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
        if previous_article and ranged:
            between = _expand(previous_article, article)
            if between is None:
                found.append({"unparsed": f"{name} {previous_article} ~ {article}"})
            for number_between in between or []:
                found.append(_ref(name, number_between, None, None, old_law, version_note, source[match.start():position]))
        for paragraph_value, item_value in refs or [(None, None)]:
            found.append(_ref(name, article, paragraph_value, item_value, old_law, version_note,
                              f"{name} {source[match.start():position].strip(_SEPARATORS)}"))
        previous_article = article

    for kind, index in note_mark.findall(source[position:]):
        if kind == "c" and found and "article" in found[-1]:
            found[-1]["current_text"] = notes[int(index)]
    tail = note_mark.sub(" ", source[position:]).strip(_SEPARATORS)
    if found and _meaningful(tail):
        found.append({"unparsed": tail})
    if not found:  # 조를 하나도 못 읽었으면 원문 그대로("… 시행령 [별표 6]" 의 법 이름을 버리지 않는다)
        return [{"unparsed": original}] if original.strip(_SEPARATORS) else []
    return found + [{"unparsed": text} for text in dropped]


def _ref(name, article, paragraph, item, old_law, version_note, text) -> dict:
    return {"name": name, "article": article, "paragraph": paragraph, "item": item, "old_law": old_law,
            "version_note": version_note, "current_text": None, "text": " ".join(text.split())[:200]}
