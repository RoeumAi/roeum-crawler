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
BODY_PARSER_VERSION = 1  # 본문 조각을 찾는 규칙이 바뀌면 올린다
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
_NAME = (r"(?<![가-힣A-Za-z0-9])(?:구\s*)?(?:「[^」\n]{2,40}」"
         rf"|(?:(?!{_WORD}*(?:법|법률|령|규칙)\s+및){_WORD}+\s+및\s+)?{_WORD}*(?:법률|법)(?:\s*시행령|\s*시행규칙)?"
         r"|(?:같은|동)\s*(?:법률|법|령)(?:\s*시행령|\s*시행규칙)?|시행령|시행규칙)")
_NOTES = r"(?:\s*\([^()]*(?:\([^()]*\))?[^()]*\))*"
_ARTS = r"(?:\s*(?:[,ㆍ·]|및|또는|내지|부터)?\s*제\s*\d+\s*[조항호](?:\s*의\s*\d+)?)+"
_REF = re.compile(rf"(?P<name>{_NAME})(?P<notes>{_NOTES})\s*(?=제\s*\d+\s*조)(?P<arts>{_ARTS})")
_PAREN = re.compile(r"\(([^()]*(?:\([^()]*\))?[^()]*)\)")
_AFTER_ALIAS = re.compile(r"\s*\(\s*이하[^()]*\)")
_ALIAS_CLAUSE = re.compile(r"[,，]?\s*이하\s*[^()]*$")
_ALIAS_NAME = re.compile(r"[‘'\"“「]\s*([^’'\"”」]{1,20}?)\s*[’'\"”」]")
_SENTENCE_END = re.compile(r"다\.(?=\s|$)|\n")
_PARTY = re.compile(r"(?:원고|피고|상고인|피상고인|청구인|피청구인|신청인|피신청인|항소인|피항소인|참가인)[\s\S]{0,300}?(?:주장|다투|항변)")
_LOWER = re.compile(r"원심[\s\S]{0,300}?(?:판단|판시|인정|보아|설시|기각|배척|채택|이유로)")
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
    sentence = text[left:right + 2]
    if any(word in section for word in _PARTY_SECTIONS) or _PARTY.search(sentence):
        return "party"
    if _LOWER.search(sentence):
        return "lower_court"
    return "court"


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
        text = re.sub(r"[「」]", "", token).strip()
        old = bool(re.match(r"구\s", text))
        text = re.sub(r"^구\s*", "", text)
        squeezed = _squeeze(text)
        derived = ""
        for tail in ("시행령", "시행규칙"):
            if squeezed.endswith(tail) and squeezed != tail:
                squeezed, derived = squeezed[:-len(tail)], f" {tail}"
        base = self.aliases.get(squeezed)
        if base is None:
            same = re.match(r"^(?:같은|동)(?:법률|법|령)?$", squeezed)
            if squeezed in ("시행령", "시행규칙"):
                resolved = citation_text._resolve_same(squeezed, _plain(self.last)) if self.last else None
                base = self._with(resolved) if resolved else None
                if base is None:
                    return None, _UNKNOWN_ALIAS_REASONS[1]
            elif same:
                if not self.last:
                    return None, _UNKNOWN_ALIAS_REASONS[1]
                base = self.last
            elif squeezed == "법":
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


def extract_refs(text: str, section: str = "이유") -> List[dict]:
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
            if "이하" in note:
                aliases += _ALIAS_NAME.findall(_ALIAS_CLAUSE.search(note).group(0))
                note = _ALIAS_CLAUSE.sub("", note).strip()
            if note:
                kept.append(note)
        late = _AFTER_ALIAS.match(text, end)
        if late:
            aliases += _ALIAS_NAME.findall(late.group(0))
            end = late.end()
        position = end
        who = speaker_of(text, bounds, match.start(), end, section)
        prefix, reason = context.resolve_token(match.group("name"))
        if prefix is None and reason == _NOT_A_LAW:
            continue  # 법 이름이 아닌 낱말은 인용이 아니라 건너뛴다(unparsed 로도 남기지 않는다)
        if prefix is None:
            found.append({"unparsed": " ".join(match.group(0).split())[:200], "reason": reason,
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
                context.aliases[_squeeze(alias)] = context.last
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


def body_edges(sections: Dict[str, str], resolve, decided_at, history, is_official) -> List[dict]:
    found: Dict[tuple, dict] = {}
    for title, text in sections.items():
        for ref in extract_refs(_clean(text), title):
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
                   now: Optional[str] = None) -> Optional[dict]:
    subtitle = next((r.get("sub_title") for r in rows if r.get("sub_title")), "")
    case_key, decided = citation_text.parse_subtitle(subtitle)
    decided_at = next((e for e in map(case_citation._effective, rows) if e), None) or decided
    consulted: set = set()

    def seen(law_id: str) -> LawHistory:
        consulted.add(law_id)
        return history(law_id)

    edges = body_edges(section_texts(rows), resolve, decided_at, seen, is_official)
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
                new_doc = build_body_doc(name, doc_id, rows, resolver.resolve, history, is_official, version)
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
