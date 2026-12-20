"""법령 과거 시행본(행위시법)을 `law` 옛 판본 행으로 만드는 순수 함수(#69).

네트워크·DB 없이 법제처 Open API 응답(`target=eflaw` 목록·상세)을 `law` 행 모양으로 바꾼다. 호출·저장은
`scripts/migrations/law_history_backfill.py`(`manual.py import:law-history`)가 맡는다. 설계: `docs/law-history-backfill.md`.

행 규칙(일일 수집이 저장하는 `law` 조 단위 행과 같은 칸):
- doc_id = `<MST>-<시행일 YYYYMMDD>` (`version_doc_id` 규칙). 같은 MST 가 시행일을 나눠 갖는 경우도 키가 겹치지 않는다.
- chunk_id = `law:<doc_id>:article:<조번호>`, 별표는 `별표N`. 조번호는 '5', 가지 조는 '5.2'.
- metadata.is_active=false, is_upcoming=false, history=true. 임베딩 칸(`embedding`·`is_searchable`)은 쓰지 않는다.
- content_hash·source_version_id·metadata.updated_at 을 반드시 채운다(임베딩 작업이 변경을 알아보는 칸).
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Tuple

from scripts.core import provenance as prov
from scripts.core.database.source_versioning import enrich_source_document
from scripts.core.identifiers import article_chunk_id
from scripts.core.failure_class import is_empty, outcome
from scripts.core.law_meta import iso_day, read_document_meta
from scripts.core.annex_units import raw_units, unreadable_items
from scripts.core.lawgokr_annex import law_annexes, unreadable_annexes
from scripts.core.relations.keys import normalize_name
from scripts.law.logic.version_doc_id import version_doc_id

logger = logging.getLogger(__name__)

SOURCE_ID = "lawgokr-eflaw-history"
SOURCE_NAME = "국가법령정보센터 (법령 연혁)"
LICENSE_NOTE = "저작권법 제7조 비보호 저작물(법령). 국가법령정보 공동활용 Open API 이용(OC 신청)"
DETAIL_URL = "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq={mst}&efYd={ef}"
DEPT_CODE = "1492000"
DEFAULT_SINCE_YEAR = 2015

# 1단계 핵심 18건: 법률 6개와 각 시행령·시행규칙
BASE_LAWS = ("근로기준법", "최저임금법", "근로자퇴직급여 보장법", "남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률",
             "고용보험법", "산업안전보건법")
CORE_LAW_NAMES = tuple(name for base in BASE_LAWS for name in (base, f"{base} 시행령", f"{base} 시행규칙"))

@dataclass(frozen=True)
class Version:
    """한 시행본(MST + 시행일)."""
    law_id: str
    name: str
    mst: str
    ef_ymd: str                      # 20240701
    promulgation_date: Optional[str]  # 2024-06-25
    promulgation_number: Optional[str]
    revision_kind: Optional[str]

    @property
    def effective(self) -> str:
        return f"{self.ef_ymd[:4]}-{self.ef_ymd[4:6]}-{self.ef_ymd[6:]}"

    @property
    def doc_id(self) -> str:
        return version_doc_id(self.mst, self.ef_ymd)

    @property
    def source_url(self) -> str:
        return DETAIL_URL.format(mst=self.mst, ef=self.ef_ymd)


def pick_law_id(rows: Iterable[dict], name: str) -> Optional[str]:
    """이름이 정확히 같은 법령의 법령ID(목록 행들에서). 같은 이름이 여럿이면 None(사람이 정한다)."""
    ids = {str(r.get("법령ID") or "") for r in rows if normalize_name(str(r.get("법령명한글") or "")) == normalize_name(name)}
    ids.discard("")
    return ids.pop() if len(ids) == 1 else None


def _promulgation_key(row: dict) -> Tuple[str, int, int]:
    number = str(row.get("공포번호") or "")
    mst = str(row.get("법령일련번호") or "")
    return (str(row.get("공포일자") or ""), int(number) if number.isdigit() else 0, int(mst) if mst.isdigit() else 0)


def plan_versions(rows: Iterable[dict], law_id: str, since_year: int = DEFAULT_SINCE_YEAR) -> Tuple[List[Version], dict]:
    """연혁 목록(`nw=1`) → 넣을 시행본(시행일 오름차순)과 센 값.

    - 기준일(since_year 의 1월 1일) 이전 시행본은 뺀다. 다만 기준일에 시행 중이던 판본(기준일 이전 중 가장 늦은 시행일 하나)은
      남긴다. 기준일 당일에 시행되는 판본이 있거나 현행·시행예정 행이 기준일 이전·당일에 시행되면 기준일 시행본은 이미 정해졌으므로
      기준일 이전 연혁 행은 모두 뺀다. 못 읽는 기준일 이전 행이 기준일 시행본 후보가 될 수 있으면 `unreadable_rows` 로 센다(계획 실패).
    - 같은 (법령ID, 시행일)에 공포본이 둘 이상이면 나중에 공포된 것 하나만 둔다. 먼저 공포된 것은 그 시행일에 이미 개정된 글이라
      시행된 적이 없다(AI 시점 조회 키 `(law_id, 조번호, 시행일)` 이 겹치지 않게 하는 규칙이기도 하다).
    - 같은 MST 가 시행일을 나눠 가지면 시행일마다 한 시행본이다(조항별 분할 시행).
    """
    stats = {"listed": 0, "before_since": 0, "same_day_superseded": 0, "not_history": 0, "unreadable_rows": 0}
    best: Dict[str, dict] = {}
    since_ymd = f"{since_year:04d}0101"
    current_covers = False          # 현행·시행예정 행이 기준일 이전·당일에 시행돼 기준일 시행본이 연혁 밖에 있다
    pre_unreadable: List[int] = []  # 기준일 이전 연도인데 시행일·일련번호를 못 읽은 행의 연도
    for row in rows:
        if str(row.get("법령ID") or "") != str(law_id):
            continue
        stats["listed"] += 1
        ef = str(row.get("시행일자") or "")
        mst = str(row.get("법령일련번호") or "")
        if row.get("현행연혁코드") not in (None, "", "연혁"):
            stats["not_history"] += 1   # 현행·시행예정은 일일 수집이 맡는다
            if re.fullmatch(r"\d{8}", ef) and ef <= since_ymd:
                current_covers = True
            continue
        if ef[:4].isdigit() and int(ef[:4]) < since_year and not (re.fullmatch(r"\d{8}", ef) and mst):
            pre_unreadable.append(int(ef[:4]))   # 기준일 시행본 후보인지는 아래에서 정한다
            continue
        # 어차피 빠질 행(현행·시행예정·기준 연도 이전)은 위에서 거른 뒤에 센다. 남은 연혁 행을 못 읽으면 그 시행본이 빠진다
        if not re.fullmatch(r"\d{8}", ef) or not mst:
            stats["unreadable_rows"] += 1
            continue
        kept = best.get(ef)
        if kept is None:
            best[ef] = row
        elif _promulgation_key(row) > _promulgation_key(kept):
            best[ef] = row
            stats["same_day_superseded"] += 1
        else:
            stats["same_day_superseded"] += 1
    before = sorted(ef for ef in best if ef < since_ymd)
    covered = current_covers or since_ymd in best   # 기준일 시행본이 이미 정해져 앞 판본은 모두 뺀다
    keep_in_force = before[-1] if before and not covered else None
    for ef in before:
        if ef != keep_in_force:
            del best[ef]
            stats["before_since"] += 1
    threshold = int(before[-1][:4]) if before else None
    for year in pre_unreadable:
        # 못 읽은 행이 기준일 시행본(기준일 이전 중 가장 늦은 시행일)일 수 있으면 계획을 실패시킨다
        if covered or (threshold is not None and year < threshold):
            stats["before_since"] += 1
        else:
            stats["unreadable_rows"] += 1
    versions = [Version(law_id=str(law_id), name=str(r.get("법령명한글") or "").strip(), mst=str(r["법령일련번호"]),
                        ef_ymd=ef, promulgation_date=iso_day(r.get("공포일자")),
                        promulgation_number=str(r.get("공포번호") or "").lstrip("0") or None,
                        revision_kind=str(r.get("제개정구분명") or "").strip() or None)
                for ef, r in sorted(best.items())]
    return versions, stats


# ---------------------------------------------------------------------------
# 상세 응답 → 조문 행
# ---------------------------------------------------------------------------

def _as_list(value: Any) -> list:
    if is_empty(value):
        return []
    return value if isinstance(value, list) else [value]


_CONTENT_KEYS = (("항", "항내용", "항번호"), ("호", "호내용", "호번호"), ("목", "목내용", "목번호"))


def _walk(node: dict, level: int = 0) -> List[str]:
    """항 → 호 → 목을 위에서 아래로 한 줄씩 편다(각 줄의 번호 표기는 응답의 '…내용'에 이미 들어 있다).

    응답이 단계를 건너뛰어 항 없이 호를 바로 달기도 해서, 이 단계에 칸이 없으면 다음 단계를 본다."""
    for current in range(level, len(_CONTENT_KEYS)):
        key, text_key, number_key = _CONTENT_KEYS[current]
        items = [i for i in _as_list(node.get(key)) if isinstance(i, dict)]
        if not items:
            continue
        lines: List[str] = []
        for item in items:
            text = item.get(text_key)
            if isinstance(text, list):
                text = "\n".join(str(t) for t in text)
            text = str(text or "").strip() or str(item.get(number_key) or "").strip()
            if text:
                lines.append(text)
            lines.extend(_walk(item, current + 1))
        return lines
    return []


def _unreadable_nodes(node: dict, level: int = 0) -> int:
    """_walk 가 dict 가 아니라 건너뛰는 항·호·목 원소 수."""
    for current in range(level, len(_CONTENT_KEYS)):
        items = _as_list(node.get(_CONTENT_KEYS[current][0]))
        if not items:
            continue
        readable = [i for i in items if isinstance(i, dict)]
        deeper = sum(_unreadable_nodes(i, current + 1) for i in readable)
        if readable:
            return len(items) - len(readable) + deeper
        return len(items) + _unreadable_nodes(node, current + 1)
    return 0


def version_unreadable(record: Optional[dict]) -> Tuple[List[str], int]:
    """이 시행본에서 읽지 못해 조문·별표 행이 빠지거나 줄어드는 것의 (설명 목록, 못 읽은 원소 수).

    원소 수는 행이 몇 개 빠질 수 있는지의 상한이다(비객체 `조문단위`·못 읽은 `별표단위`만 센다. 조문 안 항·호·목 깨짐은 설명에만 남는다)(저장된 행 수와 견주는 데 쓴다). 칸 하나를 통째로 못 읽으면 1로 센다."""
    law = (record or {}).get("법령")
    block = law.get("조문") if isinstance(law, dict) else None
    if not is_empty(block) and not isinstance(block, dict):
        return ["조문 칸을 읽을 수 없음"], 1
    units = _as_list((block or {}).get("조문단위"))
    skipped_units = sum(1 for u in units if not isinstance(u, dict))  # 행이 될 뻔한 원소: 행 상한에 넣는다
    nested = sum(_unreadable_nodes(u) for u in units if isinstance(u, dict))  # 이미 저장된 조문 안 항·호·목: 행을 만들지 않으므로 상한에 넣지 않는다
    count = skipped_units
    problems = [f"조문·항·호·목 중 읽을 수 없는 원소 {skipped_units + nested}개"] if skipped_units or nested else []
    # 연혁은 별표 파일을 받지 않고 응답 글만 쓰므로 별표의 파일 링크 값은 보지 않는다
    annex_problems = unreadable_annexes("law", record, links=False)
    units_broken = unreadable_items(raw_units(law)) if isinstance(law, dict) else 0
    return problems + annex_problems, count + max(units_broken, 1 if annex_problems else 0)


def unreadable_version_parts(record: Optional[dict]) -> List[str]:
    return version_unreadable(record)[0]


def article_units(record: Optional[dict]) -> List[dict]:
    law = (record or {}).get("법령")
    units = ((law or {}).get("조문") or {}).get("조문단위") if isinstance(law, dict) else None
    return [u for u in _as_list(units) if isinstance(u, dict)]


def parse_articles(record: Optional[dict]) -> Tuple[List[dict], dict]:
    """상세 응답의 조문 → [{article_number, article_number_numeric, article_title, content}].

    일일 수집(split_articles_by_number)과 같은 규칙: 제목 있는 '조문'만 행이 된다(장·절 제목 '전문'과 제목 없는 삭제 조는 뺀다).
    같은 조번호가 다시 나오면 앞의 것만 둔다.
    """
    articles: List[dict] = []
    stats = {"chapter_titles": 0, "untitled": 0, "duplicate_numbers": 0}
    seen = set()
    for unit in article_units(record):
        if unit.get("조문여부") != "조문":
            stats["chapter_titles"] += 1
            continue
        number = str(unit.get("조문번호") or "").strip()
        branch = str(unit.get("조문가지번호") or "").strip()
        title = str(unit.get("조문제목") or "").strip()
        if not number.isdigit() or not title:
            stats["untitled"] += 1
            continue
        key = f"{int(number)}.{int(branch)}" if branch.isdigit() and int(branch) else str(int(number))
        if key in seen:
            stats["duplicate_numbers"] += 1
            continue
        seen.add(key)
        head = re.sub(r"\s+", " ", str(unit.get("조문내용") or "")).strip()
        lines = [head] + _walk(unit)
        label = f"제{int(number)}조의{int(branch)}" if "." in key else f"제{int(number)}조"
        articles.append({"article_number": key, "article_number_numeric": float(key),
                         "article_title": f"{label}({title})",
                         "content": "\n".join(line for line in lines if line)})
    return articles, stats


def parse_annexes(record: Optional[dict]) -> Tuple[List[dict], dict]:
    """상세 응답의 별표 → [{article_number, article_title, content}]. 응답의 `별표내용` 글만 쓴다(PDF 추출 없음, 설계 P1-3).

    글이 없는 별표(파일만 있음)는 넣지 않고 센다. 별지 서식은 빈 양식이라 넣지 않는다(일일 수집과 같다).
    """
    annexes, stats = [], {"annex_without_text": 0}
    for annex in law_annexes(record):
        text = annex.layout.strip()
        if not text:
            stats["annex_without_text"] += 1
            continue
        annexes.append({"article_number": annex.article_number, "article_number_numeric": None,
                        "article_title": annex.title, "content": text})
    return annexes, stats


def sub_title(record: Optional[dict], version: Version) -> str:
    """부제(공포 표기). 예: '대통령령 제28711호, 2018. 3. 20., 일부개정'. 읽을 수 없는 칸은 뺀다."""
    basic = (((record or {}).get("법령") or {}).get("기본정보")) or {}
    kind = basic.get("법종구분")
    kind = str(kind.get("content") if isinstance(kind, dict) else kind or "").strip()
    if kind == "부령":
        ministry = basic.get("소관부처")
        ministry = str(ministry.get("content") if isinstance(ministry, dict) else ministry or "").strip()
        kind = f"{ministry}령" if ministry else kind
    parts = []
    if version.promulgation_number:
        parts.append(f"{kind} 제{version.promulgation_number}호".strip())
    if version.promulgation_date:
        y, m, d = version.promulgation_date.split("-")
        parts.append(f"{y}. {int(m)}. {int(d)}.")
    if version.revision_kind:
        parts.append(version.revision_kind)
    return ", ".join(parts)


def build_rows(record: dict, version: Version, *, now: Optional[datetime] = None, doc_meta: bool = True,
               effective_to: Optional[str] = None, superseded_by: Optional[str] = None,
               run_id: Optional[str] = None) -> Tuple[List[dict], dict]:
    """한 시행본의 `law` 행 목록(조문 → 별표 순)과 센 값. `_id`·`version`·`previous_version_id` 는 사슬을 이을 때 붙인다."""
    now = now or datetime.now()
    articles, stats = parse_articles(record)
    if not isinstance((record or {}).get("법령"), dict):  # no_body(C): 읽을 본체가 없어 이 시행본은 넣지 않고 건수만 센다
        stats["no_body"] = 1
        return [], stats
    annexes, annex_stats = parse_annexes(record)
    stats.update(annex_stats)
    unreadable, unreadable_count = version_unreadable(record)
    if unreadable:
        stats["unreadable"], stats["unreadable_count"] = unreadable, unreadable_count
    entries = articles + annexes
    if not entries:
        return [], stats

    basic = (((record or {}).get("법령") or {}).get("기본정보")) or {}
    law_id = str(basic.get("법령ID") or version.law_id)
    ministry = basic.get("소관부처")
    ministry_name = str(ministry.get("content") if isinstance(ministry, dict) else ministry or "").strip() or "고용노동부"
    title = str(basic.get("법령명_한글") or version.name).strip()
    subtitle = sub_title(record, version)
    source = prov.provenance(source_id=SOURCE_ID, source_name=SOURCE_NAME, source_url=version.source_url,
                             method=prov.OPENAPI, query=f"eflaw:MST={version.mst}&efYd={version.ef_ymd}", now=now)
    source["license_note"] = LICENSE_NOTE
    meta_extra: Dict[str, Any] = {}
    if doc_meta:
        # 메타 칸의 알 수 없는 모양·해석 예외는 다시 받아도 같다(C): 경고와 건수만 남기고 읽은 칸은 넣는다. 서식 목록·조문 단위·링크(A)는
        # 판본의 대표 행에 들어갈 칸이 빠지는 것이라 계획의 실패로 남겨 --apply 를 막는다(stats["meta_unreadable"]).
        meta_extra, found = read_document_meta(record)
        shapes = [f.detail for f in found if outcome(f.reason) == "warn"]
        if shapes:
            logger.warning("문서 단위 칸 경고(C): doc_id=%s: %s", version.doc_id, "; ".join(shapes))
            stats["doc_meta_warned"] = 1
        failed_meta = [f.detail for f in found if outcome(f.reason) == "fail" and f.detail not in unreadable]
        if failed_meta:
            stats["meta_unreadable"] = failed_meta

    rows = []
    for idx, entry in enumerate(entries, 1):
        metadata = {
            **source,
            "effective": version.effective, "created_at": now.strftime("%Y-%m-%d"), "updated_at": now.isoformat(),
            "is_active": False, "is_upcoming": False, "history": True,
            "law_id": law_id, "dept_name": ministry_name, "dept_code": DEPT_CODE,
            "article_index": idx, "total_articles": len(entries),
        }
        for key, value in (("promulgation_date", version.promulgation_date),
                           ("promulgation_number", version.promulgation_number),
                           ("revision_kind", version.revision_kind),
                           ("effective_to", effective_to), ("superseded_by", superseded_by),
                           ("history_run_id", run_id)):
            if value:
                metadata[key] = value
        if entry["article_number"].startswith("별표"):
            metadata.update({"is_annex": True, "annex_source": "lawgokr-eflaw-text"})
        if idx == 1 and meta_extra:
            metadata.update(meta_extra)
        row = {
            "chunk_id": article_chunk_id("law", version.doc_id, entry["article_number"]),
            "doc_id": version.doc_id, "doc_type": "법령",
            "article_number": entry["article_number"], "article_number_numeric": entry["article_number_numeric"],
            "article_title": entry["article_title"], "title": title, "sub_title": subtitle,
            "content": entry["content"], "metadata": metadata,
        }
        rows.append(enrich_source_document(row, "law"))
    stats["rows"], stats["article_rows"], stats["annex_rows"] = len(rows), len(articles), len(annexes)
    return rows, stats


def link_chain(rows: List[dict], previous_ids: Dict[str, Any], ids: Optional[Dict[str, Any]] = None,
               new_id=None) -> None:
    """같은 조문(조번호)의 앞 시행본 행을 `previous_version_id` 로 잇고 `version` 을 매긴다.

    previous_ids: 조번호 → 앞 시행본 행의 `_id`(이 함수가 이번 시행본 행의 `_id` 로 갱신한다).
    ids: chunk_id → 이미 저장된 행의 `_id`(다시 실행할 때 같은 `_id` 를 쓴다). version 은 이 법령 연혁 안의 순서(1부터)다.
    """
    from bson import ObjectId
    new_id = new_id or ObjectId
    for row in rows:
        row["_id"] = (ids or {}).get(row["chunk_id"]) or new_id()
        previous = previous_ids.get(row["article_number"])
        meta = row["metadata"]
        meta["version"] = meta["current_version"] = (previous["version"] + 1) if previous else 1
        meta["previous_version_id"] = previous["_id"] if previous else None
        previous_ids[row["article_number"]] = {"_id": row["_id"], "version": meta["version"]}


def effective_to_of(next_effective: Optional[str]) -> Optional[str]:
    """다음 시행본 시행일 전날(없으면 None)."""
    if not next_effective:
        return None
    return (date.fromisoformat(next_effective) - timedelta(days=1)).isoformat()
