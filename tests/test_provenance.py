"""출처 메타데이터와 500자 검색 제외 규칙(#61)."""
import unittest
from datetime import datetime, timezone

from scripts.core import provenance as prov
from scripts.core.run_report import record_failure, start_run_report, strip_oc


class ProvenanceTest(unittest.TestCase):
    def test_public_url_drops_only_the_api_key(self):
        self.assertEqual(prov.public_url("https://www.law.go.kr/DRF/lawService.do?OC=someone&target=nlrc&ID=1&mobileYn="),
                         "https://www.law.go.kr/DRF/lawService.do?target=nlrc&ID=1&mobileYn=")
        self.assertEqual(prov.public_url("https://x/p?precSeq=9&oc=a"), "https://x/p?precSeq=9")

    def test_fields_use_korea_time_and_omit_empty_optionals(self):
        fields = prov.provenance(source_id="lawgokr-eiac", source_name="출처", source_url="https://x/a?OC=k&b=1",
                                 method=prov.OPENAPI, now=datetime(2026, 11, 29, 15, 30, tzinfo=timezone.utc))
        self.assertEqual(fields["acquired_at"], "2026-11-30T00:30:00+09:00")
        self.assertEqual((fields["source_type"], fields["source_url"], fields["acquisition_method"]),
                         ("web", "https://x/a?b=1", "openapi"))
        self.assertTrue(fields["license_note"])
        self.assertNotIn("acquisition_query", fields)
        self.assertNotIn("data_provider", fields)

    def test_acquired_at_is_written_only_on_insert(self):
        always, first = prov.split_insert_only({"acquired_at": "t", "source_id": "s"})
        self.assertEqual((always, first), ({"source_id": "s"}, {"acquired_at": "t"}))

    def test_five_hundred_character_boundary(self):
        self.assertTrue(prov.is_body_too_short(["가" * 499]))
        self.assertFalse(prov.is_body_too_short(["가" * 500]))
        self.assertFalse(prov.is_body_too_short(["가" * 250, "나" * 250]))
        # 공백을 늘려 길이를 채운 것은 본문으로 세지 않는다
        self.assertTrue(prov.is_body_too_short(["가" + " \n" * 600 + "나"]))

    def test_exclusion_meta(self):
        self.assertEqual(prov.search_exclusion_meta(True), {"body_missing": True, "is_searchable": False})
        self.assertEqual(prov.search_exclusion_meta(False), {})


class StripOcTest(unittest.TestCase):
    def test_oc_parameter_is_removed_from_text_wherever_it_sits(self):
        cases = {
            "url: https://x/a.do?OC=key&target=prec": "url: https://x/a.do?target=prec",
            "url: https://x/a.do?target=prec&OC=key&ID=1 end": "url: https://x/a.do?target=prec&ID=1 end",
            "Max retries exceeded with url: /DRF/a.do?oc=key (Caused": "Max retries exceeded with url: /DRF/a.do? (Caused",
            "https://x/a.do?OC=&page=2": "https://x/a.do?page=2",
            "DOC=1 그대로 OC=2": "DOC=1 그대로 OC=2",
        }
        for text, expected in cases.items():
            self.assertEqual(strip_oc(text), expected)

    def test_recorded_listing_failure_has_no_oc_parameter(self):
        report = start_run_report("case")
        record_failure("list-page:2", "404 for url: https://x/a.do?OC=secretvalue&page=2")
        self.assertEqual(report.reasons, ["list-page:2: 404 for url: https://x/a.do?page=2"])


if __name__ == "__main__":
    unittest.main()
