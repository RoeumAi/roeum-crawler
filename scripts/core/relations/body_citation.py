"""판례 **본문**의 법령 인용(`case_body_citation`, roeum-crawler#121). 참조조문 칸 인용(`case_citation`)과 다른 문서·종류로 따로 둔다.

- 법령 이름·조·항·호를 읽는 규칙은 `citation_text.parse_statute_refs` 한 곳을 쓴다. 이 모듈은 줄글에서 "이름 + 제N조…" 조각을
  찾아 그 함수에 넘기고, "같은 법"·약칭("이하 '법'이라 한다")·"구 …(…전의 것)" 같은 글 속 문맥만 다룬다.
- 간선을 현행 조문에 잇는 판단(구법·전부개정 전 선고·제정 전 선고)은 `case_citation.refs_to_edges` 와 같다.
- 간선마다 `source: "body"`, 말한 쪽 `speaker`(party 당사자 주장 / lower_court 원심 / court), 나온 섹션 `sections` 를 남긴다.
- 일일 단계에는 붙이지 않았다: `manual.py relation:sync --kind case_body_citation`(기본 미리 보기).
"""
import re
import time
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
BODY_PARSER_VERSION = 2  # 본문 조각을 찾는 규칙이 바뀌면 올린다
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
_NAME = (r"(?<![가-힣A-Za-z0-9])(?:(?:구\s+)?「[^」\n]{2,40}」"
         rf"|(?P<pre>(?:(?!제\s*\d){_WORD}+[ \t]+){{0,10}})(?P<core>{_WORD}*(?:법률|법)(?:\s*시행령|\s*시행규칙)?)"
         r"|(?:같은|동)\s*영|시행령|시행규칙)")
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
               "또한", "다만", "같은", "동", "원심", "판결", "법원", "원고", "피고", "피고인", "상고인", "적용", "구체적"}
_PARTICLE_END = re.compile(r"(?:은|는|이|가|을|를|의|와|과|도|만|고|며|인|한|면|서|하여|되어|니|다|로|으로|에서|에)$")
_LAW_END = re.compile(r"(?:법|법률|령|규칙)$")


def _acceptable(word: str, right: Optional[str]) -> bool:
    if word in _KEEP_WORDS:
        return True
    if word in _STOP_WORDS or re.match(r"^(?:제?\d)", word) or _LAW_END.search(word):
        return False
    if word.endswith("에") and right in ("관한", "대한", "위한"):
        return True  # "…등에 관한 법률"
    return not _PARTICLE_END.search(word)


def _name_words(match, known: Optional[set]) -> str:
    """찾은 조각 → 법령 이름(앞에 '구 ' 붙을 수 있음). 정식 이름 목록에 가장 긴 일치가 있으면 그것, 없으면 조사·문장 경계에서 멈춘다."""
    core = " ".join(match.group("core").split()) if match.group("core") else ""
    if not core:
        return " ".join(match.group("name").split())
    pre = match.group("pre").split()
    if re.match(r"^(?:법률|법|령)(?:\s|$)", core) and pre and pre[-1] in ("같은", "동"):
        return f"{pre[-1]} {core}"
    bare = bool(re.match(r"^(?:법률|법|령)$", core)) and not (pre and pre[-1] in _KEEP_WORDS)  # "…에 관한 법률"은 이름의 일부
    if known:
        for index in range(len(pre) + 1):
            words = pre[index:]
            if "구" in words:
                continue
            if keys.normalize_name("".join(words) + core) in known:
                old = "구 " if index and pre[index - 1] == "구" else ""
                return old + " ".join([*words, core])
    if bare:  # 맨 '법'은 앞 낱말을 붙이지 않는다(정식 이름 목록에 있을 때만 위에서 예외)
        return f"구 {core}" if pre and pre[-1] == "구" else core
    taken: List[str] = []
    right: Optional[str] = core.split()[0] if core else None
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
    return " ".join([*taken, core])


class _Context:
    """한 섹션 안에서 앞에 나온 법령(같은 법)과 약칭."""

    def __init__(self):
        self.last: Optional[str] = None      # "구 근로기준법(…전의 것)" 꼴: 다시 적으면 같은 법으로 읽히는 앞머리
        self.aliases: Dict[str, str] = {}    # 정규화한 약칭 → 앞머리

    def prefix_of(self, ref: dict) -> str:
        old = ref["old_law"]
        return ("구 " if old else "") + ref["name"] + (f"({old})" if old and old != "구" else "")

    def resolve_token(self, token: str) -> Tuple[Optional[str], Optional[str]]:
        """이름 조각 → (법령 앞머리, 못 읽은 이유). 앞머리는 `parse_statute_refs` 가 읽을 수 있는 글."""
        text = " ".join(re.sub(r"[「」]", "", token).split())
        whole = self.aliases.get(_squeeze(text))  # '구법' 같은 약칭은 '구'를 떼기 전 낱말로 먼저
        if whole is not None:
            return whole, None
        old = bool(re.match(r"구\s+", text))   # '구' 뒤에 공백이 있을 때만 구법 표시("구강보건법"은 그대로)
        text = re.sub(r"^구\s+", "", text)
        squeezed = _squeeze(text)
        derived = ""
        for tail in ("시행령", "시행규칙"):
            if squeezed.endswith(tail) and squeezed != tail:
                squeezed, derived = squeezed[:-len(tail)], f" {tail}"
        base = self.aliases.get(squeezed)
        if base is None:
            same_text = re.sub(r"^(같은|동)\s*영$", r"\1 령", text)
            if re.match(r"^(?:같은|동)\s*(?:법률|법|령|시행령|시행규칙|규칙)", same_text) or squeezed in ("시행령", "시행규칙"):
                resolved = citation_text._resolve_same(same_text, _plain(self.last)) if self.last else None
                if resolved is None:
                    return None, _UNKNOWN_ALIAS_REASONS[1]
                # 이름을 더 말하지 않은 '같은 법'은 앞 법령(공포 주석 포함)을 그대로, 시행령·시행규칙은 이름만 새로 짠다.
                base = self.last if resolved == _plain(self.last) else self._with(resolved)
                return self._compose(base, "", old), None
            if squeezed == "법":
                return None, _UNKNOWN_ALIAS_REASONS[0]
        if base is not None:
            return self._compose(base, derived, old), None
        if squeezed in _NOT_LAW:
            return None, _NOT_A_LAW
        return ("구 " if old else "") + text, None

    def _with(self, name: str) -> str:
        return ("구 " if self.last and self.last.startswith("구 ") else "") + name

    @staticmethod
    def _compose(base: str, derived: str, old: bool) -> str:
        if derived:
            head, _, note = base.partition("(")
            base = head.strip() + derived
        return ("구 " if old and not base.startswith("구 ") else "") + base


def _plain(prefix: Optional[str]) -> Optional[str]:
    return re.sub(r"^구\s+", "", prefix.partition("(")[0]).strip() if prefix else None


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
        name_text = _name_words(match, known)
        prefix, reason = context.resolve_token(name_text)
        if prefix is None and reason == _NOT_A_LAW:
            continue  # 법 이름이 아닌 낱말은 인용이 아니라 건너뛴다(unparsed 로도 남기지 않는다)
        if prefix is None:
            found.append({"unparsed": " ".join(f"{name_text}{match.group('notes')} {match.group('arts')}".split())[:200], "reason": reason,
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
                tail = _squeeze(alias)
                if tail in ("시행령", "시행규칙"):  # '그 시행령은 "시행령"' — 앞 법의 시행령/시행규칙(_resolve_same 규칙)
                    context.aliases[tail] = context._compose(context.last, f" {tail}", False)
                else:
                    context.aliases[tail] = context.last
        for ref in refs:
            found.append({**ref, "speaker": who, "section": section,
                          **({"reason": "읽지 못한 조각"} if "unparsed" in ref else {})})
    return found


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
                new_doc = build_body_doc(name, doc_id, rows, resolver.resolve, history, is_official, version,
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
