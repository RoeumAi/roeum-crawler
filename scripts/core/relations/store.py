"""`law_relation` 컬렉션 읽기·쓰기. 문서 하나를 `replace_one`(upsert)으로 통째로 바꿔 반쯤 쓴 상태가 없다."""
from typing import Dict, Iterable, List, Optional

from scripts.core.relations.doc import COLLECTION, INDEX_KEYS, INDEX_NAME
from scripts.core.relations.sync_plan import decide_write


class RelationStore:
    def __init__(self, db):
        self.collection = db[COLLECTION]

    def get(self, doc_id: str) -> Optional[dict]:
        return self.collection.find_one({"_id": doc_id})

    def write(self, doc: dict, *, apply: bool, force: bool = False) -> str:
        """"write" | "unchanged" | "held". apply 가 거짓이면 판정만 하고 쓰지 않는다."""
        verdict = decide_write(self.get(doc["_id"]), doc, force=force)
        if verdict == "write" and apply:
            self.collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        return verdict

    def stale_owners(self, live_owner_keys: Iterable[str], kinds=("delegation", "hierarchy")) -> List[str]:
        """주인(현행 법령)이 없어진 관계 문서 `_id` 목록. 일일 단계는 지우지 않고 `relation:prune` 만 쓴다."""
        live = set(live_owner_keys)
        return [d["_id"] for d in self.collection.find({"kind": {"$in": list(kinds)}}, {"owner.key": 1})
                if (d.get("owner") or {}).get("key") not in live]

    def delete(self, doc_ids: Iterable[str]) -> int:
        count = 0
        for doc_id in doc_ids:
            self.collection.delete_one({"_id": doc_id})
            count += 1
        return count

    def ensure_index(self) -> None:
        self.collection.create_index(INDEX_KEYS, name=INDEX_NAME)

    def existing_indexes(self) -> Dict:
        try:
            return dict(self.collection.index_information())
        except Exception:  # noqa: BLE001 - 컬렉션이 아직 없으면 비어 있다
            return {}
