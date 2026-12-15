"""같은 사건이 법제처 경로로 저장되면 data.go.kr 보충 문서를 끈다(지우지 않는다). 판례 수집기가 저장 뒤에 부른다."""
from datetime import datetime

from scripts.core.provenance import KST
from scripts.datagokr import records


def supersede_comwel(db, doc_id: str, sub_title: str) -> int:
    ids = [records.ruling_doc_id(court, number) for court, number in records.keys_from_subtitle(sub_title)]
    if not ids or str(doc_id).startswith("comwel-"):
        return 0
    return db["case"].update_many(
        {"doc_id": {"$in": ids}, "metadata.is_active": True},
        {"$set": {"metadata.is_active": False, "metadata.superseded_by": str(doc_id),
                  "metadata.deactivated_at": datetime.now(KST).isoformat(timespec="seconds")}}).modified_count
