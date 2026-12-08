"""`law_relation` 컬렉션 읽기·쓰기. 문서 하나를 `replace_one`(upsert)으로 통째로 바꿔 반쯤 쓴 상태가 없다."""
from datetime import date, timedelta
from typing import Dict, Iterable, List, Optional

from scripts.core.relations.doc import COLLECTION, INDEX_KEYS, INDEX_NAME
from scripts.core.relations.sync_plan import Decision, decide_write, same_version


STATE_COLLECTION = "law_relation_state"  # 일일 단계가 어디까지 계산했는지(관계 문서와 섞지 않는다)
CURSOR_ID = "daily"


class RelationStore:
    def __init__(self, db):
        self.collection = db[COLLECTION]
        self.state = db[STATE_COLLECTION]

    def cursor(self) -> Optional[str]:
        """마지막으로 계산을 마친 주인의 법령ID."""
        return (self.state.find_one({"_id": CURSOR_ID}) or {}).get("last_owner")

    def save_cursor(self, law_id: str) -> None:
        self.state.replace_one({"_id": CURSOR_ID}, {"_id": CURSOR_ID, "last_owner": law_id}, upsert=True)

    def get(self, doc_id: str) -> Optional[dict]:
        return self.collection.find_one({"_id": doc_id})

    def write(self, doc: dict, existing: Optional[dict], *, apply: bool, hold_removals: bool,
              force: bool = False) -> Decision:
        """`existing`(이미 읽은 저장 문서)과 견줘 판정하고 반영한다. apply 가 거짓이면 판정만 한다.

        새 문서를 쓰면 `held` 기록은 함께 사라진다. "pending" 은 간선이나 판본이 달라졌으면 `merged` 를 쓰고, 같으면 간선·updated_at 은
        두고 `held` 만 갱신한다. "unchanged" 는 남은 `held` 를 지우고, "held"(급감)는 아무것도 건드리지 않는다."""
        decision = decide_write(existing, doc, force=force, hold_removals=hold_removals)
        if not apply:
            return decision
        if decision.verdict in ("write", "removed"):
            self.collection.replace_one({"_id": doc["_id"]}, doc, upsert=True)
        elif decision.verdict == "pending":
            changed = (decision.merged["edges_hash"] != existing.get("edges_hash")
                       or not same_version(existing, decision.merged))
            kept = {**(decision.merged if changed else existing), "held": decision.held}
            if kept != existing:
                self.collection.replace_one({"_id": doc["_id"]}, kept)
        elif decision.verdict == "unchanged" and existing.get("held"):
            self.collection.replace_one({"_id": doc["_id"]}, {k: v for k, v in existing.items() if k != "held"})
        return decision

    def keep_streak(self, existing: Optional[dict], today: str) -> None:
        """계산하지 못한 날은 거른 날로 치지 않는다: 어제까지 이어진 삭제 확인은 횟수를 둔 채 날짜만 오늘로 옮긴다."""
        held = (existing or {}).get("held")
        if held and held.get("last") == (date.fromisoformat(today) - timedelta(days=1)).isoformat():
            self.collection.replace_one({"_id": existing["_id"]}, {**existing, "held": {**held, "last": today}})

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
