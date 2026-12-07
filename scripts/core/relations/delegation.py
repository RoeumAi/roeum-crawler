"""위임(3단 비교) 관계 파서(설계 2-2·5-4 `delegation`). 순수 함수만 둔다.

주 원천은 `lsDelegated`(항·호 단위, 위임행정규칙 포함), 보조는 `thdCmp knd=2`(조 단위 짝, `lsDelegated`에 없는 짝만 더한다).
조문 원문은 저장하지 않는다.

응답 모양 주의(12-03 실측)
- `위임정보`·`위임법령조문정보`는 객체일 때도 배열일 때도 있다.
- 여러 법령을 인용하면 `위임법령제목`·`위임법령일련번호`·`위임구분`이 같은 길이의 평행 배열로 오고, `위임법령조문정보`는 그
  법령들의 조문이 한 배열에 섞여 온다(어느 법령인지는 `라인텍스트`의 「이름」으로만 알 수 있다).
- `위임법령일련번호`는 옛 값이 섞여 오므로 쓰지 않는다. 법령은 이름으로 찾는다.
- 조 번호 "0" + 제목 "모든조문"은 하위 법령 전체를 뜻한다(`to.article: null`).
"""
import re
from collections import Counter
from typing import Callable, Dict, Iterable, List, Optional, Tuple

from scripts.core.relations import keys
from scripts.core.relations.keys import as_list
from scripts.core.relations.name_resolver import NameResolver

LINE_LIMIT = 120
_QUOTED_NAME = re.compile(r"「([^」]+)」")
TYPE_BY_KIND = {"시행령": "시행령", "시행규칙": "시행규칙", "위임행정규칙": "위임행정규칙", "위임규정": "위임규정",
                "인용법령": "인용"}


class ShapeError(ValueError):
    """응답이 설계서(2-2)가 아는 모양과 다르다. 그 법령만 건너뛰고 옛 문서를 유지한다."""


def _body(data: dict) -> dict:
    """request_json 전체 응답 또는 그 안쪽 어느 쪽이든 `위임조문정보`를 품은 법령 객체를 돌려준다."""
    if not isinstance(data, dict):
        raise ShapeError("lsDelegated 응답이 객체가 아님")
    node = data
    for _ in range(3):
        if "위임조문정보" in node or "법령정보" in node:
            return node
        if "법령" in node and isinstance(node["법령"], dict):
            node = node["법령"]
        elif len(node) == 1 and isinstance(next(iter(node.values())), dict):
            node = next(iter(node.values()))
        else:
            break
    if "위임조문정보" in node or "법령정보" in node:
        return node
    raise ShapeError("lsDelegated 응답에 위임조문정보가 없음")


def _target(resolver: NameResolver, name: str, article: Optional[str]) -> Dict:
    law_id = resolver.resolve(name)
    if law_id:
        return {"key": keys.article_key(law_id, article), "law_id": law_id,
                "name": resolver.name_of(law_id) or name, "article": article}
    return {"key": keys.lawname_key(name, article), "law_id": None, "name": name, "article": article}


def _from(clause: str, fallback_article: Optional[str]) -> Dict:
    article, paragraph, item = keys.parse_clause(clause)
    return {"article": article or fallback_article, "paragraph": paragraph, "item": item}


def _line(text) -> str:
    return str(text or "").strip()[:LINE_LIMIT]


def _to_article(entry: dict) -> Optional[str]:
    """"0"(+ 제목 "모든조문")은 하위 법령 전체."""
    number = str(entry.get("위임법령조문번호") or "").strip()
    if not number or number == "0":
        return None
    return keys.article_number(number, entry.get("위임법령조문가지번호"))


def _law_entries(info: dict, resolver: NameResolver, fallback: Optional[str], skipped: Counter
                 ) -> Tuple[List[dict], int]:
    titles = [str(t) for t in as_list(info.get("위임법령제목"))]
    kinds = [str(k) for k in as_list(info.get("위임구분"))]
    entries = as_list(info.get("위임법령조문정보"))
    if not titles and not kinds:  # 결정 (a): 이름 없는 "법 제N조"·"영 제N조" 꼴 — 키가 없는 대상이라 세기만 한다
        skipped["제목없는_조문정보"] += len(entries)
        return [], 0
    if len(titles) != len(kinds) or not titles:
        raise ShapeError("위임법령제목·위임구분 길이가 다름")
    if len(titles) > 1 and len(set(kinds)) > 1:
        # 여러 법령이 섞인 평행 배열 중 인용이 아닌 것은 어느 조문이 어느 법령 것인지 알 수 없다.
        raise ShapeError(f"서로 다른 위임구분이 평행 배열로 섞임: {kinds}")
    kind = kinds[0]
    edge_type = TYPE_BY_KIND.get(kind)
    if edge_type is None:
        raise ShapeError(f"알 수 없는 위임구분: {kind}")
    out, unresolved = [], 0
    for entry in entries:
        if not isinstance(entry, dict):
            raise ShapeError("위임법령조문정보 항목이 객체가 아님")
        line = _line(entry.get("라인텍스트"))
        article = _to_article(entry)
        if edge_type == "인용":
            named = _QUOTED_NAME.search(line)
            if named:
                target = _target(resolver, named.group(1), article)
            elif len(titles) == 1 and not article:
                target = _target(resolver, titles[0], None)
            else:  # 결정 (b): 「법령명」 없는 인용("제36조")은 저장하지 않는다
                skipped["이름없는_인용"] += 1
                continue
        else:
            target = _target(resolver, titles[0], article)
        if target["law_id"] is None and edge_type != "인용":
            unresolved += 1
        out.append({"from": _from(entry.get("조항호목"), fallback), "to": target, "type": edge_type,
                    "via": ["lsDelegated"], "line": line})
    return out, unresolved


def _adrule_entries(info: dict, fallback: Optional[str], adrule_ids: Dict[str, str]) -> Tuple[List[dict], int]:
    out, unresolved = [], 0
    for entry in as_list(info.get("위임행정규칙조문정보")):
        serial = str(entry.get("위임행정규칙일련번호") or "")
        adrule_id = adrule_ids.get(serial)
        name = str(entry.get("위임행정규칙제목") or "")
        out.append({"from": _from(entry.get("조항호목"), fallback),
                    "to": {"key": keys.adrule_key(adrule_id) if adrule_id else None, "adrule_id": adrule_id,
                           "name": name, "serial": serial or None},
                    "type": "위임행정규칙", "via": ["lsDelegated"], "line": _line(entry.get("라인텍스트"))})
    return out, unresolved


def _rule_entries(info: dict, fallback: Optional[str]) -> List[dict]:
    """위임규정: 공공기관 취업규칙 등 법령·행정규칙 키가 없는 대상. 이름과 일련번호만 남긴다(키 없음)."""
    return [{"from": _from(entry.get("조항호목"), fallback),
             "to": {"key": None, "name": str(entry.get("위임규정제목") or ""),
                    "serial": str(entry.get("위임규정일련번호") or "") or None},
             "type": "위임규정", "via": ["lsDelegated"], "line": ""}
            for entry in as_list(info.get("위임규정조문정보"))]


def pending_adrule_serials(edges: Iterable[dict]) -> List[str]:
    """아직 행정규칙ID 를 못 찾은 위임행정규칙의 일련번호(체계도 등록부에 없는 것). DB `adrule`(doc_id=일련번호)로 찾는다."""
    return sorted({e["to"]["serial"] for e in edges if e["type"] == "위임행정규칙" and e["to"]["key"] is None
                   and e["to"].get("serial")})


def apply_adrule_ids(edges: List[dict], ids_by_serial: Dict[str, str]) -> int:
    """찾은 행정규칙ID 를 간선에 채운다. 끝내 못 찾은(우리 DB에 없는) 위임행정규칙 간선 수를 돌려준다(키 없이 이름·일련번호만 남김)."""
    remaining = 0
    for edge in edges:
        if edge["type"] != "위임행정규칙" or edge["to"]["key"] is not None:
            continue
        found = ids_by_serial.get(edge["to"].get("serial") or "")
        if found:
            edge["to"].update({"key": keys.adrule_key(found), "adrule_id": found})
        else:
            remaining += 1
    return remaining


def _dedupe(edges: Iterable[dict]) -> List[dict]:
    seen: Dict[tuple, dict] = {}
    for edge in edges:
        to = edge["to"]
        ident = (edge["type"], edge["from"]["article"], edge["from"]["paragraph"], edge["from"]["item"],
                 to.get("key") or to.get("serial") or to.get("name"), to.get("serial"))
        seen.setdefault(ident, edge)
    return list(seen.values())


def parse_delegated(data: dict, resolver: NameResolver, adrule_ids: Optional[Dict[str, str]] = None
                    ) -> Tuple[List[dict], int, Dict[str, int]]:
    """`lsDelegated` 응답 → (간선, 해석 못 한 위임 대상 수, 건너뛴 건수). 모양이 다르면 ShapeError.

    해석 못 한 수에는 인용(범위 밖 법령이 정상)과 위임규정을 넣지 않는다.
    """
    body = _body(data)
    skipped: Counter = Counter()
    edges, unresolved = [], 0
    for item in as_list(body.get("위임조문정보")):
        if not isinstance(item, dict):
            raise ShapeError("위임조문정보 항목이 객체가 아님")
        head = item.get("조정보") or {}
        fallback = keys.article_number(head.get("조문번호"), head.get("조문가지번호"))
        for info in as_list(item.get("위임정보")):
            if "위임법령조문정보" in info:
                found, bad = _law_entries(info, resolver, fallback, skipped)
            elif "위임행정규칙조문정보" in info:
                found, bad = _adrule_entries(info, fallback, adrule_ids or {})
            elif "위임규정조문정보" in info:
                found, bad = _rule_entries(info, fallback), 0
            elif "위임자치법규조문정보" in info:  # 결정 (a)
                skipped["위임자치법규"] += len(as_list(info.get("위임자치법규조문정보")))
                continue
            else:
                raise ShapeError(f"알 수 없는 위임정보 칸: {sorted(info)}")
            edges.extend(found)
            unresolved += bad
    return _dedupe(edges), unresolved, dict(skipped)


# ---------------------------------------------------------------------------
# thdCmp knd=2 (조 단위 짝)
# ---------------------------------------------------------------------------

def thdcmp_pairs(data: dict) -> List[Tuple[Optional[str], dict]]:
    """`thdCmp` 응답 → (법률 조 번호, 하위 조문 칸{법령명,조번호,조가지번호,_칸}) 짝 목록. `_칸`은 시행령조문·시행규칙조문."""
    if not isinstance(data, dict):
        raise ShapeError("thdCmp 응답이 객체가 아님")
    node = next(iter(data.values())) if len(data) == 1 and isinstance(next(iter(data.values())), dict) else data
    rows = (node.get("위임조문삼단비교") or {}).get("법률조문")
    if rows is None:
        raise ShapeError("thdCmp 응답에 위임조문삼단비교.법률조문이 없음")
    pairs = []
    for row in as_list(rows):
        article = keys.article_number(row.get("조번호"), row.get("조가지번호"))
        for sub_key in ("시행령조문", "시행규칙조문"):
            for sub in as_list(row.get(sub_key)):
                pairs.append((article, {**sub, "_칸": sub_key}))
    return pairs


def merge_thdcmp(edges: List[dict], data: dict, owner_id: str, resolver: NameResolver) -> Tuple[List[dict], int]:
    """`lsDelegated`에 없는 (조, 하위 조) 짝만 더한다. 같은 짝은 `via`에 `thdCmp`를 합친다. → (간선, 해석 못 한 수)"""
    merged = [dict(edge, via=list(edge["via"])) for edge in edges]
    index: Dict[Tuple[Optional[str], Optional[str]], List[dict]] = {}
    for edge in merged:
        index.setdefault((edge["from"]["article"], edge["to"].get("key")), []).append(edge)
    unresolved = 0
    for from_article, sub in thdcmp_pairs(data):
        suffix = "시행규칙" if sub.get("_칸") == "시행규칙조문" else "시행령"
        name = str(sub.get("법령명") or "")
        if not name:  # 응답이 법령명을 비운 짝(실측 고용보험법 20건): 칸 이름(시행령조문/시행규칙조문)으로 모법의 하위 법령을 찾는다
            child = resolver.child_law_id(owner_id, suffix)
            name = (resolver.name_of(child) if child else None) or ""
            if not name:
                continue
        to_article = keys.article_number(sub.get("조번호"), sub.get("조가지번호"))
        if not from_article or not to_article:
            continue
        target = _target(resolver, name, to_article)
        found = index.get((from_article, target["key"]))
        if found:
            for edge in found:
                if "thdCmp" not in edge["via"]:
                    edge["via"].append("thdCmp")
            continue
        if target["law_id"] is None:
            unresolved += 1
        edge_type = suffix
        new = {"from": {"article": from_article, "paragraph": None, "item": None}, "to": target,
               "type": edge_type, "via": ["thdCmp"], "line": ""}
        merged.append(new)
        index.setdefault((from_article, target["key"]), []).append(new)
    return merged, unresolved
