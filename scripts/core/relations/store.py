"""`law_relation` 컬렉션 읽기·쓰기. 문서 하나를 `replace_one`(upsert)으로 통째로 바꿔 반쯤 쓴 상태가 없다."""
from typing import Dict, Iterable, List, Optional

from scripts.core.relations.doc import COLLECTION, INDEX_KEYS, INDEX_NAME
from scripts.core.relations.sync_plan import Decision, decide_write


class RelationStore:
    def __init__(self, db):
        self.collection = db[COLLECTION]

    def get(self, doc_id: str) -> Optional[dict]:
        return self.collection.find_one({"_id": doc_id})

    def write(self, doc: dict, existing: Optional[dict], *, apply: bool, force: bool = False) -> Decision:
        """`existing`(이미 읽은 저장 문서)과 견줘 판정하고 반영한다. apply 가 거짓이면 판정만 한다.

        새 문서를 쓰면 `held` 기록은 함께 사라진다. "pending" 은 간선이 달라졌으면 `merged` 를 쓰고, 같으면 간선·updated_at 은
        두고 `held` 만 갱신한다. 그 밖에 쓰지 않는 판정은 남은 `held` 를 지운다."""
        decision = decide_write(existing, doc, force=force)
        if not apply:
            return decision
        if decision.verdict in ("write", "removed"):
            self.collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        elif decision.verdict == "pending":
            changed = decision.merged["edges_hash"] != existing.get("edges_hash")
            kept = {**(decision.merged if changed else existing), "held": decision.held}
            if kept != existing:
                self.collection.replace_one({"_id": doc["_id"]}, kept)
        elif existing.get("held"):
            self.collection.replace_one({"_id": doc["_id"]}, {k: v for k, v in existing.items() if k != "held"})
        return decision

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
