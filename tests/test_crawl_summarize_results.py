import unittest

from crawl import summarize_scrape_results


class SummarizeScrapeResultsTest(unittest.TestCase):
    def test_no_change_counted_separately_from_success(self):
        results = [
            {"status": "success", "action": "new_version"},
            {"status": "success", "action": "update_existing"},
            {"status": "success", "action": "no_change"},
            {"status": "success", "action": "no_change"},
            {"status": "failed", "error": "boom"},
        ]

        success, no_change, failed = summarize_scrape_results(results)

        self.assertEqual(success, 2)
        self.assertEqual(no_change, 2)
        self.assertEqual(failed, 1)

    def test_action_without_recognized_value_counts_as_success(self):
        results = [
            {"status": "success", "action": "insert"},
            {"status": "success"},
        ]

        success, no_change, failed = summarize_scrape_results(results)

        self.assertEqual(success, 2)
        self.assertEqual(no_change, 0)
        self.assertEqual(failed, 0)

    def test_exception_results_count_as_failures(self):
        results = [
            {"status": "success", "action": "new_version"},
            ValueError("gather returned an exception"),
        ]

        success, no_change, failed = summarize_scrape_results(results)

        self.assertEqual(success, 1)
        self.assertEqual(no_change, 0)
        self.assertEqual(failed, 1)


if __name__ == "__main__":
    unittest.main()


class EmptySourceCountTest(unittest.TestCase):
    def test_counts_total_and_new_and_warns_at_threshold(self):
        from crawl import count_empty_source, empty_source_result
        from scripts.core.committee_scope import EMPTY_BURST_THRESHOLD, empty_burst
        rows = [{"status": "success", "action": "no_change", "empty_source": True, "empty_new": i < 5} for i in range(7)]
        rows.append({"status": "success", "action": "insert"})
        self.assertEqual(count_empty_source(rows), (7, 5))
        self.assertEqual(empty_source_result(rows), {"empty_source": 7, "empty_source_new": 5, "empty_source_burst": True})
        self.assertEqual(empty_source_result([{"status": "success"}]), {})
        self.assertEqual(EMPTY_BURST_THRESHOLD, 5)
        self.assertEqual([empty_burst(n) for n in (0, 4, 5, 9)], [False, False, True, True])
