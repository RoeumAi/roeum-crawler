"""판례 선고일 읽기(부제 꼴 표본)와 fix:case-judgment-date (roeum-crawler#107)."""
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from bson import json_util

from scripts.case.logic.scraper import extract_judgment_date
from scripts.migrations.case_judgment_date import cited_dates, citation_date, instance_date, parse_args, run

# 운영 case 에서 선고일이 비어 있던 부제 꼴(2026-12-14 조사)
READABLE = [
    ("대법원 1984. 11. 13. 선고 84다카414 판결", "1984-11-13"),
    ("대법원 1982. 9. 14. 선고 82다174, 82다카390 판결", "1982-09-14"),
    ("대법원 1992. 12. 22. 선고 91다45165 전원합의체 판결", "1992-12-22"),
    ("대전고등법원 2011. 9. 28. 선고 (청주)2011누144 판결", "2011-09-28"),
    ("대법원 2000. 2. 25 선고 98다16814 판결", "2000-02-25"),
    ("대법원 1977. 9. 28. 선고 77다300 판결대법원 1977. 9. 28. 선고 77다300 판결", "1977-09-28"),
    ("대법원 2006. 2. 23. 자 2005부4 결정", "2006-02-23"),
    ("대법원 1991. 3. 27.자 90두24 결정", "1991-03-27"),
    ("헌법재판소 2001. 7. 19.자 99헌마663 전원합의체 결정", "2001-07-19"),
    ("대법원 2016. 6. 16. 자 2016초기318 전원합의체 결정", "2016-06-16"),
    ("서울중앙지법 2010. 6. 4. 자 2010카합182 결정 : 확정", "2010-06-04"),
    ("인천지법 부천지원 2001. 4. 13. 자 2001카합160 결정：항고기각, 확정", "2001-04-13"),
    ("서울민사지법 1988. 10. 12. 자 88가합39479 제18부결정 : 확정", "1988-10-12"),
    ("대법원 1979. 12. 7. 자 79초70 재정", "1979-12-07"),
    ("대법원 1994. 3. 16. 자 93마1822, 1823 결정", "1994-03-16"),
    ("대구고등법원 2012. 6. 22. 2011누281 항소취하", "2012-06-22"),
    ("대법원 2017. 6. 15. 2017두36861 처분청승소", "2017-06-15"),
    ("대법원 2008. 8. 21. 2008두8239 처분청패소", "2008-08-21"),
    # 괄호 속 날짜(원심·재결)는 세지 않는다
    ("대법원 2004. 3. 25. 선고 2003다67359 판결 (원심 서울고법 2003. 10. 1. 선고 2002나1234 판결)", "2004-03-25"),
    ("대법원 2004. 3. 25. 선고 2003다67359 판결 (원심 (춘천)서울고법 2003. 10. 1. 선고 2002나1 판결)", "2004-03-25"),
    ("서울행정법원 2003. 5. 2. 선고 2002구합1 판결 (재결 2002.09.18.)", "2003-05-02"),
    # 같은 날짜의 다른 표기는 하나다
    ("대법원 2004. 3. 25. 선고 2003다67359 판결대법원 2004. 03. 25. 선고 2003다67359 판결", "2004-03-25"),
]

UNREADABLE = [
    # 여러 심급의 날짜가 섞인 부제(운영 618235·423464) — 추측하지 않는다
    "대법원 2026. 3. 12. 2026두30056 기각][수원고등법원 2025. 12. 12. 2025누695 기각][수원지방법원 2025. 1. 15. 2024구합60672 처분청 일부 패소",
    ("대법원 2022. 11. 17. 2022두50946 처분청 승소][서울고등법원 2022. 6. 21. 2021누36709 처분청 승소]"
     "[서울행정법원 2021. 2. 10. 2020구단59072 처분청 패소"),
    "대법원 2004. 3. 25. 선고 2003다1 판결, 2004. 4. 8. 선고 2003다2 판결",
    "대법원 2004. 3. 25. 선고 2003다1 판결][서울고법 2004. 3. 25. 선고 2002나1 판결",
    "서울행정법원 2009구합6780",
    "광주고등법원-2016나10826",
    "행정심판위원회-행정심판재결례-2000-05313 (2000.09.18.)",  # 선고일이 아니라 재결례 표기
    "대법원 2001. 13. 40. 선고 2000다1 판결",
    "",
    None,
]


@pytest.mark.parametrize("subtitle,expected", READABLE)
def test_reads_every_observed_shape(subtitle, expected):
    assert extract_judgment_date(subtitle) == expected


@pytest.mark.parametrize("subtitle", UNREADABLE)
def test_leaves_uncertain_subtitle_empty(subtitle):
    assert extract_judgment_date(subtitle) is None


def row(_id, doc_id="84367", sub_title="대법원 2006. 2. 23. 자 2005부4 결정", **meta):
    return {"_id": _id, "doc_id": doc_id, "sub_title": sub_title,
            "metadata": {"effective": None, "updated_at": "2026-07-05T12:17:03", **meta}}


def database(rows):
    collection = MagicMock()
    collection.find.return_value = rows
    collection.update_one.return_value = MagicMock(modified_count=1)
    return {"case": collection}, collection


def args(backup=None, from_citations=False, min_citations=2):
    return SimpleNamespace(apply=bool(backup), backup=backup, samples=5, from_citations=from_citations,
                           min_citations=min_citations)


def silent(_):
    pass


def test_preview_never_writes():
    db, collection = database([row(1), row(2)])
    stat = run(args(), db, out=silent, fetch=lambda _: "20060223", sleep=silent)
    collection.update_one.assert_not_called()
    assert (stat["docs"], stat["rows"], stat["written"]) == (1, 2, 0)


def test_apply_backs_up_previous_values_then_sets_two_fields(tmp_path):
    path = tmp_path / "backup.jsonl"
    db, collection = database([row(1)])
    seen = []
    collection.update_one.side_effect = lambda *a, **k: seen.append(path.read_text()) or MagicMock(modified_count=1)
    stat = run(args(str(path)), db, out=silent, fetch=lambda _: "20060223", sleep=silent)
    assert stat["written"] == 1
    line = json_util.loads(seen[0])
    assert line["_id"] == 1
    assert line["before"] == {"metadata.effective": None, "metadata.updated_at": "2026-07-05T12:17:03"}
    query, update = collection.update_one.call_args.args
    assert query == {"_id": 1, "metadata.effective": {"$in": [None, ""]}}
    assert set(update["$set"]) == {"metadata.effective", "metadata.updated_at"}
    assert update["$set"]["metadata.effective"] == "2006-02-23"


def test_skips_mismatch_mixed_instances_and_counts_failures(tmp_path):
    def fetch(doc_id):
        if doc_id == "fail":
            raise KeyError("선고일자")
        return "00010101"

    db, collection = database([row(1, "mismatch"), row(2, "fail"), row(3, "mixed", UNREADABLE[0])])
    unmatched = {"선고일자": "20250115", "법원명": "", "사건번호": ""}
    stat = run(args(str(tmp_path / "b.jsonl")), db, out=silent, fetch=fetch, sleep=silent, detail=lambda _: unmatched)
    collection.update_one.assert_not_called()
    assert (stat["mismatched"], stat["failed"], stat["unreadable"], stat["docs"]) == (1, 1, 1, 0)


def test_apply_requires_backup():
    with pytest.raises(SystemExit):
        parse_args(["--apply"])


def test_picks_the_instance_named_by_the_api_from_a_mixed_subtitle():
    mixed = UNREADABLE[0]
    assert instance_date(mixed, "수원지방법원", "2024구합60672") == "2025-01-15"
    assert instance_date(mixed, "수원고등법원", "2025누695") == "2025-12-12"
    assert instance_date(mixed, "서울행정법원", "2024구합60672") is None
    assert instance_date(mixed, "", "") is None


def test_fills_mixed_subtitle_only_when_instance_and_api_agree():
    body = {"선고일자": "20250115", "법원명": "수원지방법원", "사건번호": "2024구합60672"}
    db, _ = database([row(1, "618235", UNREADABLE[0])])
    stat = run(args(), db, out=silent, sleep=silent, detail=lambda _: body)
    assert (stat["docs"], stat["by_basis"]["instance"]) == (1, 1)
    db, _ = database([row(1, "618235", UNREADABLE[0])])
    stat = run(args(), db, out=silent, sleep=silent, detail=lambda _: {**body, "선고일자": "20250116"})
    assert (stat["docs"], stat["mismatched"]) == (0, 1)


def citing(doc_id, content):
    return {"doc_id": doc_id, "content": content}


def test_citation_date_requires_one_agreed_date_from_another_document():
    subtitle = "서울행정법원 2009구합6780"
    text = "【제1심판결】 서울행정법원 2009. 10. 1. 선고 2009구합6780 판결"
    later = "서울행정법원 2009. 10. 8. 선고 2009구합6780 판결"
    cited = cited_dates([citing("2", text), citing("3", "서울행법 2009.10.1. 선고 2009구합6780")])
    assert citation_date("1", subtitle, cited) == ("2009-10-01", 2)
    assert citation_date("2", subtitle, cited) == ("2009-10-01", 1)  # 자기 글은 근거 수에서 뺀다
    assert citation_date("2", subtitle, cited_dates([citing("2", text)])) == (None, 0)  # 자기 글만
    other = cited_dates([citing("2", text), citing("3", later)])
    assert citation_date("1", subtitle, other) == (None, 2)
    own = cited_dates([citing("1", later), citing("2", text), citing("3", text)])
    assert citation_date("1", subtitle, own) == (None, 2)  # 자기 글의 다른 날짜
    early = cited_dates([citing("2", "서울행정법원 2008. 10. 1. 선고 2009구합6780 판결")])
    assert citation_date("1", subtitle, early) == (None, 0)  # 접수 연도보다 이른 선고
    assert cited_dates([citing("2", "2009. 10. 1. 선고 2009구합6780"), citing("3", "서울행정법원 2009구합6780")]) == {}


def citation_database(*sources):
    target = row(1, "369110", "서울행정법원 2009구합6780")
    collection = MagicMock()
    collection.find.side_effect = lambda query, *_: [target] if "metadata.effective" in query else list(sources)
    return {"case": collection}


CITED = "서울행정법원 2009. 10. 1. 선고 2009구합6780 판결"


def test_citation_fill_is_opt_in_and_yields_to_a_real_api_date():
    def db():
        return citation_database(citing("2", CITED), citing("3", CITED))

    assert run(args(), db(), out=silent, fetch=lambda _: "00010101", sleep=silent)["docs"] == 0
    stat = run(args(from_citations=True), db(), out=silent, fetch=lambda _: "00010101", sleep=silent)
    assert (stat["docs"], stat["by_basis"]["citation"], stat["citation_sources"]) == (1, 1, {"1": 0, "2+": 1})
    stat = run(args(from_citations=True), db(), out=silent, fetch=lambda _: "20091002", sleep=silent)
    assert (stat["docs"], stat["mismatched"]) == (0, 1)


def test_single_citation_is_filled_only_when_asked():
    def never(_):
        raise AssertionError("근거가 모자라면 API 를 부르지 않는다")

    db = citation_database(citing("2", CITED))
    stat = run(args(from_citations=True), db, out=silent, fetch=never, sleep=silent)
    assert (stat["docs"], stat["citation_below_min"]) == (0, 1)
    db = citation_database(citing("2", CITED))
    stat = run(args(from_citations=True, min_citations=1), db, out=silent, fetch=lambda _: "00010101", sleep=silent)
    assert (stat["docs"], stat["citation_sources"]) == (1, {"1": 1, "2+": 0})


def test_conflicting_citation_dates_are_counted_and_skipped():
    db = citation_database(citing("2", CITED), citing("369110", CITED.replace("10. 1.", "10. 8.")))
    stat = run(args(from_citations=True, min_citations=1), db, out=silent, fetch=lambda _: "00010101", sleep=silent)
    assert (stat["docs"], stat["citation_conflict"]) == (0, 1)


def test_min_citations_defaults_to_two_and_rejects_zero():
    assert parse_args([]).min_citations == 2
    with pytest.raises(SystemExit):
        parse_args(["--min-citations", "0"])


def test_backup_line_holds_only_the_fields_that_existed(tmp_path):
    path = tmp_path / "backup.jsonl"
    bare = {"_id": 2, "doc_id": "84367", "sub_title": "대법원 2006. 2. 23. 자 2005부4 결정", "metadata": {}}
    db, _ = database([row(1), bare])
    run(args(str(path)), db, out=silent, fetch=lambda _: "20060223", sleep=silent)
    assert [json_util.loads(line) for line in path.read_text().splitlines()] == [
        {"collection": "case", "_id": 1, "doc_id": "84367",
         "before": {"metadata.effective": None, "metadata.updated_at": "2026-07-05T12:17:03"}},
        {"collection": "case", "_id": 2, "doc_id": "84367", "before": {}},
    ]


def test_write_failure_stops_the_run_with_previous_values_already_saved(tmp_path):
    path = tmp_path / "backup.jsonl"
    db, collection = database([row(1, "a"), row(2, "a"), row(3, "b")])
    collection.update_one.side_effect = [MagicMock(modified_count=1), RuntimeError("write failed")]
    with pytest.raises(RuntimeError):
        run(args(str(path)), db, out=silent, fetch=lambda _: "20060223", sleep=silent)
    assert collection.update_one.call_count == 2  # 다음 문서는 손대지 않는다
    assert [json_util.loads(line)["_id"] for line in path.read_text().splitlines()] == [1, 2]
