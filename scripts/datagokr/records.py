"""data.go.kr 응답을 저장 모양으로 바꾸는 순수 함수: 사건번호·법원 정규화, 개인정보 가림, 섹션 나눔, 해시."""
import hashlib
import re

NUMBER = re.compile(r"(\d{2,4})([가-힣]{1,4})(\d+)")
_COURT_FIXES = {"서울행정병원": "서울행정법원", "천천지방법원": "춘천지방법원", "대법관": "대법원"}
_COURT_SHORT = (("지법", "지방법원"), ("고법", "고등법원"), ("행법", "행정법원"))
_COURT = re.compile(r"^(.*?(?:고등법원|지방법원|행정법원|가정법원|특허법원|대법원|헌법재판소))")


def compact(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def clean_case_number(value: str) -> str:
    """화면에 쓸 사건번호: 공백과 앞의 '사건'을 지운다."""
    return re.sub(r"^사건", "", compact(value))


def case_numbers(value: str) -> list[str]:
    """비교용 번호(연도+부호+일련번호). 지역 괄호·꼬리는 버리고 병합(1,2)은 나눈다."""
    numbers, prefix = [], None
    for part in re.split(r"[,·ㆍ]", clean_case_number(value)):
        found = NUMBER.search(part)
        if found:
            numbers.append("".join(found.groups()))
            prefix = found.group(1) + found.group(2)
        elif prefix and re.match(r"\d+", part):
            numbers.append(prefix + re.match(r"\d+", part).group())
    return numbers


def court_base(value: str) -> str:
    """지원·재판부를 뗀 본원 이름. 알아볼 수 없으면 빈 글."""
    name = re.sub(r"[(（].*?[)）]", "", compact(value)).split("-")[0]
    name = _COURT_FIXES.get(name, name)
    for short, full in _COURT_SHORT:
        name = name.replace(short, full)
    found = _COURT.match(name)
    return found.group(1) if found else ""


def keys_from_subtitle(sub_title: str) -> list[tuple[str, str]]:
    """우리 `case` 부제('법원 [날짜 선고] 번호 판결', '법원-번호')에서 (법원, 번호) 열쇠."""
    head = re.match(r"[^\d]+", sub_title or "")
    if not head:
        return []
    court = court_base(head.group().rstrip(" -"))
    if not court:
        return []
    rest = sub_title[head.end():]
    rest = re.sub(r"\d{4}\.\s*\d{1,2}\.\s*\d{1,2}\.?", " ", rest)  # 선고일
    return [(court, n) for n in case_numbers(rest)]


def ruling_doc_id(court: str, number: str) -> str:
    return "comwel-" + hashlib.sha1(f"{court}|{number}".encode("utf-8")).hexdigest()[:16]


# 생년월일·생년 표기. '발생'·'생긴'처럼 뒤에 다른 말이 이어지는 '생'은 건드리지 않는다.
_BIRTH_TAIL = r"생(?=$|[^가-힣]|인|으로|이며|이고|이다|의|은|임)"
_BIRTH_DATE = r"(?:(?:19|20)?\d{2})\s*(?:\.|년|-)\s*\d{1,2}\s*(?:\.|월|-)\s*\d{1,2}\s*(?:\.|일)?"
_MASKS = (
    (re.compile(rf"(?<!\d){_BIRTH_DATE}(\s*){_BIRTH_TAIL}"), r"○○○○. ○. ○.\1생"),
    (re.compile(rf"(생\s*년\s*월\s*일\s*[:：]?\s*\(?){_BIRTH_DATE}"), r"\1○○○○. ○. ○."),
    (re.compile(rf"(?<!\d)(?:19|20)\d{{2}}(\s*년\s*){_BIRTH_TAIL}"), r"○○○○\1생"),
    # 붙여 쓴 '년생'('78년생', ‘66.년생, '1970년생 남자'). 두 자리 생년이 판정서에 가장 많다.
    (re.compile(r"(?<!\d)(?:19|20)\d{2}(\s*\.?\s*년)생(?![산활])"), r"○○○○\1생"),
    (re.compile(r"(?<![\d○])\d{2}(\s*\.?년)생(?![산활])"), r"○○\1생"),
    (re.compile(r"(?<!\d)(?:(?:19|20)\d{2}|\d{2})(\s*\.?\s*년\s*)\d{1,2}(\s*월)\s*생(?![산활필])"), r"○○○○\1○\2생"),
    (re.compile(r"(생\s*년\s*월\s*일\s*[:：]?\s*\(?)(?:19|20)\d{2}(\s*년)"), r"\1○○○○\2"),
    (re.compile(rf"(?<!\d){_BIRTH_DATE}(\s*)(?=출\s*생)"), r"○○○○. ○. ○.\1"),
    (re.compile(r"(?<!\d)(?:19|20)\d{2}(\s*년\s*)(?=출\s*생)"), r"○○○○\1"),
    (re.compile(r"(?<!\d)\d{6}\s*-\s*[1-8](?:\d{6}|[*●○xX]{2,6})"), "○○○○○○-○○○○○○○"),
    (re.compile(r"(?<!\d)01[016789][-.\s]?\d{3,4}[-.\s]?\d{4}(?!\d)"), "○○○-○○○○-○○○○"),
)


def mask_personal(text: str) -> str:
    """생년월일·주민등록번호·휴대전화 표기를 가린다. 이름은 원본에서 이미 가려져 온다."""
    for pattern, replacement in _MASKS:
        text = pattern.sub(replacement, text or "")
    return text or ""


def is_boilerplate_dismissal(body: str) -> bool:
    """심리불속행처럼 내용 없이 상고를 기각하는 정형문."""
    text = compact(body)
    return len(text) < 1500 and ("심리불속행" in text or "상고심절차에관한특례법" in text)


RULING_MARKERS = {"주문", "청구취지", "항소취지", "청구취지및항소취지", "이유"}
DISEASE_MARKERS = {"주문", "청구취지", "신청취지", "신청내용", "신청인주장", "진료기록및의학적소견", "의학적소견",
                   "인정사실", "관련법령", "판단", "결론"}
REVIEW_MARKERS = {"주문", "청구취지", "이유"}
_SECTION_NAMES = {"청구취지및항소취지": "청구취지 및 항소취지", "신청인주장": "신청인 주장",
                  "진료기록및의학적소견": "진료기록 및 의학적 소견"}


def split_sections(body: str, markers: set) -> list[dict]:
    """표지 한 줄('주         문', '이   유')로 나눈다. 표지 앞 글은 '전문'. 같은 표지가 다시 나오면 새 조각이다."""
    sections = [{"title": "전문", "lines": []}]
    for line in (body or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        name = compact(line)
        if name in markers:
            sections.append({"title": _SECTION_NAMES.get(name, name), "lines": []})
        else:
            sections[-1]["lines"].append(line.rstrip())
    out = []
    for section in sections:
        text = re.sub(r"\n{3,}", "\n\n", "\n".join(section["lines"])).strip()
        if text:
            out.append({"title": section["title"], "text": text})
    return out


def source_hash(title: str, body: str, *facets: str) -> str:
    """증분 비교용: 저장할 제목·본문(공백 제외)과 결과·유형 칸."""
    joined = "\x1f".join([title or "", compact(body), *[f or "" for f in facets]])
    return hashlib.sha1(joined.encode("utf-8")).hexdigest()
