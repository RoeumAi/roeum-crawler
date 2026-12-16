"""저장 제목에 남는 HTML 엔티티(`&#8231;` 등) 해제 — 수집(nlrc 목록)과 순수 함수."""
import unittest

from scripts.core.entities import ENTITY_PATTERN, decode_entities
from scripts.utils.nlrc_list import parse_rows

ROW = ('<table><tr><td><a data-event="click-detail" data-jgmt-sn="7" data-jgmt-dcsn-se-cd="67">{title}</a></td>'
       '<td>2026-10-01</td></tr></table>')


class DecodeEntitiesTest(unittest.TestCase):
    def test_numeric_and_named_entities(self):
        self.assertEqual(decode_entities("일&#8231;가정 양립"), "일‧가정 양립")
        self.assertEqual(decode_entities("일&#x2027;가정"), "일‧가정")
        self.assertEqual(decode_entities("A &amp; B &lt;사건&gt;"), "A & B <사건>")

    def test_double_escaped_is_fully_decoded(self):
        self.assertEqual(decode_entities("일&amp;#8231;가정"), "일‧가정")

    def test_nbsp_becomes_plain_space(self):
        # 수집기 clean_text 가 같은 글을 보통 공백으로 만들므로 맞춘다(리뷰 2차)
        self.assertEqual(decode_entities("부당해고&nbsp;구제"), "부당해고 구제")
        self.assertEqual(decode_entities("부당해고&amp;nbsp;구제"), "부당해고 구제")

    def test_plain_text_is_untouched(self):
        for text in ("", None, "근로기준법 제60조", "R&D 수당", "a & b;c"):
            self.assertEqual(decode_entities(text), text or "")

    def test_pattern_finds_only_entities(self):
        self.assertTrue(ENTITY_PATTERN.search("a&#8231;b"))
        self.assertFalse(ENTITY_PATTERN.search("R&D 수당 a & b;c"))


class NlrcListTitleTest(unittest.TestCase):
    def rows(self, title):
        return parse_rows(ROW.format(title=title), "67", "https://x/detail.do", "decision", True)

    def test_double_escaped_title_is_decoded(self):
        item = self.rows("일&amp;#8231;가정 양립 지원")[0]
        self.assertEqual(item["title"], "일‧가정 양립 지원")
        self.assertNotIn("&", item["name"])

    def test_clean_title_unchanged(self):
        self.assertEqual(self.rows("부당해고 구제")[0]["title"], "부당해고 구제")


class NlrcDetailTitleTest(unittest.TestCase):
    """판정·조정 상세 화면 제목도 여러 번 감싼 엔티티를 끝까지 푼다 — 정비 도구가 고친 제목을 다음 수집이 되돌리지 않게(리뷰 2차)."""

    HTML = '<table class="BD_table"><tr><th class="title">{title}</th></tr></table>'

    def test_judgment_detail_title(self):
        from scripts.judgment.logic.scraper import _parse_detail
        self.assertEqual(_parse_detail(self.HTML.format(title="일&amp;amp;#8231;가정&amp;nbsp;판정"))["title"], "일‧가정 판정")

    def test_mediation_detail_title(self):
        from scripts.mediation_case.logic.scraper import _parse_detail
        self.assertEqual(_parse_detail(self.HTML.format(title="일&amp;amp;#8231;가정 조정"))["title"], "일‧가정 조정")


if __name__ == "__main__":
    unittest.main()
