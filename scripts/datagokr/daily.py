"""일일 실행의 산재 3종 증분 단계. `run_daily.sh` 가 수집 뒤에 부른다.

초기 적재(수동)가 끝난 자료만 돈다. 판결문은 매일 전체를 받아 비교하고, 판정서·심사결정서는 totalCount 가 바뀌었을 때만 받는다.
어떤 실패도 다른 수집을 막지 않는다. 결과는 --out JSON 으로 남겨 일일 요약·BATCH_RESULT 가 읽는다.
"""
import argparse
import json
import logging
import time

from dotenv import load_dotenv

from scripts.core.config import load_datagokr_config
from scripts.datagokr import client, store, sync

logger = logging.getLogger(__name__)

FINISH_MARGIN_SECONDS = 30  # 정리·결과 쓰기 몫
CRASHED = {"saved": 0, "failed": 1, "failed_targets": ["datagokr:run"], "datasets": {}}


def run_dataset(db, dataset: str, config, deadline: float, *, fetch=client.fetch_page,
                save=store.save_document) -> dict:
    collection = db[store.COLLECTION[dataset]]
    query = {"metadata.source_id": store.SOURCE_ID[dataset]} if dataset == "rulings" else {}
    previous = store.previous_total(collection, query)
    if not previous:
        return {"status": "not_loaded"}
    if sync.time_short(deadline, time.monotonic):
        return {"status": "paused", "paused": True}
    options = dict(apply=True, limit=config.daily_max_new, deadline=deadline, fetch=fetch, save=save)
    if dataset == "rulings":
        return {"status": "synced", **sync.sync_rulings(db, config, **options)}
    total, _ = fetch(dataset, 1, 1)
    sync.check_total(total, previous)
    if total == previous:
        return {"status": "unchanged", "total": total}
    return {"status": "synced", **sync.sync_simple(db, dataset, config, **options)}


def effective_budget(config, budget=None) -> int:
    """기한(초). run_daily.sh 가 넘긴 남은 시간에서 마무리 여유를 빼고 설정값과 견주어 작은 쪽."""
    if budget is None:
        return config.daily_time_budget_seconds
    return max(0, min(int(budget) - FINISH_MARGIN_SECONDS, config.daily_time_budget_seconds))


def run(db, config, *, fetch=client.fetch_page, save=store.save_document, budget=None) -> dict:
    deadline = time.monotonic() + effective_budget(config, budget)
    out = {"saved": 0, "failed": 0, "failed_targets": [], "datasets": {}}
    for dataset in ("review", "rulings", "disease"):
        if not getattr(config, dataset):
            continue
        try:
            result = run_dataset(db, dataset, config, deadline, fetch=fetch, save=save)
        except Exception as exc:  # noqa: BLE001 - 자료 하나의 실패는 남기고 다음으로
            logger.warning("%s 증분 실패: %s", dataset, exc)
            result = {"status": "failed", "failed": 1}
        out["datasets"][dataset] = result
        out["saved"] += result.get("saved", 0)
        if result.get("failed"):
            out["failed"] += result["failed"]
            out["failed_targets"].append(f"datagokr:{dataset}")
    return out


def _write(path: str, result: dict) -> None:
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="")
    parser.add_argument("--budget", type=int, default=None, help="이 단계에 남은 초(run_daily.sh 가 넘김)")
    args = parser.parse_args(argv)
    load_dotenv()
    config = load_datagokr_config()
    if not config.enabled or not client.service_key():
        print("산재 자료 증분: 꺼짐" if not config.enabled else f"산재 자료 증분: {client.KEY_ENV} 없음(건너뜀)")
        return
    _write(args.out, CRASHED)  # 중간에 끊기면 실패로 남는다
    try:
        from scripts.core.database.mongo_client import get_mongo_db
        result = run(get_mongo_db(), config, budget=args.budget)
    except Exception as exc:  # noqa: BLE001
        logger.warning("산재 자료 증분 실패: %s", type(exc).__name__)
        result = CRASHED
    _write(args.out, result)
    print("산재 자료 증분:", json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
