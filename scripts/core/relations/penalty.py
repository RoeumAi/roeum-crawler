"""벌칙·과태료 관계(설계 5-4 C, 2026-12-21 계획 3-5): `law` 의 벌칙·과태료 조문과 시행령 과태료 부과기준 별표 → `law_relation` 의 `penalty` 문서.

주인은 법률 하나다(`_id = penalty:law:{법령ID}`). **외부 호출 0**, `law` 는 읽기만 한다(`law`·`adrule` 에 한 칸도 쓰지 않는다).
수동 `manual.py relation:sync --kind penalty`(기본 미리 보기)와 일일 단계(`RelationSyncConfig.penalty`, 2026-12-22 부터 켜짐)가 같은 함수를 쓴다.
확정하지 못하는 연결은 만들지 않고 `unparsed` 로 남긴다. 파서 판은 `penalty_text.PENALTY_PARSER_VERSION`(공용 `doc.PARSER_VERSION` 과 별개).
"""
import hashlib
import json
import logging
from collections import Counter
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from scripts.core.relations import doc, keys, penalty_reviewed, penalty_text
from scripts.core.relations.name_resolver import strip_abbreviation
from scripts.core.relations.store import RelationStore
from scripts.core.relations.sync import CURRENT_FILTER, Owner, build_resolver, load_owners

logger = logging.getLogger(__name__)

KIND = "penalty"
ARTICLE_PROJECTION = {"doc_id": 1, "article_number": 1, "article_title": 1, "content": 1, "content_hash": 1,
                      "metadata.law_id": 1, "metadata.save_incomplete": 1}
ANNEX_PROJECTION = {**ARTICLE_PROJECTION, "metadata.document_blocks": 1, "title": 1}
CSV_COLUMNS = ["법령", "종류", "벌칙·과태료 조문", "대상 조문", "대상 항·호", "형량·금액", "원문 일부", "비고", "검수", "머리글", "보류"]   # 비고: relation·조건·unparsed 이유


@dataclass
class PenaltySummary:
    counts: Counter = field(default_factory=Counter)
    previews: List[dict] = field(default_factory=list)       # 쓸(쓴) 문서
    failed_targets: List[str] = field(default_factory=list)
    held_targets: List[str] = field(default_factory=list)
    skipped: Counter = field(default_factory=Counter)
    review_needed: List[dict] = field(default_factory=list)      # G2: 검수 전이라 연결하지 못한 글(법령·조·항 또는 별표·행)
    bytes: int = 0

    def as_dict(self) -> dict:
        return {"updated": {KIND: self.counts["updated"]}, "unchanged": self.counts["unchanged"],
                "held": len(self.held_targets), "failed": len(self.failed_targets), "failed_targets": self.failed_targets,
                "held_targets": self.held_targets, "skipped": dict(self.skipped), "documents": self.counts["documents"],
                "edges": self.counts["edges"], "unparsed": self.counts["unparsed"],
                "annexes_unread": self.counts["annexes_unread"], "annexes_skipped": self.counts["annexes_skipped"], "review_needed": self.review_needed,
                "links_removed": self.counts["links_removed"], "bytes": self.bytes}


def _title_of(article_title: str) -> str:
    """"제110조(벌칙)" → "벌칙". 괄호가 없으면 글 그대로."""
    text = str(article_title or "").strip()
    start, end = text.rfind("("), text.rfind(")")
    return text[start + 1:end].strip() if 0 <= start < end else text


def is_penalty_row(row: dict) -> bool:
    number = str(row.get("article_number") or "")
    return bool(number) and not number.startswith("별") and _title_of(row.get("article_title")) in penalty_text.PENALTY_TITLES


def _annex_title(row: dict) -> str:
    """별표 제목(공백을 모두 지운 글): "과태료의 부과 기준"도 "과태료의부과기준"으로 견준다(C5)."""
    return "".join(f"{row.get('article_title') or ''} {str(row.get('content') or '')[:120]}".split())


def is_fine_annex(row: dict) -> bool:
    """시행령 별표 중 과태료 부과기준: 제목(공백 무시)에 "과태료"와 "부과기준"이 있는 것."""
    title = _annex_title(row)
    return str(row.get("article_number") or "").startswith("별표") and "과태료" in title and "부과기준" in title


def fine_annex_skipped(row: dict) -> Optional[str]:
    """"과태료"가 든 별표인데 부과기준 별표로 읽지 않는 이유(건너뛰는 것을 숨기지 않으려고 남긴다, C5). 건너뛰지 않으면 None."""
    title = _annex_title(row)
    if not str(row.get("article_number") or "").startswith("별표") or "과태료" not in title or is_fine_annex(row):
        return None
    return "제목에 '부과기준'이 없어 과태료 부과기준 별표로 읽지 않음"


def _sha(parts: List[str]) -> str:
    return "sha256:" + hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def annex_hash(row: dict) -> str:
    """별표 행의 해시. 언제나 표(`document_blocks`)와 글에서 만든다(R14: 글이 같고 표 금액만 바뀌어도 달라진다)."""
    blocks = (row.get("metadata") or {}).get("document_blocks") or []
    return _sha([json.dumps(blocks, ensure_ascii=False, sort_keys=True), str(row.get("content") or "")])


def known_hash(known: set) -> str:
    """현행 조 번호 목록의 해시(R13): 조가 더해지거나 빠지면 범위·대상 확인이 달라지므로 다시 계산한다."""
    return _sha(sorted(str(n) for n in known))


def source_hash(articles: List[dict]) -> str:
    """벌칙·과태료 조문 글의 해시(조 번호 순서와 무관)."""
    return _sha(sorted(f"{r.get('article_number')}:{r.get('content_hash') or r.get('content')}" for r in articles))


def _ref(law_id: str, ref: dict) -> dict:
    return {"key": keys.article_key(law_id, ref["article"]), "article": ref["article"], "paragraph": ref["paragraph"],
            "item": ref["item"], "part": ref["part"]}


def _label(number: str, paragraph: Optional[int] = None) -> str:
    main, _, branch = str(number).partition(".")
    return f"제{main}조" + (f"의{branch}" if branch else "") + (f" 제{paragraph}항" if paragraph else "")


def article_edges(law_id: str, row: dict, known: set, today: Optional[str] = None, reviewed=None, needed: Optional[list] = None, preview: bool = False) -> tuple:
    """벌칙·과태료 조문 한 개 → (간선, 시행 전이라 뺀 항·호의 가장 이른 시행일). 현행 법령에 없는 조를 가리키면 연결을 만들지 않고 unparsed 로 남긴다.

    "제43조부터 제45조까지" 같은 범위는 그 법의 현행 조문 목록(`known`)으로 편다. 검수 목록(`reviewed`)에 없는 항(글이 바뀐 항 포함)은
    파서가 읽어도 연결하지 않고 항·호마다 unparsed("검수 전 글") 하나로 저장하며 `needed` 에 싣는다(G2)."""
    reviewed = reviewed or penalty_reviewed.load()
    number = str(row["article_number"])
    edges = []
    parsed, pending = penalty_text.parse_penalties_dated(str(row.get("content") or ""), today, known)
    units = penalty_text.article_units(str(row.get("content") or ""))
    unreviewed = {key for key, text in units.items() if reviewed.check(law_id, penalty_reviewed.article_unit(number, key), text) is None}
    flagged = set()
    for edge in parsed:
        origin = {**edge["from"], "article": number}
        key = edge["from"]["paragraph"] or 0
        if edge["type"] == "unparsed":
            built = {**edge, "from": origin}
        elif edge["to"]["article"] not in known:
            built = {"type": "unparsed", "from": origin, "reason": "대상 조가 현행 법령에 없음",
                     "text": f"대상 제{edge['to']['article']}조가 현행 법령에 없음: {edge.get('sanction') or ''}"[:200]}
        else:
            built = {**edge, "from": origin, "to": _ref(law_id, edge["to"])}
        if key in unreviewed:
            if needed is not None and (number, key) not in {(n["article"], n["paragraph"]) for n in needed if n.get("law_id") == law_id}:
                needed.append({"law_id": law_id, "unit": _label(number, key or None), "article": number, "paragraph": key})
            if preview:
                built["review"] = "검수 전"
                built["head"] = units[key].split("\n")[0][:200]
            elif built["type"] != "unparsed":
                marker = (origin["paragraph"], origin["item"])
                if marker in flagged:
                    continue
                flagged.add(marker)
                built = {"type": "unparsed", "from": origin, "reason": "검수 전 글", "text": str(edge.get("text") or "")[:200]}
        elif preview:
            built["review"] = "검수함"
            built["head"] = units.get(key, "").split("\n")[0][:200]
        edges.append(built)
    return edges, pending


def annex_edges(law_id: str, decree_id: str, row: dict, known: set, today: Optional[str] = None, reviewed=None,
                needed: Optional[list] = None, preview: bool = False) -> tuple:
    """시행령 과태료 별표 한 개 → (간선, 읽은 표 수, 못 읽은 표 수, 별표 전체를 못 읽었는지, 시행 전이라 뺀 행의 가장 이른 시행일).

    검수 목록(`reviewed`)에 없는 행은 파서가 읽어도 unparsed("검수 전 글"), 검수한 행에 `effective` 가 있고 그날 전이면 unparsed("시행 전").
    별표에 `[시행일…` 글이 있는데 검수하지 않았으면 그 별표 전체가 unparsed(G4).

    읽은 행이 하나도 없으면 별표 전체를 unparsed 하나로 남긴다(S2). 못 읽은 표·표 밖의 행·대상이나 근거를 못 읽은 행도 각각 unparsed(S4 포함)."""
    reviewed = reviewed or penalty_reviewed.load()
    today = today or penalty_text.kst_today()
    annex = str(row["article_number"])
    annex_key = keys.article_key(decree_id, annex)
    result = penalty_text.parse_fine_schedule((row.get("metadata") or {}).get("document_blocks") or [], known)
    effective_text = result.get("effective_text") or ""
    effective_unreviewed = bool(effective_text) and reviewed.check(law_id, penalty_reviewed.annex_effective_unit(annex), effective_text) is None
    if effective_unreviewed and not preview:
        if needed is not None:
            needed.append({"law_id": law_id, "unit": f"{annex} 시행일 글", "annex": annex, "row": None})
        return ([{"type": "unparsed", "from": {"key": annex_key, "row": None}, "text": effective_text[:200], "reason": "검수하지 않은 시행일 글"}],
                result["tables"], result["skipped_tables"], True, None)
    pending: Optional[str] = None
    flagged = set()
    edges: List[dict] = []
    for item in result["unread"]:
        edges.append({"type": "unparsed", "from": {"key": annex_key, "row": item.get("row")}, "text": item["text"], "reason": item["reason"]})
    for line in result["rows"]:
        origin = {"key": annex_key, "row": line["row"]}
        if line["sub"] is not None:
            origin["sub"] = line["sub"]
        if line["refs"] is None or line["basis"] is None:
            reason = line["reason"] if line["refs"] is None else line["basis_reason"]
            edges.append({"type": "unparsed", "from": origin, "reason": reason, "text": f"{reason}: {line['text']}"[:200]})
            continue
        if line["basis"]["article"] not in known:
            edges.append({"type": "unparsed", "from": origin, "reason": "근거 조가 현행 법령에 없음",
                          "text": f"근거 제{line['basis']['article']}조가 현행 법령에 없음: {line['text']}"[:200]})
            continue
        entry = reviewed.check(law_id, penalty_reviewed.annex_row_unit(annex, line["row"]), line.get("unit_text", line["text"]))
        if entry is None:
            if needed is not None and line["row"] not in flagged:
                needed.append({"law_id": law_id, "unit": f"{annex} 행{line['row'] % 1000}", "annex": annex, "row": line["row"]})
            flagged.add(line["row"])
            if not preview:
                edges.append({"type": "unparsed", "from": origin, "reason": "검수 전 글", "text": line["text"][:200]})
                continue
        tag = {"review": "검수함" if entry is not None else "검수 전"} if preview else {}
        if entry and not effective_text and (entry.get("effective") or entry.get("condition")) \
                and penalty_reviewed.annex_effective_unit(annex) in reviewed.effective_entries(law_id):
            # N6: 목록엔 별표 시행일 글 줄이 있는데 지금 별표엔 없다 — 그 별표의 시행일·조건 줄은 검수 전으로 본다
            if needed is not None and line["row"] not in flagged:
                needed.append({"law_id": law_id, "unit": f"{annex} 행{line['row'] % 1000}", "annex": annex, "row": line["row"]})
            flagged.add(line["row"])
            if not preview:
                edges.append({"type": "unparsed", "from": origin, "reason": "검수 전 글", "text": line["text"][:200]})
                continue
        if entry and entry.get("effective") and entry["effective"] > today:
            edges.append({"type": "unparsed", "from": origin, "reason": "시행 전", "text": f"{entry['effective']} 시행: {line['text']}"[:200], **tag})
            pending = entry["effective"] if pending is None or entry["effective"] < pending else pending
            continue
        base = {"type": "과태료기준", "from": origin, "basis": line["basis"], "text": line["text"],
                "amount_text": line["amount_text"], "amounts": line["amounts"], "unit": line["unit"]}
        for relation, ref in line["refs"]:
            if ref["article"] not in known:   # S4: 조용히 버리지 않는다
                edges.append({"type": "unparsed", "from": origin, "reason": "대상 조가 현행 법령에 없음",
                              "text": f"대상 제{ref['article']}조가 현행 법령에 없음: {line['text']}"[:200]})
                continue
            edge = {**base, "relation": relation, "to": _ref(law_id, ref), **tag}
            conditions = [c for c in (ref.get("condition"), (entry or {}).get("condition")) if c]
            if conditions:   # 검수 줄의 시행 조건(규모별 시행일 등)은 원문 조건 뒤에 잇는다
                edge["condition"] = " / ".join(conditions)
            edges.append(edge)
    whole = not result["rows"]
    if whole:
        edges.append({"type": "unparsed", "from": {"key": annex_key, "row": None}, "text": "과태료 별표에서 읽은 행이 없음",
                      "reason": "읽은 행이 없음"})
    return edges, result["tables"], result["skipped_tables"], whole, pending


def review_units(law_id: str, articles: List[dict], annexes: List[dict], known: set) -> List[dict]:
    """지금 글에서 만들 수 있는 검수 단위 전부 → [{"unit", "label", "text", "hash"}]. `penalty-accept` 와 처음 목록 만들기에 쓴다(읽기만 한다).
    조문은 항, 별표는 행과 시행일 글이다. 머리글만 있고 연결을 만들 수 없는 항도 단위로 센다."""
    out: List[dict] = []
    for row in sorted(articles, key=lambda r: _number(r["article_number"])):
        number = str(row["article_number"])
        found = penalty_text.article_units(str(row.get("content") or ""))
        if not found:   # K2: 벌칙·과태료 조문으로 고른 문서는 단위가 0개일 수 없다 — 글 전체가 한 단위
            found = {0: " ".join(str(row.get("content") or row.get("article_title") or "(글 없음)").split())}
        for key, text in sorted(found.items()):
            out.append({"unit": penalty_reviewed.article_unit(number, key), "label": _label(number, key or None), "text": text,
                        "article": number, "paragraph": key})
    for row in annexes:
        annex = str(row["article_number"])
        result = penalty_text.parse_fine_schedule((row.get("metadata") or {}).get("document_blocks") or row.get("document_blocks") or [], known)
        if result.get("effective_text"):
            out.append({"unit": penalty_reviewed.annex_effective_unit(annex), "label": f"{annex} 시행일 글", "text": result["effective_text"],
                        "annex": annex, "row": None})
        if not result["units"] and not result.get("effective_text"):   # K2: 과태료 별표로 고른 문서는 단위가 0개일 수 없다 — 글 전체가 한 단위
            whole = " ".join(str(row.get("content") or row.get("title") or row.get("article_title") or "(글 없음)").split())
            out.append({"unit": penalty_reviewed.annex_row_unit(annex, 900000), "label": f"{annex} 전체 글", "text": whole, "row": 900000, "annex": annex})
        for line in result["units"]:   # H1·H7: 파서가 읽었는지와 상관없이 별표의 모든 글(삭제 행만 뺀다)
            where = {"row": f"행{line['row'] % 1000}(표 {line['row'] // 1000})", "text": "표 밖 글", "table": ""}[line["kind"]]
            out.append({"unit": penalty_reviewed.annex_row_unit(annex, line["row"]),
                        "label": f"{annex} {where} {line['label'][:40]}".replace("  ", " ").strip(),
                        "text": line["text"], "row": line["row"], "annex": annex})
    for unit in out:
        unit["hash"] = penalty_reviewed.text_hash(unit["text"])
    return out


def unreviewed_units(law_id: str, articles: List[dict], annexes: List[dict], known: set, reviewed) -> List[dict]:
    """H1: 파서·보류·`unchanged` 와 상관없이 지금 글의 **모든** 검수 단위를 목록과 견줘 검수 전인 것만 [{law_id, unit, article|annex, ...}] 로 낸다."""
    out = []
    units = review_units(law_id, articles, annexes, known)
    renew = {u["unit"][: -len(":effective")] for u in units
             if u["unit"].endswith(":effective") and reviewed.check(law_id, u["unit"], u["text"]) is None}      # K3: 시행일 글이 검수 전인 별표
    current = {u["unit"] for u in units}
    renew |= {name[: -len(":effective")] for name in reviewed.effective_entries(law_id) if name not in current}   # N6: 목록엔 시행일 글 줄이 있는데 지금 별표엔 없다
    for unit in units:
        entry = reviewed.check(law_id, unit["unit"], unit["text"])
        held_back = (entry is not None and bool(entry.get("effective") or entry.get("condition"))
                     and penalty_reviewed.annex_of(unit["unit"]) is not None and f"annex:{unit['annex']}" in renew)
        if entry is None or held_back:
            found = {"law_id": law_id, "unit": unit["label"].split("(")[0] if "annex" in unit else unit["label"],
                     "id": unit["unit"], "text": unit["text"]}
            for key in ("article", "paragraph", "annex", "row"):
                if key in unit:
                    found[key] = unit[key]
            out.append(found)
    return out


def build_penalty_doc(owner: Owner, articles: List[dict], annexes: List[dict], decree: Optional[Owner], known: set,
                      now: Optional[str] = None, today: Optional[str] = None, allow_empty: bool = False,
                      annexes_skipped: Optional[List[dict]] = None, reviewed=None, needed: Optional[list] = None, preview: bool = False) -> Optional[dict]:
    """법률 하나의 벌칙 문서. 벌칙·과태료 조문이 없으면 None(`allow_empty` 는 `--force` 로 비울 때만: 간선 없는 문서)."""
    if not articles and not allow_empty:
        return None
    edges: List[dict] = []
    pending: Optional[str] = None
    for row in sorted(articles, key=lambda r: str(r["article_number"])):
        found, later = article_edges(owner.law_id, row, known, today, reviewed, needed, preview)
        edges += found
        pending = later if pending is None or (later and later < pending) else pending
    tables = skipped = unread_annexes = 0
    depends_on: Dict[str, str] = {}
    if not articles:   # `--force` 로 비우는 문서: 별표 행도 연결하지 않는다
        decree = None
        annexes = []
    if decree:
        depends_on[decree.key] = decree.mst
        for row in annexes:
            more, read, unread, whole, later = annex_edges(owner.law_id, decree.law_id, row, known, today, reviewed, needed, preview)
            pending = later if pending is None or (later and later < pending) else pending
            unread_annexes += 1 if whole else 0
            edges += more
            tables += read
            skipped += unread
            depends_on[keys.article_key(decree.law_id, str(row["article_number"]))] = annex_hash(row)
    source = {"type": "parsed", "mst": owner.mst, "hash": source_hash(articles), "depends_on": depends_on,
              "penalty_parser": penalty_text.PENALTY_PARSER_VERSION, "articles_hash": known_hash(known),
              "reviewed_hash": (reviewed or penalty_reviewed.load()).signature(owner.law_id)}
    if annexes_skipped:   # C5: 과태료가 든 별표를 건너뛰었으면 이유와 함께 남긴다
        source["annexes_skipped"] = annexes_skipped
    if pending:   # S1: 시행 전이라 뺀 항·호가 있으면 그날(KST)이 되면 다시 계산한다
        source["pending_effective"] = pending
    unresolved = sum(1 for e in edges if e["type"] == "unparsed")
    built = doc.build_doc(KIND, owner.doc_owner(), source, edges, unresolved=unresolved, now=now,
                          parser_version=penalty_text.PENALTY_PARSER_VERSION)
    built["counts"].update({"annexes_skipped": len(annexes_skipped or []), "annex_tables": tables, "annex_tables_unread": skipped, "annexes": len(annexes) if decree else 0,
                            "annexes_unread": unread_annexes})
    return built


def is_current(existing: Optional[dict], owner: Owner, articles: List[dict], depends_on: Dict[str, str],
               today: Optional[str] = None, known: Optional[set] = None, reviewed=None) -> bool:
    """판본·시행령·별표 해시·조문 글·파서 판이 모두 같고, 뺀 항·호의 시행일(`pending_effective`)이 오지 않았으면 다시 계산하지 않는다."""
    if not existing:
        return False
    source = existing.get("source") or {}
    if source.get("pending_effective") and (today or penalty_text.kst_today()) >= source["pending_effective"]:
        return False
    return (existing.get("parser_version") == penalty_text.PENALTY_PARSER_VERSION
            and (existing.get("owner") or {}).get("doc_id") == owner.doc_id
            and source.get("mst") == owner.mst and source.get("hash") == source_hash(articles)
            and (source.get("depends_on") or {}) == depends_on
            and (known is None or source.get("articles_hash") == known_hash(known))
            and (reviewed is None or source.get("reviewed_hash") == reviewed.signature(owner.law_id)))


def _decree_of(owner: Owner, resolver, by_id: Dict[str, Owner]) -> Optional[Owner]:
    return by_id.get(resolver.resolve(f"{strip_abbreviation(owner.name)} 시행령") or "")


def _mixed_versions(rows: List[dict]) -> bool:
    """현행으로 켜진 판본(`doc_id` — 같은 공포라도 시행일이 다르면 다르다)이 둘 이상인가. 새 시행본을 저장한 날 현행 재계산이 실패하면 옛 판본도 켜진 채 남는다 —
    두 판본을 합쳐 읽으면 옛 형량 연결이 남으므로 그 법은 보류한다."""
    return len({str(r["doc_id"]) for r in rows if r.get("doc_id")}) > 1


def _read(database, owner: Owner, decree: Optional[Owner]) -> tuple:
    rows = list(database["law"].find({**CURRENT_FILTER, "metadata.law_id": owner.law_id}, ARTICLE_PROJECTION))
    known = {str(r["article_number"]) for r in rows if r.get("article_number") and not str(r["article_number"]).startswith("별")}
    articles = [r for r in rows if is_penalty_row(r)]
    annexes, skipped, incomplete = [], [], any((r.get("metadata") or {}).get("save_incomplete") for r in rows) or _mixed_versions(rows)
    if decree:
        found = list(database["law"].find({**CURRENT_FILTER, "metadata.law_id": decree.law_id,
                                           "article_number": {"$regex": "^별표"}}, ANNEX_PROJECTION))
        annexes = sorted((r for r in found if is_fine_annex(r)), key=lambda r: str(r["article_number"]))
        skipped = [{"annex": str(r["article_number"]), "reason": fine_annex_skipped(r)} for r in sorted(found, key=lambda r: str(r["article_number"]))
                   if fine_annex_skipped(r)]
        decree_docs = [{"doc_id": d} for d in database["law"].distinct("doc_id", {**CURRENT_FILTER, "metadata.law_id": decree.law_id})]
        incomplete = incomplete or _mixed_versions(decree_docs) or any((r.get("metadata") or {}).get("save_incomplete") for r in found) or bool(
            database["law"].find_one({**CURRENT_FILTER, "metadata.law_id": decree.law_id, "metadata.save_incomplete": True}, {"_id": 1}))
    return articles, annexes, known, skipped, incomplete


def _links(document: Optional[dict]) -> int:
    """저장 문서의 실제 연결 수(unparsed 제외)."""
    return sum(1 for e in (document or {}).get("edges") or [] if e.get("type") != "unparsed")


def _link_keys(document: Optional[dict]) -> set:
    """실제 연결이 무엇을 잇는지의 집합. 늘어난 연결이 빠진 연결을 가리지 않게 수가 아니라 집합으로 견준다. 별표 행 번호는 밀릴 수 있어 글로 센다."""
    return {json.dumps([e.get("type"), {k: v for k, v in (e.get("from") or {}).items() if k != "row"}, e.get("to"),
                        e.get("text") if e.get("type") == "과태료기준" else None], ensure_ascii=False, sort_keys=True)
            for e in (document or {}).get("edges") or [] if e.get("type") != "unparsed"}


def _fine_edges(document: Optional[dict]) -> int:
    return sum(1 for e in (document or {}).get("edges") or [] if e.get("type") == "과태료기준")


def run_penalty_sync(database, *, apply: bool, scope: str = "core", owner_ids: Optional[List[str]] = None,
                     force: bool = False, today: Optional[str] = None, reviewed=None, preview: bool = False) -> PenaltySummary:
    """법률마다 벌칙 문서를 계산해 쓴다(`apply=False` 면 쓰지 않는다). 실패는 그 법령만 건너뛰고 옛 문서를 유지한다.

    삭제 확인 보류(`hold_removals`)는 쓰지 않는다 — 외부 응답이 흔들릴 일이 없고, `edge_ident` 가 항을 구분하지 않는다.
    보류(`--force` 로만 반영): 간선이 절반 아래로 줄 때 / 저장된 문서가 있는데 벌칙·과태료 조문이 없어졌을 때 /
    저장된 과태료기준 간선이 있었는데 별표에서 읽은 행이 하나도 없을 때.
    `today`(YYYY-MM-DD, 기본 오늘 KST)는 시행 전 항·호를 빼는 기준이고, 뺀 항·호의 시행일이 되면 `is_current` 가 다시 계산하게 한다."""
    if preview and apply:
        raise ValueError("검수 표시 미리 보기(preview)는 저장과 함께 쓸 수 없다")
    summary = PenaltySummary()
    reviewed = reviewed or penalty_reviewed.load()
    today = today or penalty_text.kst_today()
    everyone = load_owners(database, "all")
    by_id = {o.law_id: o for o in everyone}
    resolver = build_resolver(everyone)
    store = RelationStore(database)
    if owner_ids:   # 지정한 법은 범위(core)와 상관없이 "all" 에서 찾는다(검수 파일 내보내기·받기와 같은 범위). 없는 법령ID 는 오류로 센다
        candidates = [o for o in everyone if o.level == "법률" and o.law_id in owner_ids]
        for missing in sorted(set(owner_ids) - {o.law_id for o in candidates}):
            logger.warning("현행 법률을 찾지 못한 법령ID: %s", missing)
            summary.failed_targets.append(f"relation:{KIND}:law:{missing}")
    else:
        candidates = [o for o in load_owners(database, scope) if o.level == "법률"]
    for owner in candidates:
        target = f"relation:{KIND}:{owner.key}"
        new_doc = None
        hold_reason = None
        try:
            decree = _decree_of(owner, resolver, by_id)
            articles, annexes, known, annexes_skipped, incomplete = _read(database, owner, decree)
            # H1: 관문은 파서·보류·unchanged 보다 먼저, 모든 단위를 센다 — 알림은 그 법이 보류돼도 매일 계속 나온다
            pending_review = unreviewed_units(owner.law_id, articles, annexes, known, reviewed)
            summary.review_needed += [{k: v for k, v in n.items() if k not in ("law_id", "text")} | {"law": owner.name} for n in pending_review]
            bad = reviewed.invalid(owner.law_id)
            if bad:   # H4: 목록 파일을 손으로 고쳐 모양이 틀리면 그 법은 실패로 센다
                logger.warning("검수 목록 모양이 틀려 계산 실패: %s %s", target, bad[:3])
                summary.failed_targets.append(target)
                continue
            existing = store.get(doc.doc_id(KIND, owner.key))
            if incomplete:   # R20: 법률·시행령 행 가운데 저장이 덜 끝난 것이 있으면 계산하지 않고 옛 문서를 유지한다
                logger.warning("저장이 덜 끝난 행이 있거나 현행 판본이 둘 이상이라 계산 보류: %s", target)
                summary.held_targets.append(target)
                if not preview:
                    continue
                hold_reason = "저장이 덜 끝난 행이 있거나 현행 판본이 둘 이상임"
            if not articles and not existing:
                summary.skipped["no_penalty_articles"] += 1
                continue
            if not articles and existing and not existing.get("edges"):   # R12: 이미 비워 둔 문서는 다시 쓰지 않는다
                summary.counts["unchanged"] += 1
                continue
            if not articles and not force and hold_reason is None:   # S3: 저장된 문서가 있는데 벌칙·과태료 조문이 없어졌다 — 비우지 않고 알린다
                logger.warning("벌칙·과태료 조문이 없어 저장 보류: %s", target)
                summary.held_targets.append(target)
                if preview:   # N5: 미리 보기(CSV)는 조문이 사라져 보류된 법도 한 줄 싣는다
                    summary.previews.append({"owner": owner.doc_owner(), "edges": [], "counts": {"edges": 0, "unresolved": 0}, "stub": True,
                                             "hold_reason": "벌칙·과태료 조문이 없어 저장 보류", "unreviewed": pending_review})
                continue
            depends_on = {decree.key: decree.mst, **{keys.article_key(decree.law_id, str(r["article_number"])): annex_hash(r)
                                                      for r in annexes}} if decree else {}
            if not force and not preview and hold_reason is None and is_current(existing, owner, articles, depends_on, today, known, reviewed):
                summary.counts["unchanged"] += 1
                continue
            new_doc = build_penalty_doc(owner, articles, annexes, decree, known, today=today, allow_empty=force,
                                        annexes_skipped=annexes_skipped, reviewed=reviewed, needed=None, preview=preview)
            if new_doc is None:   # K4: 보류된 법에서 새 문서가 만들어지지 않아도 미리 보기(CSV)는 실패로 세지 않고 법 이름과 이유 한 줄을 싣는다
                if preview:
                    summary.previews.append({"owner": owner.doc_owner(), "edges": [], "counts": {"edges": 0, "unresolved": 0}, "stub": True,
                                             "hold_reason": hold_reason or "벌칙·과태료 조문이 없어 새 문서를 만들지 않음", "unreviewed": pending_review})
                continue
            checked = build_penalty_doc(owner, articles, annexes, decree, known, today=today, allow_empty=force,
                                        annexes_skipped=annexes_skipped, reviewed=reviewed) if preview else new_doc   # 미리 보기도 실제로 저장될 문서로 보류를 가린다
            # M2: 급감 보류는 파서가 읽은 연결 수로 견준다 — 검수 전이라 빠진 연결은 급감이 아니다(글이 바뀐 항·행만 "검수 전 글"이 되고 옛 연결은 남지 않는다)
            parsed = None

            def parser_view():
                nonlocal parsed
                if parsed is None:
                    parsed = build_penalty_doc(owner, articles, annexes, decree, known, today=today, allow_empty=force,
                                               annexes_skipped=annexes_skipped, reviewed=penalty_reviewed.ACCEPT_ALL)
                return parsed
            if hold_reason is None and not force and _links(existing) and _links(checked) * 2 < _links(existing) \
                    and _links(parser_view()) * 2 < _links(existing):
                logger.warning("실제 연결이 급감해 저장 보류: %s", target)
                summary.held_targets.append(target)
                hold_reason = "실제 연결이 절반 아래로 줄어듦"
            elif hold_reason is None and not force and _fine_edges(existing) and not _fine_edges(checked) and not _fine_edges(parser_view()):   # S2
                logger.warning("과태료 별표에서 읽은 행이 없어 저장 보류: %s", target)
                summary.held_targets.append(target)
                hold_reason = "별표에서 읽은 과태료기준 행이 없음"
            if preview:   # H9: 검수 전 단위는 하나도 빠짐없이 CSV 에 한 줄씩(연결이 없는 시행일 글·시행 전 항·못 읽은 행 포함)
                new_doc["unreviewed"] = pending_review
            if hold_reason:
                if preview:   # H5: 미리 보기(CSV)는 보류된 법도 싣고 이유를 적는다
                    new_doc["hold_reason"] = hold_reason
                    summary.previews.append(new_doc)
                continue
            decision = store.write(new_doc, existing, apply=apply, force=True, hold_removals=False)   # 급감 검사는 위에서 실제 연결 수로 이미 했다(unparsed 포함 수로 다시 막지 않는다)
        except Exception as exc:  # noqa: BLE001 - 그 법령만 건너뛰고 옛 문서를 유지한다
            logger.warning("벌칙 계산 실패 %s: %s: %s", target, type(exc).__name__, exc)
            summary.failed_targets.append(target)
            continue
        summary.counts["annexes_unread"] += new_doc["counts"].get("annexes_unread", 0)
        summary.counts["annexes_skipped"] += new_doc["counts"].get("annexes_skipped", 0)
        if decision.verdict == "held":
            logger.warning("간선이 급감해 저장 보류: %s", target)
            summary.held_targets.append(target)
            continue
        if decision.verdict == "unchanged":
            summary.counts["unchanged"] += 1
            continue
        summary.counts["updated"] += 1
        summary.counts["links_removed"] += len(_link_keys(existing) - _link_keys(checked))   # 별표 시행일 글처럼 단위 하나로 여러 연결이 빠질 때도 규모가 보이게
        summary.counts["documents"] += 1
        summary.counts["edges"] += new_doc["counts"]["edges"]
        summary.counts["unparsed"] += new_doc["counts"]["unresolved"]
        summary.bytes += len(json.dumps(new_doc, ensure_ascii=False).encode("utf-8"))
        summary.previews.append(new_doc)
    return summary


# ------------------------------------------------------------------ 검수용 CSV
def _article(point: Optional[dict]) -> str:
    if not point or point.get("article") is None:
        return ""
    main, _, branch = str(point["article"]).partition(".")
    return f"제{main}조" + (f"의{branch}" if branch else "")


def _clause(point: Optional[dict], with_article: bool = True) -> str:
    if not point:
        return ""
    parts = [_article(point)] if with_article else []
    if point.get("paragraph") is not None:
        parts.append(f"제{point['paragraph']}항")
    if point.get("item") is not None:
        item = str(point["item"]).replace(".", "의")
        parts.append(f"제{item}호")
    if point.get("part"):
        parts.append(point["part"])
    return "".join(parts)


def _number(value) -> tuple:
    main, _, branch = str(value if value is not None else "").partition(".")
    return (int(main) if main.isdigit() else 0, int(branch) if branch.isdigit() else 0)


def _csv_order(edge: dict) -> tuple:
    origin, to = edge.get("from") or {}, edge.get("to") or {}
    group = 1 if edge["type"] == "과태료기준" else 0     # 조문 간선이 먼저, 별표 행이 뒤
    return (group, origin.get("row") or 0, _number(origin.get("article")), origin.get("paragraph") or 0,
            _number(origin.get("item")), _number(to.get("article")), to.get("paragraph") or 0, str(to.get("part") or ""))


def csv_rows(document: dict) -> List[List[str]]:
    """문서의 간선을 한 줄씩. 리드 검수표(법령 원문 대조)용이다. 형량·금액 칸은 법령 글에서 읽은 그대로다."""
    name = (document.get("owner") or {}).get("name", "")
    rows = []
    if document.get("stub"):   # K4: 새 문서가 없는 보류 법은 이름과 보류 이유 한 줄
        rows.append([name, "보류", "", "", "", "", "", "새 문서를 만들지 못함", "", "", document.get("hold_reason", "")])
    for edge in sorted(document["edges"], key=_csv_order):
        origin = edge.get("from") or {}
        if edge["type"] == "과태료기준":
            row = f"{origin.get('row')}" + (f"-{origin['sub']}" if origin.get("sub") is not None else "")
            source = f"{origin.get('key')} 행{row}(근거 {_clause(edge.get('basis'))})"
            sanction = ("/".join(edge["amounts"]) + edge["unit"]) if edge.get("amounts") else " / ".join(edge.get("amount_text") or [])
            text = edge["text"]
        else:
            source = _clause(origin) if origin.get("key") is None else f"{origin.get('key')} 행{origin.get('row')}"
            sanction = edge.get("sanction", "")
            text = edge.get("text") or ""
        to = edge.get("to")
        notes = [edge["reason"]] if edge["type"] == "unparsed" else [{"violation": "위반한 조", "basis": "에 따른 의무·명령 불이행"}.get(edge.get("relation"), "")]
        if edge.get("condition"):
            notes.append(f"조건: {edge['condition']}")
        rows.append([name, edge["type"], source, _article(to), _clause(to, with_article=False), sanction,
                     text[:200], " / ".join(n for n in notes if n), edge.get("review", ""), edge.get("head", ""),
                     document.get("hold_reason", "")])
    for unit in document.get("unreviewed") or []:   # H9: 검수 파일(`penalty-review-export`)의 단위와 같은 목록
        rows.append([name, "검수 전 단위", unit["unit"], "", "", "", str(unit.get("text", ""))[:200], f"단위 {unit['id']}", "검수 전", "",
                     document.get("hold_reason", "")])
    return rows
