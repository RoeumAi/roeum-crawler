"""
case list_scraper — 국가법령정보 Open API(prec) 방식

2026-11-15 law.go.kr 화면 개편으로 소관부처 분류 목록(precAstScListR.do)이 목록을 돌려주지 않아
Open API 로 바꿨다. Open API 에는 '소관부처 분류'가 없어 참조 법령(JO) 조건을 쓴다:
고용노동부 소관 현행 법령마다 그 법령을 참조한 판례를 받아 합친다.
(11-15 실측: 옛 분류로 받은 판례 17,580건 중 99%, 2025년 이후는 100% 포함)

상세 수집은 그대로 화면(precInfoP.do?precSeq=…)을 읽으므로 URL 모양은 바꾸지 않는다.

참조 법령 목록에 없는 노동 판결은 사건명·본문 키워드 검색으로 더 받는다(#61, 규칙은 keywords.py).
"""
import asyncio
import concurrent.futures as cf
import os
import re
import sys
import time

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
sys.path.append(project_root)

from scripts.utils.logger_config import get_logger
from scripts.case.logic import keywords, screened_out
from scripts.core.lawgokr_openapi import MAX_WORKERS, jurisdiction_laws, search
from scripts.core.run_report import record_failure, time_budget_exhausted
from scripts.datagokr.records import COMWEL_PROVIDER

logger = get_logger(__name__, scraper_type='case')

DETAIL_URL = "https://www.law.go.kr/LSW/precInfoP.do?mode=0&precSeq={seq}"
# 키워드 검색은 쪽·검색어 사이를 띄워 하나씩 받는다.
KEYWORD_PAUSE_SECONDS = 2.5


def _item(row: dict) -> dict | None:
    seq = str(row.get("판례일련번호") or "")
    if not seq.isdigit():
        return None
    name = re.sub(r'[\\/*?:"<>|]', "", (row.get("사건명") or "").strip()).strip()
    item = {"name": name or f"case_{seq}", "url": DETAIL_URL.format(seq=seq)}
    if str(row.get("데이터출처명") or "").strip() == COMWEL_PROVIDER:
        item["data_provider"] = COMWEL_PROVIDER    # 저장할 때 생년월일을 가리는 표시
    return item


def collect_items(max_pages_arg: int | None = None, get=None, laws: dict | None = None) -> list:
    laws = laws or jurisdiction_laws(get=get)

    def by_law(name: str) -> list:
        return list(search("prec", {"JO": name}, max_pages=max_pages_arg, get=get))

    items, seen = [], set()
    with cf.ThreadPoolExecutor(MAX_WORKERS) as pool:
        futures = {pool.submit(by_law, name): name for name in laws["current"]}
        for future in cf.as_completed(futures):
            name = futures[future]
            try:
                rows = future.result()
            except Exception as e:  # noqa: BLE001 - 법령 하나 실패는 기록하고 나머지를 모은다
                logger.warning(f"판례 목록 실패({name}): {e}")
                record_failure(f"list-law:{name}", e)
                continue
            for row in rows:
                item = _item(row)
                if item and item["url"] not in seen:
                    seen.add(item["url"])
                    items.append(item)
    return items


def _merge_screen(item: dict, rule: str | None, word: str) -> None:
    """같은 판례가 다른 검색어로 또 잡히면 거르기 대안을 합친다. 대안 중 하나라도 통과하면 받고,
    거르기 규칙이 없는 검색어로 잡힌 적이 있으면 거르지 않는다(검색 순서가 영구 제외를 정하지 않게)."""
    if item["screens"] and not rule:
        item["screens"] = []
    elif item["screens"] and rule:
        item["screens"].append({"rule": rule, "phrase": word})


def collect_keyword_items(known_urls: set, max_pages_arg: int | None = None, get=None,
                          pause_seconds: float = KEYWORD_PAUSE_SECONDS, sleep=time.sleep,
                          should_stop=time_budget_exhausted, skip_ids: set | None = None,
                          rejected_ids: set | None = None) -> list:
    """참조 법령 목록(known_urls)에 없는 노동 법원 판결. 항목에 잡은 검색 조건·원 제공처를 싣는다.

    skip_ids: 이미 거르기에서 제외돼 기록된 판례일련번호(다시 받지 않는다).
    거르기 없는 검색어(직무발명)에 잡히면 skip_ids 여도 받는다. 단 rejected_ids(사람이 '넣지 않음')는 받지 않는다.
    시간 예산(should_stop)을 넘기면 다음 쪽을 받지 않고 그때까지 모은 것만 돌려준다.
    """
    items, seen = [], set(known_urls)
    skip_ids = skip_ids or set()
    rejected_ids = rejected_ids or set()
    by_url = {}
    skipped = set()
    rejected = {"provider": set(), "public_discipline": set(), "non_labor": set()}
    for index, (word, mode) in enumerate(keywords.keyword_searches()):
        if should_stop():
            break
        if index and pause_seconds:
            sleep(pause_seconds)

        def page_error(page, exc, word=word, mode=mode):
            record_failure(f"list-keyword:{mode}:{word}:{page}", exc)

        try:
            for row in search("prec", {"query": word, "search": mode, **keywords.LIST_PARAMS}, max_pages=max_pages_arg, get=get,
                              on_page_error=page_error, pause_seconds=pause_seconds, should_stop=should_stop):
                item = _item(row)
                if item and item["url"] in by_url:
                    _merge_screen(by_url[item["url"]], keywords.screen_rule(word, mode), word)
                    continue
                if not item or item["url"] in seen:
                    continue
                seq = str(row.get("판례일련번호"))
                if seq in skip_ids and (word not in keywords.NO_SCREEN_OVERRIDE_KEYWORDS or seq in rejected_ids):
                    skipped.add(item["url"])
                    continue
                reason = keywords.rejection_reason(row)
                if reason:
                    rejected[reason].add(item["url"])
                    continue
                seen.add(item["url"])
                item["acquisition_query"] = keywords.search_label(word, mode)
                item["data_provider"] = str(row.get("데이터출처명") or "").strip()
                rule = keywords.screen_rule(word, mode)
                item["screens"] = [{"rule": rule, "phrase": word}] if rule else []
                by_url[item["url"]] = item
                items.append(item)
        except Exception as e:  # noqa: BLE001 - 검색어 하나 실패는 기록하고 나머지를 모은다
            logger.warning(f"판례 키워드 목록 실패({word}): {e}")
            record_failure(f"list-keyword:{mode}:{word}", e)
    if should_stop():
        logger.warning("판례 키워드 목록: 시간 예산을 넘겨 남은 검색·쪽은 이번 목록에서 뺍니다")
    skipped -= {item["url"] for item in items}  # 거르기 없는 검색어로 다시 받은 건은 건너뛴 수에서 뺀다
    logger.info(f"판례 키워드 보강 {len(items)}건 (제외: 원 제공처 {len(rejected['provider'])} · "
                f"거르기 제외 기록 {len(skipped)} · 공무원·교원 징계 {len(rejected['public_discipline'])} · 비노동 사건명 {len(rejected['non_labor'])})")
    return items


async def fetch_urls(start_url: str, max_pages_arg: int | None):
    """소관 법령을 참조한 판례 상세 URL 목록. start_url 은 쓰지 않는다(호출 계약 유지용)."""
    logger.info("판례 목록 수집 시작 (Open API prec, 참조 법령 조건)")
    items = await asyncio.to_thread(collect_items, max_pages_arg)
    if not items:
        return items  # 참조 법령 목록이 통째로 비면 목록 실패다. 키워드 결과로 가리지 않는다.
    skip_ids = await asyncio.to_thread(screened_out.load_ids)
    rejected_ids = await asyncio.to_thread(screened_out.load_rejected_ids)
    items += await asyncio.to_thread(collect_keyword_items, {i["url"] for i in items}, max_pages_arg,
                                     skip_ids=skip_ids, rejected_ids=rejected_ids)
    logger.info(f"URL 수집 완료: {len(items)}건 unique")
    return items
