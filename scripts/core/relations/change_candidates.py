"""대법원 판례 변경 표시 **후보** 추출(crawler#125, 설계 P2-4). 읽기 전용 — 아무것도 저장하지 않는다.

대법원 전원합의체 판결문의 "…이 판결의 견해와 배치되는 범위 내에서 이를 모두 변경하기로 한다" 문장에서
(변경한 판결, 변경된 판결 사건번호) 후보를 뽑아 사람이 검수할 CSV 로 낸다. 자동 판정만으로 "변경됨"을 표시하면 위험하므로
(일부 변경·"이 사건 처분을 변경" 같은 다른 뜻) 이 모듈은 **검수 목록의 후보**까지만 만든다. 순수 함수만 둔다.
"""
import csv
import io
import re
from typing import Dict, Iterable, List, Optional

from scripts.core.relations import citation_text as ct
from scripts.core.relations import decision_citation as dc

# 변경 선언 꼴의 **단 하나의 출처**. 문장 판정(`_DECLARE`)과 `collect()` 의 Mongo 앞단 정규식(`MONGO_PATTERN`)이 이 목록에서 같이 만들어져 어긋날 수 없다.
# 선언은 문장 끝(`다` 뒤 `.`·닫는 괄호·글 끝)이어야 한다: "변경한다고 하더라도"·"폐기한다면" 은 선언이 아니다.
# "제1심판결을 …변경하기로 하여"(하급심 주문)·"…방식으로 변경하기로 결의"도 "한다" 로 끝나지 않아 걸러진다.
# 공백은 NBSP·전각 공백도 받는다(Mongo PCRE 의 \s 는 이 둘을 받지 않음). \u 이스케이프는 PCRE 가 모르므로 글자를 그대로 넣는다.
_WS = "[\\s\u00a0\u3000]*"
DECLARATION_FORMS = ("(?:변경|폐기)하기로" + _WS + "한다", "(?:변경|폐기)한다", "변경함이?" + _WS + "(?:상당|타당)하다")
_SENTENCE_END = "(?=" + _WS + "(?:[.)\\]”’\"']|$))"
_CLOSE = re.compile(r"[)\]”’\"']*")  # 끝 마침표는 문장에 넣지 않던 기존 모양 유지
MONGO_PATTERN = "(?:" + "|".join(DECLARATION_FORMS) + ")" + _SENTENCE_END
_DECLARE = re.compile(MONGO_PATTERN)
_SENTENCE_START = re.compile(r"(?<=[가-힣]다)\.\s+|(?<=\))\.\s+")  # '…판결 참조). ' 도 문장 끝
# '변경한다' 만으로는 주문·하급심의 "…부분을 다음과 같이 변경한다"와 구별되지 않아, 앞에 대법원 판결 언급이 있는 문장만 선언으로 본다.
_PLAIN_CHANGE = re.compile(r"변경한다|폐기한다")
_PRECEDENT_MENTION = re.compile(r"당원|대법원|\d{2,4}\s*[가-힣]{1,3}\s*\d{1,7}\s*(?:전원합의체\s*)?판결")
# 파기자판 주문 꼴("원심판결 중 … 부분을 다음과 같이 변경한다")만 제외. 사건번호+판결이 든 문장은 당사자 단어가 있어도 둔다.
_ORDER_FORM = re.compile(r"(?:원심|제1심)\s*판결\s*중.*부분을\s*다음과\s*같이\s*변경한다")
_PARTIAL = re.compile(r"\s중\s|부분")
_CSV_COLUMNS = ["decider_key", "decider_doc_id", "decider_decided_at", "target_key", "scope", "status", "reviewer",
                "reviewed_at", "note", "sentence"]
STATUSES = ("pending", "confirmed", "rejected")


def declaration_sentences(text: str) -> List[str]:
    """본문에서 변경 선언이 든 문장들(앞 문장 경계부터)."""
    plain = " ".join(str(text or "").split())
    found = []
    for match in _DECLARE.finditer(plain):
        head = plain[:match.start()]
        starts = list(_SENTENCE_START.finditer(head))
        begin = starts[-1].end() if starts else 0
        # 문장은 선언과 그 바로 뒤 닫는 부호에서 끝낸다 — 뒤 문장의 사건번호·'부분' 이 대상·범위로 섞이지 않게
        end = _CLOSE.match(plain, match.end()).end()
        sentence = plain[begin:end].rstrip()
        if _PLAIN_CHANGE.fullmatch(match.group(0)) and (
                not _PRECEDENT_MENTION.search(sentence) or _ORDER_FORM.search(sentence)):
            continue
        found.append(sentence)
    return found


def candidates(doc_id, subtitle: str, sections: Iterable[dict]) -> List[dict]:
    """한 판례(섹션 행들) → 후보 행들. 대법원 전원합의체가 아니면 []. 같은 문장은 한 번만."""
    if "전원합의체" not in (subtitle or ""):
        return []
    decider_key, decided = ct.parse_subtitle(subtitle)
    if not decider_key or not decider_key.startswith("casenum:대법원|"):
        return []
    seen, rows = set(), []
    for section in sorted(sections, key=lambda s: 0 if s.get("doc_type") == "이유" else 1):
        if section.get("doc_type") == "주문":
            continue
        for sentence in declaration_sentences(section.get("content") or ""):
            if sentence in seen:
                continue
            seen.add(sentence)
            refs, _ = dc.scan_case_refs(sentence.replace("당원", "대법원"))
            targets = [r["key"] for r in refs if r["key"] != decider_key]
            if refs and not targets:
                continue  # 자기 자신만 말하는 문장
            scope = "partial" if _PARTIAL.search(sentence) else "all"
            for key in targets or [""]:  # 번호를 못 읽은 문장도 사람이 보도록 빈 대상으로 남긴다
                rows.append({"decider_key": decider_key, "decider_doc_id": str(doc_id), "decider_decided_at": decided or "",
                             "target_key": key, "scope": scope, "status": "pending", "reviewer": "", "reviewed_at": "",
                             "note": "" if key else "사건번호를 읽지 못함", "sentence": sentence[:600]})
    return rows


def to_csv(rows: List[dict]) -> str:
    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=_CSV_COLUMNS, lineterminator="\n")
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue()


def confirmed_targets(csv_text: str) -> Dict[str, List[str]]:
    """검수가 끝난 목록에서 `status=confirmed` 만 {변경된 판례 키: [변경한 판례 키…]} 로. (표시 저장은 후속 PR)"""
    found: Dict[str, List[str]] = {}
    for row in csv.DictReader(io.StringIO(csv_text)):
        if row.get("status") == "confirmed" and row.get("target_key") and row.get("reviewer"):
            found.setdefault(row["target_key"], []).append(row["decider_key"])
    return found


def collect(database, limit: Optional[int] = None) -> List[dict]:
    """`case` 의 대법원 전원합의체 판결에서 후보를 모은다(읽기만)."""
    collection = database["case"]
    flt = {"content": {"$regex": MONGO_PATTERN}, "sub_title": {"$regex": "전원합의체"},
           "metadata.is_active": {"$ne": False}}
    grouped: Dict[object, dict] = {}
    for row in collection.find(flt, {"doc_id": 1, "doc_type": 1, "content": 1, "sub_title": 1}):
        entry = grouped.setdefault(row["doc_id"], {"sub_title": row.get("sub_title") or "", "sections": []})
        entry["sections"].append(row)
    rows: List[dict] = []
    for doc_id, entry in sorted(grouped.items(), key=lambda kv: str(kv[0])):
        rows += candidates(doc_id, entry["sub_title"], entry["sections"])
        if limit and len(rows) >= limit:
            break
    return rows
