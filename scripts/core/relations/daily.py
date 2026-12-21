"""일일 실행의 관계 동기화 단계. `run_daily.sh` 가 재계산 뒤에 부른다.

설정(`config.RELATION_SYNC.enabled`)이 꺼져 있으면 아무것도 하지 않는다. 어떤 실패도 일일 실행의 종료코드를 바꾸지 않는다
(수집 실패로 세지 않고 일일 요약 줄만 WARN 으로 만든다, 설계 8절). 결과는 `--out` JSON 으로 남겨 일일 요약이 읽는다.

판본(MST)이 같아도 법제처 연결 자료는 달라질 수 있어(2026-12-08 핵심 18건 위임 간선이 같은 날 3,331 → 3,437) 매번 다시
계산한다(`recheck`). 해시가 같으면 쓰지 않고, 간선은 3번의 검사 회차에 이어 빠질 때만 뺀다(보류는 이 일일 단계만, `sync_plan.decide_write`).
"""
import argparse
import json
import logging
import time

from scripts.core.config import RELATION_SYNC

logger = logging.getLogger(__name__)


def _with_penalty(result: dict, database) -> dict:
    """벌칙 단계. 실패해도 위임·체계도 결과와 일일 실행은 그대로이고, 요약 줄에 실패로만 드러난다."""
    try:
        from scripts.core.relations.penalty import run_penalty_sync
        found = run_penalty_sync(database, apply=True, scope=RELATION_SYNC.scope).as_dict()
    except Exception as exc:  # noqa: BLE001
        logger.warning("벌칙 단계 실패: %s", type(exc).__name__)
        found = {"updated": {}, "held": 0, "failed": 1, "failed_targets": ["relation:penalty"]}
    review = found.get("review_needed") or []
    if review:   # G2: 검수 전 글은 연결하지 않고 unparsed 로 저장했다 — 일일 요약이 WARN 으로 알린다
        logger.warning("벌칙 검수 전 글 %d건(연결하지 않음): %s", len(review), ", ".join(f"{r['law']} {r['unit']}" for r in review[:10]))
    return {**result, "review_needed": review, "updated": {**(result.get("updated") or {}), **(found.get("updated") or {})},
            "held": int(result.get("held") or 0) + int(found.get("held") or 0),
            "failed": int(result.get("failed") or 0) + int(found.get("failed") or 0),
            "failed_targets": [*(result.get("failed_targets") or []), *(found.get("failed_targets") or [])],
            "held_targets": [*(result.get("held_targets") or []), *(found.get("held_targets") or [])],
            "penalty": found}


def run(out_path: str = "") -> dict:
    if not RELATION_SYNC.enabled:
        return {}
    try:
        from scripts.core.database.mongo_client import get_mongo_db
        from scripts.core.lawgokr_maintenance import probe_maintenance
        from scripts.core.relations.sync import run_sync
        if RELATION_SYNC.scope != "core":  # 전체 범위는 체계도 이름 읽기만으로 시간 상한을 넘겨 매일 아무것도 못 한다
            logger.error("일일 관계 동기화는 scope=core 만 된다(설정: %s)", RELATION_SYNC.scope)
            raise ValueError("relation daily scope")
        summary = run_sync(get_mongo_db(), apply=True, scope=RELATION_SYNC.scope, recheck=True,
                           pause_seconds=RELATION_SYNC.pause_seconds, maintenance=probe_maintenance,
                           resume=True, hold_removals=True,
                           deadline=time.monotonic() + RELATION_SYNC.time_budget_seconds)
        result = summary.as_dict()
        if RELATION_SYNC.penalty:
            result = _with_penalty(result, get_mongo_db())
    except Exception as exc:  # noqa: BLE001 - 단계 전체 실패도 일일 실행을 막지 않는다
        logger.warning("관계 동기화 단계 실패: %s", type(exc).__name__)
        result = {"failed": 1, "failed_targets": ["relation:run"], "updated": {}, "held": 0, "skipped": {}}
    if out_path:
        with open(out_path, "w", encoding="utf-8") as handle:
            json.dump(result, handle, ensure_ascii=False)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default="")
    print("관계 동기화:", run(parser.parse_args().out) or "꺼짐")
