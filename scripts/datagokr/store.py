"""data.go.kr 문서 저장 모양. 저장 자체는 판례·위원회 수집기와 같은 `save_section_chunks` 를 쓴다."""
from datetime import datetime

from scripts.core.database.section_chunks import save_section_chunks
from scripts.core.provenance import KST, search_exclusion_meta
from scripts.datagokr import records

SOURCE_ID = {"rulings": "data_go_kr_comwel", "disease": "data_go_kr_comwel_disease",
             "review": "data_go_kr_comwel_review"}
DATASET_ID = {"rulings": "15041878", "disease": "15110836", "review": "15110818"}
COLLECTION = {"rulings": "case", "disease": "comwel_disease_verdict", "review": "comwel_review_decision"}
SOURCE_NAME = {"rulings": "근로복지공단 산재 판결문 (공공데이터포털)",
               "disease": "근로복지공단 업무상질병 판정서 (공공데이터포털)",
               "review": "근로복지공단 산재 심사결정서 (공공데이터포털)"}
LICENSE_NOTE = {"rulings": "출처: 근로복지공단, 공공데이터포털. 공공누리 제1유형(출처표시)",
                "disease": "출처: 근로복지공단, 공공데이터포털. 이용허락범위 제한 없음",
                "review": "출처: 근로복지공단, 공공데이터포털. 이용허락범위 제한 없음"}


def source_url(dataset: str) -> str:
    return f"https://www.data.go.kr/data/{DATASET_ID[dataset]}/openapi.do"  # 건별 원문 주소가 없다


def base_meta(dataset: str) -> dict:
    return {"source_id": SOURCE_ID[dataset], "source_name": SOURCE_NAME[dataset],
            "source_dataset": DATASET_ID[dataset], "acquisition_method": "openapi",
            "acquisition_source": SOURCE_ID[dataset], "license_note": LICENSE_NOTE[dataset],
            "dept_name": "고용노동부"}


def build_document(dataset: str, item: dict, config, *, short: bool = False) -> dict:
    """API 항목 하나 → 저장할 문서(개인정보를 가린 뒤). `hash` 가 같으면 다시 쓰지 않는다."""
    number = records.clean_case_number(item.get("accnum", ""))
    body = records.mask_personal(item.get("noncontent", ""))
    title = records.mask_personal((item.get("title") or "").strip())
    kind_a, kind_b, kind_c = (str(item.get(k) or "").strip() for k in ("kinda", "kindb", "kindc"))
    meta = base_meta(dataset)
    if dataset == "rulings":
        court = (item.get("courtname") or "").strip()
        court_key, numbers = records.court_base(court), records.case_numbers(number)
        number_key = records.primary_number(numbers)
        doc_id = records.ruling_doc_id(court_key, number_key)
        sub_title = f"{court} {number}"
        title = title or "산업재해 사건"
        markers = records.RULING_MARKERS
        meta.update(effective=None, case_result=kind_a, case_type=kind_b, injury_type=kind_c,
                    case_key=f"{court_key}|{number_key}", public_hidden=short, **search_exclusion_meta(short))
    elif dataset == "disease":
        doc_id = number
        meta.update(industry=title, result=kind_a, occupation=kind_b, disease_type=kind_c,
                    case_year=number[4:8], public_hidden=not config.disease_public)
        title = f"{kind_c or '업무상질병'} 업무상질병 판정({kind_a})"
        sub_title = f"업무상질병판정위원회 {number}"
        markers = records.DISEASE_MARKERS
    else:
        doc_id = number
        meta.update(result=kind_a, claim_type=kind_b, issue=kind_c, case_year=number[:4], public_hidden=False)
        title = title or "산업재해보상보험 심사결정"
        sub_title = f"근로복지공단 심사결정 {number}"
        markers = records.REVIEW_MARKERS
    digest = records.source_hash(title, body, sub_title, kind_a, kind_b, kind_c, str(meta.get("public_hidden")))
    meta["source_hash"] = digest
    return {"doc_id": doc_id, "title": title, "sub_title": sub_title, "body": body,
            "chunks": records.split_sections(body, markers), "meta": meta, "hash": digest}


def save_document(dataset: str, document: dict) -> bool:
    now = datetime.now(KST).isoformat(timespec="seconds")
    if dataset != "rulings":
        from scripts.core.lawgokr_committee import ensure_indexes
        ensure_indexes(COLLECTION[dataset])
    if dataset == "rulings" and document["meta"]["public_hidden"]:
        # 더 짧게 바뀐 판결의 옛 조각이 새 조각을 쓰기 전이나 일부 실패 때 공개로 남지 않게 먼저 숨긴다.
        from scripts.core.database.mongo_client import get_mongo_db
        get_mongo_db()["case"].update_many({"doc_id": document["doc_id"]}, {"$set": {"metadata.public_hidden": True}})
    return save_section_chunks(
        COLLECTION[dataset], document["doc_id"], document["title"], document["sub_title"], source_url(dataset),
        document["chunks"], hash_skip=True, extra_chunk_meta=document["meta"],
        # 짧아서 숨겼던 판결이 길어지면 검색 제외 표시를 푼다(크롤러가 붙인 행만 지운다).
        clear_search_exclusion=dataset == "rulings" and not document["meta"]["public_hidden"],
        refresh_meta=document["meta"], insert_only_meta={"acquired_at": now})


def existing_hashes(collection, query: dict | None = None) -> dict:
    """{doc_id: (source_hash, 켜져 있는지, 일부만 저장됐는지)}."""
    found: dict = {}
    for row in collection.find(query or {}, {"doc_id": 1, "metadata.source_hash": 1, "metadata.is_active": 1,
                                             "metadata.save_incomplete": 1}):
        meta = row.get("metadata") or {}
        old_hash, active, incomplete = found.get(row["doc_id"], (None, False, False))
        if meta.get("is_active") is not False:
            old_hash, active = meta.get("source_hash"), True
            incomplete = incomplete or bool(meta.get("save_incomplete"))
        found[row["doc_id"]] = (old_hash, active, incomplete)
    return found


def previous_total(collection, query: dict | None = None) -> int:
    """마지막으로 끝까지 받은 실행의 totalCount. 초기 적재가 끝난 적이 없으면 0."""
    rows = collection.find({**(query or {}), "metadata.source_total": {"$exists": True}},
                           {"metadata.source_total": 1})
    return max((int(r["metadata"]["source_total"]) for r in rows), default=0)
