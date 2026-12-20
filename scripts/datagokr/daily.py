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
from scripts.datagokr import client, state, store, sync

logger = logging.getLogger(__name__)

FINISH_MARGIN_SECONDS = 30  # 정리·결과 쓰기 몫
MIN_SLICE_SECONDS = client.PAGE_WORST_SECONDS + sync.PROCESS_MARGIN_SECONDS  # 280: 이보다 적은 몫은 쪽 하나도 못 받는다
MIN_STAGE_SECONDS = MIN_SLICE_SECONDS + FINISH_MARGIN_SECONDS  # run_daily.sh 가 이 단계를 시작하는 최소 남은 시간
DATASETS = ("review", "rulings", "disease")
CRASHED = {"saved": 0, "failed": 1, "warnings": 0, "failed_targets": ["datagokr:run"], "datasets": {}}


def run_dataset(db, dataset: str, config, deadline: float, *, fetch=client.fetch_page,
                save=store.save_document) -> dict:
    collection = db[store.COLLECTION[dataset]]
    query = {"metadata.source_id": store.SOURCE_ID[dataset]} if dataset == "rulings" else {}
    previous = store.previous_total(collection, query)
    if not previous:
        return {"status": "not_loaded"}
    if sync.time_short(deadline - sync.PROCESS_MARGIN_SECONDS, time.monotonic):  # 받아도 처리할 시간이 없으면 부르지 않는다
        return {"status": "paused", "paused": True}
    options = dict(apply=True, limit=config.daily_max_new, deadline=deadline, fetch=fetch, save=save,
                   resume=True, margin=sync.PROCESS_MARGIN_SECONDS)
    if dataset == "rulings":
        return {"status": "synced", **sync.sync_rulings(db, config, **options)}
    cursor = state.load(db, dataset)
    try:
        total, _ = sync.bounded(fetch, deadline)(dataset, 1, 1)
    except client.OutOfTime:
        return {"status": "paused", "paused": True}
    sync.check_total(total, previous)
    # 바퀴가 시작됐거나(1쪽 저장 실패 포함) 받은 수 불일치로 다시 시작해야 하면 totalCount 가 같아도 받는다
    if total == previous and not cursor["cycle_started_at"] and not cursor["restart_pending"]:
        return {"status": "unchanged", "total": total}
    return {"status": "synced", **sync.sync_simple(db, dataset, config, **options)}


def effective_budget(config, budget=None) -> int:
    """기한(초). run_daily.sh 가 넘긴 남은 시간에서 마무리 여유를 빼고 설정값과 견주어 작은 쪽."""
    if budget is None:
        return config.daily_time_budget_seconds
    return max(0, min(int(budget) - FINISH_MARGIN_SECONDS, config.daily_time_budget_seconds))

def rotated(active: list, moment=None) -> list:
    """날짜(KST)로 시작 자료를 돌려 매일 다른 자료가 먼저 기한을 쓴다."""
    if not active:
        return active
    shift = (moment or state.now()).toordinal() % len(active)
    return active[shift:] + active[:shift]

def run(db, config, *, fetch=client.fetch_page, save=store.save_document, budget=None) -> dict:
    start = time.monotonic()
    end = start + effective_budget(config, budget)
    out = {"saved": 0, "failed": 0, "warnings": 0, "failed_targets": [], "datasets": {}}
    active = []
    for dataset in DATASETS:
        if not getattr(config, dataset):
            continue
        query = {"metadata.source_id": store.SOURCE_ID[dataset]} if dataset == "rulings" else {}
        try:
            loaded = bool(store.previous_total(db[store.COLLECTION[dataset]], query))
        except Exception:  # noqa: BLE001 - 아래 run_dataset 이 같은 실패를 보고한다
            loaded = True
        if loaded:
            active.append(dataset)
        else:
            out["datasets"][dataset] = {"status": "not_loaded"}
    order = rotated(active)
    for index, dataset in enumerate(order):
        remaining = end - time.monotonic()
        share = remaining / (len(order) - index)  # 남은 몫은 다음 자료가 이어받는다
        if share < MIN_SLICE_SECONDS:
            # 몫이 쪽 하나도 못 받을 만큼 작다: 이번엔 건너뛰고 남은 시간은 다음 자료가 받는다(순서는 날마다 돈다)
            result = {"status": "skipped_share"}
        else:
            try:
                result = run_dataset(db, dataset, config, time.monotonic() + share, fetch=fetch, save=save)
            except Exception as exc:  # noqa: BLE001 - 자료 하나의 실패는 남기고 다음으로
                logger.warning("%s 증분 실패: %s", dataset, exc)
                result = {"status": "failed", "failed": 1}
                partial = getattr(exc, "partial", None)
                if partial:  # 받은 쪽은 저장했다(판결문 중간 쪽 실패)
                    result["saved"] = partial.get("saved", 0)
        out["datasets"][dataset] = result
        out["saved"] += result.get("saved", 0)
        if result.get("failed"):
            out["failed"] += result["failed"]
            out["failed_targets"].append(f"datagokr:{dataset}")
        try:
            if state.stalled(state.load(db, dataset)):
                result["stalled"] = True
                logger.warning("%s: 한 바퀴가 %d일 넘게 끝나지 않음", dataset, state.STALL_DAYS)
        except Exception as exc:  # noqa: BLE001
            logger.warning("%s 상태 확인 실패: %s", dataset, type(exc).__name__)
        out["warnings"] += bool(result.get("stalled")) + bool(result.get("seen_large")) + bool(result.get("cycle_mismatch"))
    return out

def _write(path: str, result: dict) -> None:
    if path:
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False)


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", default="")
    parser.add_argument("--min-seconds", action="store_true", help="이 단계를 시작하는 최소 남은 시간(초)만 출력")
    parser.add_argument("--budget", type=int, default=None, help="이 단계에 남은 초(run_daily.sh 가 넘김)")
    args = parser.parse_args(argv)
    if args.min_seconds:
        print(MIN_STAGE_SECONDS)
        return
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
