"""저장 경로를 운영 DB 대신 메모리에 받는 가짜 DB.

행정규칙 과거 버전 넣기(`scripts/adrule/history_import.py`)가 일일 수집과 같은 저장 함수를 그대로 돌린 뒤, 온전히 읽은
판본만 골라 `adrule` 에 넣는 데 쓴다. 저장 경로가 쓰는 연산만 있고, 모르는 조건·갱신 연산은 조용히 틀리지 않게 오류다.
"""
import copy
from types import SimpleNamespace

from bson import ObjectId

def _eq(value, arg) -> bool:
    """Mongo 처럼 배열 칸은 배열 전체나 원소 하나가 같으면 맞다."""
    return value == arg or (isinstance(value, list) and arg in value)


_FILTER_OPS = {"$ne": lambda value, arg: not _eq(value, arg),
               "$in": lambda value, arg: any(_eq(value, a) for a in arg),
               "$nin": lambda value, arg: not any(_eq(value, a) for a in arg)}


def _get(doc: dict, path: str):
    for part in path.split("."):
        if isinstance(doc, list):
            raise NotImplementedError(f"메모리 DB 는 배열 안쪽 경로를 모른다: {path}")
        doc = doc.get(part) if isinstance(doc, dict) else None
    return doc


def _matches(doc: dict, flt: dict) -> bool:
    for key, cond in flt.items():
        value = _get(doc, key)
        if key.startswith("$"):
            raise NotImplementedError(f"메모리 DB 가 모르는 조건: {key}")
        if isinstance(cond, dict) and any(op.startswith("$") for op in cond):
            for op, arg in cond.items():
                if op not in _FILTER_OPS:
                    raise NotImplementedError(f"메모리 DB 가 모르는 조건: {op}")
                if not _FILTER_OPS[op](value, arg):
                    return False
        elif not _eq(value, cond):
            return False
    return True


def _apply(doc: dict, update: dict) -> None:
    for op, changes in update.items():
        if op not in ("$set", "$unset"):
            raise NotImplementedError(f"메모리 DB 가 모르는 갱신: {op}")
        for path, value in changes.items():
            *parents, leaf = path.split(".")
            node = doc
            for part in parents:
                node = node.setdefault(part, {})
            if op == "$set":
                node[leaf] = value
            else:
                node.pop(leaf, None)


class MemoryCursor(list):
    """find 결과. 저장 경로가 커서에 붙이는 sort·limit·max_time_ms 를 같은 뜻으로 받는다."""

    def sort(self, key_or_list, direction: int = 1):
        keys = [(key_or_list, direction)] if isinstance(key_or_list, str) else list(key_or_list)
        for key, order in reversed(keys):
            # 형이 섞인 칸은 Mongo 처럼 형끼리 묶는다(숫자와 문자열을 직접 견주지 않는다)
            list.sort(self, key=lambda d: (_get(d, key) is not None, type(_get(d, key)).__name__, _get(d, key)),
                      reverse=order < 0)
        return self

    def limit(self, count: int):
        return MemoryCursor(self[:count]) if count else self

    def max_time_ms(self, _milliseconds: int):
        return self


def _result(**values):
    """pymongo 결과 객체처럼 건수·_id 를 속성으로 준다."""
    return SimpleNamespace(**values)


class MemoryCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def create_index(self, *args, **kwargs) -> None:
        pass

    def _stored(self, flt=None) -> list:
        return [d for d in self.docs if _matches(d, flt or {})]

    def find(self, flt=None, projection=None) -> MemoryCursor:
        return MemoryCursor(copy.deepcopy(self._stored(flt)))  # pymongo 처럼 읽은 문서를 고쳐도 저장은 그대로다

    def find_one(self, flt=None, projection=None):
        return next(iter(self.find(flt)), None)

    def delete_many(self, flt: dict):
        before = len(self.docs)
        self.docs = [d for d in self.docs if not _matches(d, flt)]
        return _result(deleted_count=before - len(self.docs))

    def distinct(self, field: str, flt=None) -> list:
        return sorted({_get(d, field) for d in self.find(flt)}, key=str)

    def insert_one(self, doc: dict):
        doc.setdefault("_id", ObjectId())  # pymongo 처럼 넘긴 문서에 _id 를 채운다
        self.docs.append(copy.deepcopy(doc))
        return _result(inserted_id=doc["_id"])

    def insert_many(self, docs, ordered=True):
        return _result(inserted_ids=[self.insert_one(doc).inserted_id for doc in docs])

    def update_one(self, flt: dict, update: dict):
        found = next(iter(self._stored(flt)), None)
        if found is not None:
            _apply(found, copy.deepcopy(update))
        return _result(matched_count=int(found is not None), modified_count=int(found is not None), upserted_id=None)

    def update_many(self, flt: dict, update: dict):
        found = self._stored(flt)
        for doc in found:
            _apply(doc, copy.deepcopy(update))
        return _result(matched_count=len(found), modified_count=len(found), upserted_id=None)


class MemoryDB:
    def __init__(self):
        self._collections: dict[str, MemoryCollection] = {}

    def __getitem__(self, name: str) -> MemoryCollection:
        return self._collections.setdefault(name, MemoryCollection())
