"""국가인권위원회(nhrck)·개인정보보호위원회(ppc) 결정문 — 범위 판정과 저장(roeum-work#82).
tests/fixtures/committee/ 의 nhrck_*·ppc_* 는 2026-12-10 실제 Open API 응답 표본(긴 본문은 줄임)."""
import json
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from scripts.core import committee_scope as scope
from scripts.core import lawgokr_committee as com
from scripts.core.lawgokr_openapi import ScopeCheckStore
from tests.fakes import FakeDB

FIXTURES = Path(__file__).parent / "fixtures" / "committee"


def load(name):
    return json.loads((FIXTURES / f"{name}.json").read_text(encoding="utf-8"))


class FakeScopeColl:
    """lawgokr_scope_checks 대용(find_one·update_one 의 $set·$unset 만)."""
    def __init__(self):
        self.docs = {}
        self.indexes = []

    def create_index(self, keys, **kw):
        self.indexes.append((keys, kw))

    def find_one(self, query):
        doc = self.docs.get(query["doc_id"])
        return dict(doc) if doc else None

    def update_one(self, query, update, upsert=False):
        doc = self.docs.get(query["doc_id"])
        if doc is None:
            if not upsert:
                return
            doc = self.docs[query["doc_id"]] = {"doc_id": query["doc_id"]}
        doc.update(update.get("$set", {}))
        for key in update.get("$unset", {}):
            doc.pop(key, None)


    @staticmethod
    def _match(doc, query):
        for key, want in query.items():
            if key == "collection":
                continue
            if key == "$or":
                if not any(FakeScopeColl._match(doc, sub) for sub in want):
                    return False
            elif isinstance(want, dict) and "$in" in want:
                if doc.get(key) not in want["$in"]:
                    return False
            elif isinstance(want, dict) and "$exists" in want:
                if (key in doc) != want["$exists"]:
                    return False
            elif doc.get(key) != want:
                return False
        return True

    def find(self, query):
        return [dict(d) for d in self.docs.values() if self._match(d, query)]

    def bulk_write(self, ops, ordered=False):
        for op in ops:
            self.update_one(op._filter, op._doc, upsert=op._upsert)


class VerdictStoreTest(unittest.TestCase):
    def setUp(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        self.coll = FakeScopeColl()
        self.store = ScopeCheckStore("nhrck_decision", "v", db={"lawgokr_scope_checks": self.coll})

    def test_auto_verdicts_and_manual_decisions_are_kept_apart(self):
        self.store.save_verdict("a", "review", reason="r", title="t")
        self.store.save_verdict("b", "out")
        self.store.save_manual("c", "in", title="x")
        self.assertEqual(self.store.load(["a", "b", "c"]), {"a": False, "b": False, "c": True})
        self.assertEqual([d["doc_id"] for d in self.store.find_by_verdict("review")], ["a"])
        self.assertEqual(self.store.find_by_verdict("review")[0]["title"], "t")
        self.assertEqual((self.store.manual_verdict("c"), self.store.manual_verdict("a")), ("in", None))

    def test_manual_decision_survives_a_rule_version_bump_and_an_auto_record(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        self.store.save_manual("a", "out")
        self.store.save_manual("b", "in")
        self.store.save_verdict("c", "review")
        newer = ScopeCheckStore("nhrck_decision", "v+1", db={"lawgokr_scope_checks": self.coll})
        self.assertEqual(newer.load(["a", "b", "c"]), {"a": False, "b": True})     # 판 번호가 달라진 자동 판정(c)만 다시 판정
        self.store.save_verdict("a", "review")                                       # 자동 기록이 덮으려 해도
        self.assertEqual(newer.load(["a"]), {"a": False})
        self.assertEqual(newer.manual_verdict("a"), "out")
        self.assertNotIn("a", [d["doc_id"] for d in self.store.find_by_verdict("review")])

    def test_write_failures_are_raised_not_swallowed(self):
        class Broken:
            def update_one(self, *a, **k):
                raise RuntimeError("db down")
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        store = ScopeCheckStore("nhrck_decision", "v", db={"lawgokr_scope_checks": Broken()})
        for call in (lambda: store.save_verdict("a", "out"), lambda: store.save_manual("a", "in")):
            with self.assertRaises(RuntimeError):
                call()

    def test_load_records_raises_but_load_still_swallows(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore

        class Broken:
            def find(self, *a, **k):
                raise RuntimeError("db down")
        store = ScopeCheckStore("nhrck_decision", "v", db={"lawgokr_scope_checks": Broken()})
        with self.assertRaises(RuntimeError):
            store.load_records(["a"])
        self.assertEqual(store.load(["a"]), {})

    def test_review_count_uses_the_same_condition_as_the_list(self):
        self.coll.count_documents = lambda q: len(self.coll.find(q))
        self.store.save_verdict("a", "review")
        self.store.save_verdict("b", "review")
        self.store.save_manual("c", "out")
        self.assertEqual(self.store.count_by_verdict("review"), len(self.store.find_by_verdict("review")))
        self.assertEqual(self.store.count_by_verdict("review"), 2)

    def test_checked_at_is_kst(self):
        self.store.save_verdict("a", "out")
        self.assertTrue(self.coll.docs["a"]["checked_at"].endswith("+09:00"))


class EmptyReasonTest(unittest.TestCase):
    def test_empty_response_failures_are_counted_as_their_own_reason(self):
        from scripts.core.run_report import EMPTY_JUDGING, classify_failure
        self.assertEqual(classify_failure("law.go.kr Open API 상세에 범위 판정에 쓰는 칸이 모두 비어 있음(nhrck)"), EMPTY_JUDGING)


class Response:
    def __init__(self, data):
        self._data = data

    def json(self):
        return self._data

    def raise_for_status(self):
        pass


class Store:
    def __init__(self):
        self.saved = {}
        self.verdicts = {}
        self.manual = {}
        self.empty = {}
        self.fail_writes = False

    def save_verdict(self, doc_id, verdict, **info):
        if self.fail_writes:
            raise RuntimeError("db down")
        self.verdicts[doc_id] = (verdict, info)

    def manual_verdict(self, doc_id):
        return self.manual.get(doc_id)

    def empty_state(self, doc_id):
        return self.empty.get(doc_id) or {"verdict": None, "empty_count": None, "empty_at": None}

    def save_empty(self, doc_id, verdict, count):
        self.empty[doc_id] = {"verdict": verdict, "empty_count": count, "empty_at": "t"}

    def clear_empty(self, doc_id):
        self.empty.pop(doc_id, None)

    def load(self, ids):
        return {}

    def save(self, decisions):
        self.saved.update(decisions)


def detail_get(target, body):
    def get(url, params=None, timeout=None, **_):
        wrapped = {"의결서": body} if target == "ppc" else body
        return Response({f"{target.capitalize()}Service": wrapped})
    return get


class NhrckScopeTest(unittest.TestCase):
    def v(self, number="", category="", title="", summary="", order=""):
        got = scope.nhrck_verdict(number, category, title, summary, order)
        return got.verdict, got.reason

    def test_workplace_bullying_is_kept_and_harassment_needs_an_employment_context(self):
        for kw in ({"title": "직장내 괴롭힘 등"}, {"title": "직장 내 괴롭힘 피해 2차 가해"},
                   {"summary": "회사 직원에 대한 성희롱 2차 피해예방을 권고한다"}, {"title": "근로자 성희롱 사건 조사 미흡"},
                   {"category": "배치-성별", "title": "성희롱 피해자 인사 불이익"}):
            self.assertEqual(self.v(**kw), (scope.KEEP, "성희롱·직장내괴롭힘"), kw)

    def test_employment_ministry_and_insurance_names_are_not_employment_context(self):
        for title in ("고용노동부의 성희롱 대응 미흡", "고용보험 안내문의 성희롱 표현", "고용센터 이용 중 성희롱"):
            self.assertEqual(self.v(title=title, category="기타-성별")[0], scope.REVIEW, title)
        self.assertEqual(self.v(title="고용 관계에서의 성희롱", category="기타-성별")[0], scope.KEEP)

    def test_teachers_and_civil_servants_alone_are_not_a_workplace_context(self):
        for title in ("교원의 학생 성희롱", "교직원의 성희롱", "공무원의 성희롱 발언", "초등학교 교사의 성희롱"):
            self.assertEqual(self.v(title=title, category="기타-성별")[0], scope.REVIEW, title)
        self.assertEqual(self.v(title="직원의 성희롱", category="기타-성별")[0], scope.KEEP)

    def test_harassment_in_a_service_category_goes_to_review_even_with_workplace_words(self):
        for category in ("재화의 공급이용-성별", "용역의 공급이용-성별", "교육시설의 이용-성별"):
            self.assertEqual(self.v(category=category, title="직장 근로자 성희롱 피해")[0], scope.REVIEW, category)
        self.assertEqual(self.v(category="채용-성별", title="성희롱 피해")[0], scope.KEEP)

    def test_teacher_staff_word_is_not_an_employment_title(self):
        self.assertEqual(self.v(category="기타-기타", title="교직원에 대한 차별")[0], scope.EXCLUDE)
        self.assertEqual(self.v(category="기타-기타", title="직원에 대한 차별")[0], scope.REVIEW)

    def test_the_word_user_alone_is_not_an_employment_context(self):
        self.assertEqual(self.v(title="서비스 사용자에 대한 성희롱", category="기타-성별")[0], scope.REVIEW)
        self.assertEqual(self.v(title="사업주의 성희롱", category="기타-성별")[0], scope.KEEP)

    def test_harassment_without_employment_context_goes_to_review(self):
        for kw in ({"summary": "성희롱 2차 피해예방을 권고한다"}, {"title": "학교 교사의 성희롱", "category": "기타-성별"},
                   {"order": "피해자에게 성희롱 예방 교육을", "category": "교육시설의 이용-성별"}):
            self.assertEqual(self.v(**kw)[0], scope.REVIEW, kw)

    def test_bullying_outside_the_workplace_is_out(self):
        for title in ("군대 내 갑질과 괴롭힘 등", "장애 학생에 대한 장애 학교 교사의 괴롭힘", "의무소방원 근무시 선임들에 의한 괴롭힘"):
            self.assertEqual(self.v(category="언어적 폭력-폭언 욕설 등", title=title)[0], scope.EXCLUDE, title)
        self.assertEqual(self.v(category="배치-기타", title="선임의 괴롭힘")[0], scope.KEEP)

    def test_employment_stage_category_is_kept(self):
        for category in ("모집-장애", "채용-성별", "임금지급-사회적신분", "해고-인종", "배치-기타", "퇴직-나이",
                         "모집·채용-나이", "모집/채용-성별", "임금외 금품지급-성별", "정년-나이", "승진-성별"):
            self.assertEqual(self.v(category=category), (scope.KEEP, "고용차별"), category)

    def test_real_category_list_non_employment_stages_are_out(self):
        for category in ("언어적 폭력-폭언 욕설 등", "입원절차위반-강제이송", "학교폭력-폭행", "법령제도개선", "기타-기타", ""):
            self.assertEqual(self.v(category=category)[0], scope.EXCLUDE, category)

    def test_service_stage_is_out_even_when_the_title_says_employment_discrimination(self):
        for category in ("재화의 공급이용-기타", "용역의 공급이용-나이", "교통수단의 공급이용-장애", "교육시설의 이용-학벌/학력",
                         "주거시설의 공급이용-장애", "직업훈련기관의 이용-나이"):
            self.assertEqual(self.v(category=category, title="종사자에 대한 임금차별")[0], scope.EXCLUDE, category)

    def test_title_rule_and_conditional_education_go_to_review(self):
        for title in ("공동생활가정 종사자에 대한 임금차별", "공직유관단체의 공무직에 대한 유연근무 적용 차별", "고용 차별"):
            self.assertEqual(self.v(category="기타-사회적신분", title=title)[0], scope.REVIEW, title)
        self.assertEqual(self.v(category="교육-나이", title="지방공무원 교육 시 50세 이하 제한")[0], scope.REVIEW)
        self.assertEqual(self.v(category="교육-장애", title="장애특례전형 실기시험 시 장애인 차별 등")[0], scope.EXCLUDE)
        # 정책·의견표명 문서는 사건명 규칙에서 뺀다
        self.assertEqual(self.v("23정책0033", "", "고용상 연령차별금지 법안에 대한 의견표명")[0], scope.EXCLUDE)

    def test_human_rights_violation_and_policy_documents_are_out(self):
        self.assertEqual(self.v("04진인0000412", "기타-기타-모든기본권", "외부교통권등인권침해")[0], scope.EXCLUDE)
        self.assertEqual(self.v("22정책0023", "", "청소년 노동인권 증진을 위한 제도개선 권고")[0], scope.EXCLUDE)
        self.assertEqual(self.v("19진정0414800", "수사절차 위반-불심검문/임의동행-12조_신체의자유", "불심검문")[0], scope.EXCLUDE)

    def test_a_word_only_in_the_long_body_does_not_pull_a_decision_in(self):
        body = dict(load("nhrck_human_rights_case"), 결정례전문="이 사건 본문에는 성희롱·직장 내 괴롭힘·고용차별 이 한 번씩 나온다")
        self.assertEqual(com.scope_verdict("nhrck", com.scoped_fields("nhrck", body)).verdict, scope.EXCLUDE)


class PpcScopeTest(unittest.TestCase):
    def v(self, title="시정조치", summary="", order="", body=""):
        got = scope.ppc_verdict(title, summary, order, body)
        return got.verdict, got.reason

    def test_worker_or_employee_in_the_title_is_kept(self):
        self.assertEqual(self.v("경찰청 직원의 개인정보 처리에 관한 질의 건"), (scope.KEEP, "제목에 근로자·직원"))
        self.assertEqual(self.v("「외국인근로자의 고용 등에 관한 법률 시행규칙」 개정안에 관한 건")[0], scope.KEEP)

    def test_information_expression_without_a_title_word_goes_to_review(self):
        self.assertEqual(self.v(body="사업자로서 근로자의 개인정보를 처리하는")[0], scope.REVIEW)
        self.assertEqual(self.v(order="소속 직원의 성명, 생년월일을 이용할 수 있다.")[0], scope.REVIEW)
        self.assertEqual(self.v(summary="소속 직원의 주민등록번호를 수집할 수 없다")[0], scope.REVIEW)

    def test_plain_words_in_order_or_summary_do_not_count(self):
        self.assertEqual(self.v(order="전 직원을 대상으로 개인정보 보호 교육을 실시할 것")[0], scope.EXCLUDE)
        self.assertEqual(self.v(summary="전 직원 대상 교육을 실시할 것")[0], scope.EXCLUDE)
        self.assertEqual(self.v(order="소속 직원을 통해 현장점검을 실시할 것")[0], scope.EXCLUDE)

    def test_protection_education_and_handler_wordings_are_not_worker_information(self):
        for text in ("임직원 개인정보보호 교육을 실시할 것", "직원의 개인정보 보호 조치를 이행할 것", "임직원 개인정보 교육",
                     "직원의 개인정보 취급 권한을 제한할 것", "직원 개인정보처리시스템 접근통제", "직원이 개인정보 처리자로서"):
            self.assertEqual(self.v(order=text)[0], scope.EXCLUDE, text)
        self.assertEqual(self.v(order="직원의 개인정보를 수집하였다")[0], scope.REVIEW)

    def test_assessment_of_a_law_amendment_is_judged_by_the_body_only(self):
        title = "「근로자퇴직급여 보장법 시행령」 일부개정안에 대한 개인정보 침해요인 평가에 관한 건"
        self.assertEqual(self.v(title, order="원안 동의한다", body="별지 서식")[0], scope.EXCLUDE)
        self.assertEqual(self.v(title, order="원안 동의한다", body="근로자의 주민등록번호를 수집한다")[0], scope.REVIEW)

    def test_hiring_alone_in_the_title_goes_to_review(self):
        self.assertEqual(self.v("채용정보 활용에 관한 건"), (scope.REVIEW, "제목에 채용"))
        self.assertEqual(self.v("직원 채용 관련 개인정보 처리 건")[0], scope.KEEP)
        self.assertEqual(self.v("「채용절차법」 개정안 침해요인 평가에 관한 건")[0], scope.EXCLUDE)

    def test_unspaced_employee_words_count_but_school_staff_do_not(self):
        for text in ("계약직원의 주민등록번호", "소속직원의 영상정보", "사무직원 개인정보"):
            self.assertEqual(self.v(body=text)[0], scope.REVIEW, text)
        self.assertEqual(self.v(body="교직원의 개인정보")[0], scope.EXCLUDE)

    def test_summary_header_is_cut_only_when_it_fits_from_start_to_date(self):
        head = ("안건번호 : 제2024-008-182호안건명 : 개인정보보호 법규 위반행위에 대한 시정조치에 관한 건"
                "신청인 : 주식회사 가나다사업자등록번호 : 123-45-67890대표자 : 홍길동의결연월일 : 2023. 2 .22.")
        self.assertEqual(scope.clean_ppc_summary(head), ("", False))
        self.assertEqual(scope.clean_ppc_summary(head + "요지 문장"), ("요지 문장", False))
        self.assertEqual(scope.clean_ppc_summary("안건번호 : 제1호안건명 : 가신청인 : 나의결연월일 : 2016년 3월 14일 요지"), ("요지", False))
        self.assertEqual(scope.clean_ppc_summary("개인정보 처리 요지 문장"), ("개인정보 처리 요지 문장", False))

    def test_summary_is_dropped_whole_when_the_header_does_not_fit(self):
        for text in ("안건번호 : 제2024-1호안건명 : 시정조치 건신청인 : ○○주식회사대표자 : 홍길동",
                     "신청인 : ○○주식회사에 대하여 다음과 같이 명한다.",
                     "안건번호 : 제1호안건명 : 가의결연월일 : 날짜없음 신청인 : 나",
                     "요지 문장 신청인 : 뒤",
                     "안건번호 : 제1호안건명 : 가의결연월일 : 2016. 3. 14. 피신청인 : 홍길동 외 1명"):
            self.assertEqual(scope.clean_ppc_summary(text), ("", True), text)

    def test_party_lists_are_removed_up_to_the_next_annex(self):
        text = "<별지 1>○ 진정인 명단 1. 박○○ 2. 정○○ ○ 피해자 명단 1. 이○○<별지 2>관련 규정 1. 헌법 제11조"
        self.assertEqual(scope.strip_party_lists(text), "<별지 1> <별지 2>관련 규정 1. 헌법 제11조")
        self.assertEqual(scope.strip_party_lists("<별지>관련 규정 1. 헌법"), "<별지>관련 규정 1. 헌법")

    def test_party_list_stops_at_the_end_of_the_items_and_keeps_what_follows(self):
        text = "<별지 1>○ 진정인 명단 1. 박○○ 2. 정○○ 3. 이○○\n\n관련 규정 1. 헌법 제11조 2. 국가인권위원회법 제2조"
        self.assertEqual(scope.strip_party_lists(text), "<별지 1>\n\n관련 규정 1. 헌법 제11조 2. 국가인권위원회법 제2조")
        same_line = "○ 피해자 명단 1. 김○○ 외 3명 2. 최○○ 관련 규정 1. 헌법"
        self.assertEqual(scope.strip_party_lists(same_line), "관련 규정 1. 헌법")
        self.assertEqual(scope.strip_party_lists("결과 ○ 피해자 명단\n별도 설명이 이어진다"), "결과 \n별도 설명이 이어진다")

    def test_null_string_is_empty(self):
        self.assertEqual(scope.clean_null("null"), "")
        self.assertEqual(scope.clean_null(None), "")
        self.assertEqual(scope.clean_null(" 안건 "), "안건")


class ParseTest(unittest.TestCase):
    def test_nhrck_fields_and_no_party_information(self):
        d = com.parse_decision("nhrck", load("nhrck_decision"), "2782")
        self.assertEqual(d.doc_id, "nhrck_2782")
        self.assertEqual(d.title, "기간제교원의 고정급 적용으로 인한 차별")
        self.assertEqual(d.metadata["scope_reason"], "고용차별")
        self.assertEqual(d.metadata["category"], "임금지급-사회적신분")
        self.assertEqual(d.metadata["committee"], "국가인권위원회")
        self.assertEqual(d.metadata["meeting_type"], "차별시정위원회")
        self.assertRegex(d.metadata["decided_at"], r"^\d{4}-\d{2}-\d{2}$")
        stored = json.dumps([d.metadata, d.sections, d.title, d.sub_title], ensure_ascii=False)
        for party in (load("nhrck_decision")["신청인"], load("nhrck_decision")["피신청인"]):
            self.assertNotIn(party, stored)

    def test_ppc_nested_body_null_title_and_meeting_name(self):
        body = dict(load("ppc_decision"), 안건명="null", 회의종류="제 1 소 위 원 회")
        d = com.parse_decision("ppc", body, "10119")
        self.assertTrue(d.title.startswith("개인정보보호위원회 결정 10119"))
        self.assertNotIn("null", d.title + d.sub_title)
        self.assertEqual(d.metadata["meeting_type"], "제1소위원회")
        self.assertEqual(com.parse_decision("ppc", dict(body, 결정="결\t정"), "1").metadata["decision_type"], "결정")
        self.assertNotIn("신청인", [name for name, _ in d.sections] + list(d.metadata))

    def test_summaries_repeating_each_other_keep_the_longer_one_and_the_order_stays(self):
        base = dict(load("nhrck_decision"), 주문요지="", 주문="요지 문장입니다.")
        for 결정요지, 판단요지, kept in (("요지 문장입니다.", "요지 문장입니다. 그리고 판단 이유", "판단요지"),   # 짧은 쪽이 긴 쪽에 들어 있음
                                      ("요지 문장입니다. 그리고 판단 이유", "요지 문장입니다.", "결정요지"),
                                      ("같은 말", "같은 말", "결정요지"),                                # 같으면 결정요지만
                                      ("[1] 쟁점 머리말", "판단 문장", None)):                           # 서로 다르면 둘 다
            d = com.parse_decision("nhrck", dict(base, 결정요지=결정요지, 판단요지=판단요지), "1")
            names = [n for n, _ in d.sections]
            self.assertEqual([n for n in names if n in ("결정요지", "판단요지")],
                             [kept] if kept else ["결정요지", "판단요지"], (결정요지, 판단요지))
            self.assertIn("주문", names)      # 주문은 요지와 같아도 빼지 않는다

    def test_party_list_in_the_annex_is_not_stored(self):
        body = dict(load("nhrck_decision"), 별지="<별지 1>○ 진정인 명단 1. 박○○ ○ 피해자 명단 1. 이○○<별지 2>관련 규정 1. 헌법")
        sections = dict(com.parse_decision("nhrck", body, "1").sections)
        self.assertNotIn("명단", sections["별지"])
        self.assertIn("관련 규정", sections["별지"])

    def test_body_is_missing_when_the_reason_is_short_even_if_summaries_are_long(self):
        body = dict(load("nhrck_human_rights_case"), 결정요지="가" * 700, 판단요지="나" * 700, 이유="", 주문="", 별지="")
        self.assertTrue(com.parse_decision("nhrck", body, "1").body_excluded)
        self.assertFalse(com.parse_decision("nhrck", dict(body, 이유="다" * 600), "1").body_excluded)
        stub = dict(load("ppc_decision"), 이유="별지와 같다.이상과 같은 이유로 주문과 같이 의결한다.", 별지="", 주문="라" * 800)
        self.assertTrue(com.parse_decision("ppc", stub, "1").body_excluded)
        self.assertFalse(com.parse_decision("ppc", dict(stub, 별지="마" * 600), "1").body_excluded)

    def test_repeated_summary_does_not_inflate_the_body_length(self):
        text = "가" * 200
        body = dict(load("nhrck_human_rights_case"), 결정요지=text, 판단요지=text, 주문요지="", 주문="", 이유="다" * 250, 별지="")
        self.assertTrue(com.parse_decision("nhrck", body, "1").body_excluded)      # 요지를 한 번만 세면 450자(<500)
        self.assertFalse(com.parse_decision("nhrck", dict(body, 판단요지="나" * 200), "1").body_excluded)   # 다른 글이면 650자

    def test_parse_date_accepts_compact_dates(self):
        self.assertEqual(com.parse_date("20080519"), "2008-05-19")
        self.assertIsNone(com.parse_date("20081340"))
        self.assertIsNone(com.parse_date("2008"))

    def test_list_rows(self):
        row = com.parse_list_row("nhrck", {"결정문일련번호": "2108", "사건명": "채용 시 응시연령 제한", "의결일자": "2008.05.19"})
        self.assertEqual((row["doc_id"], row["date"]), ("nhrck_2108", "2008-05-19"))
        row = com.parse_list_row("ppc", {"결정문일련번호": "10119", "안건명": "", "의결일": "2025.9.24."})
        self.assertEqual((row["doc_id"], row["name"], row["date"]), ("ppc_10119", "ppc_10119", "2025-09-24"))


PPC_KEEP = dict(load("ppc_decision"), 안건명="경찰청 직원의 개인정보 처리에 관한 질의 건")
BLANK = {"결정문일련번호": "1", "데이터기준일시": "2026-12-09"}


class ScrapeTest(unittest.TestCase):
    def setUp(self):
        self.db = FakeDB()
        patcher = patch("scripts.core.database.mongo_client.get_mongo_db", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        com._indexed.clear()

    def scrape(self, target, seq, body, store):
        item = {"target": target, "seq": seq, "doc_id": f"{target}_{seq}"}
        return com.scrape_one(item, get=detail_get(target, body), store=store)

    def test_kept_decision_is_saved_in_its_own_collection_with_public_page(self):
        store = Store()
        result = self.scrape("nhrck", "2782", load("nhrck_decision"), store)
        self.assertEqual(result, {"doc_id": "nhrck_2782", "status": "success", "action": "insert"})
        rows = self.db["nhrck_decision"].docs
        self.assertEqual(rows[0]["metadata"]["source_url"], "https://www.law.go.kr/LSW/nhrckInfoP.do?nhrckSeq=2782&mode=3")
        self.assertEqual(rows[0]["metadata"]["scope_reason"], "고용차별")
        self.assertEqual(store.verdicts, {})

    def test_excluded_is_not_saved_and_is_remembered(self):
        store = Store()
        result = self.scrape("nhrck", "956", load("nhrck_human_rights_case"), store)
        self.assertEqual((result["status"], result["action"]), ("success", "no_change"))
        self.assertEqual(self.db["nhrck_decision"].docs, [])
        self.assertEqual(store.verdicts, {"nhrck_956": ("out", {})})

    def test_review_is_not_saved_and_keeps_the_columns_for_the_list(self):
        store = Store()
        body = dict(load("nhrck_decision"), 분류명="기타-사회적신분", 사건명="공무직에 대한 유연근무 적용 차별")
        result = self.scrape("nhrck", "7", body, store)
        self.assertEqual((result["action"], result.get("review")), ("no_change", True))
        self.assertEqual(self.db["nhrck_decision"].docs, [])
        verdict, info = store.verdicts["nhrck_7"]
        self.assertEqual(verdict, "review")
        self.assertEqual(info["title"], "공무직에 대한 유연근무 적용 차별")
        self.assertEqual(info["source_url"], "https://www.law.go.kr/LSW/nhrckInfoP.do?nhrckSeq=7&mode=3")
        self.assertNotIn("신청인", json.dumps(info, ensure_ascii=False))

    def test_ppc_three_tiers_and_nested_detail(self):
        store = Store()
        self.assertEqual(self.scrape("ppc", "5801", load("ppc_assessment"), store)["action"], "no_change")
        self.assertEqual(store.verdicts["ppc_5801"][0], "out")
        review = self.scrape("ppc", "1081", load("ppc_decision"), store)    # 본문 표현만(제목에 직원 말 없음)
        self.assertEqual((review["action"], review.get("review")), ("no_change", True))
        self.assertEqual(store.verdicts["ppc_1081"][0], "review")
        self.assertEqual(self.db["ppc_decision"].docs, [])
        self.assertEqual(self.scrape("ppc", "203", PPC_KEEP, store)["action"], "insert")
        self.assertEqual(self.db["ppc_decision"].docs[0]["metadata"]["source_url"],
                         "https://www.law.go.kr/LSW/ppcInfoP.do?ppcSeq=203&mode=8")

    def test_dropped_summary_section_is_not_stored(self):
        body = dict(PPC_KEEP, 결정요지="안건번호 : 제1호안건명 : 가신청인 : 홍길동")
        result = self.scrape("ppc", "203", body, Store())
        self.assertEqual(result, {"doc_id": "ppc_203", "status": "success", "action": "insert"})
        self.assertNotIn("결정요지", [r["doc_type"] for r in self.db["ppc_decision"].docs])
        self.assertNotIn("홍길동", json.dumps(self.db["ppc_decision"].docs, ensure_ascii=False))

    def test_manual_in_is_saved_without_judging_and_survives_a_rescrape(self):
        store = Store()
        store.manual["nhrck_956"] = "in"
        result = self.scrape("nhrck", "956", load("nhrck_human_rights_case"), store)     # 자동 판정은 제외일 건
        self.assertEqual(result["action"], "insert")
        self.assertEqual(self.db["nhrck_decision"].docs[0]["metadata"]["scope_reason"], "검토 후 추가")
        self.assertEqual(store.verdicts, {})

    def test_collect_items_carries_manual_decisions_and_skips_out(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        coll = FakeScopeColl()
        store = ScopeCheckStore("nhrck_decision", scope.SCOPE_RULE_VERSION, db={"lawgokr_scope_checks": coll})
        store.save_manual("nhrck_1", "out")
        store.save_manual("nhrck_2", "in")
        rows = [{"결정문일련번호": str(i), "사건명": "사건", "의결일자": "2024.01.0%d" % i} for i in (1, 2, 3)]
        with patch.object(com, "search", return_value=iter(rows)):
            items = com.collect_items(("nhrck",), get=lambda *a, **k: None, store=store)
        self.assertEqual({i["doc_id"]: i["manual"] for i in items}, {"nhrck_2": "in", "nhrck_3": None})
        # item 에 manual 이 있으면 scrape_one 이 다시 읽지 않는다
        fresh = Store()
        fresh.manual_verdict = lambda doc_id: (_ for _ in ()).throw(AssertionError("re-read"))
        item = dict(items[1], target="nhrck")
        self.assertEqual(com.scrape_one(item, get=detail_get("nhrck", load("nhrck_decision")), store=fresh)["action"], "insert")

    def test_unreadable_scope_records_skip_the_run_as_one_failure(self):
        class Broken:
            def load_records(self, ids):
                raise RuntimeError("db down")
        rows = [{"결정문일련번호": "1", "사건명": "사건", "의결일자": "2024.01.01"}]
        with patch.object(com, "search", return_value=iter(rows)), patch.object(com, "record_failure") as failed:
            self.assertEqual(com.collect_items(("nhrck",), get=lambda *a, **k: None, store=Broken()), [])
        self.assertEqual(failed.call_count, 1)
        self.assertTrue(failed.call_args[0][0].startswith("scope-load:"))

    def test_manual_out_is_skipped_without_fetching_or_recording(self):
        store = Store()
        store.manual["nhrck_2782"] = "out"
        calls = []
        item = {"target": "nhrck", "seq": "2782", "doc_id": "nhrck_2782"}
        result = com.scrape_one(item, get=lambda *a, **k: calls.append(1), store=store)
        self.assertEqual((result["action"], calls, store.verdicts, self.db["nhrck_decision"].docs), ("no_change", [], {}, []))

    def test_is_stored_only_reads(self):
        self.assertFalse(com.is_stored("nhrck_decision", "nhrck_1"))
        self.assertEqual((self.db["nhrck_decision"].index_calls, self.db["nhrck_decision"].docs), (0, []))

    def test_refill_keeps_the_stored_scope_reason(self):
        store = Store()
        self.scrape("nhrck", "2782", load("nhrck_decision"), store)
        for row in self.db["nhrck_decision"].docs:
            row["metadata"]["scope_reason"] = "사람이 붙인 이유"
        self.scrape("nhrck", "2782", dict(load("nhrck_decision"), 사건명="무관한 사건", 분류명="기타-기타"), store)
        self.assertEqual({r["metadata"].get("scope_reason") for r in self.db["nhrck_decision"].docs}, {"사람이 붙인 이유"})

    def test_stored_document_is_refilled_without_judging_and_leaves_no_record(self):
        store = Store()
        self.assertEqual(self.scrape("nhrck", "2782", load("nhrck_decision"), store)["action"], "insert")
        body = dict(load("nhrck_decision"), 분류명="기타-기타", 사건명="무관한 사건")        # 지금 기준으로는 제외일 내용
        result = self.scrape("nhrck", "2782", body, store)                                # save_incomplete 재수집
        self.assertEqual(result["action"], "insert")
        self.assertEqual(store.verdicts, {})                                              # 기록은 그대로(새로 쓰지 않음)
        self.assertIn("무관한 사건", json.dumps(self.db["nhrck_decision"].docs, ensure_ascii=False, default=str))   # 새 내용으로 채움

    def test_record_write_failure_fails_the_document(self):
        store = Store()
        store.fail_writes = True
        result = self.scrape("nhrck", "956", load("nhrck_human_rights_case"), store)
        self.assertEqual(result["status"], "failed")
        self.assertIn("RuntimeError", result["error"])

    def test_missing_inner_block_names_it_in_the_error(self):
        item = {"target": "ppc", "seq": "1", "doc_id": "ppc_1"}

        def get(url, params=None, timeout=None, **_):
            return Response({"PpcService": {"기타": "x"}})

        with patch("scripts.core.run_report.time.sleep"):
            result = com.scrape_one(item, get=get, store=Store())
        self.assertIn("PpcService.의결서", result["error"])

    def test_empty_or_unwrapped_detail_is_a_failure_not_a_record(self):
        store = Store()
        for target in ("nhrck", "ppc"):
            item = {"target": target, "seq": "1", "doc_id": f"{target}_1"}

            def get(url, params=None, timeout=None, **_):
                return Response({f"{target.capitalize()}Service": {"의결서": {}} if target == "ppc" else {}})

            with patch("scripts.core.run_report.time.sleep"):
                result = com.scrape_one(item, get=get, store=store)
            self.assertEqual(result["status"], "failed", target)
        self.assertEqual(store.verdicts, {})

    def test_records_use_their_own_rule_version(self):
        self.assertEqual(com.skip_store("nhrck_decision").fingerprint, scope.SCOPE_RULE_VERSION)
        self.assertEqual(com.skip_store("ppc_decision").fingerprint, scope.SCOPE_RULE_VERSION)
        self.assertEqual(com.skip_store("nlrc_decision").fingerprint, com.SKIP_RULE_VERSION)
        self.assertEqual(com.skip_store("committee_decision").fingerprint, com.SKIP_RULE_VERSION)


class ReviewToolTest(unittest.TestCase):
    def setUp(self):
        from scripts.core import committee_review as tool
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        self.tool = tool
        self.colls = {}

        def store_for(collection):
            coll = self.colls.setdefault(collection, FakeScopeColl())
            return ScopeCheckStore(collection, scope.SCOPE_RULE_VERSION, db={"lawgokr_scope_checks": coll})

        self.store_for = store_for
        self.db = FakeDB()
        patcher = patch("scripts.core.database.mongo_client.get_mongo_db", return_value=self.db)
        patcher.start()
        self.addCleanup(patcher.stop)
        com._indexed.clear()

    def test_review_table_lists_review_records_as_markdown(self):
        self.store_for("nhrck_decision").save_verdict("nhrck_7", "review", reason="사건명이 고용 차별", title="공무직 | 차별",
                                                      case_number="23진정1", decided_at="2023-05-01", source_url="https://x/7")
        self.store_for("ppc_decision").save_verdict("ppc_9", "review", reason="판정 칸 없음", source_url="https://x/9")
        self.store_for("ppc_decision").save_verdict("ppc_10", "out")
        table = self.tool.review_table(self.tool.review_rows(["nhrck", "ppc"], self.store_for))
        self.assertIn("| nhrck | nhrck_7 | 23진정1 | 공무직 / 차별 | 2023-05-01 | 사건명이 고용 차별 | [보기](https://x/7) |", table)
        self.assertIn("(제목 없음)", table)
        self.assertNotIn("ppc_10", table)

    def test_add_previews_by_default_and_saves_with_apply_marking_added(self):
        body = dict(load("nhrck_decision"), 분류명="기타-사회적신분", 사건명="공무직에 대한 유연근무 적용 차별")
        get = detail_get("nhrck", body)
        out = self.tool.add_docs(["nhrck_7"], False, get=get, store_for=self.store_for)
        self.assertEqual((len(out["preview"]), out["added"], self.db["nhrck_decision"].docs), (1, [], []))
        out = self.tool.add_docs(["nhrck_7"], True, get=get, store_for=self.store_for)
        self.assertEqual((out["added"], out["failed"]), (["nhrck_7"], []))
        self.assertEqual(self.db["nhrck_decision"].docs[0]["metadata"]["scope_reason"], "검토 후 추가")
        rec = self.colls["nhrck_decision"].docs["nhrck_7"]
        self.assertEqual((rec["verdict"], rec["in_scope"]), ("in", True))

    def test_reject_only_takes_review_records_and_keeps_the_decision_across_versions(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        store = self.store_for("nhrck_decision")
        store.save_verdict("nhrck_7", "review", reason="r")
        store.save_verdict("nhrck_8", "out")
        store.save_manual("nhrck_9", "in")                        # 이미 저장한 문서
        out = self.tool.reject_docs(["nhrck_7"], False, target="nhrck", store_for=self.store_for)
        self.assertEqual((len(out["preview"]), out["rejected"]), (1, []))
        self.assertEqual(self.colls["nhrck_decision"].docs["nhrck_7"]["verdict"], "review")
        out = self.tool.reject_docs(["nhrck_7", "nhrck_8", "nhrck_9", "ppc_9"], True, target="nhrck",
                                    store_for=self.store_for)
        self.assertEqual(out["rejected"], ["nhrck_7"])
        self.assertEqual([f["doc_id"] for f in out["failed"]], ["nhrck_8", "nhrck_9", "ppc_9"])
        self.assertIn("검토 대기가 아님(현재 판정: in)", out["failed"][1]["error"])
        self.assertEqual(self.colls["nhrck_decision"].docs["nhrck_9"]["manual_verdict"], "in")   # 저장된 문서는 그대로
        self.assertNotIn("ppc_decision", self.colls)
        newer = ScopeCheckStore("nhrck_decision", "v-next", db={"lawgokr_scope_checks": self.colls["nhrck_decision"]})
        self.assertEqual(newer.load(["nhrck_7"]), {"nhrck_7": False})      # 판 번호를 올려도 제외 유지

    def test_reject_takes_a_document_with_no_record_and_later_collection_skips_it(self):
        # 빈 응답으로 계속 실패하던 문서(기록 없음)도 사람이 제외로 정할 수 있다
        get = detail_get("nhrck", load("nhrck_decision"))
        out = self.tool.reject_docs(["nhrck_11"], False, target="nhrck", store_for=self.store_for, get=get)
        self.assertEqual(out["preview"], [{"doc_id": "nhrck_11", "note": "기록 없음 — 상세 확인됨"}])   # 미리 보기는 쓰지 않는다
        self.assertEqual(self.colls["nhrck_decision"].docs, {})
        out = self.tool.reject_docs(["nhrck_11"], True, target="nhrck", store_for=self.store_for, get=get)
        self.assertEqual((out["rejected"], out["failed"]), (["nhrck_11"], []))
        store = self.store_for("nhrck_decision")
        self.assertEqual(store.load(["nhrck_11"]), {"nhrck_11": False})
        calls = []
        item = {"target": "nhrck", "seq": "11", "doc_id": "nhrck_11"}
        result = com.scrape_one(item, get=lambda *a, **k: calls.append(1), store=store)
        self.assertEqual((result["action"], calls), ("no_change", []))

    def test_reject_refuses_a_document_whose_detail_does_not_exist(self):
        def missing(url, params=None, timeout=None, **_):
            return Response({"NhrckService": {}})
        with patch("scripts.core.run_report.time.sleep"):
            out = self.tool.reject_docs(["nhrck_99999"], True, target="nhrck", store_for=self.store_for, get=missing)
        self.assertEqual((out["rejected"], len(out["failed"])), ([], 1))
        self.assertIn("상세도 확인하지 못함", out["failed"][0]["error"])
        self.assertEqual(self.colls["nhrck_decision"].docs, {})

    def test_reject_treats_an_old_version_record_like_no_record(self):
        from scripts.core.lawgokr_openapi import ScopeCheckStore
        old = ScopeCheckStore("nhrck_decision", "old-v", db={"lawgokr_scope_checks": self.colls.setdefault("nhrck_decision", FakeScopeColl())})
        old.save_verdict("nhrck_15", "out")
        old.save_verdict("nhrck_16", "review")
        get = detail_get("nhrck", load("nhrck_decision"))
        out = self.tool.reject_docs(["nhrck_15", "nhrck_16"], False, target="nhrck", store_for=self.store_for, get=get)
        self.assertEqual([p["note"] for p in out["preview"]], ["옛 판 기록 — 상세 확인됨"] * 2)
        out = self.tool.reject_docs(["nhrck_15"], True, target="nhrck", store_for=self.store_for, get=get)
        self.assertEqual(out["rejected"], ["nhrck_15"])
        # 현재 판의 제외(out) 기록은 여전히 거절
        self.store_for("nhrck_decision").save_verdict("nhrck_17", "out")
        out = self.tool.reject_docs(["nhrck_17"], True, target="nhrck", store_for=self.store_for, get=get)
        self.assertEqual(len(out["failed"]), 1)

    def test_reject_refuses_a_stored_document(self):
        out = self.tool.reject_docs(["nhrck_12"], True, target="nhrck", store_for=self.store_for,
                                    is_stored=lambda collection, doc_id: True)
        self.assertEqual((out["rejected"], len(out["failed"])), ([], 1))
        self.assertIn("이미 저장된 문서", out["failed"][0]["error"])
        self.assertEqual(self.colls["nhrck_decision"].docs, {})

    def test_a_failed_record_write_is_reported_as_failed(self):
        class Broken:
            fingerprint = scope.SCOPE_RULE_VERSION

            def record(self, doc_id):
                return {"verdict": "review", "fingerprint": scope.SCOPE_RULE_VERSION}

            def save_manual(self, *a, **k):
                raise RuntimeError("db down")
        out = self.tool.reject_docs(["nhrck_7"], True, store_for=lambda c: Broken(), is_stored=lambda c, d: False)
        self.assertEqual((out["rejected"], len(out["failed"])), ([], 1))

    def test_adapter_admit_refuses_an_id_of_another_collection(self):
        out = self.tool.add_docs(["ppc_9"], True, only="nhrck", get=detail_get("nhrck", load("nhrck_decision")),
                                 store_for=self.store_for)
        self.assertEqual((out["added"], len(out["failed"])), ([], 1))
        self.assertEqual(self.db["nhrck_decision"].docs, [])

    def test_scope_review_registers_both_committee_collections_with_the_shared_flags(self):
        from scripts.tools import scope_review
        for name in ("nhrck_decision", "ppc_decision"):
            self.assertEqual(set(scope_review.ADAPTERS[name]), {"list", "admit", "reject"})
        calls = []
        with patch.object(self.tool, "add_docs", side_effect=lambda ids, apply, only=None, **k: calls.append((ids, apply, only)) or
                          {"added": [], "preview": [], "failed": []}):
            self.assertEqual(scope_review.main(["admit", "--collection", "ppc_decision", "--ids", "ppc_9"]), 0)
            self.assertEqual(scope_review.main(["admit", "--collection", "ppc_decision", "--ids", "ppc_9", "--apply"]), 0)
        self.assertEqual(calls, [(["ppc_9"], False, "ppc"), (["ppc_9"], True, "ppc")])

    def test_add_rejects_ids_that_are_not_scoped_targets(self):
        with self.assertRaises(ValueError):
            self.tool.split_doc_id("nlrc_12")
        self.assertEqual(self.tool.split_doc_id("ppc_10899"), ("ppc", "10899"))


class EmptySourceRuleTest(unittest.TestCase):
    NOW = datetime(2026, 12, 20, 12, 0, tzinfo=timezone(timedelta(hours=9)))

    def test_count_and_confirm(self):
        self.assertEqual([scope.next_empty_count(p) for p in (None, 0, 1, 2)], [1, 1, 2, 3])
        self.assertEqual([scope.empty_source_confirmed(c) for c in (0, 1, 2, 3, 4)], [False, False, False, True, True])

    def test_same_kst_day_does_not_count_again(self):
        today_morning = datetime(2026, 12, 20, 0, 5, tzinfo=timezone(timedelta(hours=9))).isoformat()
        yesterday_late = datetime(2026, 12, 19, 23, 55, tzinfo=timezone(timedelta(hours=9))).isoformat()
        utc_same_kst_day = datetime(2026, 12, 19, 16, 0, tzinfo=timezone.utc).isoformat()  # KST 12-20 01:00
        self.assertEqual(scope.next_empty_count(2, today_morning, self.NOW), 2)
        self.assertEqual(scope.next_empty_count(2, utc_same_kst_day, self.NOW), 2)
        self.assertEqual(scope.next_empty_count(2, yesterday_late, self.NOW), 3)
        self.assertEqual(scope.next_empty_count(None, today_morning, self.NOW), 1)
        self.assertEqual(scope.next_empty_count(2, "깨진 값", self.NOW), 3)

    def test_skip_within_seven_days_then_recheck(self):
        def at(days):
            return (self.NOW - timedelta(days=days)).isoformat()
        skipped = lambda verdict, when: scope.empty_source_skipped(verdict, when, self.NOW)
        self.assertTrue(skipped("empty_source", at(0)))
        self.assertTrue(skipped("empty_source", at(6.9)))
        self.assertFalse(skipped("empty_source", at(7)))
        self.assertFalse(skipped("empty_source", at(30)))
        self.assertFalse(skipped("empty_source", None))
        self.assertFalse(skipped("empty_source", "깨진 값"))
        self.assertFalse(skipped("out", at(0)))


class EmptySourceFlowTest(unittest.TestCase):
    def test_same_day_rerun_does_not_confirm_then_next_day_does(self):
        store = Store()
        kst = timezone(timedelta(hours=9))
        store.empty["ppc_11117"] = {"verdict": "empty_pending", "empty_count": 2,
                                    "empty_at": datetime.now(kst).isoformat()}
        item = {"target": "ppc", "seq": "11117", "doc_id": "ppc_11117", "empty": store.empty["ppc_11117"]}
        result = self.run_once(store, {"안건명": ""}, item)
        self.assertEqual(result["status"], "failed")   # 오늘 이미 센 문서 — 하루에 확정되지 않는다
        self.assertEqual(store.empty["ppc_11117"]["empty_count"], 2)
        item["empty"] = {"verdict": "empty_pending", "empty_count": 2, "empty_at": (datetime.now(kst) - timedelta(days=1)).isoformat()}
        result = self.run_once(store, {"안건명": ""}, item)
        self.assertEqual((result["status"], result["empty_source"], result["empty_new"]), ("success", True, True))


    def setUp(self):
        patcher = patch("scripts.core.database.mongo_client.get_mongo_db", return_value=FakeDB())
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_once(self, store, body, item=None):
        item = item or {"target": "ppc", "seq": "11117", "doc_id": "ppc_11117"}

        def get(url, params=None, timeout=None, **_):
            return Response({"PpcService": {"의결서": body}})
        with patch("scripts.core.run_report.time.sleep"):
            return com.scrape_one(item, get=get, store=store)

    def test_third_consecutive_empty_becomes_empty_source_and_succeeds(self):
        store = Store()
        for n in (1, 2):
            result = self.run_once(store, {"안건명": ""})
            self.assertEqual(result["status"], "failed")
            self.assertEqual(store.empty["ppc_11117"]["verdict"], "empty_pending")
            self.assertEqual(store.empty["ppc_11117"]["empty_count"], n)
        result = self.run_once(store, {"안건명": ""})
        self.assertEqual((result["status"], result.get("empty_source")), ("success", True))
        self.assertEqual(store.empty["ppc_11117"]["verdict"], "empty_source")
        # 7일 뒤 재확인에서도 비면 계속 성공(건너뜀), 횟수는 이어서 센다
        result = self.run_once(store, {"안건명": ""})
        self.assertEqual(result["status"], "success")
        self.assertEqual(store.empty["ppc_11117"]["empty_count"], 4)

    def test_filled_response_resets_count(self):
        store = Store()
        self.run_once(store, {"안건명": ""})
        self.assertIn("ppc_11117", store.empty)
        item = {"target": "ppc", "seq": "11117", "doc_id": "ppc_11117"}
        with patch.object(com, "judging_fields_empty", return_value=False), \
                patch.object(com, "scoped_fields", return_value={}), \
                patch.object(com, "scope_verdict", return_value=scope.OUT):
            self.run_once(store, {"안건명": "x"}, item)
        self.assertNotIn("ppc_11117", store.empty)
        self.assertEqual(store.verdicts["ppc_11117"][0], "out")

    def test_collect_items_skip_and_recheck_due(self):
        coll = FakeScopeColl()
        store = ScopeCheckStore("ppc_decision", scope.SCOPE_RULE_VERSION, db={"lawgokr_scope_checks": coll})
        now = datetime.now(com.KST)
        for doc_id, days in (("ppc_1", 1), ("ppc_2", 8)):
            coll.docs[doc_id] = {"doc_id": doc_id, "in_scope": False, "verdict": "empty_source", "empty_count": 3,
                                 "fingerprint": scope.SCOPE_RULE_VERSION, "empty_at": (now - timedelta(days=days)).isoformat()}
        rows = [{"ppc": {"의결일": "2026.12.01", "id": str(i)}} for i in (1, 2, 3)]
        with patch.object(com, "search", return_value=[{"결정문일련번호": str(i), "의결일": "20261201"} for i in (1, 2, 3)]), \
                patch.object(com, "parse_list_row", side_effect=lambda t, r: {
                    "doc_id": f"ppc_{r['결정문일련번호']}", "target": "ppc", "seq": r["결정문일련번호"], "date": "2026-12-01"}):
            items = com.collect_items(("ppc",), store=store)
        self.assertEqual(sorted(i["doc_id"] for i in items), ["ppc_2", "ppc_3"])
        self.assertEqual({i["doc_id"]: i["empty"]["verdict"] for i in items}["ppc_2"], "empty_source")


if __name__ == "__main__":
    unittest.main()
