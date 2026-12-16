"""판례 **본문**의 법령 인용(`case_body_citation`, roeum-crawler#121). 참조조문 칸 인용(`case_citation`)과 다른 문서·종류로 따로 둔다.

- 법령 이름·조·항·호를 읽는 규칙은 `citation_text.parse_statute_refs` 한 곳을 쓴다. 이 모듈은 줄글에서 "이름 + 제N조…" 조각을
  찾아 그 함수에 넘기고, "같은 법"·약칭("이하 '법'이라 한다")·"구 …(…전의 것)" 같은 글 속 문맥만 다룬다.
- 간선을 현행 조문에 잇는 판단(구법·전부개정 전 선고·제정 전 선고)은 `case_citation.refs_to_edges` 와 같다.
- 간선마다 `source: "body"`, 말한 쪽 `speaker`(party 당사자 주장 / lower_court 원심 / court), 나온 섹션 `sections` 를 남긴다.
- 일일 단계에는 붙이지 않았다: `manual.py relation:sync --kind case_body_citation`(기본 미리 보기).
"""
import re
import time
from dataclasses import dataclass
import logging
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from scripts.core import law_former_titles
from scripts.core.relations import case_citation, citation_text, doc, keys
from scripts.core.relations.case_citation import CASE_COLLECTIONS, CaseSummary, LawHistory
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync import build_resolver, load_owners
from scripts.core.relations.sync_plan import HOLD_RATIO

logger = logging.getLogger(__name__)

KIND = "case_body_citation"
BODY_PARSER_VERSION = 4  # 본문 조각을 찾는 규칙이 바뀌면 올린다
# 인용 칸·당사자·주문은 본문 인용이 아니다. 나머지 섹션(판시사항·판결요지·이유·전문·상고이유 …)을 읽는다.
EXCLUDED_SECTIONS = ("참조조문", "참조판례", "연관판결", "인정근거", "주문", "원고", "피고")
ROW_FILTER = {"doc_type": {"$nin": list(EXCLUDED_SECTIONS)}, "metadata.is_active": {"$ne": False},
              "metadata.search_only": {"$ne": True}}
PROJECTION = {"doc_id": 1, "doc_type": 1, "chunk_seq": 1, "content": 1, "content_hash": 1, "sub_title": 1,
              "metadata.effective": 1}
SPEAKERS = ("party", "lower_court", "court")
_BATCH = 200
_MASS_DELETE = 10

_WORD = r"[가-힣A-Za-z0-9ㆍ·]"
# 법 이름: 「…」 / (앞 낱말들 + 법·법률 낱말 [+ 시행령·시행규칙]) / 같은 영·동 영 / 시행령·시행규칙.
# 앞 낱말들(`pre`)은 띄어쓰기 있는 이름("근로자퇴직급여 보장법")을 위해 넓게 잡고, 어디까지가 이름인지는 `_name_words` 가 정한다.
_NAME = (r"(?<![가-힣A-Za-z0-9])(?:(?:구\s+)?「[^」\n]{2,40}」(?:\s*(?:시행령|시행규칙))?"
         rf"|(?P<pre>(?:(?!제\s*\d){_WORD}+[ \t]+){{0,10}})(?P<core>{_WORD}*(?:법률|법)(?:\s*시행령|\s*시행규칙)?)"
         r"|(?:구\s+)?(?:같은|동)\s*영|시행령|시행규칙|영)")
_NOTES = r"(?:\s*\([^()]*(?:\([^()]*\))?[^()]*\))*"
_ARTS = r"(?:\s*(?:[,ㆍ·]|및|또는|내지|부터)?\s*제\s*\d+\s*[조항호](?:\s*의\s*\d+)?)+"
_REF = re.compile(rf"(?P<name>{_NAME})(?P<notes>{_NOTES})\s*(?=제\s*\d+\s*조)(?P<arts>{_ARTS})")
_PAREN = re.compile(r"\(([^()]*(?:\([^()]*\))?[^()]*)\)")
# 약칭절은 '이하 … 이라 한다'·'이하 같다' 꼴만. ("상시 4명 이하(5명 미만)" 같은 이하는 약칭이 아니다.)
_QUOTE_OPEN = "[‘'\"“「]"
_ALIAS_HEAD = rf"이하\s*(?={_QUOTE_OPEN})"  # '이하' 바로 뒤 따옴표 이름이 있으면 약칭절(끝맺음은 무엇이든)
_ALIAS_CLAUSE = re.compile(rf"[,，]?\s*{_ALIAS_HEAD}.*", re.S)
_AFTER_ALIAS = re.compile(rf"\s*\(\s*{_ALIAS_HEAD}[^()]*(?:\([^()]*\))?[^()]*\)")
_ALIAS_NAME = re.compile(r"[‘'\"“「]\s*([^’'\"”」]{1,20}?)\s*[’'\"”」]")
_SENTENCE_END = re.compile(r"다\.(?=\s|$)|\n")
_PARTY_WORD = r"(?:원고|피고인|피고|상고인|피상고인|청구인|피청구인|신청인|피신청인|항소인|피항소인|참가인|변호인)(?:들|측)?(?:은|는|이|가)(?![가-힣])"
_PARTY_BEFORE = re.compile(_PARTY_WORD)
_CLAIM_AFTER = re.compile(r"주장|항변|다투")
_REJECTED = re.compile(r"받아들일 수 없|받아들이지|이유 없|이유가 없|배척|옳지|인정되지|인정할 수 없|판단하")
_LOWER = re.compile(r"원심[\s\S]{0,300}?(?:판단|판시|인정|보아|설시|기각|배척|채택|이유로|적용|보았|하였)")
_PARTY_SECTIONS = ("상고이유", "항소이유", "청구이유")
# 법 이름처럼 보이지만 아닌 낱말(방법·위법 …). 이름이 이런 낱말이면 읽지 않는다.
_NOT_LAW = {"방법", "위법", "불법", "합법", "적법", "탈법", "편법", "입법", "용법", "사법", "무법", "비법", "민사소송", "형법상"}
_NOT_A_LAW = "법령 이름이 아닌 낱말"
# 법제처 약칭 칸에 없지만 판결문에서 흔히 쓰는 줄임말 → 정식 이름. 줄임말을 늘릴 곳은 여기 하나(해석은 `make_resolve`).
COMMON_ALIASES = {"산재법": "산업재해보상보험법", "노조법": "노동조합 및 노동관계조정법",
                  "보험료징수법": "고용보험 및 산업재해보상보험의 보험료징수 등에 관한 법률",
                  "공노법": "공무원의 노동조합 설립 및 운영 등에 관한 법률", "진폐예방법": "진폐의 예방과 진폐근로자의 보호 등에 관한 법률"}
_TAIL_SPLIT = re.compile(r"^(.*?)\s*(시행령|시행규칙)$")
_UNKNOWN_ALIAS_REASONS = ("법·시행령 약칭이 앞에서 정해지지 않음", "같은 법이 가리키는 앞 법령 없음")


def _squeeze(text: str) -> str:
    return re.sub(r"\s+", "", text)


def _sentence_bounds(text: str) -> List[Tuple[int, int]]:
    cuts = [(m.start(), m.end()) for m in _SENTENCE_END.finditer(text)]
    return cuts


def speaker_of(text: str, bounds: List[Tuple[int, int]], start: int, end: int, section: str) -> str:
    """인용이 든 문장의 말한 쪽. 당사자 주장 문장·상고이유 섹션은 party, 원심의 판단 문장은 lower_court."""
    left = max([cut_end for _, cut_end in bounds if cut_end <= start], default=0)
    right = min([cut_start for cut_start, _ in bounds if cut_start >= end], default=len(text))
    before, after = text[left:start], text[end:right + 2]
    # 원심의 말이 먼저. 그다음 당사자: 주장 절 안(당사자 주어 → 인용 → 주장한다)일 때만. 애매하면 court.
    if any(word in section for word in _PARTY_SECTIONS):
        return "party"
    if _LOWER.search(before + after) and "원심" in before:
        return "lower_court"
    if _PARTY_BEFORE.search(before) and _CLAIM_AFTER.search(after) and not _REJECTED.search(after):
        return "party"
    return "court"


_KEEP_WORDS = ("및", "관한", "대한", "위한")
_STOP_WORDS = {"이", "그", "위", "해당", "관련", "당시", "현행", "신", "사건", "사안", "본건", "이른바", "따라서", "그러나",
               "또한", "다만", "같은", "동", "원심", "판결", "법원", "원고", "피고", "피고인", "상고인", "적용", "구체적",
               # 접속·부사·수량·지시 낱말(2026-12-17 검수 표본: "각 형법"·"한편 헌법"·"우리 헌법" 처럼 이름에 붙던 것)
               "각", "각각", "채", "우리", "한편", "따라", "따른", "그런데", "개정", "경우", "있어", "아니라", "법리", "비추어",
               "모두", "이상", "결국", "또", "즉", "선택", "본", "아울러", "달리", "비록", "후", "먼저", "특히", "다음",
               "이처럼", "의미", "요지", "오히려", "무릇", "살피건대", "살펴본", "있으나", "원칙", "규정", "계속", "보아",
               "연", "뿐", "없어", "위헌", "위헌성", "전부개정", "신법", "중", "여부", "판단", "그리고", "그러므로", "이와", "위와"}
_PARTICLE_END = re.compile(r"(?:은|는|이|가|을|를|의|와|과|도|만|고|며|인|한|면|서|하여|되어|니|다|로|으로|에서|에|에게|까지|부터|처럼|된|던|라는|라고)$")
_LAW_END = re.compile(r"(?:법|법률|령|규칙)$")
_TAILS = ("시행령", "시행규칙")
_TAIL_ALIASES = {"시행령": "시행령", "시행규칙": "시행규칙", "영": "시행령"}  # 약칭 → 시행령/시행규칙
_BRACKET = re.compile(r"^(구\s+)?「([^」]*)」\s*(시행령|시행규칙)?$")
_CORE_PARTS = re.compile(r"^(.*?)(?:\s*(시행령|시행규칙))?$")
_SAME_HEAD = re.compile(r"^(같은|동)\s*(법률|법)$")

def _acceptable(word: str, right: Optional[str]) -> bool:
    if word in _KEEP_WORDS:
        return True
    if word in _STOP_WORDS or re.match(r"^(?:제?\d)", word) or _LAW_END.search(word):
        return False
    if word.endswith("에") and right in ("관한", "대한", "위한"):
        return True  # "…등에 관한 법률"
    return not _PARTICLE_END.search(word)

def _keys(old: bool, bases: Iterable[str], tail: str = "") -> Tuple[str, ...]:
    """약칭 조회 열쇠(공백 뺀 글). 꼬리까지 붙인 것이 먼저, 구 표시 붙인 것이 그 변형보다 먼저."""
    found: List[str] = []
    for part in ([_squeeze(tail), ""] if tail else [""]):
        for base in bases:
            found += (["구" + base + part] if old else []) + [base + part]
    return tuple(dict.fromkeys(found))

def _plain(prefix: Optional[str]) -> Optional[str]:
    return re.sub(r"^구\s+", "", prefix.partition("(")[0]).strip() if prefix else None

# ---- 이름 해석 표: 이름 조각을 종류로 나누고(classify), 종류마다 해석 함수 하나(_Context._KINDS)가 맡는다 ----
#  bracket 「」 정식명 / known 정식 법령명 목록 가장 긴 일치 / (약칭: 아래 alias_keys 로 종류와 무관하게 먼저 조회)
#  same 같은 법·동법·같은 영·맨 시행령(+시행령/시행규칙) / bare 맨 법·법률(+시행령/시행규칙) / other 그 밖 여러 낱말 이름
@dataclass
class _Name:
    kind: str
    shown: str                      # unparsed 로 남길 때 쓰는 글
    text: str = ""                  # bracket·known·other 의 이름
    old: bool = False               # 앞에 공백 둔 '구'
    tail: str = ""                  # 시행령/시행규칙 꼬리
    alias_keys: Tuple[str, ...] = ()  # 약칭 조회 열쇠(공백 뺀 글, 앞이 우선)
    same: str = ""                  # same 종류가 `_resolve_same` 에 넘길 글

def classify(match, known: Optional[set]) -> _Name:
    """찾은 조각 → 이름 종류. 앞 문맥(약칭·같은 법)은 보지 않는다."""
    if not match.group("core"):
        whole = " ".join(match.group("name").split())
        if "「" in whole:
            old_mark, inner, tail = _BRACKET.match(whole).groups()
            return _Name("bracket", whole, text=" ".join(filter(None, [inner.strip(), tail])), old=bool(old_mark))
        old = bool(re.match(r"구\s+", whole))
        whole = re.sub(r"^구\s+", "", whole)
        if whole == "영":  # 맨 '영'은 약칭으로 정했을 때만 읽는다(맨 '법'과 같이, 없으면 못 읽은 조각)
            return _Name("bare", ("구 " if old else "") + whole, old=old, alias_keys=(whole,))
        if whole in _TAIL_ALIASES:
            return _Name("same", ("구 " if old else "") + whole, old=old, tail=_TAIL_ALIASES[whole], alias_keys=(whole,),
                         same=_TAIL_ALIASES[whole])
        return _Name("same", ("구 " if old else "") + whole, old=old, tail="시행령",
                     same=re.sub(r"^(같은|동)\s*영$", r"\1 령", whole))
    core = " ".join(match.group("core").split())
    pre = match.group("pre").split()
    head, tail = _CORE_PARTS.match(core).groups()
    tail = tail or ""
    head_key = _squeeze(head)
    last_pre = pre[-1] if pre else ""
    same = _SAME_HEAD.match(head)
    if not same and head in ("법", "법률") and last_pre in ("같은", "동"):
        same = re.match(r"(같은|동)\s*(법률|법)$", f"{last_pre} {head}")
    if same:
        pre_same = last_pre in ("같은", "동") and not _SAME_HEAD.match(head)
        old = (len(pre) >= 2 and pre[-2] == "구") if pre_same else (last_pre == "구")
        return _Name("same", ("구 " if old else "") + " ".join(filter(None, [last_pre if pre_same else "", core])),
                     old=old, tail=tail, same=" ".join(filter(None, [same.group(1), same.group(2), tail])))
    for index in range(len(pre) + 1):   # ② 정식 법령명 목록의 가장 긴 일치
        words = pre[index:]
        if known and "구" not in words and keys.normalize_name("".join(words) + core) in known:
            old = bool(index and pre[index - 1] == "구")
            return _Name("known", core, text=" ".join([*words, core]), old=old, tail=tail,
                         alias_keys=_keys(old, [_squeeze("".join(words) + head)], tail))
    if head in ("법", "법률") and last_pre not in _KEEP_WORDS:  # "…에 관한 법률"은 이름의 일부(other)
        old = last_pre == "구"
        return _Name("bare", ("구 " if old else "") + core, old=old, tail=tail, alias_keys=_keys(old, [head_key], tail))
    taken: List[str] = []
    right: Optional[str] = head
    for word in reversed(pre):
        if word == "구":
            taken.insert(0, word)
            break
        if not _acceptable(word, right):
            break
        taken.insert(0, word)
        right = word
    while taken and taken[0] in _KEEP_WORDS:
        taken.pop(0)
    if len(head_key) == 2 and not any(word in _KEEP_WORDS for word in taken):  # 형법·헌법·상법·민법은 한 낱말로 끝나는 이름이다.
        taken = [word for word in taken if word == "구"]  # 앞 명사("법리 형법"·"상상적 경합 형법")를 붙이지 않는다
    old = bool(taken and taken[0] == "구")
    words = taken[1:] if old else taken
    keys_ = _keys(old, [_squeeze("".join(words) + head), head_key], tail)
    return _Name("other", ("구 " if old else "") + " ".join([*words, core]), text=" ".join([*words, core]), old=old,
                 tail=tail, alias_keys=keys_)

class _Context:
    """한 섹션 안에서 앞에 나온 법령(같은 법)과 약칭. 이름 종류별 해석은 `_KINDS` 표 한 곳."""

    def __init__(self):
        self.last: Optional[str] = None      # "구 근로기준법(…전의 것)" 꼴: 다시 적으면 같은 법으로 읽히는 앞머리
        self.aliases: Dict[str, str] = {}    # 정규화한 약칭 → 앞머리

    def prefix_of(self, ref: dict) -> str:
        old = ref["old_law"]
        return ("구 " if old else "") + ref["name"] + (f"({old})" if old and old != "구" else "")

    @staticmethod
    def derive(base: str, tail: str) -> str:
        """앞머리에서 시행령/시행규칙 이름 유도(`_resolve_same` 규칙). 이미 그 꼬리로 끝나면 그대로."""
        plain = _plain(base)
        if not tail or plain.endswith(tail):
            return base
        resolved = citation_text._resolve_same(f"같은 법 {tail}", plain)
        return ("구 " if base.startswith("구 ") else "") + resolved

    def register_alias(self, alias: str) -> None:
        """'이하 "X"': X가 시행령/시행규칙이면 앞 법의 그 이름, 아니면 앞 법."""
        key = _squeeze(alias)
        self.aliases[key] = self.derive(self.last, _TAIL_ALIASES[key]) if key in _TAIL_ALIASES else self.last

    def resolve(self, name: _Name) -> Tuple[Optional[str], Optional[str]]:
        """이름 조각 → (법령 앞머리, 못 읽은 이유). 앞머리는 `parse_statute_refs` 가 읽을 수 있는 글."""
        if name.kind != "bracket":
            for key in name.alias_keys:  # ③ 약칭이 먼저(정식명 목록보다도 먼저. 「」만 제외)
                if key in self.aliases:
                    whole = key in _TAIL_ALIASES or (name.tail and key.endswith(_squeeze(name.tail)))  # 꼬리까지 약칭
                    base = self.derive(self.aliases[key], "" if whole else name.tail)
                    return self._mark(base, name.old and not key.startswith("구")), None
        return getattr(self, f"_{name.kind}")(name)

    @staticmethod
    def _mark(base: str, old: bool) -> str:
        return ("구 " if old and not base.startswith("구 ") else "") + base

    def _bracket(self, name: _Name):
        return self._mark(name.text, name.old), None

    _known = _bracket

    def _same(self, name: _Name):
        resolved = citation_text._resolve_same(name.same, _plain(self.last)) if self.last else None
        if resolved is None:
            return None, _UNKNOWN_ALIAS_REASONS[1]
        if resolved == _plain(self.last):
            return self._mark(self.last, name.old), None
        return ("구 " if name.old or self.last.startswith("구 ") else "") + resolved, None

    def _bare(self, name: _Name):
        return None, _UNKNOWN_ALIAS_REASONS[0]  # 약칭이 없으면 앞 낱말도 붙이지 않고 못 읽은 조각

    def _other(self, name: _Name):
        if _squeeze(name.text) in _NOT_LAW or (name.alias_keys and name.alias_keys[-1] in _NOT_LAW):
            return None, _NOT_A_LAW
        return self._mark(name.text, name.old), None

def extract_refs(text: str, section: str = "이유", known: Optional[set] = None) -> List[dict]:
    """섹션 글 → `parse_statute_refs` 모양의 인용(+`speaker`, `section`)과 못 읽은 조각(`unparsed`, `reason`)."""
    text = str(text or "")
    bounds = _sentence_bounds(text)
    context = _Context()
    found: List[dict] = []
    position = 0
    for match in _REF.finditer(text):
        if match.start() < position:
            continue
        end = match.end()
        notes = _PAREN.findall(match.group("notes"))
        kept, aliases = [], []
        for note in notes:
            clause = _ALIAS_CLAUSE.search(note)
            if clause:
                aliases += _ALIAS_NAME.findall(clause.group(0))
                note = note[:clause.start()].strip()
            if note:
                kept.append(note)
        late = _AFTER_ALIAS.match(text, end)
        if late:
            aliases += _ALIAS_NAME.findall(late.group(0))
            end = late.end()
        position = end
        who = speaker_of(text, bounds, match.start("core") if match.group("core") else match.start(), end, section)
        name = classify(match, known)
        prefix, reason = context.resolve(name)
        if prefix is None and reason == _NOT_A_LAW:
            continue  # 법 이름이 아닌 낱말은 인용이 아니라 건너뛴다(unparsed 로도 남기지 않는다)
        if prefix is None:
            found.append({"unparsed": " ".join(f"{name.shown}{match.group('notes')} {match.group('arts')}".split())[:200], "reason": reason,
                          "speaker": who, "section": section})
            continue
        # 앞머리에 이미 공포 주석이 있으면 이 자리의 괄호는 다시 붙이지 않는다.
        note_text = "" if "(" in prefix else "".join(f"({note})" for note in kept)
        snippet = f"{prefix}{note_text} {' '.join(match.group('arts').split())}"
        refs = citation_text.parse_statute_refs(snippet)
        named = next((r for r in refs if "name" in r), None)
        if named:
            context.last = context.prefix_of(named)
            for alias in aliases:
                context.register_alias(alias)
        for ref in refs:
            found.append({**ref, "speaker": who, "section": section,
                          **({"reason": "읽지 못한 조각"} if "unparsed" in ref else {})})
    return found


def make_resolve(resolver) -> Callable[[str], Optional[str]]:
    """이름 → 법령ID. 정식명·법제처 약칭은 `resolver` 그대로, 못 찾으면 흔한 줄임말(`COMMON_ALIASES`)과
    "약칭 + 시행령/시행규칙"(법제처 약칭 칸은 모법만 담는다)을 모법 정식명으로 바꿔 한 번 더 찾는다."""
    def resolve(name: str) -> Optional[str]:
        found = resolver.resolve(name)
        if found:
            return found
        match = _TAIL_SPLIT.match(" ".join(str(name).split()))
        base, tail = match.groups() if match else (name, "")
        parent = resolver.resolve(COMMON_ALIASES.get(_squeeze(base), base))
        official = resolver.name_of(parent) if parent else None
        if not official:
            return None
        return resolver.resolve(f"{official} {tail}") if tail else parent
    return resolve

def section_texts(rows: List[dict]) -> Dict[str, str]:
    """{섹션 제목: 이어 붙인 본문}. 같은 섹션의 청크는 chunk_seq 순서로."""
    grouped: Dict[str, list] = {}
    for row in rows:
        grouped.setdefault(str(row.get("doc_type")), []).append(row)
    return {title: "\n".join(str(r.get("content") or "") for r in sorted(group, key=lambda r: r.get("chunk_seq") or 0))
            for title, group in sorted(grouped.items())}


def _clean(text: str) -> str:
    from scripts.case.logic.screening import strip_tags
    return strip_tags(text)


def _ident(edge: dict) -> tuple:
    to = edge.get("to") or {}
    return (edge["type"], to.get("key"), to.get("paragraph"), to.get("item"), edge.get("old_law"),
            edge["speaker"], None if to else edge["text"])


def body_edges(sections: Dict[str, str], resolve, decided_at, history, is_official, known: Optional[set] = None) -> List[dict]:
    found: Dict[tuple, dict] = {}
    for title, text in sections.items():
        for ref in extract_refs(_clean(text), title, known):
            meta = {"source": "body", "speaker": ref["speaker"]}
            if "unparsed" in ref:
                edges = [{"type": "unparsed", "text": ref["unparsed"][:200], "reason": ref["reason"], **meta}]
            else:
                edges = [{**edge, **meta} for edge in case_citation.refs_to_edges(
                    [{k: v for k, v in ref.items() if k not in ("speaker", "section")}], resolve, decided_at,
                    history, is_official)]
            for edge in edges:
                kept = found.setdefault(_ident(edge), {**edge, "sections": []})
                if title not in kept["sections"]:
                    kept["sections"].append(title)
    return [{**e, "sections": sorted(e["sections"])} for e in found.values()]


def build_body_doc(collection: str, doc_id, rows: List[dict], resolve, history, is_official, resolver_version: str,
                   now: Optional[str] = None, known: Optional[set] = None) -> Optional[dict]:
    subtitle = next((r.get("sub_title") for r in rows if r.get("sub_title")), "")
    case_key, decided = citation_text.parse_subtitle(subtitle)
    decided_at = next((e for e in map(case_citation._effective, rows) if e), None) or decided
    consulted: set = set()

    def seen(law_id: str) -> LawHistory:
        consulted.add(law_id)
        return history(law_id)

    edges = body_edges(section_texts(rows), resolve, decided_at, seen, is_official, known)
    if not edges:
        return None
    owner = {"key": f"doc:{collection}:{doc_id}", "collection": collection, "doc_id": str(doc_id),
             "case_key": case_key, "decided_at": decided_at}
    source = {"type": "parsed", "hash": case_citation.source_hash(rows), "resolver_version": resolver_version,
              "citation_parser": citation_text.CITATION_PARSER_VERSION, "body_parser": BODY_PARSER_VERSION,
              "laws": sorted(consulted), "history_hash": case_citation.history_digest(consulted, history)}
    unresolved = sum(1 for e in edges if e["type"] == "unparsed"
                     or str((e.get("to") or {}).get("key", "")).startswith("lawname:"))
    return doc.build_doc(KIND, owner, source, edges, unresolved=unresolved, now=now)


def is_current(existing: Optional[dict], rows: List[dict], resolver_version: str, history) -> bool:
    if not existing:
        return False
    source = existing.get("source") or {}
    return (existing.get("parser_version") == doc.PARSER_VERSION
            and source.get("citation_parser") == citation_text.CITATION_PARSER_VERSION
            and source.get("body_parser") == BODY_PARSER_VERSION
            and source.get("hash") == case_citation.source_hash(rows)
            and source.get("resolver_version") == resolver_version
            and source.get("history_hash") == case_citation.history_digest(source.get("laws") or [], history))


def stored_owners(store: RelationStore, collection: str) -> Dict[str, str]:
    found = store.collection.find({"kind": KIND, "owner.collection": collection}, {"owner.doc_id": 1})
    return {str((d.get("owner") or {}).get("doc_id")): d["_id"] for d in found}


def stale_body_documents(database, store: RelationStore) -> List[str]:
    stale = []
    for name in CASE_COLLECTIONS:
        live = {str(d) for d in database[name].distinct("doc_id", ROW_FILTER)}
        stale += [found for owner, found in sorted(stored_owners(store, name).items()) if owner not in live]
    return stale


def _batches(collection, doc_ids: list) -> Iterable[tuple]:
    for start in range(0, len(doc_ids), _BATCH):
        grouped: Dict[object, list] = {}
        for row in collection.find({**ROW_FILTER, "doc_id": {"$in": doc_ids[start:start + _BATCH]}}, PROJECTION):
            grouped.setdefault(row["doc_id"], []).append(row)
        yield from grouped.items()


def run_body_sync(database, *, apply: bool, owner_ids: Optional[List[str]] = None, force: bool = False,
                  pause_seconds: float = 0.3, get: Optional[Callable] = None,
                  sleep: Callable[[float], None] = time.sleep) -> CaseSummary:
    """`run_case_sync` 와 같은 틀(연혁 조회·급감 보류·저장 규칙). 저장 종류만 case_body_citation."""
    summary = CaseSummary()
    resolver = build_resolver(load_owners(database, "all"))
    version = resolver.version()
    known = resolver.names()
    resolve = make_resolve(resolver)
    store = RelationStore(database)
    cache: Dict[str, Optional[LawHistory]] = {}

    def is_official(law_id: str, name: str) -> bool:
        return keys.normalize_name(resolver.name_of(law_id) or "") == keys.normalize_name(name)

    def history(law_id: str) -> LawHistory:
        if law_id not in cache:
            sleep(pause_seconds)
            try:
                rows = law_former_titles.fetch_history(law_id, get)
                cache[law_id] = case_citation.law_history(rows) if rows else LawHistory(known=False)
            except Exception as exc:  # noqa: BLE001 - 그 법을 인용한 판례만 건너뛴다
                logger.warning("연혁 조회 실패 법령ID %s: %s", law_id, type(exc).__name__)
                cache[law_id] = None
        if cache[law_id] is None:
            raise LookupError(law_id)
        return cache[law_id]

    wanted = set(map(str, owner_ids)) if owner_ids else None
    for name in CASE_COLLECTIONS:
        collection = database[name]
        live = sorted(collection.distinct("doc_id", ROW_FILTER), key=str)
        stored = stored_owners(store, name)
        doc_ids = [d for d in live if wanted is None or str(d) in wanted]
        live_ids = set(map(str, live))
        gone = [found for owner, found in sorted(stored.items())
                if owner not in live_ids and (wanted is None or owner in wanted)]
        for doc_id, rows in _batches(collection, doc_ids):
            summary.counts["documents"] += 1
            existing = store.get(doc.doc_id(KIND, f"doc:{name}:{doc_id}"))
            try:
                if not force and is_current(existing, rows, version, history):
                    summary.counts["unchanged"] += 1
                    continue
                new_doc = build_body_doc(name, doc_id, rows, resolve, history, is_official, version,
                                         known=known)
                if new_doc is None:
                    summary.counts["no_edges"] += 1
                    if existing:
                        gone.append(existing["_id"])
                    continue
                case_citation._save(store, new_doc, existing, name, summary, apply=apply, force=force)
            except Exception as exc:  # noqa: BLE001
                logger.warning("판례 본문 인용 계산 실패 %s %s: %s", name, doc_id, type(exc).__name__)
                summary.failed_targets.append(f"{name}:{doc_id}")
        if not force and len(gone) > max(_MASS_DELETE, len(stored) * HOLD_RATIO):
            logger.warning("%s 본문 인용 문서 %d/%d개를 지우게 되어 보류(--force)", name, len(gone), len(stored))
            summary.held_targets += gone
        elif gone:
            summary.counts["removed"] += len(gone)
            if apply:
                store.delete(gone)
    return summary


CSV_COLUMNS = ["collection", "doc_id", "case_key", "decided_at", "sections", "speaker", "type", "law", "article",
               "paragraph", "item", "old_law", "pre_full_revision", "to_key", "text"]


def csv_rows(document: dict) -> List[list]:
    """미리 보기 CSV 한 줄씩(간선 하나 = 한 줄). 검수 표본 뽑기용."""
    owner = document["owner"]
    rows = []
    for edge in document["edges"]:
        to = edge.get("to") or {}
        rows.append([owner["collection"], owner["doc_id"], owner.get("case_key"), owner.get("decided_at"),
                     "|".join(edge.get("sections") or []), edge.get("speaker"), edge["type"], to.get("name"),
                     to.get("article"), to.get("paragraph"), to.get("item"), edge.get("old_law"),
                     edge.get("pre_full_revision"), to.get("key"), edge.get("text")])
    return rows
