"""법령 과거 시행본 → law 옛 판본 행(crawler#69): 계획 규칙·행 모양·사슬·미리 보기/저장(가짜 DB, 가짜 Open API)."""
import json
import copy
import tempfile
import unittest
from argparse import Namespace
from datetime import datetime
from pathlib import Path

from scripts.core import law_history as lh
from scripts.migrations import law_history_backfill as backfill

NOW = datetime(2026, 12, 3, 10, 0, 0)


def row(mst, ef, law_id="005247", promulgated="20180101", number="100", status="연혁", name="최저임금법 시행령"):
    return {"현행연혁코드": status, "법령일련번호": mst, "법령명한글": name, "법령ID": law_id, "시행일자": ef,
            "공포일자": promulgated, "공포번호": number, "제개정구분명": "일부개정"}


def record(articles=None, annexes=None, law_id="005247", with_addenda=True):
    law = {"기본정보": {"법령ID": law_id, "법령명_한글": "최저임금법 시행령", "소관부처": {"content": "고용노동부"},
                       "법종구분": {"content": "대통령령"}, "공포번호": "100"},
           "조문": {"조문단위": articles if articles is not None else [
               {"조문번호": "1", "조문여부": "조문", "조문제목": "목적", "조문내용": "제1조(목적) 이 영은 목적을 정한다."},
               {"조문번호": "2", "조문여부": "조문", "조문제목": "", "조문내용": "제2조 삭제 <2005.8.31>"}]},
           "별표": {"별표단위": annexes or []}}
    if with_addenda:
        law["부칙"] = {"부칙단위": {"부칙키": "k", "부칙공포일자": "20180101", "부칙내용": [["부칙", "이 영은 공포한 날부터 시행한다."]]}}
    return {"법령": law}


class PlanVersionsTest(unittest.TestCase):
    def test_keeps_history_since_year_only_and_latest_promulgation_per_day(self):
        rows = [row("1", "20141231"),                                              # since 이전
                row("2", "20150101", promulgated="20141209", number="5"),          # 같은 시행일 먼저 공포 → 제외
                row("3", "20150101", promulgated="20141231", number="7"),
                row("4", "20200101", status="현행"), row("5", "20270101", status="시행예정"),
                row("6", "20200101", law_id="999")]                                # 다른 법령
        versions, stats = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual([(v.mst, v.ef_ymd) for v in versions], [("3", "20150101")])
        self.assertEqual(stats["same_day_superseded"], 1)
        self.assertEqual(stats["before_since"], 1)
        self.assertEqual(stats["not_history"], 2)

    def test_keeps_latest_version_before_since_date_as_in_force_on_base_day(self):
        rows = [row("1", "20120701"), row("2", "20140701"), row("3", "20180320")]
        versions, stats = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual([(v.mst, v.ef_ymd) for v in versions], [("2", "20140701"), ("3", "20180320")])
        self.assertEqual(stats["before_since"], 1)

    def test_version_effective_on_base_day_replaces_earlier_one(self):
        versions, _ = lh.plan_versions([row("1", "20140701"), row("2", "20150101")], "005247", 2015)
        self.assertEqual([v.mst for v in versions], ["2"])

    def test_no_version_before_base_day(self):
        versions, stats = lh.plan_versions([row("3", "20180320")], "005247", 2015)
        self.assertEqual([v.mst for v in versions], ["3"])
        self.assertEqual(stats["before_since"], 0)

    def test_same_day_before_base_day_uses_latest_promulgation(self):
        rows = [row("1", "20140701", promulgated="20140101", number="1"), row("2", "20140701", promulgated="20140301", number="2")]
        versions, _ = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual([v.mst for v in versions], ["2"])

    def test_current_row_in_force_on_base_day_drops_earlier_history(self):
        rows = [row("1", "20140701"), row("2", "20100101", status="현행")]
        versions, stats = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual(versions, [])
        self.assertEqual(stats["before_since"], 1)
        rows = [row("1", "20140701"), row("2", "20150101", status="현행"), row("3", "20180101")]
        versions, _ = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual([v.mst for v in versions], ["3"])

    def test_current_row_after_base_day_keeps_in_force_history(self):
        versions, _ = lh.plan_versions([row("1", "20140701"), row("2", "20200101", status="현행")], "005247", 2015)
        self.assertEqual([v.mst for v in versions], ["1"])

    def test_unreadable_row_that_could_be_in_force_on_base_day_is_unreadable(self):
        rows = [row("1", "20120701"), row("2", "20140701"), row("", "20141001")]   # 일련번호 없음, 기준일 직전 해
        versions, stats = lh.plan_versions(rows, "005247", 2015)
        self.assertEqual(stats["unreadable_rows"], 1)
        rows = [row("2", "20140701"), row("3", "2014")]   # 시행일 형식 깨짐
        self.assertEqual(lh.plan_versions(rows, "005247", 2015)[1]["unreadable_rows"], 1)
        rows = [row("3", "2014")]   # 읽을 수 있는 기준일 전 행이 없을 때도 후보
        self.assertEqual(lh.plan_versions(rows, "005247", 2015)[1]["unreadable_rows"], 1)

    def test_unreadable_row_older_than_kept_version_or_covered_is_before_since(self):
        stats = lh.plan_versions([row("2", "20140701"), row("3", "2010")], "005247", 2015)[1]
        self.assertEqual(stats["unreadable_rows"], 0)
        stats = lh.plan_versions([row("2", "20150101"), row("3", "2014")], "005247", 2015)[1]
        self.assertEqual(stats["unreadable_rows"], 0)
        stats = lh.plan_versions([row("2", "20100101", status="현행"), row("3", "2014")], "005247", 2015)[1]
        self.assertEqual(stats["unreadable_rows"], 0)

    def test_same_mst_with_several_effective_dates_is_one_version_each(self):
        versions, _ = lh.plan_versions([row("10", "20210101"), row("10", "20220101")], "005247", 2015)
        self.assertEqual([v.doc_id for v in versions], ["10-20210101", "10-20220101"])
        self.assertEqual(versions[0].source_url, "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=10&efYd=20210101")

    def test_pick_law_id_requires_exactly_one_exact_name(self):
        rows = [row("1", "20200101", law_id="A", name="고용보험법"), row("2", "20200101", law_id="B", name="고용보험법 시행령")]
        self.assertEqual(lh.pick_law_id(rows, "고용보험법"), "A")
        self.assertIsNone(lh.pick_law_id(rows + [row("3", "20200101", law_id="C", name="고용보험법")], "고용보험법"))
        self.assertEqual(lh.pick_law_id([row("1", "20200101", law_id="X", name="남녀고용평등과 일·가정 양립 지원에 관한 법률")],
                                        "남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률"), "X")

    def test_core_list_is_18(self):
        self.assertEqual(len(lh.CORE_LAW_NAMES), 18)

    def test_pick_law_id_matches_period_written_as_middle_dot(self):
        rows = [{"법령ID": "000900", "법령명한글": "초ㆍ중등교육법"}]
        self.assertEqual(lh.pick_law_id(rows, "초.중등교육법"), "000900")


class ParseTest(unittest.TestCase):
    def test_articles_flatten_paragraph_item_subitem_and_skip_untitled_and_chapter(self):
        units = [
            {"조문번호": "1", "조문여부": "전문", "조문내용": "제1장 총칙"},
            {"조문번호": "4", "조문여부": "조문", "조문제목": "협조 요청", "조문내용": "제4조(협조 요청)",
             "항": [{"항번호": "①", "항내용": "① 다음과 같다.",
                    "호": [{"호번호": "1.", "호내용": "1. 가", "목": [{"목번호": "가.", "목내용": "가. 세부"}]},
                          {"호번호": "2.", "호내용": "2. 나"}]},
                   {"항번호": "②", "항내용": "② 둘째"}]},
            {"조문번호": "5", "조문가지번호": "2", "조문여부": "조문", "조문제목": "신설", "조문내용": "제5조의2(신설) 내용"},
            {"조문번호": "6", "조문여부": "조문", "조문제목": "", "조문내용": "제6조 삭제 <2020.1.1>"},
            {"조문번호": "7", "조문여부": "조문", "조문제목": "호만", "조문내용": "제7조(호만)", "호": {"호번호": "1.", "호내용": "1. 항 없이 호"}},
        ]
        articles, stats = lh.parse_articles(record(units))
        self.assertEqual([a["article_number"] for a in articles], ["4", "5.2", "7"])
        self.assertEqual(articles[0]["content"], "제4조(협조 요청)\n① 다음과 같다.\n1. 가\n가. 세부\n2. 나\n② 둘째")
        self.assertEqual(articles[1]["article_title"], "제5조의2(신설)")
        self.assertEqual(articles[1]["article_number_numeric"], 5.2)
        self.assertEqual(articles[2]["content"], "제7조(호만)\n1. 항 없이 호")
        self.assertEqual((stats["chapter_titles"], stats["untitled"]), (1, 1))

    def test_duplicate_article_numbers_keep_first(self):
        unit = {"조문번호": "1", "조문여부": "조문", "조문제목": "목적", "조문내용": "제1조(목적) 처음"}
        articles, stats = lh.parse_articles(record([unit, {**unit, "조문내용": "제1조(목적) 둘째"}]))
        self.assertEqual(len(articles), 1)
        self.assertIn("처음", articles[0]["content"])
        self.assertEqual(stats["duplicate_numbers"], 1)

    def test_annexes_use_text_only_and_count_missing_text(self):
        units = [{"별표번호": "0001", "별표가지번호": "00", "별표구분": "별표", "별표제목": "과태료", "별표내용": [["[별표 1]", "내용  "]]},
                 {"별표번호": "0002", "별표가지번호": "00", "별표구분": "별표", "별표제목": "파일만", "별표서식PDF파일링크": "/x.pdf"},
                 {"별표번호": "0003", "별표구분": "서식", "별표제목": "양식", "별표내용": "빈 양식"}]
        annexes, stats = lh.parse_annexes(record(annexes=units))
        self.assertEqual([a["article_number"] for a in annexes], ["별표1"])
        self.assertEqual(annexes[0]["content"], "[별표 1]\n내용")
        self.assertEqual(stats["annex_without_text"], 1)


class BuildRowsTest(unittest.TestCase):
    def setUp(self):
        self.version = lh.Version("005247", "최저임금법 시행령", "202828", "20180320", "2018-03-20", "28711", "일부개정")

    def test_row_shape_and_required_fields(self):
        rows, stats = lh.build_rows(record(), self.version, now=NOW, effective_to="2019-01-01", superseded_by="x-1", run_id="r1")
        self.assertEqual(stats["rows"], 1)
        r = rows[0]
        self.assertEqual((r["doc_id"], r["chunk_id"]), ("202828-20180320", "law:202828-20180320:article:1"))
        self.assertEqual(r["sub_title"], "대통령령 제28711호, 2018. 3. 20., 일부개정")
        m = r["metadata"]
        self.assertIs(m["is_active"], False)
        self.assertIs(m["history"], True)
        self.assertEqual((m["effective"], m["law_id"], m["source_id"]), ("2018-03-20", "005247", "lawgokr-eflaw-history"))
        self.assertEqual(m["source_url"], self.version.source_url)
        self.assertTrue(r["content_hash"])
        self.assertTrue(r["source_version_id"].startswith("law:law:202828-20180320:article:1:"))
        self.assertEqual(m["updated_at"], NOW.isoformat())
        self.assertEqual((m["effective_to"], m["superseded_by"], m["history_run_id"]), ("2019-01-01", "x-1", "r1"))
        self.assertNotIn("embedding", r)
        self.assertNotIn("is_searchable", m)
        self.assertIn("addenda", m)            # 대표 행(첫 행)에만
        self.assertEqual(m["total_articles"], 1)

    def test_doc_meta_only_on_first_row_and_can_be_skipped(self):
        units = [{"조문번호": str(i), "조문여부": "조문", "조문제목": "t", "조문내용": f"제{i}조(t) 내용"} for i in (1, 2)]
        rows, _ = lh.build_rows(record(units), self.version, now=NOW)
        self.assertIn("addenda", rows[0]["metadata"])
        self.assertNotIn("addenda", rows[1]["metadata"])
        rows, _ = lh.build_rows(record(units), self.version, now=NOW, doc_meta=False)
        self.assertNotIn("addenda", rows[0]["metadata"])

    def test_annex_rows_follow_articles(self):
        units = [{"별표번호": "0001", "별표구분": "별표", "별표제목": "표", "별표내용": "표 내용"}]
        rows, stats = lh.build_rows(record(annexes=units), self.version, now=NOW)
        self.assertEqual([r["article_number"] for r in rows], ["1", "별표1"])
        self.assertIs(rows[1]["metadata"]["is_annex"], True)
        self.assertEqual((stats["article_rows"], stats["annex_rows"]), (1, 1))

    def test_no_rows_when_no_articles(self):
        rows, _ = lh.build_rows(record([]), self.version, now=NOW)
        self.assertEqual(rows, [])

    def test_broken_document_meta_keeps_rows(self):
        from unittest.mock import patch
        expected, _ = lh.build_rows(record(), self.version, now=NOW, doc_meta=False)
        with patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")), \
             self.assertLogs(lh.logger, "WARNING"):
            rows, stats = lh.build_rows(record(), self.version, now=NOW)
        self.assertEqual(rows, expected)
        self.assertEqual(stats["doc_meta_warned"], 1)


class LinkChainTest(unittest.TestCase):
    def test_versions_chain_by_article_and_reuse_saved_ids(self):
        def rows_for(ef):
            version = lh.Version("005247", "n", "1", ef, None, None, None)
            return lh.build_rows(record(), version, now=NOW)[0]
        previous = {}
        first, second = rows_for("20180101"), rows_for("20190101")
        counter = iter(range(1, 100))
        lh.link_chain(first, previous, new_id=lambda: next(counter))
        lh.link_chain(second, previous, ids={second[0]["chunk_id"]: 77}, new_id=lambda: next(counter))
        self.assertEqual((first[0]["_id"], first[0]["metadata"]["version"], first[0]["metadata"]["previous_version_id"]), (1, 1, None))
        self.assertEqual((second[0]["_id"], second[0]["metadata"]["version"], second[0]["metadata"]["previous_version_id"]), (77, 2, 1))

    def test_effective_to_is_day_before_next(self):
        self.assertEqual(lh.effective_to_of("2019-01-01"), "2018-12-31")
        self.assertIsNone(lh.effective_to_of(None))


# ---------------------------------------------------------------------------
# 가짜 DB·가짜 Open API
# ---------------------------------------------------------------------------

def _get(doc, path):
    cur = doc
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _match(filter_, doc):
    for key, cond in filter_.items():
        value = _get(doc, key)
        if isinstance(cond, dict):
            for op, arg in cond.items():
                if op == "$ne" and value == arg:
                    return False
                if op == "$gt" and not (value is not None and value > arg):
                    return False
                if op == "$in" and value not in arg:
                    return False
        elif value != cond:
            return False
    return True


def point_next(law, prev_mst, next_doc_id):
    """저장된 시행본의 종료일·다음 판본을 새 시행본에 맞춘다 — 이어 하기 상태(I7: 새 판본이 저장 판본의 적용 기간 밖이면 통과).
    가짜 DB 에는 현행 행이 없어 마지막 저장 판본의 effective_to 가 비어 있으므로 시험이 그 상태를 만든다."""
    from datetime import date, timedelta
    ef = next_doc_id.split("-")[1]
    end = (date(int(ef[:4]), int(ef[4:6]), int(ef[6:])) - timedelta(days=1)).isoformat()
    for d in law.docs:
        if str(d["doc_id"]).startswith(f"{prev_mst}-"):
            d["metadata"].update(superseded_by=next_doc_id, effective_to=end)


class FakeLaw:
    def __init__(self, docs=None):
        self.docs = list(docs or [])
        self.inserted = 0

    def find(self, filter_, projection=None):
        if "metadata.previous_version_id" in filter_:   # 색인 없는 칸 조회 횟수(_id 조회는 세지 않음)
            self.find_calls = getattr(self, "find_calls", 0) + 1
        return [d for d in self.docs if _match(filter_, d)]

    def find_one(self, filter_, projection=None, sort=None):
        found = self.find(filter_)
        if sort:
            found.sort(key=lambda d: _get(d, sort[0][0]))
        return found[0] if found else None

    def insert_many(self, docs, ordered=True):
        self.docs.extend(docs)
        self.inserted += len(docs)

    def update_one(self, filter_, update):
        self.updates = getattr(self, "updates", [])
        self.updates.append((filter_, update))
        for d in self.docs:
            if _match(filter_, d):
                for path, value in update["$set"].items():
                    cur = d
                    *head, last = path.split(".")
                    for part in head:
                        cur = cur[part]
                    cur[last] = value
                return Namespace(matched_count=1)
        return Namespace(matched_count=0)

    def delete_one(self, filter_):
        self.deleted = getattr(self, "deleted", [])
        for d in self.docs:
            if _match(filter_, d):
                self.docs.remove(d)
                self.deleted.append(d["_id"])
                return Namespace(deleted_count=1)
        return Namespace(deleted_count=0)


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload


class FakeApi:
    """eflaw 목록(현행 이름 검색·연혁)과 상세. 호출 횟수를 센다."""

    def __init__(self):
        self.detail_calls = 0
        self.history = [row("101", "20160101", promulgated="20151201", number="1"),
                        row("102", "20180320", promulgated="20180320", number="2"),
                        row("103", "20200101", status="현행")]

    def __call__(self, url, params=None, timeout=None):
        if params["target"] == "eflaw" and "MST" in params:
            self.detail_calls += 1
            return FakeResponse(record())
        if "LID" in params:
            rows = self.history
        else:
            rows = [row("103", "20200101", status="현행")]
        return FakeResponse({"LawSearch": {"totalCnt": str(len(rows)), "law": rows}})


def args(**kw):
    base = dict(law=["최저임금법 시행령"], since_year=2015, limit_versions=0, cache_dir=None, pause=0, skip_doc_meta=False,
                samples=3, no_db=False, apply=False, backup=None, run_id="run-1")
    base.update(kw)
    return Namespace(**base)


class RunTest(unittest.TestCase):
    def run_it(self, collection, api=None, **kw):
        lines = []
        result = backfill.run(args(**kw), collection, out=lines.append, get=api or FakeApi())
        return result, lines

    def test_preview_counts_without_writing(self):
        law = FakeLaw()
        api = FakeApi()
        result, lines = self.run_it(law, api)
        self.assertEqual(law.inserted, 0)
        self.assertEqual(result["total"]["versions"], 2)
        self.assertEqual(result["total"]["new_rows"], 2)
        self.assertIn("미리 보기만 했다", lines[-1])
        self.assertTrue(any("previous=" in line for line in lines))

    def test_chain_links_second_version_to_first_and_next_live(self):
        live = {"doc_id": "103", "metadata": {"law_id": "005247", "effective": "2020-01-01"}}
        result, _ = self.run_it(FakeLaw([live]))
        first, second = (item["rows"][0] for item in result["plans"][0]["versions"])
        self.assertEqual(second["metadata"]["previous_version_id"], first["_id"])
        self.assertEqual(first["metadata"]["superseded_by"], "102-20180320")
        self.assertEqual(first["metadata"]["effective_to"], "2018-03-19")
        self.assertEqual((second["metadata"]["superseded_by"], second["metadata"]["effective_to"]), ("103", "2019-12-31"))

    def test_apply_inserts_writes_backup_and_second_run_adds_nothing(self):
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            backup = Path(tmp) / "backup.jsonl"
            result, _ = self.run_it(law, apply=True, backup=str(backup))
            self.assertEqual(law.inserted, 2)
            lines = [json.loads(line) for line in backup.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(lines[0]["run_id"], "run-1")
            self.assertEqual({line["_id"] for line in lines[1:]}, {str(d["_id"]) for d in law.docs})
            again, _ = self.run_it(law, apply=True, backup=str(Path(tmp) / "backup2.jsonl"))
            self.assertEqual(law.inserted, 2)
            self.assertEqual(again["total"]["new_rows"], 0)
            self.assertEqual(again["total"]["existing_rows"], 2)

    def test_partial_version_is_completed_with_same_ids(self):
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            lost = law.docs.pop()          # 마지막 시행본 행이 빠졌다고 치자
            kept_ids = {d["chunk_id"]: d["_id"] for d in law.docs}
            self.run_it(law, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
            self.assertEqual(len(law.docs), 2)
            self.assertEqual({d["chunk_id"]: d["_id"] for d in law.docs if d["chunk_id"] in kept_ids}, kept_ids)
            self.assertEqual(law.docs[-1]["chunk_id"], lost["chunk_id"])

    def _front_attach_setup(self, tmp):
        """저장: 2018 판본만. 그 뒤 앞 판본(2016)이 새로 생긴 상황."""
        law = FakeLaw()
        api = FakeApi()
        later = row("102", "20180320", promulgated="20180320", number="2")
        api.history = [later]
        self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        api.history = [row("101", "20160101", promulgated="20151201", number="1"), later]
        return law, api

    def test_new_version_before_stored_version_is_planned_as_front_attach_relink(self):
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            result, lines = self.run_it(law, api)
        self.assertEqual(result["total"]["failed"], 0, lines)
        self.assertEqual(result["total"]["relink_rows"], 1)
        self.assertEqual(result["total"]["relink_laws"], 1)
        self.assertEqual(law.inserted, 1)
        self.assertTrue(any("사슬 다시 이을 저장 행 1(법령 1개)" in line for line in lines))
        (stored_after, before), = result["plans"][0]["relink"]
        self.assertEqual((before["version"], before["previous_version_id"]), (1, None))
        self.assertEqual(stored_after["metadata"]["version"], 2)

    def test_front_attach_apply_inserts_then_relinks_only_three_chain_fields(self):
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            old = copy.deepcopy(next(d for d in law.docs if d["doc_id"] == "102-20180320"))
            backup = Path(tmp) / "b2.jsonl"
            result, _ = self.run_it(law, api, apply=True, backup=str(backup))
            lines = [json.loads(line) for line in backup.read_text(encoding="utf-8").splitlines()]
        self.assertEqual(result["done"]["relinked"], 1)
        new = next(d for d in law.docs if d["doc_id"] == "101-20160101")
        stored = next(d for d in law.docs if d["doc_id"] == "102-20180320")
        self.assertEqual((new["metadata"]["version"], new["metadata"]["previous_version_id"]), (1, None))
        self.assertEqual((stored["metadata"]["version"], stored["metadata"]["current_version"]), (2, 2))
        self.assertEqual(stored["metadata"]["previous_version_id"], new["_id"])
        self.assertEqual(set(law.updates[0][1]["$set"]), {"metadata.version", "metadata.current_version", "metadata.previous_version_id"})
        changed = {k for k in old if old[k] != stored[k]} | {k for k in old["metadata"] if old["metadata"][k] != stored["metadata"][k]}
        self.assertTrue(changed <= {"metadata", "version", "current_version", "previous_version_id"}, changed)
        self.assertEqual(old["content_hash"] if "content_hash" in old else None, stored.get("content_hash"))
        self.assertEqual(old["metadata"]["updated_at"], stored["metadata"]["updated_at"])
        relink_lines = [line for line in lines if line.get("relink")]
        self.assertEqual(len(relink_lines), 1)
        self.assertEqual(relink_lines[0]["before"]["version"], 1)
        self.assertEqual(relink_lines[0]["after"]["version"], 2)
        self.assertIn("relink", lines[0]["note"])

    def test_front_attach_is_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b3.jsonl"))
        self.assertEqual((result["total"]["new_rows"], result["total"]["relink_rows"]), (0, 0))
        self.assertEqual(len(law.updates), 1)

    def test_insert_failure_skips_relink_of_that_law(self):
        class FailInsert(FakeLaw):
            def insert_many(self, docs, ordered=True):
                if docs[0]["doc_id"] == "101-20160101":
                    raise RuntimeError("write failed")
                super().insert_many(docs, ordered)
        with tempfile.TemporaryDirectory() as tmp:
            base, api = self._front_attach_setup(tmp)
            law = FailInsert(base.docs)
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual(len(result["done"]["failed_versions"]), 1)
        self.assertFalse(getattr(law, "updates", []))

    def test_resume_after_insert_without_relink_fixes_chain(self):
        """새 행만 들어가고 끊긴 상태(v1 둘): 다시 실행하면 새 행 0, 사슬만 고친다."""
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            law.docs.append(self._run_front_insert_only(api))
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual((result["total"]["new_rows"], result["done"]["inserted"], result["done"]["relinked"]), (0, 0, 1))

    def _run_front_insert_only(self, api):
        built, _ = lh.build_rows(record(), lh.plan_versions(api.history, "005247", 2015)[0][0], run_id="run-0")
        lh.link_chain(built, {})
        return built[0]

    def test_relink_conflict_is_counted_and_others_still_fixed(self):
        class Racy(FakeLaw):
            def update_one(self, filter_, update):
                if not getattr(self, "raced", False):
                    self.raced = True
                    for d in self.docs:
                        if d["doc_id"] == "102-20180320":
                            d["metadata"]["version"] = 9   # 그사이 다른 실행이 바꿈
                return super().update_one(filter_, update)
        with tempfile.TemporaryDirectory() as tmp:
            base, api = self._front_attach_setup(tmp)
            law = Racy(base.docs)
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual((result["done"]["relinked"], result["done"]["conflicts"]), (0, 1))

    def test_stored_rows_changed_between_plan_and_relink_are_conflicts(self):
        """미리 보기(계획) 뒤 적용 전에 저장 연혁 행이 바뀌면, 다시 읽은 사슬로 조용히 고치지 않고 경합으로 멈춘다(리뷰 3차)."""
        class Moved(FakeLaw):
            def insert_many(self, docs, ordered=True):
                for d in self.docs:
                    if d["doc_id"] == "102-20180320":
                        d["metadata"]["version"] = 5   # 계획과 적용 사이에 다른 실행이 바꿈
                super().insert_many(docs, ordered)
        with tempfile.TemporaryDirectory() as tmp:
            base, api = self._front_attach_setup(tmp)
            law = Moved(base.docs)
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual((result["done"]["relinked"], result["done"]["conflicts"]), (0, 1))
        self.assertFalse(getattr(law, "updates", []))

    def test_stored_rows_changed_before_insert_skip_the_whole_law(self):
        """계획 뒤 넣기 전에 저장 연혁 행이 바뀌었으면 새 행도 넣지 않는다 — 넣고 나서 사슬을 못 고쳐 끊긴 채 남지 않게(리뷰 4차)."""
        import io
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            result, _ = self.run_it(law, api)   # 미리 보기 = 계획
            before_count = len(law.docs)
            next(d for d in law.docs if d["doc_id"] == "102-20180320")["metadata"]["version"] = 5
            done = backfill.insert_plan(result["plans"], law, io.StringIO(), out=lambda line: None)
        self.assertEqual((done["inserted"], len(law.docs)), (0, before_count))
        self.assertGreater(done["conflicts"], 0)

    def test_stored_row_added_before_insert_skips_the_law(self):
        """계획 뒤 그 법령에 저장 연혁 행이 새로 생겨도(다시 이을 행 칸은 그대로) 넣지 않는다(리뷰 5차)."""
        import copy
        import io
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            result, _ = self.run_it(law, api)
            extra = copy.deepcopy(next(d for d in law.docs if d["doc_id"] == "102-20180320"))
            extra["_id"] = "extra-row"
            extra["doc_id"] = "103-20170101"
            law.docs.append(extra)
            before_count = len(law.docs)
            done = backfill.insert_plan(result["plans"], law, io.StringIO(), out=lambda line: None)
        self.assertEqual((done["inserted"], len(law.docs)), (0, before_count))

    def test_backup_write_failure_skips_update_of_that_row(self):
        class BadBackup:
            def __init__(self):
                self.lines = []

            def write(self, text):
                if '"relink"' in text:
                    raise OSError("disk full")
                self.lines.append(text)

            def flush(self):
                pass
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            plans = backfill.run(args(), law, out=lambda line: None, get=api)["plans"]
            done = backfill.insert_plan(plans, law, BadBackup(), out=lambda line: None)
        self.assertFalse(getattr(law, "updates", []))
        self.assertEqual(done["relink_failed"], 1)

    def test_new_version_between_stored_versions_fails_plan(self):
        law = FakeLaw()
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                       row("103", "20200101", promulgated="20191201", number="3")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            api.history = [api.history[0], row("102", "20180320", promulgated="20180320", number="2"), api.history[1]]
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertTrue(result.get("aborted"))
        self.assertEqual(law.inserted, 2)
        self.assertTrue(any("I5" in line and "끼우" in line for line in lines), lines)

    def test_chain_mismatch_with_link_chain_fails_plan(self):
        from unittest.mock import patch
        from scripts.core import law_history_chain as chain
        real = chain.link

        def broken(rows):
            out = real(rows)
            return [{**r, "metadata": {**r["metadata"], "version": r["metadata"]["version"] + 5}} for r in out]
        with patch.object(chain, "link", broken):
            result, lines = self.run_it(FakeLaw())
        self.assertGreater(result["total"]["failed"], 0)

    def test_history_less_rows_are_never_relinked(self):
        """현행·보관 행(history 없음)은 사슬 입력에 들지 않는다."""
        archived = {"_id": "arch", "doc_id": "050-20100101", "chunk_id": "x", "article_number": "1",
                    "metadata": {"law_id": "005247", "effective": "2010-01-01", "is_active": False, "version": 1}}
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            law.docs.append(archived)
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual(archived["metadata"]["version"], 1)
        self.assertNotIn("previous_version_id", archived["metadata"])

    def test_undo_restores_chain_then_deletes_inserted_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            before = copy.deepcopy([d for d in law.docs])
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            n = len(law.docs)
            preview = backfill.run_undo(Namespace(undo=str(backup), apply=False), law, out=lambda line: None)
            self.assertEqual((preview["relink"], preview["skipped"], preview["inserted"]), (1, 0, 1))
            self.assertEqual(len(law.docs), n)
            self.assertEqual(len(law.updates), 1)
            done = backfill.run_undo(Namespace(undo=str(backup), apply=True), law, out=lambda line: None)
        self.assertEqual((done["relinked"], done["deleted"]), (1, 1))
        self.assertEqual(law.docs, before)

    def test_undo_skips_rows_changed_since_and_other_run_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            next(d for d in law.docs if d["doc_id"] == "102-20180320")["metadata"]["version"] = 7
            next(d for d in law.docs if d["doc_id"] == "101-20160101")["metadata"]["history_run_id"] = "other-run"
            done = backfill.run_undo(Namespace(undo=str(backup), apply=True), law, out=lambda line: None)
        self.assertEqual((done["relinked"], done["skipped"], done["deleted"]), (0, 1, 0))

    def test_undo_keeps_inserted_rows_still_pointed_at_by_skipped_relink(self):
        """사슬 되돌리기를 건너뛴 저장 행이 넣은 행을 가리키면 그 행은 지우지 않는다(끊어진 previous_version_id 방지)."""
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            stored = next(d for d in law.docs if d["doc_id"] == "102-20180320")
            stored["metadata"]["version"] = 7   # 지금 값이 after 와 달라 되돌리기를 건너뜀(previous_version_id 는 넣은 행)
            lines = []
            done = backfill.run_undo(Namespace(undo=str(backup), apply=True), law, out=lines.append)
            ids = {d["_id"] for d in law.docs}
        self.assertEqual((done["skipped"], done["deleted"], done["kept"]), (1, 0, 1), lines)
        self.assertIn(stored["metadata"]["previous_version_id"], ids)

    def test_undo_finds_referrers_in_batches_not_per_inserted_row(self):
        """넣은 행마다 색인 없는 조회를 하지 않는다 — 가리키는 행은 묶음($in)으로 한 번에 읽는다(리뷰 2차)."""
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            law.find_calls = 0
            backfill.run_undo(Namespace(undo=str(backup), apply=True), law, out=lambda line: None)
        self.assertLessEqual(law.find_calls, 1)

    def test_undo_exit_code_is_nonzero_when_anything_is_left_undone(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            with patch("scripts.core.database.mongo_client.get_mongo_db", return_value={"law": law}):
                clean = backfill.main(["--undo", str(backup), "--apply"])
        self.assertEqual(clean, 0)
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            next(d for d in law.docs if d["doc_id"] == "102-20180320")["metadata"]["version"] = 7
            with patch("scripts.core.database.mongo_client.get_mongo_db", return_value={"law": law}):
                self.assertEqual(backfill.main(["--undo", str(backup), "--apply"]), 1)

    def test_undo_update_matching_nothing_is_counted_as_failed(self):
        class Racy(FakeLaw):
            def update_one(self, filter_, update):
                return Namespace(matched_count=0)
        with tempfile.TemporaryDirectory() as tmp:
            law, api = self._front_attach_setup(tmp)
            backup = Path(tmp) / "b2.jsonl"
            self.run_it(law, api, apply=True, backup=str(backup))
            racy = Racy(law.docs)
            done = backfill.run_undo(Namespace(undo=str(backup), apply=True), racy, out=lambda line: None)
        self.assertEqual(done["relink_failed"], 1)
        self.assertEqual(backfill.undo_failed(done), True)

    def test_front_attach_with_stored_no_body_version_and_new_later_version_keeps_i6(self):
        """앞 붙이기(V1 새로)·저장된 V2 가 본체 없이 옴·V3 새로: V3 는 재연결될 V2(version 2)에 이어져 사슬 검사(I6)를 통과한다."""
        class Api(FakeApi):
            def __init__(self, full):
                super().__init__()
                self.full = full
                self.history = [row("102", "20180320", promulgated="20180320", number="2")]
                if full:
                    self.history = [row("101", "20160101", promulgated="20151201", number="1"), self.history[0],
                                    row("104", "20190101", promulgated="20181201", number="3")]

            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if self.full and params["target"] == "eflaw" and params.get("MST") == "102":
                    response.payload = {"Law": {"x": 1}}
                return response
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "102", "104-20190101")
            result, lines = self.run_it(law, Api(True), apply=True, backup=str(Path(tmp) / "again.jsonl"))
            self.assertEqual(result["total"]["failed"], 0, lines)
        by = {d["doc_id"]: d for d in law.docs if d["article_number"] == "1"}
        v1, v2, v3 = by["101-20160101"], by["102-20180320"], by["104-20190101"]
        self.assertEqual([x["metadata"]["version"] for x in (v1, v2, v3)], [1, 2, 3])
        self.assertEqual(v3["metadata"]["previous_version_id"], v2["_id"])

    def test_undo_cannot_combine_with_other_options(self):
        for extra in (["--law", "x"], ["--backup", "y"]):
            with self.assertRaises(SystemExit):
                backfill.parse_args(["--undo", "z", *extra])

    def test_new_version_after_last_stored_one_with_open_end_fails_plan(self):
        """I7: 마지막 저장 연혁 판본의 종료일이 비어 있으면(끝 없는 기간) 그 뒤에 붙는 새 판본도 막는다. 저장 행은 그대로."""
        law = FakeLaw()
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            api.history = FakeApi().history[:2]
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertTrue(result.get("aborted"))
        self.assertEqual(law.inserted, 1)
        self.assertTrue(any("I7" in line and "끼어듦" in line for line in lines), lines)

    def test_new_versions_after_stored_ones_are_added_when_end_date_matches(self):
        """이어 하기: 앞 저장 판본의 종료일이 새 판본 시행일 전날이면 통과해 새 행이 붙는다."""
        law = FakeLaw()
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            point_next(law, "101", "102-20180320")
            api.history = FakeApi().history[:2]
            result, _ = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual((result["total"]["failed"], law.inserted), (0, 2))
        self.assertEqual(law.docs[1]["metadata"]["version"], 2)

    def _daily_row(self, doc_id, effective, history=False):
        return {"_id": f"daily-{doc_id}", "doc_id": doc_id, "chunk_id": f"law:{doc_id}:article:1", "article_number": "1",
                "metadata": {"law_id": "005247", "effective": effective, "is_active": False,
                             "source_url": f"https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq={doc_id.split('-')[0]}&efYd={effective.replace('-', '')}"}}

    def test_resume_after_failed_insert_next_to_a_version_the_daily_run_stored(self):
        """리뷰 1: 매일 수집이 넣은 102(겹침)가 있고, 1차에 101만 들어가고 104가 실패한 뒤 2차가 104를 이어 넣어야 한다."""
        law = FakeLaw([self._daily_row("102", "2018-03-20"), self._daily_row("200", "2020-01-01")])
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            first = [d for d in law.docs if d["doc_id"].startswith("101-")][0]["metadata"]
            self.assertEqual((first["effective_to"], first["superseded_by"]), ("2018-03-19", "102"))
            api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                           row("102", "20180320", promulgated="20180320", number="2"),
                           row("104", "20190101", promulgated="20181201", number="3")]
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b2.jsonl"))
        self.assertEqual(result["total"]["failed"], 0, lines)
        self.assertFalse(result.get("aborted"))
        self.assertTrue([d for d in law.docs if d["doc_id"] == "104-20190101"])

    def test_rerun_with_nothing_to_insert_passes_even_when_a_stored_version_became_archive(self):
        """리뷰 2: 102(보관)·104-20190101(시행 예정으로 먼저 저장돼 지금은 보관)·현행 200 옆에서 1차 성공 뒤 같은 명령을 다시 돌려도 넣을 것이 없어 통과한다."""
        law = FakeLaw([self._daily_row("102", "2018-03-20"), self._daily_row("200", "2020-01-01")])
        api = FakeApi()
        api.history = [row("104", "20190101", promulgated="20181201", number="3")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "a.jsonl"))
            for d in law.docs:                                         # 104 행이 연혁 행이 아니라 보관 행으로 남은 상태
                if d["doc_id"].startswith("104-"):
                    d["metadata"].pop("history", None)
            api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                           row("102", "20180320", promulgated="20180320", number="2"),
                           row("104", "20190101", promulgated="20181201", number="3")]
            first, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            self.assertEqual(first["total"]["failed"], 0, lines)
            inserted = law.inserted
            again, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "c.jsonl"))
        self.assertEqual(again["total"]["failed"], 0, lines)
        self.assertFalse(again.get("aborted"))
        self.assertEqual(law.inserted, inserted)

    def test_limit_versions_then_full_run_uses_the_next_version_of_the_uncut_list(self):
        """리뷰 2차 1: 101·102·104 + 현행 200 에서 --limit-versions 1 은 101 의 다음 판본을 자르기 전 목록(102)으로 정한다. 이어서 전체를 넣을 수 있다."""
        law = FakeLaw([self._daily_row("200", "2020-01-01")])
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                       row("102", "20180320", promulgated="20180320", number="2"),
                       row("104", "20190101", promulgated="20181201", number="3")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "a.jsonl"), limit_versions=1)
            first = [d for d in law.docs if d["doc_id"].startswith("101-")][0]["metadata"]
            self.assertEqual((first["effective_to"], first["superseded_by"]), ("2018-03-19", "102-20180320"))
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertEqual(result["total"]["failed"], 0, lines)
        self.assertEqual({d["doc_id"] for d in law.docs if d["metadata"].get("history")}, {"101-20160101", "102-20180320", "104-20190101"})

    def test_limit_versions_uses_the_overlapping_doc_id_of_the_next_version(self):
        law = FakeLaw([self._daily_row("102", "2018-03-20")])
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                       row("102", "20180320", promulgated="20180320", number="2")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "a.jsonl"), limit_versions=1)
        meta = [d for d in law.docs if d["doc_id"].startswith("101-")][0]["metadata"]
        self.assertEqual((meta["effective_to"], meta["superseded_by"]), ("2018-03-19", "102"))

    def test_archived_row_of_an_older_version_is_not_in_the_chain_and_apply_finishes(self):
        """리뷰 2차 2: 보관 행 101(history 아님)·연혁 104·현행 200 에 102 를 새로 넣어도 막히지 않고, 사슬은 연혁 행끼리만 이어진다(--apply 까지)."""
        law = FakeLaw([self._daily_row("200", "2020-01-01")])
        api = FakeApi()
        with tempfile.TemporaryDirectory() as tmp:
            api.history = [row("101", "20160101", promulgated="20151201", number="1")]
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "a.jsonl"))
            api.history = [row("104", "20190101", promulgated="20181201", number="3")]
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
            for d in law.docs:
                if d["doc_id"].startswith("101-"):
                    d["metadata"].pop("history", None)                 # 101 은 연혁 행이 아니라 보관 행으로 남은 상태
            api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                           row("102", "20180320", promulgated="20180320", number="2"),
                           row("104", "20190101", promulgated="20181201", number="3")]
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "c.jsonl"))
            self.assertEqual(result["total"]["failed"], 0, lines)
            self.assertFalse(result.get("aborted"))
            again, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "d.jsonl"))
        self.assertEqual(again["total"]["failed"], 0, lines)
        by_doc = {d["doc_id"]: d for d in law.docs if d["article_number"] == "1"}
        v102, v104 = by_doc["102-20180320"], by_doc["104-20190101"]
        self.assertEqual((v102["metadata"]["version"], v102["metadata"]["previous_version_id"]), (1, None))
        self.assertEqual((v104["metadata"]["version"], v104["metadata"]["previous_version_id"]), (2, v102["_id"]))
        self.assertNotIn("history", by_doc["101-20160101"]["metadata"])           # 보관 행은 건드리지 않았다

    def test_new_version_between_last_stored_and_a_daily_overlap_version_fails_plan(self):
        """막을 경우: 마지막 연혁(종료일이 겹친 판본 앞날)과 겹친 판본 사이에 새 판본이 끼면 멈춘다."""
        law = FakeLaw([self._daily_row("200", "2020-01-01")])
        api = FakeApi()
        api.history = [row("101", "20160101", promulgated="20151201", number="1"),
                       row("103", "20200101", status="현행")]
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, api, apply=True, backup=str(Path(tmp) / "a.jsonl"))
            api.history = [api.history[0], row("104", "20190101", promulgated="20181201", number="3"), row("103", "20200101", status="현행")]
            result, lines = self.run_it(law, api, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertTrue(result.get("aborted"))
        self.assertTrue(any("I7" in line for line in lines), lines)

    def test_overlap_with_other_doc_is_skipped_not_written(self):
        existing = {"doc_id": "102", "chunk_id": "law:102:article:1",
                    "metadata": {"source_url": "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=102&efYd=20180320",
                                 "law_id": "005247", "effective": "2018-03-20"}}
        law = FakeLaw([existing])
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.run_it(law, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertEqual(result["total"]["overlap"], 1)
        self.assertEqual(law.inserted, 1)
        self.assertEqual(len(law.docs), 2)

    def test_same_law_id_and_effective_under_other_doc_id_is_overlap(self):
        existing = {"doc_id": "other", "metadata": {"law_id": "005247", "effective": "2016-01-01"}}
        result, _ = self.run_it(FakeLaw([existing]))
        self.assertEqual(result["total"]["overlap"], 1)

    def test_cache_dir_reuses_detail_between_runs(self):
        api = FakeApi()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(FakeLaw(), api, cache_dir=tmp)
            calls = api.detail_calls
            self.run_it(FakeLaw(), api, cache_dir=tmp)
        self.assertEqual(api.detail_calls, calls)

    def test_doc_meta_exception_is_a_counted_warning_not_a_failure(self):
        """메타 해석 예외는 다시 받아도 같다(C): 경고·건수만 남기고 시행본을 넣는다."""
        from unittest.mock import patch
        lines = []
        with patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")), \
             self.assertLogs(lh.logger, "WARNING"):
            result = backfill.run(args(), FakeLaw(), out=lines.append, get=FakeApi())
        total = result["total"]
        self.assertGreater(total["doc_meta_warned"], 0)
        self.assertEqual(total["failed"], 0)
        self.assertTrue(any(f"문서 단위 칸 모양·해석 경고 {total['doc_meta_warned']}" in line for line in lines))

    def test_doc_meta_exception_does_not_block_apply(self):
        from unittest.mock import patch
        law = FakeLaw()
        before = len(law.docs)
        with tempfile.TemporaryDirectory() as tmp, \
             patch("scripts.core.law_meta.law_document_meta", side_effect=ValueError("boom")), \
             self.assertLogs(lh.logger, "WARNING"):
            backup = Path(tmp) / "backup.jsonl"
            result = backfill.run(args(apply=True, backup=str(backup)), law, out=lambda line: None, get=FakeApi())
        self.assertNotIn("aborted", result)
        self.assertGreater(len(law.docs), before)

    def test_law_without_history_rows_is_counted_not_failed(self):
        """개정 이력이 없는 법령(목록에 이 법령 행은 있으나 넣을 연혁 시행본 0)은 B: 건수만 세고 --apply 를 막지 않는다."""
        lines = []
        api = FakeApi()
        api.history = [row("103", "20200101", status="현행")]
        result = backfill.run(args(), FakeLaw(), out=lines.append, get=api)
        self.assertEqual((result["total"]["failed"], result["total"]["no_history"]), (0, 1))

    def test_preview_exit_code_ignores_meta_warnings(self):
        from unittest.mock import patch
        total = {"failed": 0, "doc_meta_warned": 1}
        with patch.object(backfill, "run", return_value={"total": total}):
            self.assertEqual(backfill.main(["--no-db"]), 0)

    def test_unreadable_response_parts_block_apply(self):
        broken = record()
        broken["법령"]["조문"]["조문단위"].append("깨짐")
        self.assertEqual(lh.unreadable_version_parts(broken), ["조문·항·호·목 중 읽을 수 없는 원소 1개"])
        self.assertEqual(lh.unreadable_version_parts(record()), [])
        nested = {"법령": {"조문": {"조문단위": [{"항": [{"호": ["깨짐", {"목": "깨짐"}]}]}]}}}
        self.assertEqual(lh.unreadable_version_parts(nested), ["조문·항·호·목 중 읽을 수 없는 원소 2개"])
        law = FakeLaw()
        before = len(law.docs)
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(lh, "version_unreadable", return_value=(["별표 칸을 읽을 수 없음"], 1)):
            result, _ = self.run_it(law, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertTrue(result["aborted"])
        self.assertEqual(len(law.docs), before)

    def _stored_law(self, tmp, extra_rows: int):
        """한 번 저장한 뒤 시행본마다 chunk_id 가 다른 행을 extra_rows 개씩 더 둔다(못 읽은 원소 쪽 행이 저장된 상황)."""
        law = FakeLaw()
        self.run_it(law, apply=True, backup=str(Path(tmp) / "first.jsonl"))
        for doc_id in sorted({d["doc_id"] for d in law.docs}):
            for i in range(extra_rows):
                law.docs.append({"_id": f"extra-{doc_id}-{i}", "doc_id": doc_id, "chunk_id": f"extra:{doc_id}:{i}"})
        return law

    def test_unreadable_parts_warn_only_when_stored_rows_cover_unreadable_elements(self):
        """저장 행이 (읽은 행 + 못 읽은 원소 수) 이상일 때만 경고. 읽은 행이 모두 저장돼 있다는 것만으로는 부족하다."""
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            covered = self._stored_law(tmp, extra_rows=1)
            with patch.object(lh, "version_unreadable", return_value=(["별표 칸을 읽을 수 없음"], 1)):
                result, lines = self.run_it(covered, apply=True, backup=str(Path(tmp) / "again.jsonl"))
            self.assertEqual(result["total"]["failed"], 0)
            self.assertNotIn("aborted", result)
            self.assertIn("(넣을 행 없음)", "\n".join(lines))

    def test_unreadable_parts_fail_when_the_unread_element_may_be_the_unsaved_row(self):
        from unittest.mock import patch
        with tempfile.TemporaryDirectory() as tmp:
            law = self._stored_law(tmp, extra_rows=0)  # 읽은 행은 모두 저장돼 있지만 못 읽은 원소 1개의 행은 모른다
            with patch.object(lh, "version_unreadable", return_value=(["별표 칸을 읽을 수 없음"], 1)):
                result, lines = self.run_it(law, apply=True, backup=str(Path(tmp) / "again.jsonl"))
        self.assertGreater(result["total"]["failed"], 0)
        self.assertTrue(result["aborted"])
        self.assertNotIn("(넣을 행 없음)", "\n".join(lines))

    def test_version_without_body_breaks_the_chain_and_blocks_apply(self):
        """V1·V2(본체 없음)·V3: V2 만 빠지면 사슬이 V1→V3 로 건너 이어져 영구히 틀리므로 미리 보기가 실패로 세고 --apply 는 넣지 않는다."""
        class Api(FakeApi):
            def __init__(self):
                super().__init__()
                self.history = [row("101", "20160101", promulgated="20151201", number="1"),
                                row("102", "20180320", promulgated="20180320", number="2"),
                                row("104", "20190101", promulgated="20181201", number="3"),
                                row("103", "20200101", status="현행")]

            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if params["target"] == "eflaw" and params.get("MST") == "102":
                    response.payload = {"Law": {"x": 1}}
                return response
        result, lines = self.run_it(FakeLaw(), Api())
        self.assertEqual((result["total"]["failed"], result["total"]["no_body"]), (1, 1))
        law = FakeLaw()
        before = len(law.docs)
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.run_it(law, Api(), apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertTrue(result["aborted"])
        self.assertEqual((len(law.docs), law.inserted), (before, 0))

    def test_stored_version_without_body_and_nothing_new_after_is_only_a_warning(self):
        """이미 다 저장된 V2 가 이후 본체 없이 계속 와도 뒤에 넣을 새 행이 없으면 사슬은 그대로라 --apply 를 영구히 막지 않는다."""
        class Api(FakeApi):
            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if params["target"] == "eflaw" and params.get("MST") == "102":
                    response.payload = {"Law": {"x": 1}}
                return response
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, apply=True, backup=str(Path(tmp) / "first.jsonl"))
            result, lines = self.run_it(law, Api(), apply=True, backup=str(Path(tmp) / "again.jsonl"))
        self.assertEqual((result["total"]["failed"], result["total"]["no_body"]), (0, 1), lines)
        self.assertNotIn("aborted", result)

    def test_stored_no_body_version_with_built_version_between_does_not_block(self):
        """V2(저장됨, 본체 없음)·V3(저장됨, 정상)·V4(새 행): V4 는 V3 에 이어지므로 사슬이 끊기지 않아 막지 않는다."""
        class Api(FakeApi):
            def __init__(self, with_v4):
                super().__init__()
                self.history = [row("101", "20160101", promulgated="20151201", number="1"),
                                row("102", "20180320", promulgated="20180320", number="2"),
                                row("104", "20190101", promulgated="20181201", number="3")]
                if with_v4:
                    self.history.append(row("105", "20200101", promulgated="20191201", number="4"))
                self.history.append(row("103", "20210101", status="현행"))
                self.no_body = with_v4

            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if self.no_body and params["target"] == "eflaw" and params.get("MST") == "102":
                    response.payload = {"Law": {"x": 1}}
                return response
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "104", "105-20200101")
            result, lines = self.run_it(law, Api(True), backup=None)
        self.assertEqual((result["total"]["failed"], result["total"]["no_body"]), (0, 1), lines)

    def test_stored_no_body_version_keeps_chain_from_its_stored_rows(self):
        """V1·V2 저장 뒤 V2 가 본체 없이 오고 V3 가 새로 들어오면, V3 행은 V1 이 아니라 저장된 V2 행에 이어진다(실패 아님)."""
        class Api(FakeApi):
            def __init__(self, with_v3):
                super().__init__()
                self.history = [row("101", "20160101", promulgated="20151201", number="1"),
                                row("102", "20180320", promulgated="20180320", number="2")]
                if with_v3:
                    self.history.append(row("104", "20190101", promulgated="20181201", number="3"))
                self.history.append(row("103", "20210101", status="현행"))
                self.no_body = with_v3

            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if self.no_body and params["target"] == "eflaw" and params.get("MST") == "102":
                    response.payload = {"Law": {"x": 1}}
                return response
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "102", "104-20190101")
            v2 = {d["article_number"]: d for d in law.docs if "102" in str(d["doc_id"])}
            result, lines = self.run_it(law, Api(True), apply=True, backup=str(Path(tmp) / "again.jsonl"))
        self.assertEqual(result["total"]["failed"], 0, lines)
        v3 = [d for d in law.docs if "104" in str(d["doc_id"])]
        self.assertTrue(v3)
        self._v2_api = Api
        for d in v3:
            self.assertEqual(d["metadata"]["previous_version_id"], v2[d["article_number"]]["_id"])
            self.assertEqual(d["metadata"]["version"], v2[d["article_number"]]["metadata"]["version"] + 1)

    def test_stored_no_body_version_without_recoverable_chain_fails(self):
        """저장된 V2 행에 정수 version 이 없으면 사슬 자리를 되살릴 수 없으므로 저장 안 된 시행본처럼 실패로 센다."""
        self.test_stored_no_body_version_keeps_chain_from_its_stored_rows()
        Api = self._v2_api
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "102", "104-20190101")
        for d in law.docs:
            if "102" in str(d["doc_id"]):
                d["metadata"]["version"] = None
        result, lines = self.run_it(law, Api(True))
        self.assertEqual(result["total"]["failed"], 1, lines)

    def test_stored_no_body_chain_ignores_search_only_child_rows(self):
        """저장된 V2 에 검색 전용 조각 행(version 없음)이 섞여 있어도 대표 행으로 사슬을 잇고 실패하지 않는다."""
        self.test_stored_no_body_version_keeps_chain_from_its_stored_rows()
        Api = self._v2_api
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "102", "104-20190101")
        parent = next(d for d in law.docs if "102" in str(d["doc_id"]))
        child = copy.deepcopy(parent)
        child["_id"] = "child-1"
        child["chunk_id"] = f"{parent['chunk_id']}:part:0001"
        child["metadata"]["search_only"] = True
        child["metadata"].pop("version", None)
        law.docs.append(child)
        with tempfile.TemporaryDirectory() as tmp:
            result, lines = self.run_it(law, Api(True), apply=True, backup=str(Path(tmp) / "again.jsonl"))
        self.assertEqual(result["total"]["failed"], 0, lines)
        v3 = next(d for d in law.docs if "104" in str(d["doc_id"]) and d["article_number"] == parent["article_number"])
        self.assertEqual(v3["metadata"]["previous_version_id"], parent["_id"])

    def test_unrecoverable_stored_no_body_with_nothing_new_after_is_only_a_warning(self):
        """사슬 자리를 되살리지 못한 저장된 V2 라도 뒤에 넣을 새 행이 없으면 끊길 것이 없어 막지 않는다."""
        self.test_stored_no_body_version_keeps_chain_from_its_stored_rows()
        Api = self._v2_api

        class NoNew(Api):
            def __init__(self):
                super().__init__(True)
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, NoNew(), backup=None)  # 미리 보기만: V2 본체 없음이라 첫 실행은 아무것도 안 넣음
            self.run_it(law, Api(False), apply=True, backup=str(Path(tmp) / "first.jsonl"))
            point_next(law, "102", "104-20190101")
            fuller = Api(True)
            fuller.no_body = False
            self.run_it(law, fuller, apply=True, backup=str(Path(tmp) / "second.jsonl"))
        for d in law.docs:
            if "102" in str(d["doc_id"]):
                d["metadata"]["version"] = None
        result, lines = self.run_it(law, NoNew())
        self.assertEqual(result["total"]["failed"], 0, lines)

    def test_broken_nested_node_in_fully_stored_version_is_only_a_warning(self):
        """이미 다 저장된 시행본에서 항 하나가 비객체여도 행을 만들 원소가 아니므로 --apply 를 막지 않는다."""
        article = {"조문번호": "1", "조문여부": "조문", "조문제목": "목적", "조문내용": "제1조(목적) 이 영은 목적을 정한다.", "항": ["깨짐"]}

        class Api(FakeApi):
            def __call__(self, url, params=None, timeout=None):
                response = super().__call__(url, params, timeout)
                if params["target"] == "eflaw" and "MST" in params:
                    response.payload = record(articles=[article])
                return response
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            self.run_it(law, apply=True, backup=str(Path(tmp) / "first.jsonl"))
            result, lines = self.run_it(law, Api(), apply=True, backup=str(Path(tmp) / "again.jsonl"))
        self.assertEqual(result["total"]["failed"], 0, lines)
        self.assertNotIn("aborted", result)
        self.assertIn("(넣을 행 없음)", "\n".join(lines))

    def test_unresolved_name_is_a_failure(self):
        result, _ = self.run_it(FakeLaw(), law=["최저임금법 시행령", "없는 법"])
        self.assertEqual(result["total"]["failed"], 1)

    def test_failed_version_blocks_apply(self):
        class BrokenApi(FakeApi):
            def __call__(self, url, params=None, timeout=None):
                if "MST" in params and params["MST"] == "102":
                    return FakeResponse({"Law": "일치하는 법령이 없습니다"})
                return super().__call__(url, params, timeout)
        law = FakeLaw()
        with tempfile.TemporaryDirectory() as tmp:
            result, lines = self.run_it(law, BrokenApi(), apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertTrue(result.get("aborted"))
        self.assertEqual(law.inserted, 0)

    def test_superseded_by_points_to_existing_doc_when_next_version_overlaps(self):
        existing = {"doc_id": "102", "chunk_id": "law:102:article:1",
                    "metadata": {"source_url": "https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=102&efYd=20180320",
                                 "law_id": "005247", "effective": "2018-03-20"}}
        result, _ = self.run_it(FakeLaw([existing]))
        first = result["plans"][0]["versions"][0]["rows"][0]
        self.assertEqual(first["metadata"]["superseded_by"], "102")

    def test_failed_insert_stops_later_versions_of_the_law(self):
        class FailFirst(FakeLaw):
            def insert_many(self, docs, ordered=True):
                if docs[0]["doc_id"] == "101-20160101":
                    raise RuntimeError("write failed")
                super().insert_many(docs, ordered)
        law = FailFirst()
        with tempfile.TemporaryDirectory() as tmp:
            result, _ = self.run_it(law, apply=True, backup=str(Path(tmp) / "b.jsonl"))
        self.assertEqual(law.inserted, 0)
        self.assertEqual(len(result["done"]["failed_versions"]), 1)

    def test_apply_requires_backup(self):
        with self.assertRaises(SystemExit):
            backfill.parse_args(["--apply"])


if __name__ == "__main__":
    unittest.main()
