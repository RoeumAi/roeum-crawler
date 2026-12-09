from scripts.core.relations import doc, keys
from scripts.core.relations.name_resolver import NameResolver
from scripts.core.relations.sync_plan import decide_write, needs_rebuild


def test_article_number_normalizes_api_forms():
    assert keys.article_number("0011", "00") == "11"
    assert keys.article_number("0076", "03") == "76.3"
    assert keys.article_number("7", "2") == "7.2"
    assert keys.article_number("별표7") == "별표7"
    assert keys.article_number("") is None and keys.article_number("가") is None


def test_parse_clause():
    assert keys.parse_clause("제17조제1항제5호") == ("17", 1, 5)
    assert keys.parse_clause("제12조") == ("12", None, None)
    assert keys.parse_clause("제43조의2제1항") == ("43.2", 1, None)
    assert keys.parse_clause("제37조제1항제2호의2") == ("37", 1, "2.2")
    assert keys.parse_clause("") == (None, None, None)


def test_key_builders():
    assert keys.article_key("001872", "76.3") == "law:001872:76.3"
    assert keys.article_key("001872", None) == "law:001872"
    assert keys.lawname_key("민 법", "750") == "lawname:민법:750"
    assert keys.adrule_key("22131") == "adrule:22131"


def test_normalize_name_treats_middle_dot_variants_and_spaces_as_same():
    # 인용 글('일.가정')과 저장 제목('일ㆍ가정')의 가운뎃점 모양: . · ㆍ ‧ ・ 와 공백
    for mark in (".", "\u00b7", "\u318d", "\u2027", "\u30fb", " ", ""):
        assert keys.normalize_name(f"일{mark}가정") == "일가정", repr(mark)
    assert keys.normalize_name("초\u318d중등 교육법") == keys.normalize_name("초.중등교육법") == "초중등교육법"
    assert keys.normalize_name("가-나(다)법, 라") == "가-나(다)법,라"  # 다른 기호는 그대로
    for mark in ("\uff0e", "\uff65", "\u2219", "\u119e", "\u2022", "\u22c5"):
        assert keys.normalize_name(f"일{mark}가정") == "일가정", repr(mark)


def test_normalize_name_keeps_dot_between_digits():
    for written in ("5.18민주화운동 등에 관한 특별법", "5ㆍ18민주화운동 등에 관한 특별법", "5．18 민주화운동 등에 관한 특별법"):
        assert keys.normalize_name(written) == "5.18민주화운동등에관한특별법", written
    assert keys.normalize_name("518민주화운동") != keys.normalize_name("5.18민주화운동")
    assert keys.lawname_key("초.중등교육법", "20") == "lawname:초중등교육법:20"


def test_normalize_name_folds_width_and_dot_runs():
    for mark in ("\u2e31", "\u0387", "\u2024", "..", "\u318d.", ". ."):
        assert keys.normalize_name(f"일{mark}가정") == "일가정", repr(mark)
    for written in ("５．１８민주화운동", "5..18민주화운동", "5ㆍ.18민주화운동", "5\u2e3118 민주화운동"):
        assert keys.normalize_name(written) == "5.18민주화운동", written


def test_dot_characters_are_an_explicit_set():
    assert keys._DOTS == frozenset(".\uff0e\u2024\ufe52\u00b7\u0387\u318d\u119e\u2027\u30fb\uff65\u2022\u2219\u22c5\u2e31")
    written = (".", "\u00b7", "\u318d", "\u2027", "\u30fb", "\uff65", "\u2022", "\u2219", "\u22c5", "\u119e", "\u2e31", "\u0387")
    assert all(keys.normalize_name(f"일{mark}가정") == "일가정" for mark in written)
    # 가운뎃점이 아닌 둥근 기호·옛한글 모음은 그대로 둔다
    for mark in ("\u2299", "\u22a1", "\u25e6", "\u2023", "\u2043", "\u11a2", "\u119d"):
        assert keys.normalize_name(f"일{mark}가정") != "일가정", repr(mark)


def test_normalize_name_drops_format_characters():
    for mark in ("\u200b", "\u2060", "\ufeff", "\u200d", "\u00ad"):
        assert keys.normalize_name(f"일{mark}가정") == "일가정", repr(mark)
    assert keys.normalize_name("5\u200b.\u200b18") == "5.18"


def test_normalize_name_drops_dot_unless_digits_on_both_sides():
    for written in ("남북.6자", "남북ㆍ6자", "남북 6자"):
        assert keys.normalize_name(written) == "남북6자", written
    assert keys.normalize_name("6.남북") == keys.normalize_name("6남북")
    for written in ("5.18.", "5ㆍ18.", ".5.18"):
        assert keys.normalize_name(written) == "5.18", written


def test_normalize_name_converts_only_width_of_letters_and_digits():
    assert keys.normalize_name("ＡＢｃ１２\u3000법") == "ABc12법"
    assert keys.normalize_name("\u1100\u1161법") == "가법"  # 풀어 쓴 한글(NFD)
    for kept in ("\u3131\u314f", "\u2161", "\u2460", "\u321c", "\uff1a", "\uff08가\uff09"):
        assert keys.normalize_name(kept) == kept, repr(kept)
    # 전각 콜론이 lawname 키 구분자가 되지 않는다
    assert keys.lawname_key("가\uff1a나법", "3").split(":") == ["lawname", "가\uff1a나법", "3"]


def test_name_resolver_matches_dot_variants():
    r = NameResolver()
    r.add_law("1", "남녀고용평등과 일\u318d가정 양립 지원에 관한 법률")
    for mark in (".", "\u2027", "\u30fb"):
        assert r.resolve(f"남녀고용평등과 일{mark}가정 양립 지원에 관한 법률") == "1"


def test_name_resolver_names_abbreviation_and_ambiguity():
    r = NameResolver()
    r.add_law("1", "남녀고용평등과 일ㆍ가정 양립 지원에 관한 법률", ["남녀고용평등법"])
    r.add_law("2", "근로기준법")
    r.add_law("3", "근로기준법 시행령")
    r.add_law("4", "가나법 ( 약칭: 다라법 )")
    assert r.resolve("남녀고용평등과 일·가정 양립 지원에 관한 법률") == "1"
    assert r.resolve("남녀고용평등법") == "1"
    assert r.resolve("다라법") == "4" and r.resolve("가나법") == "4"
    assert r.child_law_id("2", "시행령") == "3"
    assert r.resolve("민법") is None
    r.add("근로기준법", "999")
    assert r.resolve("근로기준법") is None  # 둘 이상에 걸리면 해석하지 않음


def test_resolver_version_is_order_independent():
    a, b = NameResolver(), NameResolver()
    a.add_law("1", "가법"); a.add_law("2", "나법")
    b.add_law("2", "나법"); b.add_law("1", "가법")
    assert a.version() == b.version()
    b.add_law("3", "다법")
    assert a.version() != b.version()


def _edge(article, key):
    return {"from": {"article": article, "paragraph": None, "item": None}, "to": {"key": key}, "type": "시행령",
            "via": ["lsDelegated"], "line": ""}


def test_build_doc_to_keys_hash_and_id():
    owner = {"key": "law:1"}
    e1, e2, e3 = _edge("1", "law:2:8"), _edge("2", "law:2:7"), _edge("3", "law:2:8")
    first = doc.build_doc("delegation", owner, {"mst": "9"}, [e1, e2, e3], now="t")
    second = doc.build_doc("delegation", owner, {"mst": "9"}, [e3, e1, e2], now="t2")
    assert first["_id"] == "delegation:law:1"
    assert first["to_keys"] == ["law:2:7", "law:2:8"]
    assert first["edges_hash"] == second["edges_hash"]
    assert first["counts"] == {"edges": 3, "unresolved": 0}


def test_decide_write_unchanged_changed_and_hold():
    owner = {"key": "law:1"}
    src = {"mst": "9", "depends_on": {}}
    edges = [_edge(str(i), f"law:2:{i}") for i in range(10)]
    old = doc.build_doc("delegation", owner, src, edges, now="t")
    assert decide_write(None, old, hold_removals=False).verdict == "write"
    assert decide_write(old, doc.build_doc("delegation", owner, src, list(reversed(edges)), now="t2"), hold_removals=False).verdict == "unchanged"
    more = doc.build_doc("delegation", owner, src, edges + [_edge("11", "law:2:11")])
    assert decide_write(old, more, hold_removals=False).verdict == "write"
    shrunk = doc.build_doc("delegation", owner, src, edges[:4])
    assert decide_write(old, shrunk, hold_removals=False).verdict == "held"
    assert decide_write(old, shrunk, force=True, hold_removals=False).verdict == "write"


def test_needs_rebuild_rules():
    owner = {"key": "law:1"}
    existing = doc.build_doc("delegation", owner, {"mst": "9", "depends_on": {"law:2": "5"}}, [])
    assert not needs_rebuild(existing, "9", {"law:2": "5"})
    assert needs_rebuild(existing, "10", {"law:2": "5"})        # 주인 판본 바뀜
    assert needs_rebuild(existing, "9", {"law:2": "6"})         # 하위 법령 판본만 바뀜
    assert needs_rebuild(None, "9", {})
    assert needs_rebuild({**existing, "parser_version": 0}, "9", {"law:2": "5"})


def test_same_mst_new_effective_version_rebuilds_and_rewrites():
    owner = {"key": "law:1", "doc_id": "9-20260101"}
    edges = [_edge("1", "law:2:1")]
    old = doc.build_doc("delegation", owner, {"mst": "9", "depends_on": {}}, edges, now="t")
    assert not needs_rebuild(old, "9", {}, "9-20260101")
    assert needs_rebuild(old, "9", {}, "9-20261001")                 # MST 는 같고 시행일만 달라진 분할 시행
    moved = doc.build_doc("delegation", {**owner, "doc_id": "9-20261001"}, {"mst": "9", "depends_on": {}}, edges)
    assert decide_write(old, moved, hold_removals=False).verdict == "write"                       # 간선이 같아도 주인 판본 표시는 갱신


def test_normalize_name_treats_only_ascii_digits_as_digits():
    assert keys.normalize_name("٥.١법") == "٥١법"  # 아랍 숫자 사이 점은 지운다


def test_lawname_key_keeps_field_count_when_name_has_colon():
    assert keys.lawname_key("가:나법", "3") == "lawname:가：나법:3"
    assert keys.lawname_key("가:나법") == "lawname:가：나법"
