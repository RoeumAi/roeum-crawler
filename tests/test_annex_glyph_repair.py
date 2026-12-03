from scripts.core import annex_glyph_repair as g


def _line(text, x=0.0, y=0.0):
    return {"spans": [{"chars": [{"c": c, "bbox": (x + i * 10, y, x + i * 10 + 10, y + 12)} for i, c in enumerate(text)]}]}


def test_cluster_with_context():
    page = {"blocks": [{"lines": [_line("3. *는해당기관이특")]}]}
    (site,) = g.sites_in_page(page, 3)
    assert (site.cluster, site.left, site.right) == ("*", "3.", "는해당기관이")
    assert not site.merged


def test_split_equation_pieces_merge():
    page = {"blocks": [{"lines": [_line("값()이", 0, 0), _line("", 12, 10), _line("", 12, -10)]}]}
    sites = g.sites_in_page(page, 2)
    merged = [s for s in sites if s.merged]
    assert len(merged) == 1 and sorted(merged[0].cluster) == sorted("")
    assert g.apply_mapping("값()이", {merged[0].key: "C/T"}) == "값(C/T)이"


def test_extract_between_requires_unique_anchors():
    assert g.extract_between('3. “*” 는 해당 기관이', "3.", "는해당기관이") == "“*”"
    assert g.extract_between('3. "*" 는 해당', "3.", "는해당") == "“*”"
    assert g.extract_between("값( $\\frac{C}{T}$ )이 1", "값(", ")이1") == "C/T"
    assert g.extract_between("전혀 다른 글", "3.", "는해당기관이") is None
    assert g.extract_between("3.가나3.다라는해당", "3.", "는해당") is None  # 앞 글자가 두 곳에 맞아 결과가 둘
    assert g.extract_between("3.는해당", "3.", "는해당") is None  # 깨진 기호가 그대로면 거부
    assert g.extract_between("3.가나다라마바사아자차카타파하는해당", "3.", "는해당") is None  # 너무 긺


def test_mapping_needs_agreement(monkeypatch):
    sites = [g.Site(1, "", "가나", "다라", (0, 0, 1, 1)), g.Site(1, "", "마바", "사아", (5, 5, 6, 6))]
    monkeypatch.setattr(g, "render_site", lambda pdf, site, scale: f"{site.left}{scale}".encode())
    answers = {"가나": "가나“다라", "마바": "마바”사아"}
    reader = lambda png: answers[png.decode()[:2]]
    report = g.build_mapping(b"", reader, sites)
    assert report.mapping == {} and "다르게 읽힘" in report.skipped[""]
    answers["마바"] = "마바“사아"
    assert g.build_mapping(b"", reader, sites).mapping == {"": "“"}


def test_two_scales_must_agree(monkeypatch):
    site = g.Site(1, "", "가나", "다라", (0, 0, 1, 1))
    monkeypatch.setattr(g, "render_site", lambda pdf, s, scale: str(scale).encode())
    reader = lambda png: "가나“다라" if png == b"3.0" else "가나”다라"
    assert g.read_site(b"", site, reader) is None


def test_repair_article_changes_content_and_blocks_only_for_read_clusters(monkeypatch):
    monkeypatch.setattr(g, "build_mapping", lambda pdf, reader: g.RepairReport(mapping={"": "“"}))
    article = {"content": "ab", "annex": {"document_blocks": [{"text": ""}], "x": 1}}
    out, _ = g.repair_article(article, b"", None)
    assert out["content"] == "a“b" and out["annex"]["document_blocks"] == [{"text": "“"}] and out["annex"]["x"] == 1
    assert article["content"] == "ab"


def test_skipped_longer_cluster_and_embedded_runs_stay_untouched():
    mapping = {"": "“"}
    skipped = ("*",)
    assert g.apply_mapping("* 그리고 ", mapping, skipped) == "* 그리고 “"
    assert g.apply_mapping("", mapping, skipped) == ""


def test_ambiguous_straight_quote_is_rejected():
    assert g.extract_between('문장의끝"이다', "문장의끝", "이다") is None
    assert g.extract_between('문장의끝”이다', "문장의끝", "이다") == "”"


def test_same_context_at_different_places_is_read_separately(monkeypatch):
    sites = [g.Site(1, "\uf000", "가나", "다라", (0, 0, 1, 1)), g.Site(2, "\uf000", "가나", "다라", (0, 0, 1, 1))]
    calls = []
    monkeypatch.setattr(g, "render_site", lambda pdf, site, scale: f"{site.page}".encode())
    reader = lambda png: calls.append(png) or ("가나“다라" if png == b"1" else "가나”다라")
    report = g.build_mapping(b"", reader, sites)
    assert report.mapping == {} and "다르게 읽힘" in report.skipped["\uf000"]


def test_cluster_with_spaces_in_text_is_matched():
    assert g.apply_mapping("3. \uf000 * \uf000 는", {"\uf000*\uf000": "“*”"}) == "3. “*” 는"
