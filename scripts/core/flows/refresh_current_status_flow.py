"""
law/adrule의 '현재 시행 버전' 매일 재계산 (run_daily.sh 가 크롤링 뒤 실행).

lawService.do로 얻은 안정 ID(law_id/adrule_id)를 기준으로 그룹핑하여,
시행예정이던 버전이 오늘 날짜로 현행이 되면 승격시키고 구 버전을 비활성화한다.
크롤러(law/adrule scraper.py)는 더 이상 이 승격/비활성화를 직접 하지 않는다.
"""

import os
import sys
from datetime import date, datetime
from typing import Dict, List, Optional

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.utils.logger_config import get_logger
from scripts.core.database.change_detector import ArticleDiffBuilder
from scripts.core.database.refresh_promotion import (
    group_active_documents_by_stable_id,
    plan_group_transitions,
)
from scripts.core.database.upcoming_diff_sync import (
    DIFF_FIELDS, DISPLAY_ROWS, sync_collection_upcoming_diffs,
)

logger = get_logger(__name__, scraper_type='refresh_current_status')


def apply_promotion(collection, group_id: str, plan: Dict) -> None:
    """plan_group_transitions()의 결정을 실제 MongoDB에 반영한다."""
    compare = bool(plan["promoted"] and plan["activate_current"] and plan["old_current"])
    if compare:
        # 옛 현행본은 아래에서 끈다. 신구 대비는 켜진 행만 보므로 끄기 전에 읽는다.
        old_articles, new_articles = (
            list(collection.find({"doc_id": doc_id, **DISPLAY_ROWS}, DIFF_FIELDS))
            for doc_id in (plan["old_current"], plan["activate_current"]))

    if plan["deactivate"]:
        collection.update_many(
            {"doc_id": {"$in": plan["deactivate"]}, "metadata.is_active": True},
            {"$set": {"metadata.is_active": False, "metadata.updated_at": datetime.now().isoformat()}},
        )

    if plan["promoted"] and plan["activate_current"]:
        new_current = plan["activate_current"]
        collection.update_many(
            # 일부러 끈 행(넣다가 거둔 별표·은퇴한 검색 조각·옛 버전 행)은 켜지 않는다.
            {"doc_id": new_current, "metadata.is_active": {"$ne": False}},
            {"$set": {"metadata.is_active": True, "metadata.is_upcoming": False,
                      "metadata.updated_at": datetime.now().isoformat()}},
        )

        if compare:
            diffs = ArticleDiffBuilder.build(*comparable_articles(old_articles, new_articles))
            new_by_article = {a["article_number"]: a for a in new_articles}
            for diff in diffs:
                if diff["article_number"] in new_by_article:
                    collection.update_one(
                        {"doc_id": new_current, "article_number": diff["article_number"], **DISPLAY_ROWS},
                        {"$set": {"metadata.update_summary": diff}},
                    )
            logger.info(f"[{group_id}] 승격: {plan['old_current']} → {new_current}, 조문 변경 {len(diffs)}건")


def _is_annex(article: Dict) -> bool:
    return str(article.get("article_number") or "").startswith("별표")


def comparable_articles(old_articles: List[Dict], new_articles: List[Dict]):
    """신구대조에 쓸 조문 쌍. 옛 버전에 별표 행이 하나도 없으면(별표 수집 전에 저장된 버전) 별표를 비교에서 뺀다.

    별표는 2026-10-28 부터 수집한다. 그 전 버전과 비교하면 모든 별표가 '신설'로 잘못 나온다.
    """
    if any(_is_annex(a) for a in old_articles):
        return old_articles, new_articles
    return old_articles, [a for a in new_articles if not _is_annex(a)]


def refresh_collection(collection, id_field: str, today: Optional[str] = None) -> Dict:
    """단일 컬렉션(law 또는 adrule)의 모든 그룹을 재계산한다."""
    today = today or date.today().isoformat()
    active_docs = list(collection.find(
        {"metadata.is_active": True},
        {"doc_id": 1, f"metadata.{id_field}": 1, "metadata.effective": 1,
         "metadata.is_upcoming": 1, "metadata.created_at": 1, "metadata.updated_at": 1},
    ))
    groups = group_active_documents_by_stable_id(active_docs, id_field)

    summary = {"groups_checked": 0, "promoted": 0, "deactivated": 0}
    for group_id, doc_reps in groups.items():
        plan = plan_group_transitions(doc_reps, today)
        apply_promotion(collection, group_id, plan)
        summary["groups_checked"] += 1
        if plan["promoted"]:
            summary["promoted"] += 1
        summary["deactivated"] += len(plan["deactivate"])

    # 승격 여부와 무관하게, 시행예정 버전들의 신구대조표를 매일 최신 상태로 유지한다.
    # (crawl.py 수집 경로에는 신구대조표 동기화 단계가 따로 없다)
    diff_summary = sync_collection_upcoming_diffs(collection, id_field)
    summary["diff_articles"] = diff_summary["diff_articles"]
    return summary


def refresh_current_status_flow() -> Dict:
    from scripts.core.database.mongo_client import get_mongo_db

    db = get_mongo_db()
    today = date.today().isoformat()

    law_summary = refresh_collection(db["law"], "law_id", today)
    logger.info(f"law 재계산 완료: {law_summary}")

    adrule_summary = refresh_collection(db["adrule"], "adrule_id", today)
    logger.info(f"adrule 재계산 완료: {adrule_summary}")

    return {
        "law": law_summary,
        "adrule": adrule_summary,
        "timestamp": datetime.now().isoformat(),
    }


if __name__ == "__main__":
    # 예외는 그대로 올려 종료코드 1로 끝낸다(run_daily.sh 가 작업 실패로 보고).
    result = refresh_current_status_flow()
    print(f"\n최종 결과: {result}")
