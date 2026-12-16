"""법령 이름 → 법령ID 해석(설계 5-2). 법령 일련번호(MST)는 옛 값이 섞여 오므로 믿지 않고 이름으로만 찾는다.

이름 출처: 정식 이름, 제목 속 `( 약칭: … )`, 약칭 칸, 같은 법령ID의 다른 이름(옛 이름), 하위 법령은 "모법 + 시행령/시행규칙".
이름이 둘 이상의 법령ID에 걸리면 해석하지 않는다(None) — 잘못 짝짓는 것보다 `lawname:` 키로 남기는 편이 낫다.
"""
import hashlib
import re
from typing import Dict, Iterable, Optional, Set

from scripts.core.relations.keys import normalize_name

_ABBREVIATION = re.compile(r"\(\s*약칭\s*:\s*([^)]+?)\s*\)")
_SUFFIXES = ("시행령", "시행규칙")


def abbreviations_in(title: str) -> list:
    return [m.strip() for m in _ABBREVIATION.findall(title or "") if m.strip()]


def strip_abbreviation(title: str) -> str:
    return _ABBREVIATION.sub("", title or "").strip()


class NameResolver:
    def __init__(self):
        self._by_name: Dict[str, Set[str]] = {}
        self._canonical: Dict[str, str] = {}

    def add(self, name: str, law_id: str, *, canonical: bool = False) -> None:
        key = normalize_name(strip_abbreviation(name))
        if not key or not law_id:
            return
        self._by_name.setdefault(key, set()).add(str(law_id))
        if canonical:
            self._canonical[str(law_id)] = strip_abbreviation(name)

    def add_law(self, law_id: str, name: str, abbreviations: Iterable[str] = ()) -> None:
        """정식 이름(제목 괄호의 약칭 포함)과 약칭들을 한 법령ID로 묶는다."""
        self.add(name, law_id, canonical=True)
        for short in (*abbreviations_in(name), *abbreviations):
            self.add(short, law_id)

    def resolve(self, name: str) -> Optional[str]:
        """법령ID. 모르거나 둘 이상에 걸리면 None."""
        key = normalize_name(strip_abbreviation(name))
        ids = self._by_name.get(key)
        if ids and len(ids) == 1:
            return next(iter(ids))
        return None

    def names(self) -> Set[str]:
        """아는 이름(정규화한 정식 이름·약칭) 전부."""
        return set(self._by_name)

    def name_of(self, law_id: str) -> Optional[str]:
        return self._canonical.get(str(law_id))

    def child_law_id(self, parent_id: str, suffix: str) -> Optional[str]:
        """모법 + " 시행령"/" 시행규칙"의 법령ID."""
        parent = self.name_of(parent_id)
        if parent is None or suffix not in _SUFFIXES:
            return None
        return self.resolve(f"{parent} {suffix}")

    def version(self) -> str:
        """이름 집합의 해시(`resolver_version`). 추가 순서와 무관하다."""
        lines = sorted(f"{name}={','.join(sorted(ids))}" for name, ids in self._by_name.items())
        return hashlib.sha1("\n".join(lines).encode("utf-8")).hexdigest()[:16]
