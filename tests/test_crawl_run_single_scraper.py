"""crawl.run_single_scraper 결과 모양: 정상 / 목록 실패 / 예상 밖 예외. 가짜 스크래퍼 모듈만 쓴다."""
import asyncio
import dataclasses
import time
import types
import unittest
from unittest.mock import patch

import crawl
from scripts.report import batch_result


def fake_modules(fetch_urls, scrape_and_save):
    modules = {
        "scripts.case.logic.list_scraper": types.SimpleNamespace(fetch_urls=fetch_urls),
        "scripts.case.logic.scraper": types.SimpleNamespace(scrape_and_save=scrape_and_save),
    }
    return lambda name: modules[name]


def run(fetch_urls, scrape_and_save, mode="full", cwd=None):
    with patch.object(crawl, "import_module", fake_modules(fetch_urls, scrape_and_save)), \
         patch("os.getcwd", return_value=cwd or "/tmp"):
        return asyncio.run(crawl.run_single_scraper("case", 2, None, mode))


class RunSingleScraperResultTest(unittest.TestCase):
    def test_normal_run_counts_success_no_change_and_failed(self):
        async def fetch_urls(start_url, max_pages_arg):
            return [{"url": f"https://x/prec?precSeq={i}"} for i in (1, 2, 3)]

        async def scrape(url, **kwargs):
            seq = url["url"][-1]
            if seq == "1":
                return {"status": "success", "doc_id": "1", "action": "insert"}
            if seq == "2":
                return {"status": "success", "doc_id": "2", "action": "no_change"}
            return {"status": "failed", "doc_id": "3"}

        result = run(fetch_urls, scrape)
        self.assertEqual(result["status"], "success")
        self.assertEqual(result["total_urls"], 3)
        self.assertEqual(result["total_success"], 1)
        self.assertEqual(result["total_no_change"], 1)
        self.assertEqual(result["total_failed"], 1)
        self.assertEqual(result["failed_targets"], ["case:doc:3"])

    def test_empty_listing_is_a_listing_failure(self):
        async def fetch_urls(start_url, max_pages_arg):
            return []

        result = run(fetch_urls, None)
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["total_urls"], 0)
        self.assertEqual(result["failed_targets"], ["case:listing"])
        self.assertEqual(crawl.compute_exit_code({"case": result}), crawl.EXIT_LISTING_FAILURE)

    def test_unexpected_exception_is_not_a_listing_failure(self):
        async def fetch_urls(start_url, max_pages_arg):
            return [{"url": "https://x/prec?precSeq=1"}]

        async def scrape(url, **kwargs):
            return {"status": "success", "doc_id": "1"}

        def broken_filter(*args, **kwargs):
            raise RuntimeError("mongo auth failed")

        with patch.object(crawl, "get_all_crawled_urls", broken_filter):
            result = run(fetch_urls, scrape, mode="update")
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_kind"], "unexpected")
        self.assertEqual(result["total_urls"], 1)  # 찾은 목록 수는 덮어쓰지 않는다
        self.assertEqual(result["total_failed"], 1)
        self.assertEqual(result["failed_targets"], ["case:run"])
        # 15분 뒤 다시 해도 같은 오류 → 목록 실패 재시도(종료코드 2) 경로로 보내지 않는다.
        self.assertEqual(crawl.compute_exit_code({"case": result}), crawl.EXIT_OK)
        self.assertEqual(batch_result.retry_scrapers({"scrapers": {"case": result}}), [])

    def test_exception_while_listing_is_still_a_listing_failure(self):
        async def fetch_urls(start_url, max_pages_arg):
            raise ConnectionError("law.go.kr reset")

        result = run(fetch_urls, None)
        self.assertEqual(result["total_urls"], 0)
        self.assertNotIn("error_kind", result)
        self.assertEqual(result["failed_targets"], ["case:listing"])
        self.assertEqual(crawl.compute_exit_code({"case": result}), crawl.EXIT_LISTING_FAILURE)
        self.assertEqual(batch_result.retry_scrapers({"scrapers": {"case": result}}), ["case"])

    def test_unexpected_error_is_reported_as_one_failure_in_batch_result(self):
        result = crawl.unexpected_error_result("case", RuntimeError("x"))
        payload, exit_code = batch_result.build_batch_result(
            {"case": result}, missing_attempt=False, last_crawl_exit_code=0,
            refresh_exit_code=0, attempts=1, duration_minutes=1)
        self.assertEqual(payload["failed"], 1)
        self.assertEqual(payload["failedTargets"], ["case:run"])
        self.assertEqual(exit_code, 0)

    def test_document_failure_reasons_feed_run_report_counts(self):
        async def fetch_urls(start_url, max_pages_arg):
            return [{"url": f"https://x/prec?precSeq={i}"} for i in (1, 2, 3, 4)]

        async def scrape(url, **kwargs):
            seq = url["url"][-1]
            if seq == "1":
                return {"status": "failed", "error": "ReadTimeout: Read timed out"}
            if seq == "2":
                raise RuntimeError("chat_generation 연결 실패")
            if seq == "3":
                return {"status": "failed", "error": "MongoDB 저장 실패"}  # 분류 불가 → 요약이 기타로 센다
            return {"status": "success", "doc_id": "4"}

        result = run(fetch_urls, scrape)
        self.assertEqual(result["total_failed"], 3)
        self.assertEqual(result["failure_reasons"], {"응답 시간 초과": 1, "문서 추출 서버 연결 실패": 1})

class NewCollectorOptionsTest(unittest.TestCase):
    """#61: 목록 항목의 doc_id 로 거르기, 한 번 실행 상한·시간 예산."""

    def run_committee(self, items, *, crawled=(), **config_changes):
        config = dataclasses.replace(crawl.get_scraper_config("nlrc_decision"), **config_changes)
        scraped = []

        async def fetch_urls(start_url, max_pages_arg):
            return items

        async def scrape(url, **kwargs):
            scraped.append(url["doc_id"])
            return {"status": "success", "doc_id": url["doc_id"], "action": "insert"}

        modules = {"scripts.nlrc_decision.logic.list_scraper": types.SimpleNamespace(fetch_urls=fetch_urls),
                   "scripts.nlrc_decision.logic.scraper": types.SimpleNamespace(scrape_and_save=scrape)}
        with patch.object(crawl, "import_module", lambda name: modules[name]), \
             patch.object(crawl, "get_scraper_config", lambda name: config), \
             patch.object(crawl, "get_all_crawled_urls", lambda *a, **k: set(crawled)), \
             patch("os.getcwd", return_value="/tmp"):
            result = asyncio.run(crawl.run_single_scraper("nlrc_decision", 1, None, "update"))
        return result, scraped

    ITEMS = [{"url": f"https://x/lawService.do?target=nlrc&ID={i}", "doc_id": f"nlrc_{i}"} for i in (3, 2, 1)]

    def test_new_collectors_are_registered_with_caps(self):
        for name in ("nlrc_decision", "committee_decision"):
            config = crawl.get_scraper_config(name)
            self.assertEqual((config.collection_name, config.update_strategy), (name, "doc_id"))
            self.assertTrue(config.max_new_per_run and config.time_budget_seconds < 170 * 60)
            self.assertIn(name, batch_result.NAMES)

    def test_stored_doc_id_is_skipped(self):
        result, scraped = self.run_committee(self.ITEMS, crawled={"nlrc_2"})
        self.assertEqual(scraped, ["nlrc_3", "nlrc_1"])
        self.assertEqual(result["skipped"], 1)
        self.assertNotIn("deferred", result)

    def test_doc_id_is_looked_up_in_the_database_candidates(self):
        self.assertIn("nlrc_3", crawl.candidate_doc_ids(self.ITEMS))

    def test_cap_defers_the_rest_after_skipping_stored_ones(self):
        result, scraped = self.run_committee(self.ITEMS, crawled={"nlrc_3"}, max_new_per_run=1)
        self.assertEqual(scraped, ["nlrc_2"])
        self.assertEqual((result["skipped"], result["deferred"], result["total_failed"]), (1, 1, 0))

    def test_time_budget_counts_from_the_daily_run_start_so_retries_get_only_what_is_left(self):
        with patch.dict("os.environ", {crawl.RUN_STARTED_AT_ENV: str(time.time() - 120 * 60)}):
            result, scraped = self.run_committee(self.ITEMS, time_budget_seconds=110 * 60)
        self.assertEqual((scraped, result["deferred"]), ([], 3))
        with patch.dict("os.environ", {crawl.RUN_STARTED_AT_ENV: str(time.time() - 60 * 60)}):
            result, scraped = self.run_committee(self.ITEMS, time_budget_seconds=110 * 60)
        self.assertEqual(len(scraped), 3)

    def test_deadline_falls_back_to_scraper_start_without_a_usable_run_start(self):
        for value in ("", "abc"):
            with patch.dict("os.environ", {crawl.RUN_STARTED_AT_ENV: value}):
                self.assertEqual(crawl.detail_deadline(10, 100.0), 110.0)
        with patch.dict("os.environ", {crawl.RUN_STARTED_AT_ENV: "50"}):
            self.assertEqual(crawl.detail_deadline(10, 100.0), 60.0)
            self.assertIsNone(crawl.detail_deadline(None, 100.0))

    def test_config_max_concurrent_caps_the_cli_value(self):
        for limit, expected in ((1, 1), (3, 3)):
            running, peak = [], []

            async def fetch_urls(start_url, max_pages_arg):
                return [{"url": f"https://x/{i}", "doc_id": f"nlrc_{i}"} for i in range(6)]

            async def scrape(url, **kwargs):
                running.append(url)
                peak.append(len(running))
                await asyncio.sleep(0.01)
                running.pop()
                return {"status": "success", "doc_id": url["doc_id"], "action": "insert"}

            config = dataclasses.replace(crawl.get_scraper_config("nlrc_decision"), max_concurrent=limit)
            modules = {"scripts.nlrc_decision.logic.list_scraper": types.SimpleNamespace(fetch_urls=fetch_urls),
                       "scripts.nlrc_decision.logic.scraper": types.SimpleNamespace(scrape_and_save=scrape)}
            with patch.object(crawl, "import_module", lambda name: modules[name]), \
                 patch.object(crawl, "get_scraper_config", lambda name: config), \
                 patch("os.getcwd", return_value="/tmp"):
                asyncio.run(crawl.run_single_scraper("nlrc_decision", 5 if limit == 3 else 3, None, "full"))
            self.assertEqual(max(peak), expected)

    def test_items_past_the_time_budget_are_deferred_not_failed(self):
        result, scraped = self.run_committee(self.ITEMS, time_budget_seconds=-1)
        self.assertEqual(scraped, [])
        self.assertEqual((result["status"], result["deferred"], result["total_failed"]), ("success", 3, 0))
        self.assertEqual(result["failed_targets"], [])


if __name__ == "__main__":
    unittest.main()
