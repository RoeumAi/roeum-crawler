"""저장 경로를 운영 DB 대신 메모리에 받는 가짜 DB.

행정규칙 과거 버전 넣기(`scripts/adrule/history_import.py`)가 일일 수집과 같은 저장 함수를 그대로 돌린 뒤, 온전히 읽은
판본만 골라 `adrule` 에 넣는 데 쓴다. 저장 경로가 쓰는 연산만 있고, 모르는 조건·갱신 연산은 조용히 틀리지 않게 오류다.
"""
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


class MemoryCollection:
    def __init__(self):
        self.docs: list[dict] = []

    def create_index(self, *args, **kwargs) -> None:
        pass

    def find(self, flt=None, projection=None) -> list[dict]:
        return [d for d in self.docs if _matches(d, flt or {})]

    def find_one(self, flt=None, projection=None):
        return next(iter(self.find(flt)), None)

    def delete_many(self, flt: dict) -> None:
        self.docs = [d for d in self.docs if not _matches(d, flt)]

    def replace_one(self, flt: dict, doc: dict) -> None:
        found = self.find_one(flt)
        if found is not None:
            self.docs[self.docs.index(found)] = doc

    def distinct(self, field: str, flt=None) -> list:
        return sorted({_get(d, field) for d in self.find(flt)}, key=str)

    def insert_one(self, doc: dict) -> None:
        doc.setdefault("_id", ObjectId())  # pymongo 처럼 넘긴 문서에 _id 를 채운다
        self.docs.append(doc)

    def insert_many(self, docs, ordered=True) -> None:
        for doc in docs:
            self.insert_one(doc)

    def update_one(self, flt: dict, update: dict) -> None:
        found = self.find_one(flt)
        if found is not None:
            _apply(found, update)

    def update_many(self, flt: dict, update: dict) -> None:
        for doc in self.find(flt):
            _apply(doc, update)


class MemoryDB:
    def __init__(self):
        self._collections: dict[str, MemoryCollection] = {}

    def __getitem__(self, name: str) -> MemoryCollection:
        return self._collections.setdefault(name, MemoryCollection())
