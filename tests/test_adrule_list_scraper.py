import unittest
from unittest.mock import patch

from scripts.adrule.logic import list_scraper
from scripts.core import lawgokr_openapi as api
from tests.test_lawgokr_openapi import FakeGet, no_retry


class AdruleListTest(unittest.TestCase):
    def setUp(self):
        patcher = patch.object(api, "call_with_retry", no_retry)
        patcher.start()
        self.addCleanup(patcher.stop)

    @patch("scripts.adrule.logic.list_scraper.date")
    def test_marks_future_effective_date_as_upcoming_and_keeps_moel_only(self, mock_date):
        mock_date.today.return_value.strftime.return_value = "20260721"
        rows = [
            {"행정규칙일련번호": "111", "시행일자": "20260101", "행정규칙명": "과거 시행 규칙", "소관부처명": "고용노동부"},
            {"행정규칙일련번호": "222", "시행일자": "20261231", "행정규칙명": "미래 시행 규칙", "소관부처명": "중앙노동위원회"},
            {"행정규칙일련번호": "333", "시행일자": "20260101", "행정규칙명": "다른 부처", "소관부처명": "환경부"},
        ]
        get = FakeGet(lambda u, p: {"AdmRulSearch": {"totalCnt": "3", "admrul": rows}})
        items = list_scraper.collect_items(get=get, extra_names=())

        by_url = {item["url"]: item for item in items}
        self.assertEqual(sorted(by_url), ["https://www.law.go.kr/admRulInfoP.do?admRulSeq=111",
                                          "https://www.law.go.kr/admRulInfoP.do?admRulSeq=222"])
        self.assertFalse(by_url["https://www.law.go.kr/admRulInfoP.do?admRulSeq=111"]["is_upcoming"])
        self.assertTrue(by_url["https://www.law.go.kr/admRulInfoP.do?admRulSeq=222"]["is_upcoming"])
        self.assertEqual(get.calls[0][1]["target"], "admrul")

    def test_extra_names_are_kept_with_their_ministry_and_missing_is_recorded(self):
        from scripts.core.run_report import start_run_report
        report = start_run_report("adrule")
        rows = [
            {"행정규칙일련번호": "1", "시행일자": "20231116", "행정규칙명": "퇴직연금감독규정", "소관부처명": "금융위원회"},
            {"행정규칙일련번호": "2", "시행일자": "20240701", "행정규칙명": "한국표준산업분류", "소관부처명": "국가데이터처"},
            {"행정규칙일련번호": "3", "시행일자": "20260101", "행정규칙명": "고용 고시", "소관부처명": "고용노동부"},
        ]
        get = FakeGet(lambda u, p: {"AdmRulSearch": {"totalCnt": "3", "admrul": rows}})
        items = list_scraper.collect_items(get=get, extra_names=("퇴직연금감독규정", "퇴직연금감독규정시행세칙"))
        self.assertEqual([(i["name"], i.get("dept_name")) for i in items],
                         [("퇴직연금감독규정", "금융위원회"), ("고용 고시", None)])
        self.assertEqual(report.failed_targets, ["adrule:list-extra:퇴직연금감독규정시행세칙"])


if __name__ == "__main__":
    unittest.main()
