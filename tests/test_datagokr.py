"""data.go.kr 산재 3종(roeum-work#82): 응답 파싱·정규화·가림·중복·증분·재시도·일일 단계."""
import json
from unittest.mock import patch

import pytest

from scripts.core.config import load_datagokr_config
from scripts.datagokr import client, daily, moleg, records, state, store, supersede, sync
from tests.fakes import FakeDB


def xml(items=(), total=None, code="00"):
    body = "".join("<item>" + "".join(f"<{k}>{v}</{k}>" for k, v in item.items()) + "</item>" for item in items)
    total = len(items) if total is None else total
    return (f"<response><header><resultCode>{code}</resultCode></header><body><items>{body}</items>"
            f"<totalCount>{total}</totalCount></body></response>").encode("utf-8")


class Response:
    def __init__(self, content, status=200):
        self.content, self.status_code = content, status


LONG = "주         문\n원고의 청구를 기각한다.\n청구취지\n처분을 취소한다.\n이         유\n" + "업무와 재해의 관련성을 살핀다. " * 80


def ruling(number="2018누41008", court="서울고등법원", body=LONG, **extra):
    return {"accnum": number, "courtname": court, "title": "요양불승인처분취소", "kinda": "기각",
            "kindb": "요양", "kindc": "사고", "noncontent": body, **extra}


def pages(*items, total=None):
    def fetch(dataset, page, rows):
        return (len(items) if total is None else total), list(items[(page - 1) * rows: page * rows])
    return fetch


@pytest.fixture
def config():
    return load_datagokr_config()


@pytest.fixture
def db():
    fake = FakeDB()
    with patch("scripts.core.database.mongo_client.get_mongo_db", lambda: fake), \
         patch("scripts.core.database.section_chunks.split_section", lambda text: [(text, len(text))]):
        yield fake


def no_rejected(db, **kwargs):
    return set()


def rulings(db, config, *items, total=None, **kwargs):
    kwargs.setdefault("rejected", no_rejected)
    return sync.sync_rulings(db, config, fetch=pages(*items, total=total), **kwargs)


# ── 응답 ──

def test_parse_response_reads_total_and_items():
    total, items = client.parse_response(xml([{"accnum": "1", "noncontent": "본문"}], total=36702))
    assert total == 36702 and items == [{"accnum": "1", "noncontent": "본문"}]


@pytest.mark.parametrize("body", [b"<html>", xml(code="99"), b"<OpenAPI_ServiceResponse><cmmMsgHeader>"
                                  b"<returnReasonCode>30</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"])
def test_parse_response_rejects_errors(body):
    with pytest.raises(client.DataGoKrError):
        client.parse_response(body)


def test_fetch_retries_then_succeeds(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "secret%3D%3D")
    replies = [Response(b"", 500), Response(xml([{"accnum": "1"}]))]
    seen, waits = [], []
    total, _ = client.fetch_page("rulings", 1, get=lambda url, params, timeout, **_: seen.append(params) or replies.pop(0),
                                 sleep=waits.append)
    assert total == 1 and waits == [5] and seen[0]["serviceKey"] == "secret=="


def test_fetch_failure_never_contains_key_and_quota_is_not_retried(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "SECRETKEY")

    def boom(url, params, timeout, **_):
        raise OSError(f"{url}?serviceKey={params['serviceKey']}")

    with pytest.raises(client.DataGoKrError) as caught:
        client.fetch_page("review", 2, get=boom, sleep=lambda s: None)
    assert "SECRETKEY" not in str(caught.value) and caught.value.__cause__ is None
    calls = []
    quota = b"<OpenAPI_ServiceResponse><cmmMsgHeader><returnReasonCode>22</returnReasonCode></cmmMsgHeader></OpenAPI_ServiceResponse>"
    with pytest.raises(client.QuotaExceeded):
        client.fetch_page("review", 1, get=lambda *a, **k: calls.append(1) or Response(quota), sleep=lambda s: None)
    assert calls == [1]


# ── 정규화·가림·섹션 ──

@pytest.mark.parametrize("raw,expected", [
    ("2018누41008", ["2018누41008"]), ("(창원)2018누10258", ["2018누10258"]), ("사건 2024구합1", ["2024구합1"]),
    ("2008두1,2", ["2008두1", "2008두2"]), ("2015나31898(본소), 2015나31904(병합)", ["2015나31898", "2015나31904"])])
def test_case_numbers(raw, expected):
    assert records.case_numbers(raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("서울고등법원(춘천)", "서울고등법원"), ("창원지방법원 진주지원", "창원지방법원"), ("서울남부지법", "서울남부지방법원"),
    ("서울행정병원", "서울행정법원"), ("대법원", "대법원"), ("알 수 없음", "")])
def test_court_base(raw, expected):
    assert records.court_base(raw) == expected


@pytest.mark.parametrize("sub_title,expected", [
    ("부산지방법원 2015구단21012", [("부산지방법원", "2015구단21012")]),
    ("대법원 1992. 2. 11. 선고 91다5976 판결", [("대법원", "91다5976")]),
    ("서울지법 북부지원 2003. 7. 3. 선고 2002가합3727 판결 : 항소", [("서울지방법원", "2002가합3727")]),
    ("대법원-2000두10151", [("대법원", "2000두10151")]),
    ("대법원 2022. 12. 1. 선고 2022다219540, 219557 판결", [("대법원", "2022다219540"), ("대법원", "2022다219557")])])
def test_keys_from_subtitle(sub_title, expected):
    assert records.keys_from_subtitle(sub_title) == expected


@pytest.mark.parametrize("raw,expected", [
    ("원고(1965. 3. 2.생)", "원고(○○○○. ○. ○.생)"), ("1965.3.2.생인 원고", "○○○○. ○. ○.생인 원고"),
    ("65. 3. 2.생으로", "○○○○. ○. ○.생으로"), ("1965년 3월 2일생, 남", "○○○○. ○. ○.생, 남"),
    ("망인은 1970년생이다", "망인은 ○○○○년생이다"), ("생년월일: 1965. 3. 2.", "생년월일: ○○○○. ○. ○."),
    ("주민번호 650302-1234567", "주민번호 ○○○○○○-○○○○○○○"), ("연락처 010-1234-5678", "연락처 ○○○-○○○○-○○○○"),
    ("근무한 78년생 남자", "근무한 ○○년생 남자"), ("아들(‘66.년생, 남", "아들(‘○○.년생, 남"),
    ("현직력(70년생 남,", "현직력(○○년생 남,"), ("1970년생 남성", "○○○○년생 남성"),
    ("1970년 3월생", "○○○○년 ○월생"), ("생년월일: 1970년 ○월", "생년월일: ○○○○년 ○월"),
    ("1965. 3. 2. 출생", "○○○○. ○. ○. 출생"), ("1970년 출생하여", "○○○○년 출생하여"),
    ("19750305생", "○○○○○○○○생"), ("750305생 남", "○○○○○○생 남"),
    ("주민등록번호 800503 1234567", "주민등록번호 ○○○○○○-○○○○○○○"), ("8005031234567", "○○○○○○-○○○○○○○"),
    ("(800503-1)", "(○○○○○○-○)"), ("생년월일: 1970. 3.", "생년월일: ○○○○. ○."),
    ("원고는 1970. 3.생으로", "원고는 ○○○○. ○.생으로"), ("1965년 3월 5일에 태어난", "○○○○. ○. ○.에 태어난"),
    ("1965년 3월에 태어난", "○○○○년 ○월에 태어난"), ("1965년에 태어난", "○○○○년에 태어난"),
    ("전화 02-123-4567", "전화 ○○○-○○○○-○○○○"), ("(031) 123-4567", "○○○-○○○○-○○○○"),
    ("070 1234 5678", "○○○-○○○○-○○○○")])
def test_mask_personal(raw, expected):
    assert records.mask_personal(raw) == expected


@pytest.mark.parametrize("text", ["2016. 3. 13.발생한 사고", "2016. 3. 2. 생긴 통증", "2016년 생산직으로 입사",
                                  "2016. 9. 2. 원고에 대하여 1,483,410원", "만 52세",
                                  "2016년생산을 시작", "20년 생활", "2016. 3. 생산 라인", "사건 2018-1",
                                  "금액 1234567890123원", "2016. 3. 2. 1,000원", "제02-1234호"])
def test_mask_leaves_other_dates(text):
    assert records.mask_personal(text) == text


def test_split_sections_by_marker_lines():
    assert [s["title"] for s in records.split_sections(LONG, records.RULING_MARKERS)] == ["주문", "청구취지", "이유"]
    assert [s["title"] for s in records.split_sections("머리\n\t신청인주장\n\t주장", records.DISEASE_MARKERS)] == ["전문", "신청인 주장"]


def test_disease_verdict_is_hidden_and_masked(config):
    item = {"accnum": "240020150000943", "title": "제조업", "kinda": "인정", "kindb": "종사원", "kindc": "호흡기질환",
            "noncontent": "주문\n신청인(1965. 3. 2.생)의 상병을 인정한다."}
    document = store.build_document("disease", item, config)
    assert document["meta"]["public_hidden"] is True and "1965" not in json.dumps(document, ensure_ascii=False)
    assert document["meta"]["industry"] == "제조업" and document["title"] == "호흡기질환 업무상질병 판정(인정)"


# ── 판결문 중복 ──

def test_ruling_skips_what_case_already_has(db, config):
    db["case"].insert_one({"doc_id": "361500", "sub_title": "서울고등법원 2018누41008", "content": "x"})
    result = rulings(db, config, ruling(), ruling("2019누1", body="취하"), apply=True)
    assert result["skipped"] == {"in_case": 1, "no_body": 1} and result["saved"] == 0


def test_ruling_dedupes_inside_source(db, config):
    longer = LONG + " 덧붙인다."
    result = rulings(db, config, ruling(), ruling(body=longer), ruling("2019누2", body=longer), apply=True)
    assert result["skipped"] == {"dup_key": 1, "dup_body": 1} and result["new"] == result["saved"] == 1


def test_ruling_other_court_same_body_is_skipped(db, config):
    db["case"].insert_one({"doc_id": "1", "sub_title": "대전지방법원 2018구단5", "content": LONG})
    same = rulings(db, config, ruling("2018구단5", "대구지방법원"))
    different = rulings(db, config, ruling("2018구단5", "대구지방법원", body="전혀 다른 판결 " * 200))
    assert same["skipped"] == {"other_court_same_body": 1} and different["new"] == 1


BOILER = "주문\n상고를 기각한다.\n이유\n상고심절차에 관한 특례법 제4조에 해당하여 심리불속행한다. " + "가" * 100


def test_ruling_short_and_boilerplate_are_stored_hidden(db, config):
    items = (ruling("2019두1", "대법원", body=BOILER), ruling("2019누3", body="이유\n" + "짧다 " * 100), ruling())
    result = rulings(db, config, *items, apply=True)
    assert (result["saved"], result["short"]) == (3, 2)
    hidden = {d["sub_title"]: d["metadata"]["public_hidden"] for d in db["case"].docs}
    assert hidden == {"대법원 2019두1": True, "서울고등법원 2019누3": True, "서울고등법원 2018누41008": False}
    assert all(d["metadata"].get("is_searchable") is False for d in db["case"].docs if d["metadata"]["public_hidden"])


def test_hidden_ruling_becomes_visible_when_body_grows(db, config):
    rulings(db, config, ruling(body="이유\n" + "짧다 " * 100), apply=True)
    assert all(d["metadata"]["public_hidden"] for d in db["case"].docs)
    assert rulings(db, config, ruling(), apply=True)["update"] == 1
    active = [d["metadata"] for d in db["case"].docs if d["metadata"]["is_active"]]
    assert active and all(m["public_hidden"] is False and "body_missing" not in m and "is_searchable" not in m
                          for m in active)


def test_review_states_public_hidden_and_disease_toggle(db, config, monkeypatch):
    assert store.build_document("review", review(), config)["meta"]["public_hidden"] is False
    monkeypatch.setenv("DATAGOKR_DISEASE_PUBLIC", "1")
    assert store.build_document("disease", review(), load_datagokr_config())["meta"]["public_hidden"] is False


def test_merged_number_order_keeps_doc_id(db, config):
    rulings(db, config, ruling("2008두1,2", "대법원"), apply=True)
    again = rulings(db, config, ruling("2008두2, 2008두1", "대법원"))
    assert again["new"] == 0 and again["update"] == 1


def test_overlapping_case_turns_supplement_off(db, config):
    rulings(db, config, ruling(), apply=True)
    db["case"].insert_one({"doc_id": "7", "sub_title": "서울고등법원 2018누41008", "doc_type": "이유",
                           "content": "짧다", "metadata": {"is_active": True}})
    assert rulings(db, config, ruling(), apply=True)["superseded"] == 0   # 본문 없는 판례로는 끄지 않는다
    db["case"].docs[-1]["content"] = "가" * 600
    assert rulings(db, config, ruling())["superseded"] == 1 and db["case"].docs[0]["metadata"]["is_active"]
    assert rulings(db, config, ruling(), apply=True)["superseded"] == 1
    assert db["case"].docs[0]["metadata"]["superseded_by"] == "7" and not db["case"].docs[0]["metadata"]["is_active"]


def test_existing_case_keys_ignores_supplements(db, config):
    rulings(db, config, ruling(), apply=True)
    for doc_type in ("주문", "이유"):
        db["case"].insert_one({"doc_id": "7", "doc_type": doc_type, "sub_title": "대법원 2000두10151"})
    keys, courts = sync.existing_case_keys(db)
    assert keys == {("대법원", "2000두10151"): "7"} and courts == {"2000두10151": {"대법원": "7"}}


def test_rejected_keys_are_fetched_once_and_failure_skips_only_that_row(db):
    for seq in ("1", "2", "3"):
        db["case_screened_out"].insert_one({"doc_id": seq, "manual_verdict": "out"})
    calls = []

    def subtitle(doc_id):
        calls.append(doc_id)
        if doc_id == "2":
            raise OSError("down")
        return f"대법원 2000두{doc_id}" if doc_id == "1" else ""

    options = dict(subtitle=subtitle, sleep=lambda s: None)
    assert sync.rejected_case_keys(db, **options) == {("대법원", "2000두1")}
    assert "case_keys" not in db["case_screened_out"].docs[0]          # 미리 보기는 쓰지 않는다
    assert sync.rejected_case_keys(db, persist=True, **options) == {("대법원", "2000두1")}
    calls.clear()
    assert sync.rejected_case_keys(db, persist=True, **options) == {("대법원", "2000두1")}
    assert calls == ["2", "3"]                                          # 저장된 1번은 다시 읽지 않는다


def test_rejected_keys_stop_fetching_after_deadline(db):
    db["case_screened_out"].insert_one({"doc_id": "1", "manual_verdict": "out", "case_keys": [["대법원", "2000두1"]]})
    db["case_screened_out"].insert_one({"doc_id": "2", "manual_verdict": "out"})
    found = sync.rejected_case_keys(db, deadline=10, clock=lambda: 11, subtitle=lambda d: pytest.fail("읽음"))
    assert found == {("대법원", "2000두1")}


def test_ruling_rejected_by_human_is_not_stored(db, config):
    result = rulings(db, config, ruling(), apply=True, rejected=lambda _, **kwargs: {("서울고등법원", "2018누41008")})
    assert result["skipped"] == {"screened_out": 1} and not db["case"].docs


# ── 증분 ──

def test_ruling_incremental_new_update_unchanged_and_missing(db, config):
    first = rulings(db, config, ruling(), ruling("2019누9", body="다른 본문 " * 300), apply=True)
    assert first["saved"] == 2 and first["complete"]
    assert store.previous_total(db["case"], {"metadata.source_id": "data_go_kr_comwel"}) == 2
    again = rulings(db, config, ruling(), ruling("2019누9", body="다른 본문 " * 300), apply=True)
    assert again["unchanged"] == 2 and again["saved"] == 0
    changed = rulings(db, config, ruling(kinda="취소"), ruling("2019누10", body="새 본문 " * 300), apply=True)
    assert (changed["update"], changed["new"]) == (1, 1)
    gone = records.ruling_doc_id("서울고등법원", "2019누9")
    assert all(d["metadata"].get("missing_since") for d in db["case"].docs if d["doc_id"] == gone)
    assert all(d["metadata"].get("is_active") for d in db["case"].docs if d["doc_id"] == gone)


def test_preview_writes_nothing(db, config):
    result = rulings(db, config, ruling())
    assert result["new"] == 1 and not db["case"].docs


@pytest.mark.parametrize("total", [0, 50])
def test_shrunk_total_changes_nothing(db, config, total):
    db["case"].insert_one({"doc_id": "comwel-x", "sub_title": "",
                           "metadata": {"source_id": "data_go_kr_comwel", "source_total": 100, "is_active": True}})
    with pytest.raises(sync.SyncFailed):
        rulings(db, config, ruling(), total=total, apply=True)
    assert len(db["case"].docs) == 1 and "missing_since" not in db["case"].docs[0]["metadata"]


def test_incomplete_download_is_failure_without_missing_mark(db, config):
    rulings(db, config, ruling(), apply=True)
    result = rulings(db, config, ruling("2019누10", body="새 본문 " * 300), total=2, apply=True)
    assert result["failed"] == 1 and result["saved"] == 1
    assert not any(d["metadata"].get("missing_since") for d in db["case"].docs)


def test_partial_save_is_retried(db, config):
    rulings(db, config, ruling(), apply=True)
    for doc in db["case"].docs:
        doc["metadata"]["save_incomplete"] = True
    assert rulings(db, config, ruling(), apply=True)["update"] == 1


def review(number="20170006001", result="기각"):
    return {"accnum": number, "title": "장해등급 결정처분 취소 청구", "kinda": result, "kindb": "장해", "kindc": "의학",
            "noncontent": "주문\n심사청구를 기각한다.\n청구취지\n취소를 구한다.\n이   유\n" + "살핀다 " * 50}


def test_review_limit_defers_and_total_is_kept_only_when_complete(db, config):
    items = (review(), review("20170006002"))
    first = sync.sync_simple(db, "review", config, apply=True, limit=1, fetch=pages(*items))
    assert (first["saved"], first["deferred"]) == (1, 1)
    assert store.previous_total(db["comwel_review_decision"]) == 0
    second = sync.sync_simple(db, "review", config, apply=True, fetch=pages(*items))
    assert (second["saved"], second["unchanged"]) == (1, 1)
    assert store.previous_total(db["comwel_review_decision"]) == 2


def test_daily_runs_only_after_initial_load_and_on_total_change(db, config):
    calls = []

    def fetch(dataset, page, rows):
        calls.append((dataset, rows))
        return 1, [review()]

    assert daily.run_dataset(db, "review", config, 1e12, fetch=fetch) == {"status": "not_loaded"} and not calls
    sync.sync_simple(db, "review", config, apply=True, fetch=pages(review()))
    assert daily.run_dataset(db, "review", config, 1e12, fetch=fetch)["status"] == "unchanged"
    assert calls == [("review", 1)]


def test_daily_failure_is_reported_and_others_continue(db, config):
    for name in ("comwel_review_decision", "comwel_disease_verdict"):
        db[name].insert_one({"doc_id": "1", "metadata": {"source_total": 1}})

    def fetch(dataset, page, rows):
        if dataset == "review":
            raise client.DataGoKrError("HTTP 500")
        return 1, []

    result = daily.run(db, config_with(6000), fetch=fetch)
    assert result["failed_targets"] == ["datagokr:review"]
    assert result["datasets"]["disease"]["status"] == "unchanged"


def test_pages_stop_before_fetch_when_time_is_short_and_not_a_failure(db, config):
    sync.sync_simple(db, "review", config, apply=True, fetch=pages(review()))
    calls = []

    def fetch(dataset, page, rows):
        calls.append(page)
        return 1, [review()]

    result = sync.sync_simple(db, "review", config, apply=True, fetch=fetch, deadline=client.PAGE_WORST_SECONDS - 1,
                              clock=lambda: 0)
    assert not calls and result["paused"] and not result["failed"] and not result["complete"]
    assert store.previous_total(db["comwel_review_decision"]) == 1  # 기준(source_total)은 그대로


def test_rulings_paused_before_first_page_returns_early(db, config):
    result = rulings(db, config, ruling(), apply=True, deadline=1, clock=lambda: 0)
    assert result["paused"] and not result["failed"] and not db["case"].docs


def test_daily_run_with_short_budget_pauses_without_failure(db, config):
    for name in ("comwel_review_decision", "comwel_disease_verdict"):
        db[name].insert_one({"doc_id": "1", "metadata": {"source_total": 1}})
    result = daily.run(db, config, fetch=lambda *a: pytest.fail("받음"), budget=60)
    assert result["failed"] == 0 and not result["failed_targets"]
    assert result["datasets"]["review"]["status"] == "skipped_share"  # 몫이 최소 몫보다 작아 이번엔 건너뜀


def test_effective_budget():
    assert daily.effective_budget(config_with(900), 400) == 370
    assert daily.effective_budget(config_with(900), 5000) == 900
    assert daily.effective_budget(config_with(900), None) == 900
    assert daily.effective_budget(config_with(900), 10) == 0


def config_with(seconds):
    from dataclasses import replace
    return replace(load_datagokr_config(), daily_time_budget_seconds=seconds)


def test_daily_summary_shows_paused_reason():
    from scripts.notify.daily_summary import datagokr_line
    text, warn = datagokr_line({"failed": 0, "datasets": {"rulings": {"status": "synced", "saved": 2, "paused": True}}})
    assert "시간 부족" in text and not warn


# ── 법제처 경로 ──

def test_moleg_lists_only_missing_and_preview_does_not_scrape(db, config):
    db["case"].insert_one({"doc_id": "1", "metadata": {"is_active": True}})
    db["case_screened_out"].insert_one({"doc_id": "2", "manual_verdict": "out"})
    rows = [{"판례일련번호": s, "데이터출처명": moleg.PROVIDER} for s in "1234"]
    searcher = lambda *a, **k: iter(rows)
    scraped = []
    assert moleg.sync_moleg(db, config, searcher=searcher, scrape=scraped.append)["new"] == 2 and not scraped
    result = moleg.sync_moleg(db, config, apply=True, limit=1, searcher=searcher, sleep=lambda s: None,
                              scrape=lambda url: scraped.append(url) or {"status": "success"})
    assert (result["saved"], result["deferred"]) == (1, 1) and scraped[0].endswith("precSeq=3")


def scrape_case(url, parsed, subtitle="[서울고등법원 2018. 1. 2. 선고 2018누41008 판결]", **kwargs):
    import asyncio
    from scripts.case.logic import scraper
    html = f'<div><h2>원고(1965. 3. 2.생) 사건</h2></div>'
    response = type("R", (), {"text": html, "raise_for_status": lambda self: None})()
    with patch.object(scraper.requests, "get", lambda *a, **k: response), \
         patch.object(scraper, "parse_case_law_content",
                      lambda *a: parsed if isinstance(parsed, list) else
                      [{"title": "이유", "text": parsed, "metadata": {"chapter": "1965. 3. 2.생"}}]), \
         patch.object(scraper, "TITLE_SELECTOR", "h2"), \
         patch.object(scraper, "subtitle_text", lambda soup: subtitle), \
         patch.object(scraper.screened_out, "manual_verdict", lambda doc_id: None):
        return asyncio.run(scraper.scrape_and_save(url, "", "t", save_jsonl=False, **kwargs))


SEQ_URL = "https://x/?precSeq=7"
SECRET = "원고(1965. 3. 2.생, 800503-1234567) "


def test_comwel_provider_case_is_masked_and_short_one_hidden(db):
    assert scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER}, SECRET + "짧다")["status"] == "success"
    stored = db["case"].docs
    assert stored and "1965" not in json.dumps(stored, ensure_ascii=False) and "800503" not in stored[0]["content"]
    assert all(d["metadata"]["public_hidden"] and d["metadata"]["is_searchable"] is False for d in stored)
    # 출처를 모르는 재수집도 가린 채로 두고, 본문이 길어지면 숨김·검색 제외가 풀린다
    scrape_case(SEQ_URL, SECRET + "판단한다 " * 300)
    active = [d for d in db["case"].docs if d["metadata"]["is_active"]]
    assert active and "1965" not in json.dumps(active, ensure_ascii=False)
    assert all(d["metadata"]["public_hidden"] is False and "body_missing" not in d["metadata"] for d in active)


def test_ordinary_case_is_not_masked_or_hidden(db):
    scrape_case(SEQ_URL, SECRET + "짧다")
    assert "1965" in db["case"].docs[0]["content"] and "public_hidden" not in db["case"].docs[0]["metadata"]


def test_moleg_save_marks_every_chunk_in_one_write(db):
    """저장 뒤 따로 표시하지 않는다: 저장 직후 모든 조각에 숨김·출처가 이미 있다."""
    chunks = [{"title": t, "text": "짧다", "metadata": {}} for t in ("주문", "이유")]
    scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER, "source_tag": moleg.ACQUISITION_SOURCE}, chunks)
    assert len(db["case"].docs) == 2
    assert all(d["metadata"]["public_hidden"] and d["metadata"]["acquisition_source"] == moleg.ACQUISITION_SOURCE
               for d in db["case"].docs)


def test_recollecting_shorter_hides_old_chunks_even_if_save_fails(db):
    scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER}, SECRET + "판단한다 " * 300)
    assert all(d["metadata"]["public_hidden"] is False for d in db["case"].docs)
    db["case"].docs.append({"doc_id": "7", "doc_type": "옛조각", "chunk_seq": 1, "metadata": {"is_active": True}})
    db["case"].fail_update = lambda update, filter_: "$setOnInsert" in update or "content" in update.get("$set", {})
    scrape_case(SEQ_URL, "짧다")
    assert all(d["metadata"]["public_hidden"] is True for d in db["case"].docs)


def test_data_go_kr_shorter_ruling_hides_old_chunks_even_if_save_fails(db, config):
    rulings(db, config, ruling(), apply=True)
    db["case"].docs.append({"doc_id": db["case"].docs[0]["doc_id"], "doc_type": "옛조각", "chunk_seq": 1,
                            "metadata": {"is_active": True, "public_hidden": False}})
    db["case"].fail_update = lambda update, filter_: "$setOnInsert" in update
    rulings(db, config, ruling(body="이유\n" + "짧다 " * 100), apply=True)
    assert all(d["metadata"]["public_hidden"] is True for d in db["case"].docs)


def test_list_items_carry_comwel_provider():
    from scripts.case.logic.list_scraper import _item
    assert _item({"판례일련번호": "1", "데이터출처명": moleg.PROVIDER})["data_provider"] == moleg.PROVIDER
    assert "data_provider" not in _item({"판례일련번호": "1", "데이터출처명": "대법원"})


def test_moleg_stores_short_and_counts_it(db, config):
    rows = [{"판례일련번호": "7", "데이터출처명": moleg.PROVIDER}]
    scrape = lambda url: scrape_case({"url": url, "data_provider": moleg.PROVIDER, "source_tag": moleg.ACQUISITION_SOURCE}, "짧다")
    result = moleg.sync_moleg(db, config, apply=True, searcher=lambda *a, **k: iter(rows), scrape=scrape)
    assert (result["saved"], result["short"]) == (1, 1) and not db["case_screened_out"].docs
    assert db["case"].docs[0]["metadata"]["acquisition_source"] == moleg.ACQUISITION_SOURCE


SUBTITLE_KEY = ("서울고등법원", "2018누41008")


def seed_comwel_doc(db):
    db["case"].docs.append({"doc_id": records.ruling_doc_id(*SUBTITLE_KEY), "doc_type": "이유", "chunk_seq": 1,
                            "metadata": {"is_active": True, "public_hidden": False}})


@pytest.mark.parametrize("parsed,retired", [("짧다", False), ("판단한다 " * 300, True)])
def test_retire_supplement_only_with_enough_body(db, parsed, retired):
    from scripts.case.logic import scraper
    seed_comwel_doc(db)
    calls = []
    with patch.object(scraper.supersede, "supersede_comwel", lambda *a: calls.append(a) or 0):
        scrape_case(SEQ_URL, parsed)
    assert bool(calls) is retired


def test_retire_supplement_failure_does_not_fail_the_case(db):
    from scripts.case.logic import scraper

    def boom(*args):
        raise RuntimeError("down")

    from scripts.core.run_report import start_run_report
    report = start_run_report("case")
    seed_comwel_doc(db)
    with patch.object(scraper.supersede, "supersede_comwel", boom):
        assert scrape_case(SEQ_URL, "판단한다 " * 300)["action"] == "insert"
    assert not report.failed_targets


def test_error_text_never_keeps_service_key():
    from scripts.core.run_report import strip_oc
    assert "SECRET" not in strip_oc("500 for url: https://apis.data.go.kr/x?serviceKey=SECRET&pageNo=1")


def test_moleg_save_retires_supplement_without_deleting(db, config):
    rulings(db, config, ruling(), apply=True)
    assert supersede.supersede_comwel(db, "999", "서울고등법원 2018. 1. 2. 선고 2018누41008 판결") > 0
    assert db["case"].docs and all(d["metadata"]["is_active"] is False and d["metadata"]["superseded_by"] == "999"
                                   for d in db["case"].docs)


# ── 일일 결과 보고 ──

def test_batch_result_counts_datagokr_without_changing_exit_code():
    from scripts.report.batch_result import build_batch_result
    result, code = build_batch_result(
        {}, missing_attempt=False, last_crawl_exit_code=0, refresh_exit_code=0, attempts=1, duration_minutes=1,
        datagokr={"saved": 3, "failed": 1, "failed_targets": ["datagokr:review"]})
    assert code == 0 and result["processed"] == 3 and result["failed"] == 1
    assert result["failedTargets"] == ["datagokr:review"] and "산재 자료 1" in result["summary"]


def test_daily_summary_shows_datagokr_line():
    from scripts.notify.daily_summary import build_message
    datagokr = {"failed": 1, "datasets": {"rulings": {"status": "synced", "saved": 2, "failed": 0},
                                          "review": {"status": "failed", "failed": 1}}}
    embed = build_message({}, duration_min=1, attempts=1, date_str="d", datagokr=datagokr)["embeds"][0]
    assert "🏥 산재 자료: 산재 판결문 저장 2, 심사결정서 실패" in embed["description"] and "WARN" in embed["footer"]["text"]


def test_daily_without_key_does_nothing(monkeypatch, tmp_path, capsys):
    monkeypatch.delenv(client.KEY_ENV, raising=False)
    monkeypatch.setattr(daily, "load_dotenv", lambda: None)
    out = tmp_path / "out.json"
    daily.main(["--out", str(out)])
    assert not out.exists() and "건너뜀" in capsys.readouterr().out


def test_unmarked_recollect_of_old_comwel_case_is_masked_and_retires_nothing_unmasked(db):
    """표시 없는 재수집이라도 같은 사건의 comwel- 문서가 있으면 산재판례로 보고 가린 채 저장한다."""
    from scripts.case.logic import scraper
    seed_comwel_doc(db)
    calls = []
    with patch.object(scraper.supersede, "supersede_comwel", lambda *a: calls.append(a) or 0):
        scrape_case(SEQ_URL, SECRET + "판단한다 " * 300)
    stored = [d for d in db["case"].docs if d["doc_id"] == "7"]
    assert stored and "1965" not in json.dumps(stored, ensure_ascii=False) and "800503" not in stored[0]["content"]
    assert calls  # 가림을 거쳤으니 보충 문서를 끈다


def test_unmarked_recollect_without_evidence_does_not_retire(db):
    """산재판례라는 증거가 없으면(일반 판례) 보충 문서를 끄는 호출도 하지 않는다."""
    from scripts.case.logic import scraper
    calls = []
    with patch.object(scraper.supersede, "supersede_comwel", lambda *a: calls.append(a) or 0):
        scrape_case(SEQ_URL, SECRET + "판단한다 " * 300)
    assert not calls and "1965" in db["case"].docs[0]["content"]


def test_hidden_save_does_not_retire_supplement(db):
    from scripts.case.logic import scraper
    seed_comwel_doc(db)
    calls = []
    with patch.object(scraper.supersede, "supersede_comwel", lambda *a: calls.append(a) or 0):
        scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER}, "판단한다 " * 100)  # 500~900자 → 숨김
    assert db["case"].docs[-1]["metadata"]["public_hidden"] is True and not calls


def test_comwel_evidence_read_failure_fails_instead_of_saving_unmasked(db):
    from scripts.case.logic import scraper
    with patch.object(scraper, "is_comwel_case", side_effect=RuntimeError("down")):
        assert scrape_case(SEQ_URL, SECRET + "판단한다 " * 300)["status"] == "failed"
    assert not [d for d in db["case"].docs if d["doc_id"] == "7"]


def test_ordinary_case_adds_exactly_one_comwel_lookup(db):
    from scripts.case.logic import scraper
    real = scraper.is_comwel_case
    calls = []
    with patch.object(scraper, "is_comwel_case", lambda *a: calls.append(a) or real(*a)):
        scrape_case(SEQ_URL, "판단한다 " * 300)
    assert len(calls) == 1


def test_mask_star_tail_resident_number_but_not_numbers():
    assert "800503" not in records.mask_personal("주민번호 800503*******")
    assert "800503" not in records.mask_personal("주민번호 800503-*******")
    for masked in ("800503-1XXXXXX", "800503-1◯◯◯◯◯◯", "800503XXXXXXX", "800503-2xxxxxx"):
        assert "800503" not in records.mask_personal(f"주민번호 {masked}"), masked
    # 숫자 사이 영문 X·사건번호는 건드리지 않는다
    for keep in ("2019X12345", "모델 123456X", "2023구합12345"):
        assert records.mask_personal(keep) == keep, keep
    for keep in ("사건 2018누41008 판결", "2018. 5. 3. 선고", "금액 1,234,560원", "번호 123456*7 확인"):
        assert records.mask_personal(keep) == keep


def test_hidden_then_released_when_body_grows(db):
    scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER}, "짧다")
    assert all(d["metadata"]["public_hidden"] and d["metadata"]["is_searchable"] is False for d in db["case"].docs)
    scrape_case({"url": SEQ_URL, "data_provider": moleg.PROVIDER}, "판단한다 " * 300)
    active = [d for d in db["case"].docs if d["metadata"]["is_active"]]
    assert active and all(d["metadata"]["public_hidden"] is False and "is_searchable" not in d["metadata"]
                          and "body_missing" not in d["metadata"] for d in active)


# ── 이어받기·시간 배분(work#82 2차) ──

def ticking(step=100):
    """쪽 하나를 받을 때마다 step 초가 흐르는 가짜 시계와 받은 쪽 기록."""
    tick, fetched = [0], []

    def wrap(inner):
        def fetch(dataset, page, rows):
            fetched.append(page)
            tick[0] += step
            return inner(dataset, page, rows)
        return fetch
    return (lambda: tick[0]), fetched, wrap


def allow_pages(n, step=100):
    return client.PAGE_WORST_SECONDS + step * (n - 1)


def mark_loaded(db, name, total, **meta):
    db[name].insert_one({"doc_id": "seed", "metadata": {"source_total": total, **meta}})


def test_review_resume_finishes_37_style_cycle_over_two_runs(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    items = tuple(review(f"2017000600{n}") for n in range(1, 6))  # 3쪽
    mark_loaded(db, "comwel_review_decision", 3)
    clock, fetched, wrap = ticking()
    fetch = wrap(pages(*items))
    first = sync.sync_simple(db, "review", config, apply=True, fetch=fetch, clock=clock,
                             deadline=allow_pages(2), resume=True)
    assert fetched == [1, 2] and first["paused"] and not first["failed"] and not first["complete"]
    assert state.load(db, "review")["cursor_page"] == 3 and state.load(db, "review")["cycle_started_at"]
    assert store.previous_total(db["comwel_review_decision"]) == 3  # 한 바퀴가 끝나기 전엔 기준을 안 바꾼다
    fetched.clear()
    second = sync.sync_simple(db, "review", config, apply=True, fetch=fetch, clock=lambda: 0,
                              deadline=1e12, resume=True)
    assert fetched == [3] and second["complete"] and not second["failed"]
    assert store.previous_total(db["comwel_review_decision"]) == 5
    assert state.load(db, "review") == {"cursor_page": 1, "cycle_started_at": None, "cycle_seen": [],
                                        "cycle_total": None, "cycle_received": 0, "restart_pending": False}
    assert len([d for d in db["comwel_review_decision"].docs if d["doc_id"] != "seed"]) >= 5


def test_review_page_with_deferred_save_keeps_cursor(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    items = tuple(review(f"2017000600{n}") for n in range(1, 5))
    mark_loaded(db, "comwel_review_decision", 3)
    result = sync.sync_simple(db, "review", config, apply=True, limit=1, fetch=pages(*items), resume=True)
    assert result["deferred"] and not result["complete"]
    assert state.load(db, "review")["cursor_page"] == 1


def gid(number, court="서울고등법원"):
    return records.ruling_doc_id(records.court_base(court), records.primary_number(records.case_numbers(number)))


def test_rulings_missing_mark_only_after_cycle_started_at_page_one_completes(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    keep = [ruling(f"2018누{n}", body=LONG + str(n)) for n in (1, 2, 3)]
    ghost = ruling("2018누9999", body=LONG + "ghost")
    rulings(db, config, *keep, ghost, apply=True)
    db["case"].update_many({}, {"$set": {"metadata.source_total": 3}})
    clock, fetched, wrap = ticking()
    fetch = wrap(pages(*keep))
    first = sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=clock, deadline=allow_pages(1),
                              rejected=no_rejected, resume=True)
    assert fetched == [1] and first["paused"] and not first["complete"]
    assert state.load(db, "rulings")["cursor_page"] == 2 and len(state.load(db, "rulings")["cycle_seen"]) == 2
    assert not any("missing_since" in d["metadata"] for d in db["case"].docs)
    second = sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=lambda: 0, deadline=1e12,
                               rejected=no_rejected, resume=True)
    assert fetched == [1, 2] and second["complete"]
    assert {d["doc_id"] for d in db["case"].docs if "missing_since" in d["metadata"]} == {gid("2018누9999")}
    assert state.load(db, "rulings")["cursor_page"] == 1 and store.previous_total(db["case"], {
        "metadata.source_id": store.SOURCE_ID["rulings"]}) == 3


def test_rulings_without_processing_time_defers_saves_and_keeps_cursor(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    mark_loaded(db, "case", 3, source_id=store.SOURCE_ID["rulings"])
    db["case"].docs[0]["metadata"]["source_id"] = store.SOURCE_ID["rulings"]
    clock, fetched, wrap = ticking(step=200)
    result = sync.sync_rulings(db, config, apply=True, fetch=wrap(pages(ruling(body=LONG + "1"), ruling("2018누2", body=LONG + "2"),
                                                ruling("2018누3", body=LONG + "3"))),
                               clock=clock, deadline=client.PAGE_WORST_SECONDS + 10,  # 받은 직후 기한이 지난다
                               rejected=no_rejected, resume=True)
    assert result["deferred"] and not result["failed"] and not result["saved"]
    assert state.load(db, "rulings")["cursor_page"] == 1  # 받은 쪽을 버리지 않지만 저장 못 했으니 커서는 그대로


def test_rulings_dedupe_is_scoped_to_one_batch_of_pages(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 1)
    first, second = ruling("2018누1"), ruling("2019누2", court="서울행정법원")  # 본문이 같은 두 사건
    mark_loaded(db, "case", 2, source_id=store.SOURCE_ID["rulings"])
    db["case"].docs[0]["metadata"]["source_id"] = store.SOURCE_ID["rulings"]
    clock, fetched, wrap = ticking()
    fetch = wrap(pages(first, second))
    sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=clock, deadline=allow_pages(1),
                      rejected=no_rejected, resume=True)
    sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=lambda: 0, deadline=1e12,
                      rejected=no_rejected, resume=True)
    stored = {d["doc_id"] for d in db["case"].docs if d["doc_id"] != "seed"}
    assert {gid("2018누1"), gid("2019누2", "서울행정법원")} <= stored  # 날을 넘으면 같은 본문도 각자 저장된다(삭제·덮어쓰기 없음)
    one_batch = FakeDB()
    with patch("scripts.core.database.mongo_client.get_mongo_db", lambda: one_batch):
        together = rulings(one_batch, config, first, second, apply=True)
    assert together["skipped"]["dup_body"] == 1  # 한 묶음 안에서는 하나만


def test_rotation_changes_with_date_and_shares_split_between_datasets(db, config):
    from datetime import datetime
    order = ["review", "rulings", "disease"]
    assert daily.rotated(order, datetime(2026, 12, 20)) != daily.rotated(order, datetime(2026, 12, 21))
    assert sorted(daily.rotated(order, datetime(2026, 12, 22))) == sorted(order)
    for name, meta in (("comwel_review_decision", {}), ("comwel_disease_verdict", {}),
                       ("case", {"source_id": store.SOURCE_ID["rulings"]})):
        mark_loaded(db, name, 1, **meta)
    shares = []

    def fake_run_dataset(db_, dataset, config_, deadline, **kw):
        shares.append((dataset, deadline - daily.time.monotonic()))
        return {"status": "unchanged"}

    with patch.object(daily, "run_dataset", fake_run_dataset), patch.object(state, "now", lambda: datetime(2026, 12, 20)):
        daily.run(db, config_with(3000))
        assert [d for d, _ in shares] == daily.rotated(order, datetime(2026, 12, 20))
        first, second, third = (share for _, share in shares)  # 3000 초를 셋이 나누고, 안 쓴 몫은 다음 자료로 넘어간다
        assert 990 < first < 1010 and 1490 < second < 1510 and 2990 < third < 3010
        shares.clear()
        daily.run(db, config_with(900))  # 기본 예산: 세 자료가 모두 최소 몫 이상을 받는다
        assert len(shares) == 3 and all(share >= daily.MIN_SLICE_SECONDS for _, share in shares)


def test_stall_alarm_after_three_days_only(db, config):
    from datetime import datetime
    mark_loaded(db, "comwel_review_decision", 1)
    config = config_with(900)
    from dataclasses import replace
    config = replace(config, rulings=False, disease=False)
    now = datetime(2026, 12, 20, tzinfo=state.KST)
    with patch.object(daily, "run_dataset", lambda *a, **k: {"status": "unchanged"}), patch.object(state, "now", lambda: now):
        db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 4, "cycle_started_at": "2026-12-18T00:00:00+09:00"})
        assert daily.run(db, config)["warnings"] == 0
        db[state.COLLECTION].docs.clear()
        db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 4, "cycle_started_at": "2026-12-16T23:00:00+09:00"})
        out = daily.run(db, config)
    assert out["warnings"] == 1 and out["datasets"]["review"]["stalled"] and not out["failed"]
    from scripts.notify.daily_summary import datagokr_line
    text, warn = datagokr_line(out)
    assert warn and "3일" in text


import threading
import time as _time


class Hanging:
    """조각은 오지만 끝나지 않는 응답. close() 가 오면 읽기가 끝난다."""
    status_code = 200

    def __init__(self, tiny=False):
        self.closed, self.release = False, threading.Event()

    def iter_content(self, size):
        while not self.release.is_set():
            yield b"x"  # 조각이 아무리 작아도 전체 시간은 타이머가 끊는다
            _time.sleep(0.01)

    def close(self):
        self.closed = True
        self.release.set()


def test_watchdog_closes_a_slow_response_regardless_of_chunk_size(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "KEY")
    slow = Hanging()
    replies = [slow, Response(xml([{"accnum": "1"}]))]
    total, _ = client.fetch_page("review", 1, get=lambda *a, **k: replies.pop(0), sleep=lambda s: None, wall=0.1)
    assert slow.closed and total == 1 and not replies


def test_watchdog_gives_up_when_every_attempt_is_too_slow(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "KEY")
    with pytest.raises(client.DataGoKrError):
        client.fetch_page("review", 1, get=lambda *a, **k: Hanging(), sleep=lambda s: None, wall=0.05)


def test_page_worst_is_one_request_wall_plus_margin_and_min_slice_follows():
    assert client.PAGE_WORST_SECONDS == client.REQUEST_WALL_SECONDS + 10 == 160
    assert daily.MIN_SLICE_SECONDS == client.PAGE_WORST_SECONDS + sync.PROCESS_MARGIN_SECONDS == 280


# ── 이어받기 보강(work#82 3차) ──

def test_1_cycle_started_after_page_one_save_failure_resumes_even_if_total_same(db, config, monkeypatch):
    mark_loaded(db, "comwel_review_decision", 2)
    db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 1, "cycle_started_at": "2026-12-19T00:00:00+09:00"})
    called = []

    def fake_sync(db_, dataset, config_, **kw):
        called.append(dataset)
        return {"saved": 0, "failed": 0}

    with patch.object(sync, "sync_simple", fake_sync):
        result = daily.run_dataset(db, "review", config, time_deadline(), fetch=pages(review(), review("20170006002")))
    assert called == ["review"] and result["status"] == "synced"
    db[state.COLLECTION].docs.clear()
    with patch.object(sync, "sync_simple", fake_sync):
        assert daily.run_dataset(db, "review", config, time_deadline(),
                                 fetch=pages(review(), review("20170006002")))["status"] == "unchanged"


def time_deadline():
    return daily.time.monotonic() + 100000


def test_2_empty_last_page_with_reached_end_completes_cycle(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    items = tuple(review(f"2017000600{n}") for n in range(1, 5))  # 정확히 2쪽
    mark_loaded(db, "comwel_review_decision", 4)
    db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 3, "cycle_started_at": "2026-12-19T00:00:00+09:00",
                                     "cycle_total": 4, "cycle_received": 4, "cycle_seen": []})
    result = sync.sync_simple(db, "review", config, apply=True, fetch=pages(*items), resume=True)
    assert result["complete"] and not result["failed"]
    assert state.load(db, "review")["cursor_page"] == 1 and state.load(db, "review")["cycle_started_at"] is None


def test_3_seen_cleared_per_page_only_when_resuming(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 1)
    same = (review("20170006001"), review("20170006001"))  # 쪽을 넘는 같은 열쇠
    mark_loaded(db, "comwel_review_decision", 2)
    full = sync.sync_simple(db, "review", config, apply=False, fetch=pages(*same))
    assert full["skipped"]["dup_key"] == 1  # 수동 전체 적재: 실행 전체에서 정리
    part = sync.sync_simple(db, "review", config, apply=False, fetch=pages(*same), resume=True)
    assert part["skipped"]["dup_key"] == 0


def test_4_min_stage_seconds_comes_from_constants(capsys):
    assert daily.MIN_STAGE_SECONDS == (client.PAGE_WORST_SECONDS + sync.PROCESS_MARGIN_SECONDS
                                       + daily.FINISH_MARGIN_SECONDS)
    daily.main(["--min-seconds"])
    assert capsys.readouterr().out.strip() == str(daily.MIN_STAGE_SECONDS)
    script = open("run_daily.sh", encoding="utf-8").read()
    assert "-ge 600" not in script and "--min-seconds" in script


def test_5_no_total_probe_without_time_to_process(db, config):
    mark_loaded(db, "comwel_review_decision", 2)
    calls = []
    now = daily.time.monotonic()
    result = daily.run_dataset(db, "review", config, now + client.PAGE_WORST_SECONDS + 1,
                               fetch=lambda *a: calls.append(a) or (2, []))
    assert result["paused"] and not calls  # 받을 시간은 있어도 처리 여유(120초)가 없다


def test_7_missing_not_marked_when_total_changed_during_cycle(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    keep = [ruling(f"2018누{n}", body=LONG + str(n)) for n in (1, 2, 3)]
    ghost = ruling("2018누9999", body=LONG + "ghost")
    rulings(db, config, *keep, ghost, apply=True)
    db["case"].update_many({}, {"$set": {"metadata.source_total": 3}})
    clock, fetched, wrap = ticking()
    fetch = wrap(pages(*keep))
    sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=clock, deadline=allow_pages(1),
                      rejected=no_rejected, resume=True)
    assert state.load(db, "rulings")["cycle_total"] == 3
    # 바퀴 도중 원본 목록이 늘었다(끝 totalCount 4, 쪽 안 받은 행 합이 맞아야 완료)
    grown = keep + [ruling("2018누4", body=LONG + "4")]
    state_row = db[state.COLLECTION].docs[0]
    state_row["cycle_received"] = 2
    second = sync.sync_rulings(db, config, apply=True, fetch=pages(*grown), clock=lambda: 0, deadline=1e12,
                               rejected=no_rejected, resume=True)
    assert second["complete"] and second["total"] == 4  # 받은 행 합은 맞지만 시작 때 totalCount(3)와 달라
    assert not any("missing_since" in d["metadata"] for d in db["case"].docs)


def test_8_received_total_mismatch_restarts_cycle_without_source_total_or_missing(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    items = tuple(review(f"2017000600{n}") for n in range(1, 5))
    mark_loaded(db, "comwel_review_decision", 3)
    db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 2, "cycle_started_at": "2026-12-19T00:00:00+09:00",
                                     "cycle_total": 4, "cycle_received": 1, "cycle_seen": []})  # 앞 쪽 받은 행이 모자란 상태
    result = sync.sync_simple(db, "review", config, apply=True, fetch=pages(*items), resume=True)
    assert result["cycle_mismatch"] and not result["complete"]
    assert store.previous_total(db["comwel_review_decision"]) == 3  # source_total 안 바꿈
    assert state.load(db, "review")["cursor_page"] == 1 and state.load(db, "review")["cycle_started_at"] is None
    config_ = config_with(900)
    from dataclasses import replace
    config_ = replace(config_, rulings=False, disease=False)
    with patch.object(daily, "run_dataset", lambda *a, **k: {"status": "synced", "cycle_mismatch": True}):
        assert daily.run(db, config_)["warnings"] == 1


# ── 보강 3(work#82 4차) ──

def three_loaded(db):
    for name, meta in (("comwel_review_decision", {}), ("comwel_disease_verdict", {}),
                       ("case", {"source_id": store.SOURCE_ID["rulings"]})):
        mark_loaded(db, name, 1, **meta)
    db["case"].docs[0]["metadata"]["source_id"] = store.SOURCE_ID["rulings"]


def test_default_config_every_dataset_gets_at_least_one_page(db, config):
    """실제 기본 설정(예산 900)·run_daily.sh 가 넘기는 예산으로 세 자료 모두 한 쪽 이상 받는다."""
    three_loaded(db)
    assert config.daily_time_budget_seconds == 900
    for budget in (None, 1200):
        calls = []

        def fetch(dataset, page, rows):
            calls.append(dataset)
            return 1, [ruling()] if dataset == "rulings" else [review()]

        out = daily.run(db, config, fetch=fetch, budget=budget)
        assert {d for d in calls if d != "x"} >= {"review", "disease", "rulings"}, (budget, out)
        assert not any(r.get("status") in ("paused", "skipped_share") for r in out["datasets"].values())


def test_min_slice_and_stage_minimum_share_constants(capsys):
    assert daily.MIN_STAGE_SECONDS == daily.MIN_SLICE_SECONDS + daily.FINISH_MARGIN_SECONDS
    daily.main(["--min-seconds"])
    assert capsys.readouterr().out.strip() == str(daily.MIN_STAGE_SECONDS)


def test_share_below_min_slice_is_skipped_share_not_paused_nor_warning(db, config):
    three_loaded(db)
    out = daily.run(db, config, fetch=lambda *a: pytest.fail("받음"), budget=daily.MIN_STAGE_SECONDS)
    statuses = [r["status"] for r in out["datasets"].values()]
    assert "skipped_share" in statuses and "paused" not in statuses
    from scripts.notify.daily_summary import datagokr_line
    text, warn = datagokr_line({"failed": 0, "warnings": 0, "datasets": {"review": {"status": "skipped_share"}}})
    assert "몫" in text and not warn and out["warnings"] == 0


def test_timer_starts_before_connect_and_closes_response_at_wall(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "KEY")
    slow = Hanging()

    def slow_get(*a, **k):
        _time.sleep(0.15)  # 연결·첫 응답에 시간을 먹는다
        return slow

    with pytest.raises(client.DataGoKrError):
        client.fetch_page("review", 1, get=slow_get, sleep=lambda s: None, wall=0.1, attempts=1)
    assert slow.closed  # 연결 단계에서 이미 시간이 지나 응답이 오자마자 닫혔다


def test_retry_is_refused_when_remaining_time_is_short(monkeypatch):
    monkeypatch.setenv(client.KEY_ENV, "KEY")
    calls = []

    def bad(*a, **k):
        calls.append(1)
        return Response(b"x", status=500) if False else Hanging()

    slept = []
    with pytest.raises(client.OutOfTime):
        client.fetch_page("review", 1, get=bad, sleep=slept.append, wall=0.01, give_up_at=100, clock=lambda: 0,
                          retry_margin=sync.PROCESS_MARGIN_SECONDS)  # 0+5+160+120 > 100
    assert len(calls) == 1 and not slept
    calls.clear()
    replies = [Hanging(), Response(xml([{"accnum": "1"}]))]
    total, _ = client.fetch_page("review", 1, get=lambda *a, **k: replies.pop(0), sleep=lambda s: None, wall=0.01,
                                 give_up_at=1000, clock=lambda: 0, retry_margin=120)
    assert total == 1


def test_out_of_time_on_retry_pauses_dataset_without_failure(db, config):
    mark_loaded(db, "comwel_review_decision", 1)

    def fetch(dataset, page, rows):
        raise client.OutOfTime("x")

    out = daily.run_dataset(db, "review", config, time_deadline(), fetch=fetch)
    assert out["status"] == "paused" and not out.get("failed")


def rulings_setup(db):
    mark_loaded(db, "case", 3, source_id=store.SOURCE_ID["rulings"])
    db["case"].docs[0]["metadata"]["source_id"] = store.SOURCE_ID["rulings"]


def test_rulings_batch_page_limit_from_remaining_time(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 1)
    rulings_setup(db)
    per = client.PAGE_WORST_SECONDS + sync.PAGE_PROCESS_SECONDS
    assert sync.batch_pages(per * 3 + 5, lambda: 0) == 3 and sync.batch_pages(10, lambda: 0) == 1
    items = [ruling(f"2018누{n}", body=LONG + str(n)) for n in range(1, 7)]
    fetched = []

    def fetch(dataset, page, rows):
        fetched.append(page)
        return pages(*items)(dataset, page, rows)

    result = sync.sync_rulings(db, config, apply=True, fetch=fetch, clock=lambda: 0, deadline=per * 2 + 1,
                               rejected=no_rejected, resume=True, margin=0)
    assert fetched == [1, 2] and result["paused"] and not result["failed"]
    assert state.load(db, "rulings")["cursor_page"] == 3  # 쪽 단위로 올림


def test_rulings_cursor_stops_before_first_unsaved_page(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 1)
    rulings_setup(db)
    items = [ruling(f"2018누{n}", body=LONG + str(n)) for n in range(1, 4)]
    bad = gid("2018누2")

    def save(dataset, document):
        return document["doc_id"] != bad

    result = sync.sync_rulings(db, config, apply=True, fetch=pages(*items), save=save, rejected=no_rejected,
                               resume=True)
    assert result["failed"] == 1 and not result["complete"]
    row = state.load(db, "rulings")
    assert row["cursor_page"] == 2 and row["cycle_received"] == 1 and len(row["cycle_seen"]) == 1  # 1쪽만 깨끗


def test_rulings_mid_batch_fetch_failure_keeps_received_pages_then_reports(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 1)
    rulings_setup(db)
    items = [ruling(f"2018누{n}", body=LONG + str(n)) for n in range(1, 4)]
    inner = pages(*items)

    def fetch(dataset, page, rows):
        if page == 3:
            raise client.DataGoKrError("HTTP 500")
        return inner(dataset, page, rows)

    with pytest.raises(client.DataGoKrError) as caught:
        sync.sync_rulings(db, config, apply=True, fetch=fetch, rejected=no_rejected, resume=True)
    stored = {d["doc_id"] for d in db["case"].docs if d["doc_id"] != "seed"}
    assert stored == {gid("2018누1"), gid("2018누2")} and caught.value.partial["saved"] == 2
    assert state.load(db, "rulings")["cursor_page"] == 3
    out = {}
    with patch.object(sync, "sync_rulings", side_effect=caught.value):
        out = daily.run_dataset.__wrapped__ if False else None
    # daily.run 은 부분 저장 건수를 실패 결과에 싣는다
    three = FakeDB()
    with patch.object(daily, "run_dataset", side_effect=caught.value):
        mark_loaded(three, "case", 1, source_id=store.SOURCE_ID["rulings"])
        from dataclasses import replace
        run = daily.run(three, replace(config, review=False, disease=False))
    assert run["datasets"]["rulings"]["saved"] == 2 and run["failed"] == 1


def test_mismatch_reset_sets_restart_pending_and_next_run_does_not_end_unchanged(db, config, monkeypatch):
    monkeypatch.setattr(client, "PAGE_ROWS", 2)
    items = tuple(review(f"2017000600{n}") for n in range(1, 5))
    mark_loaded(db, "comwel_review_decision", 4)
    db[state.COLLECTION].insert_one({"dataset": "review", "cursor_page": 2, "cycle_started_at": "2026-12-19T00:00:00+09:00",
                                     "cycle_total": 4, "cycle_received": 1, "cycle_seen": []})
    result = sync.sync_simple(db, "review", config, apply=True, fetch=pages(*items), resume=True)
    assert result["cycle_mismatch"] and state.load(db, "review")["restart_pending"]
    called = []
    with patch.object(sync, "sync_simple", lambda *a, **k: called.append(1) or {"saved": 0, "failed": 0}):
        out = daily.run_dataset(db, "review", config, time_deadline(), fetch=pages(*items))  # total(4) == previous(4)
    assert called and out["status"] == "synced"
    # 새 바퀴가 시작되면 표시가 지워진다
    done = sync.sync_simple(db, "review", config, apply=True, fetch=pages(*items), resume=True)
    assert done["complete"] and not state.load(db, "review")["restart_pending"]
