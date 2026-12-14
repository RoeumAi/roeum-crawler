"""위원회 결정문 수집(#61) — tests/fixtures/committee/ 는 실제 Open API 응답 표본(2026-11-29, 긴 본문은 줄임)."""
import asyncio
import json
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts.core import run_report
from scripts.core import lawgokr_committee as com
from scripts.core.run_report import start_run_report
from tests.fakes import FakeDB

FIXTURES = Path(__file__).parent / "fixtures" / "committee"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class Response:
    def __init__(self, data=None, text=""):
        self._data, self.text = data, text

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class Store:
    def __init__(self, known=None):
        self.known, self.saved = known or {}, {}

    def load(self, ids):
        return {i: self.known[i] for i in ids if i in self.known}

    def save(self, decisions):
        self.saved.update(decisions)


class ParseTest(unittest.TestCase):
    def test_nlrc_keeps_masked_number_out_of_titles_and_uses_registration_date(self):
        body = load("nlrc_decision")
        d = com.parse_decision("nlrc", body, "405855")
        self.assertEqual(d.doc_id, "nlrc_405855")
        self.assertEqual(d.title, "교섭단위 분리 결정 신청")
        self.assertEqual(d.sub_title, "전북지방노동위원회 2025-03-27 등록 · 단체협약의시정명령의결 · 기각")
        self.assertEqual([name for name, _ in d.sections], ["판정요지"])  # 판정결과는 섹션이 아니다
        self.assertEqual(d.metadata["result"], "기각")
        self.assertEqual(d.metadata["masked_case_number"], "2025단위OOO")
        self.assertNotIn("case_number", d.metadata)
        self.assertNotIn("effective", d.metadata)
        self.assertNotIn("decided_at", d.metadata)
        self.assertEqual((d.metadata["registered_at"], d.metadata["dept_name"]), ("2025-03-27", "전북지방노동위원회"))
        self.assertNotIn("OOO", d.title + d.sub_title)

    def test_nlrc_swaps_back_when_department_and_case_number_are_exchanged(self):
        body = dict(load("nlrc_decision"), 담당부서="2026교섭○○○", 사건번호="서울지방노동위원회", 기관명="노동위원회")
        d = com.parse_decision("nlrc", body, "420561")
        self.assertEqual((d.metadata["committee"], d.metadata["dept_name"]), ("서울지방노동위원회",) * 2)
        self.assertEqual(d.metadata["masked_case_number"], "2026교섭○○○")
        self.assertTrue(d.sub_title.startswith("서울지방노동위원회 2025-03-27 등록 · "), d.sub_title)
        self.assertNotIn("○", d.sub_title)

    def test_nlrc_without_a_committee_name_uses_the_organization_for_agency_only(self):
        for organization, agency, head in (("노동위원회", "노동위원회", "노동위원회 2025-03-27 등록 · "),
                                           ("", None, "2025-03-27 등록 · ")):
            with self.subTest(organization=organization):
                body = dict(load("nlrc_decision"), 담당부서="2026단위○○○", 사건번호="", 기관명=organization)
                d = com.parse_decision("nlrc", body, "1")
                self.assertNotIn("committee", d.metadata)
                self.assertEqual(d.metadata.get("dept_name"), agency)
                self.assertEqual(d.metadata["masked_case_number"], "2026단위○○○")
                self.assertTrue(d.sub_title.startswith(head), d.sub_title)

    def test_nlrc_generic_organization_name_does_not_hide_a_swapped_name(self):
        body = dict(load("nlrc_decision"), 담당부서="", 사건번호="서울지방노동위원회", 기관명="노동위원회")
        d = com.parse_decision("nlrc", body, "1")
        self.assertEqual(d.metadata["committee"], "서울지방노동위원회")
        self.assertNotIn("masked_case_number", d.metadata)

    def test_nlrc_committee_and_number_table(self):
        seoul, central = "서울지방노동위원회", "중앙노동위원회"
        cases = [  # (담당부서, 사건번호, 기관명) -> (위원회, 사건번호)
            ((seoul, "2024부해OOO", "노동위원회"), (seoul, "2024부해OOO")),
            (("2026교섭○○○", seoul, "노동위원회"), (seoul, "2026교섭○○○")),
            (("", seoul, "노동위원회"), (seoul, "")),
            (("노동위원회", seoul, ""), (seoul, "")),
            ((seoul, "노동위원회", ""), (seoul, "")),
            (("2026교섭○○○", "노동위원회", "노동위원회"), ("", "2026교섭○○○")),
            (("2026단위○○○", "", "노동위원회"), ("", "2026단위○○○")),
            (("중앙2026부해○○○", central, "노동위원회"), (central, "중앙2026부해○○○")),
            (("2026교섭○○○", "", central), (central, "2026교섭○○○")),
            (("2026단위○○○", "2024부해OOO", ""), ("", "2024부해OOO")),
            (("심판1과", "2024BUHAOOO", seoul), (seoul, "2024BUHAOOO")),
            ((seoul, "2024부해○○○OOO", ""), (seoul, "2024부해○○○OOO")),
            (("", "", "노동위원회"), ("", "")),
            # 사건번호 칸 값은 꼴이 낯설어도 버리지 않는다
            ((seoul, "서울특별시지방2026부해1", ""), (seoul, "서울특별시지방2026부해1")),
            ((seoul, "2024-부해-12", ""), (seoul, "2024-부해-12")),
            ((seoul, "20○○부해○○○", ""), (seoul, "20○○부해○○○")),
            ((seoul, "2024buhaooo", ""), (seoul, "2024buhaooo")),
            ((seoul, "중앙행정심판위원회", ""), (seoul, "")),
            (("2024BUHAOOO", "심판1과", seoul), (seoul, "2024BUHAOOO")),
        ]
        for given, expected in cases:
            with self.subTest(given=given):
                self.assertEqual(com.nlrc_committee_and_number(*given), expected)

    def test_nlrc_length_rule_follows_total_section_text(self):
        body = load("nlrc_decision")
        self.assertFalse(com.parse_decision("nlrc", body, "1").body_excluded)  # 표본 요지는 500자를 넘는다
        short = dict(body, 판정요지=body["판정요지"][:300])
        self.assertTrue(com.parse_decision("nlrc", short, "1").body_excluded)

    def test_nlrc_mediation_cases_and_empty_decisions_are_skipped(self):
        self.assertEqual(com.skip_reason("nlrc", load("nlrc_mediation_case")), "조정사례")
        self.assertIsNotNone(com.skip_reason("nlrc", {"자료구분": "부당해고", "판정사항": " ", "판정요지": ""}))
        self.assertIsNone(com.skip_reason("nlrc", load("nlrc_decision")))
        self.assertIsNone(com.skip_reason("iaciac", {}))

    def test_iaciac_fields_and_no_party_information(self):
        d = com.parse_decision("iaciac", load("iaciac_decision"), "12699")
        self.assertEqual(d.sub_title, "산업재해보상보험재심사위원회 2010-2071호, 2010-08-27 의결")
        self.assertEqual([name for name, _ in d.sections], ["쟁점", "청구취지", "주문", "이유"])
        self.assertEqual((d.metadata["effective"], d.metadata["decided_at"], d.metadata["case_number"]),
                         ("2010-08-27", "2010-08-27", "2010-2071호"))
        self.assertEqual(d.metadata["category"], "업무상 재해 여부 관련 > 업무상 사고 > 작업시간 중 사고")
        self.assertFalse(d.body_excluded)
        stored = json.dumps([d.metadata, d.sections, d.title, d.sub_title], ensure_ascii=False)
        self.assertNotIn("(표본에서 지움)", stored)

    def test_iaciac_image_only_reason_is_excluded_even_when_other_sections_are_long(self):
        body = dict(load("iaciac_decision"), 문서제공구분="이유 하단 이미지 개방",
                    이유='<img src="http://www.law.go.kr/flDownload.do?flSeq=1">', 쟁점="쟁점 " * 300)
        self.assertTrue(com.parse_decision("iaciac", body, "1").body_excluded)

    def test_eiac_removes_hidden_span_keeps_korean_brackets_and_footnotes(self):
        d = com.parse_decision("eiac", load("eiac_decision"), "11327")
        sections = dict(d.sections)
        self.assertEqual(sections["청구취지"], "주문과 같다.")
        self.assertIn("<근로계약서 발췌>", sections["이유"])
        self.assertNotIn("<img", sections["이유"])
        self.assertNotIn("<각주>", sections["이유"])
        self.assertIn("[주1]", sections["이유"])
        self.assertIn("[주1] 청구인의 소정급여 일수는", sections["이유"])
        self.assertEqual(list(sections), ["개요", "청구취지", "주문", "이유"])
        self.assertEqual(d.metadata["category"], "수급자격에 관한 사례")
        self.assertEqual(d.sub_title, "고용보험심사위원회 2019재결 제117호, 2019-10-23 의결")

    def test_hidden_elements_are_removed_with_nested_children(self):
        text = ('앞.<span style="display:none">A<span>B</span>C</span>'
                '<div style="color:red; DISPLAY : none"><p>D</p><span style="display:none">E</span>F</div>뒤.')
        self.assertEqual(com.clean_field(text), "앞.뒤.")

    def test_removing_hidden_elements_keeps_the_rest_of_the_text(self):
        text = ('<근로계약서 발췌></별지> 1 < 2 &amp; &lt;표&gt;<각주>3</각주><br/>다음 줄</p>'
                '<span style="display:none">숨김</span>')
        self.assertEqual(com.clean_field(text), "<근로계약서 발췌></별지> 1 < 2 & <표>[주3]\n다음 줄")

    def test_parse_date(self):
        self.assertEqual(com.parse_date("2017.12.4."), "2017-12-04")
        self.assertEqual(com.parse_date("2019.10.23"), "2019-10-23")
        for bad in ("", None, "0001.00.00", "날짜"):
            self.assertIsNone(com.parse_date(bad))

    def test_public_page_link_from_detail_html(self):
        html = '<iframe src="https://www.law.go.kr/LSW/eiacInfoP.do?decsnDocDatSeq=11647&amp;mode=6&amp;cmtClsCd=460107">'
        self.assertEqual(com.parse_public_page("eiac", html),
                         "https://www.law.go.kr/LSW/eiacInfoP.do?decsnDocDatSeq=11647&mode=6&cmtClsCd=460107")
        self.assertIsNone(com.parse_public_page("eiac", "<html>인증 실패</html>"))


class PacerTest(unittest.TestCase):
    def test_requests_are_spaced(self):
        now, slept = [100.0], []

        def sleep(seconds):
            slept.append(seconds)
            now[0] += seconds

        pacer = com.Pacer(2.5, clock=lambda: now[0], sleep=sleep)
        pacer.wait()
        pacer.wait()
        now[0] += 1.0
        pacer.wait()
        now[0] += 10.0
        pacer.wait()
        self.assertEqual(slept, [2.5, 1.5])


def list_get(pages):
    """target → 행 목록. 없는 target 은 연결 오류."""
    def get(url, params=None, timeout=None, **_):
        target = params["target"]
        if target not in pages:
            raise ConnectionError("down")
        rows = pages[target]
        return Response({target.capitalize(): {"totalCnt": str(len(rows)), target: rows}})
    return get


class PacerTurnTest(unittest.TestCase):
    def test_threads_pass_in_the_order_they_arrived(self):
        release, order = threading.Event(), []

        def sleep(_seconds):  # 차례 안에서 불리므로 호출 순서가 통과 순서다
            release.wait(5)
            order.append(int(threading.current_thread().name))

        pacer = com.Pacer(1.0, clock=lambda: 0.0, sleep=sleep)
        pacer.wait()  # 다음 요청부터는 간격을 기다린다
        threads = []
        for number in range(6):
            thread = threading.Thread(target=pacer.wait, name=str(number))
            thread.start()
            threads.append(thread)
            deadline = time.monotonic() + 5
            while pacer._issued < number + 2 and time.monotonic() < deadline:  # 번호표를 받은 뒤 다음 스레드를 세운다
                time.sleep(0.001)
            self.assertGreaterEqual(pacer._issued, number + 2)
        release.set()
        for thread in threads:
            thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(list(range(6)), order)

    def test_ticket_abandoned_before_its_turn_is_skipped(self):
        pacer = com.Pacer(0.0, clock=lambda: 0.0, sleep=lambda _s: None)
        pacer._issued = 1  # 0번은 다른 스레드가 지나는 중
        with patch.object(pacer._turn, "wait_for", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            pacer.wait()
        pacer._leave(0)
        self.assertEqual(2, pacer._serving)
        pacer.wait()

    def test_queue_wait_is_not_charged_to_the_retry_limits(self):
        now = [0.0]
        report = run_report.start_run_report("nlrc_decision")

        def fetch():
            now[0] += 100.0  # 100초 중 99초는 차례를 기다렸다
            run_report.note_queue_wait(99.0)
            raise ConnectionError("끊김")

        with self.assertRaises(ConnectionError):
            run_report.retry_detail_fetch(fetch, clock=lambda: now[0], sleep=lambda _s: None)
        # 3번 시도(90초 상한에 걸리지 않음): 대기 5+10초와 재시도 2번의 요청 1초씩만 총량에서 뺀다
        self.assertAlmostEqual(run_report.DETAIL_RETRY_BUDGET_SECONDS - 17.0, report.retry_budget_left())


class CollectItemsTest(unittest.TestCase):
    def test_targets_are_merged_newest_date_first_and_undated_last(self):
        get = list_get({
            "iaciac": [{"결정문일련번호": "12699", "사건": "가", "의결일자": "2022.08.10"},
                       {"결정문일련번호": "7", "사건": "나", "의결일자": "2018.09.07"},
                       {"결정문일련번호": "99999", "사건": "날짜 없음"}],
            "eiac": [{"결정문일련번호": "11165", "사건명": "다", "의결일자": "2021.08.04"},
                     {"결정문일련번호": "5", "사건명": "라", "의결일자": "2023.01.02"}]})
        items = com.collect_items(("iaciac", "eiac"), get=get, store=Store())
        self.assertEqual([i["doc_id"] for i in items],
                         ["eiac_5", "iaciac_12699", "eiac_11165", "iaciac_7", "iaciac_99999"])

    def test_nlrc_is_ordered_by_registration_date(self):
        get = list_get({"nlrc": [{"결정문일련번호": "900", "제목": "가", "등록일": "2017.12.04"},
                                 {"결정문일련번호": "77", "제목": "나", "등록일": "2024.05.31"}]})
        items = com.collect_items(("nlrc",), get=get, store=Store())
        self.assertEqual([i["doc_id"] for i in items], ["nlrc_77", "nlrc_900"])

    def test_items_without_dates_are_newest_number_first_without_api_key_and_skip_known_non_decisions(self):
        get = list_get({"nlrc": [{"결정문일련번호": "77", "제목": "가"}, {"결정문일련번호": "405855", "제목": "나"},
                                 {"결정문일련번호": "", "제목": "번호 없음"}]})
        items = com.collect_items(("nlrc",), get=get, store=Store({"nlrc_77": False}))
        self.assertEqual([i["doc_id"] for i in items], ["nlrc_405855"])
        self.assertEqual(items[0]["url"], "https://www.law.go.kr/DRF/lawService.do?target=nlrc&ID=405855&type=HTML")
        self.assertNotIn("OC=", items[0]["url"])

    def test_one_target_failing_is_recorded_and_the_other_kept(self):
        report = start_run_report("committee_decision")
        get = list_get({"eiac": [{"결정문일련번호": "5", "사건명": "가"}]})
        with patch("scripts.core.run_report.time.sleep"):
            items = com.collect_items(("iaciac", "eiac"), get=get, store=Store())
        self.assertEqual([i["doc_id"] for i in items], ["eiac_5"])
        self.assertEqual(report.failed_targets, ["committee_decision:list:iaciac"])

    def test_everything_failing_raises(self):
        with patch("scripts.core.run_report.time.sleep"), self.assertRaises(ConnectionError):
            com.collect_items(("nlrc",), get=list_get({}), store=Store())


def detail_get(bodies):
    def get(url, params=None, timeout=None, **_):
        target = params["target"]
        if params.get("type") == "HTML":
            return Response(text=f"/LSW/{target}InfoP.do?decsnDocDatSeq=555&mode=6")
        return Response({f"{target.capitalize()}Service": bodies[target]})
    return get


class ScrapeSaveTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        patcher = patch("scripts.core.database.mongo_client.get_mongo_db", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        com._indexed.clear()

    def scrape(self, target, seq, body, store=None):
        item = {"target": target, "seq": seq, "doc_id": f"{target}_{seq}"}
        return com.scrape_one(item, get=detail_get({target: body}), store=store or Store())

    def test_nlrc_recollection_without_a_committee_name_removes_the_stored_number(self):
        body = dict(load("nlrc_decision"), 담당부서="2026단위○○○", 사건번호="", 기관명="노동위원회")
        stale = {"_id": 1, "doc_id": "nlrc_9", "doc_type": "판정요지", "chunk_seq": 1,
                 "metadata": {"committee": "2026단위○○○", "dept_name": "2026단위○○○"}}
        self.db["nlrc_decision"].docs.append(stale)
        self.assertEqual(self.scrape("nlrc", "9", body)["status"], "success")
        for r in self.db["nlrc_decision"].docs:
            self.assertNotIn("committee", r["metadata"])
            self.assertEqual(r["metadata"]["dept_name"], "노동위원회")   # 서버 내보내기의 기관 칸
            self.assertTrue(r["sub_title"].startswith("노동위원회 2025-03-27 등록 · "), r["sub_title"])

    def test_nlrc_recollection_removes_a_stored_number_field_that_is_now_empty(self):
        body = dict(load("nlrc_decision"), 담당부서="", 사건번호="서울지방노동위원회", 기관명="노동위원회")
        self.db["nlrc_decision"].docs.append({"_id": 1, "doc_id": "nlrc_9", "doc_type": "판정요지", "chunk_seq": 1,
                                              "metadata": {"masked_case_number": "서울지방노동위원회"}})
        self.assertEqual(self.scrape("nlrc", "9", body)["status"], "success")
        for r in self.db["nlrc_decision"].docs:
            self.assertNotIn("masked_case_number", r["metadata"])
            self.assertEqual(r["metadata"]["committee"], "서울지방노동위원회")

    def test_rows_carry_provenance_and_public_page_url(self):
        result = self.scrape("iaciac", "12699", load("iaciac_decision"))
        self.assertEqual(result, {"doc_id": "iaciac_12699", "status": "success", "action": "insert"})
        rows = self.db["committee_decision"].docs
        self.assertEqual([r["doc_type"] for r in rows], ["쟁점", "청구취지", "주문", "이유"])
        for row in rows:
            meta = row["metadata"]
            self.assertEqual(meta["source_url"], "https://www.law.go.kr/LSW/iaciacInfoP.do?decsnDocDatSeq=555&mode=6")
            self.assertEqual((meta["source_id"], meta["source_type"], meta["acquisition_method"]),
                             ("lawgokr-iaciac", "web", "openapi"))
            self.assertTrue(meta["acquired_at"].endswith("+09:00") and meta["license_note"] and meta["source_name"])
            self.assertNotIn("body_missing", meta)
            self.assertNotIn("is_searchable", meta)
        self.assertEqual(self.db["committee_decision"].index_calls, 1)

    def test_nlrc_uses_seq_as_public_page_without_extra_request(self):
        self.scrape("nlrc", "405855", load("nlrc_decision"))
        self.assertEqual(self.db["nlrc_decision"].docs[0]["metadata"]["source_url"],
                         "https://www.law.go.kr/LSW/nlrcInfoP.do?nlrcSeq=405855&mode=6")

    def test_short_body_is_marked_and_mark_is_cleared_when_body_grows_keeping_acquired_at(self):
        body = load("nlrc_decision")
        self.scrape("nlrc", "1", dict(body, 판정요지="짧은 요지"))
        rows = self.db["nlrc_decision"].docs
        self.assertTrue(all(r["metadata"]["body_missing"] and r["metadata"]["is_searchable"] is False for r in rows))
        for row in rows:
            row["metadata"]["acquired_at"] = "first"
        self.scrape("nlrc", "1", body)
        for row in self.db["nlrc_decision"].docs:
            self.assertNotIn("body_missing", row["metadata"])
            self.assertNotIn("is_searchable", row["metadata"])
            self.assertEqual(row["metadata"]["acquired_at"], "first")

    def test_resaving_an_embedded_decision_keeps_is_searchable(self):
        body = load("nlrc_decision")
        self.scrape("nlrc", "1", body)
        self.db["nlrc_decision"].docs[0]["metadata"]["is_searchable"] = True  # 임베딩 작업이 쓴 값
        self.scrape("nlrc", "1", body)
        self.assertIs(self.db["nlrc_decision"].docs[0]["metadata"].get("is_searchable"), True)

    def test_partial_save_keeps_the_search_exclusion_until_every_chunk_is_saved(self):
        body = load("iaciac_decision")
        self.scrape("iaciac", "1", dict(body, 이유="짧은 이유"))
        rows = self.db["committee_decision"].docs
        self.assertTrue(all(r["metadata"]["body_missing"] for r in rows))
        old = len(rows)

        def split(content):
            if content == com.clean_field(body["주문"]):
                raise RuntimeError("tokenizer")
            return [(content, 1)]

        with patch("scripts.core.database.section_chunks.split_section", split):
            result = self.scrape("iaciac", "1", dict(body, 이유="가" * 600))
        self.assertEqual(result["status"], "failed")
        kept = [r for r in self.db["committee_decision"].docs if r["doc_type"] == "주문"]
        self.assertEqual([(r["metadata"]["body_missing"], r["metadata"]["is_searchable"]) for r in kept],
                         [(True, False)])
        self.assertEqual(len(self.db["committee_decision"].docs), old)

        self.scrape("iaciac", "1", dict(body, 이유="가" * 600))
        for row in self.db["committee_decision"].docs:
            self.assertNotIn("body_missing", row["metadata"])
            self.assertNotIn("save_incomplete", row["metadata"])

    def test_failed_exclusion_clear_is_a_failure_that_is_collected_again(self):
        body = load("nlrc_decision")
        self.scrape("nlrc", "1", dict(body, 판정요지="짧은 요지"))
        collection = self.db["nlrc_decision"]
        original = collection.update_many

        def update_many(query, update):
            if "$unset" in update:
                raise RuntimeError("write failed")
            return original(query, update)

        with patch.object(collection, "update_many", update_many):
            result = self.scrape("nlrc", "1", body)
        self.assertEqual(result["status"], "failed")
        self.assertTrue(all(r["metadata"]["save_incomplete"] for r in collection.docs))

    def test_detail_json_retries_only_transient_errors_within_the_run_budget(self):
        class HttpError(Exception):
            def __init__(self, status):
                super().__init__(str(status))
                self.response = type("R", (), {"status_code": status})()

        for error, expected in ((HttpError(404), 1), (ValueError("parse"), 1), (HttpError(503), 3),
                                (ConnectionError("reset"), 3)):
            calls = []

            def get(url, params=None, timeout=None, **_):
                calls.append(1)
                raise error

            report = start_run_report("committee_decision")
            with patch("scripts.core.run_report.time.sleep"), self.assertRaises(type(error)):
                com.fetch_detail("eiac", "1", get)
            self.assertEqual(len(calls), expected, error)
            self.assertEqual(report.retry_seconds_used >= 15, expected == 3, error)

        report.retry_seconds_used = 900.0  # 실행당 재시도 총량을 다 쓰면 한 번만 요청한다
        calls.clear()
        with self.assertRaises(ConnectionError):
            com.fetch_detail("eiac", "1", get)
        self.assertEqual(len(calls), 1)
        start_run_report("committee_decision")

    def test_empty_api_key_does_not_garble_the_error(self):
        def get(url, params=None, timeout=None, **_):
            raise ValueError("boom 404")

        with patch.object(com, "LAWGO_OC", ""):
            result = com.scrape_one({"target": "eiac", "seq": "1", "doc_id": "eiac_1"}, get=get)
        self.assertEqual(result["error"], "ValueError: boom 404")

    def test_skipped_material_saves_no_row_and_is_remembered(self):
        store = Store()
        result = self.scrape("nlrc", "77", load("nlrc_mediation_case"), store=store)
        self.assertEqual((result["status"], result["action"]), ("success", "no_change"))
        self.assertEqual(self.db["nlrc_decision"].docs, [])
        self.assertEqual(store.saved, {"nlrc_77": False})

    def test_failures_are_reported_without_the_api_key(self):
        def get(url, params=None, timeout=None, **_):
            raise ValueError(f"boom OC={com.LAWGO_OC}")

        with patch("scripts.core.run_report.time.sleep"):
            result = com.scrape_one({"target": "eiac", "seq": "1", "doc_id": "eiac_1"}, get=get)
        self.assertEqual((result["status"], result["doc_id"]), ("failed", "eiac_1"))
        self.assertNotIn(com.LAWGO_OC, result["error"])

    def test_nlrc_detail_without_normal_root_fails_and_is_not_excluded(self):
        notice = {"Law": "일치하는 결정문이 없습니다."}
        for response in ({"NlrcService": {}}, {"NlrcService": "점검 중"}, {"OtherService": {"안내": "점검 중"}},
                         notice, {}):
            store = Store()
            result = com.scrape_one({"target": "nlrc", "seq": "1", "doc_id": "nlrc_1"},
                                    get=lambda url, params=None, timeout=None, _r=response, **_: Response(_r),
                                    store=store)
            self.assertEqual(result["status"], "failed", response)
            self.assertIn("OpenApiError", result["error"], response)
            self.assertEqual(store.saved, {}, response)
        self.assertEqual(self.db["nlrc_decision"].docs, [])

    def test_document_without_sections_or_public_page_fails_and_stays_listed(self):
        store = Store()
        result = self.scrape("eiac", "1", {"사건명": "제목만"}, store=store)
        self.assertEqual((result["status"], result["error"]), ("failed", "No sections parsed"))

        def get(url, params=None, timeout=None, **_):
            if params.get("type") == "HTML":
                return Response(text="<html>화면 주소 없음</html>")
            return Response({"IaciacService": load("iaciac_decision")})

        result = com.scrape_one({"target": "iaciac", "seq": "9", "doc_id": "iaciac_9"}, get=get, store=store)
        self.assertEqual(result["status"], "failed")
        self.assertIn("공개 화면 주소가 없음", result["error"])
        self.assertEqual(store.saved, {})
        self.assertEqual(self.db["committee_decision"].docs, [])

    def test_async_entry_requires_list_item(self):
        result = asyncio.run(com.scrape_and_save("https://x", output_dir="", output_name=""))
        self.assertEqual(result["status"], "failed")


if __name__ == "__main__":
    unittest.main()
