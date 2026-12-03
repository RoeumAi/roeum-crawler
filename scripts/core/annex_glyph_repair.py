"""별표 PDF 의 깨진 기호(U+E000~F8FF)를 그 PDF 안의 글자 그림으로 읽어 바꾼다. 수동 도구 `manual.py fix:annex-reextract` 만 쓴다.

왜 재추출만으로 안 고쳐졌나(2026-12-03 확인): 깨진 기호 쪽은 글자 정보(텍스트 층)가 있어 추출 서버가 '믿을 수 있는 원문'으로 보고
이미지 인식 대신 원문을 그대로 쓴다(추출 서버의 글자 하나씩 읽는 함수 `resolve_private_glyphs` 는 정의만 있고 호출되지 않는다).
이미지 인식 대상이 되는 건 글자 정보가 없는 쪽이나 복구 영역뿐이라, 다시 추출해도 같은 깨진 기호가 나온다.

왜 코드→글자 대응표가 아닌가: 글꼴이 ToUnicode 없는 부분집합 글꼴(Identity-H)이라 같은 U+F000 이 여는·닫는 따옴표처럼 서로 다른
글자이고, 코드의 뜻도 글꼴 부분집합마다 다르다. 그래서 PDF 한 개 안에서, 깨진 기호가 실제로 어떻게 그려졌는지(글자 그림)를 읽는다.
(산업안전보건법 시행령 별표 8 의 U+F000 은 “ ”, 별표 13 의 U+E06D·E013·E002 는 분수 C/T 의 조각이다.)

방법(문서 단위, 코드 하나를 다른 문서에 일반화하지 않는다):
1. PDF 각 줄에서 깨진 기호 묶음(사이 글자 3개 이하)과 앞뒤 정상 글자 6개를 찾는다. 예: `3.` + `\\uf000*\\uf000` + `는해당기관`
2. 그 줄 부분을 그림으로 잘라 두 가지 크기로 추출 서버의 이미지 읽기(기존 `.png` 경로, 서버 변경 없음)에 보낸다.
3. 읽은 글에서 앞뒤 정상 글자를 찾아 그 사이를 묶음의 글자로 삼는다. 앞뒤 글자가 정확히 한 번 맞고, 두 크기가 같은 글자를
   읽고, 글자가 깨진 기호·수식 기호(`\\`·`{`·`}`·`$`)를 안 담을 때만 쓴다. 하나라도 어긋나면 그 묶음은 그대로 둔다.
4. 같은 묶음이 한 PDF 안에서 곳마다 다르게 읽히면 그 묶음은 쓰지 않는다.
"""
import re
from dataclasses import dataclass, field
from typing import Callable, Optional

PRIVATE = re.compile("[\ue000-\uf8ff]")
CLUSTER_GAP = 3      # 이 글자 수 이하로 떨어진 깨진 기호는 한 묶음(예: “*” 의 두 따옴표)
CONTEXT = 6          # 묶음 앞뒤 정상 글자 수
MAX_SITES = 40       # 한 별표에서 읽는 곳 상한(비용 보호). 넘는 묶음은 쓰지 않는다
MAX_REPLACEMENT = 12
SCALES = (3.0, 5.0)  # 두 크기로 읽어 같을 때만 믿는다

SET_MARK = "\x00"   # 열쇠가 '글자 집합'(순서 무관)임을 뜻하는 표지
MERGE_PAD = 2.0      # 깨진 기호끼리 이 간격(점) 안이면 한 수식으로 본다

Reader = Callable[[bytes], str]


@dataclass
class Site:
    page: int
    cluster: str
    left: str
    right: str
    rect: tuple  # (x0, y0, x1, y1), PDF 점 단위(앞뒤 정상 글자 포함)
    core: tuple = ()  # 깨진 기호 묶음만의 사각형
    merged: bool = False  # 줄이 갈라진 수식 조각을 한 묶음으로 합친 것(순서를 믿지 않는다)

    @property
    def key(self) -> str:
        """바꿀 때 찾는 열쇠. 합친 묶음은 글자 순서를 모르므로 정렬한 글자에 표지를 붙인다."""
        return SET_MARK + "".join(sorted(self.cluster)) if self.merged else self.cluster


@dataclass
class RepairReport:
    sites: int = 0
    read: int = 0
    mapping: dict = field(default_factory=dict)   # {깨진 기호 묶음: 글자}
    skipped: dict = field(default_factory=dict)   # {깨진 기호 묶음: 이유}


def _squash(text: str) -> str:
    return re.sub(r"\s+", "", text or "")


def sites_in_page(page_dict: dict, page_number: int) -> list[Site]:
    """pymupdf `get_text("rawdict")` 모양의 쪽에서 깨진 기호 묶음 위치(순수 함수)."""
    sites = []
    for block in page_dict.get("blocks", []):
        for line in block.get("lines", []):
            chars = [(ch["c"], tuple(ch["bbox"])) for span in line.get("spans", []) for ch in span.get("chars", [])
                     if ch["c"].strip()]
            pua = [i for i, (c, _) in enumerate(chars) if PRIVATE.fullmatch(c)]
            i = 0
            while i < len(pua):
                j = i
                while j + 1 < len(pua) and pua[j + 1] - pua[j] - 1 <= CLUSTER_GAP:
                    j += 1
                start, end = pua[i], pua[j]
                lo, hi = max(0, start - CONTEXT), min(len(chars), end + 1 + CONTEXT)
                boxes = [b for _, b in chars[lo:hi]]
                rect = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                        max(b[2] for b in boxes), max(b[3] for b in boxes))
                core_boxes = [b for _, b in chars[start:end + 1]]
                core = (min(b[0] for b in core_boxes), min(b[1] for b in core_boxes),
                        max(b[2] for b in core_boxes), max(b[3] for b in core_boxes))
                sites.append(Site(page_number, "".join(c for c, _ in chars[start:end + 1]),
                                  "".join(c for c, _ in chars[lo:start]), "".join(c for c, _ in chars[end + 1:hi]), rect, core))
                i = j + 1
    return merge_split_sites(sites)


def _touch(a: tuple, b: tuple) -> bool:
    return not (a[2] + MERGE_PAD < b[0] or b[2] + MERGE_PAD < a[0] or a[3] + MERGE_PAD < b[1] or b[3] + MERGE_PAD < a[1])


def merge_split_sites(sites: list[Site]) -> list[Site]:
    """수식은 분자·분모·막대가 줄로 갈라져 나온다. 같은 쪽에서 깨진 기호 자리가 맞닿으면 한 묶음으로 합친다."""
    groups: list[list[Site]] = []
    for site in sites:
        hit = [g for g in groups if g[0].page == site.page and any(_touch(m.core, site.core) for m in g)]
        merged = [m for g in hit for m in g] + [site]
        groups = [g for g in groups if g not in hit] + [merged]
    out = []
    for group in groups:
        if len(group) == 1:
            out.append(group[0])
            continue
        rects = [m.rect for m in group] + [m.core for m in group]
        out.append(Site(group[0].page, "".join(m.cluster for m in group),
                        next((m.left for m in group if m.left), ""), next((m.right for m in reversed(group) if m.right), ""),
                        (min(r[0] for r in rects), min(r[1] for r in rects), max(r[2] for r in rects), max(r[3] for r in rects)),
                        group[0].core, True))
    return out


def find_sites(pdf_bytes: bytes) -> list[Site]:
    import pymupdf
    sites = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for number, page in enumerate(doc, 1):
            sites.extend(sites_in_page(page.get_text("rawdict"), number))
    return sites


def render_site(pdf_bytes: bytes, site: Site, scale: float) -> bytes:
    import pymupdf
    x0, y0, x1, y1 = site.rect
    pad_y = max(2.0, (y1 - y0) * 0.5)  # 분수 같은 수식이 줄 위아래로 나오는 것까지 담는다
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        page = doc[site.page - 1]
        clip = pymupdf.Rect(x0 - 3, y0 - pad_y, x1 + 3, y1 + pad_y) & page.rect
        return page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip).tobytes("png")


_FRAC = re.compile(r"\\[dt]?frac\{([^{}]*)\}\{([^{}]*)\}")
_LATEX_NOISE = re.compile(r"\\(?:left|right|mathrm|text)|\$")


def normalize_reading(text: str) -> str:
    """읽은 글에서 공백과 수식 껍데기를 걷는다. 분수는 `분자/분모` 로."""
    text = _LATEX_NOISE.sub("", text or "")
    text = _FRAC.sub(lambda m: f"{m.group(1)}/{m.group(2)}", text)
    return _squash(text.replace("**", "").replace("`", ""))


def _curly(text: str) -> str:
    """곧은 큰따옴표는 한 묶음 안에서 여는·닫는 곡선 따옴표로 번갈아 바꾼다. 홀수 개면 방향을 알 수 없어 None."""
    if text.count('"') % 2:
        return None
    out, opened = [], False
    for ch in text:
        if ch == '"':
            out.append("”" if opened else "“")
            opened = not opened
        else:
            out.append(ch)
    return "".join(out)


def extract_between(reading: str, left: str, right: str) -> Optional[str]:
    """읽은 글에서 앞뒤 정상 글자 사이를 꺼낸다. 앞뒤가 정확히 한 번 맞을 때만."""
    reading, left, right = normalize_reading(reading), _squash(left), _squash(right)
    if len(left) + len(right) < 3:
        return None
    found = set()
    for match in (re.finditer(re.escape(left), reading) if left else [None]):
        begin = match.end() if match else 0
        if right:
            stop = reading.find(right, begin, begin + MAX_REPLACEMENT + len(right))
            if stop >= 0:
                found.add(reading[begin:stop])
        else:
            found.add(reading[begin:])
    if len(found) != 1:
        return None
    middle = _curly(found.pop())
    if (middle is None or not middle or len(middle) > MAX_REPLACEMENT or PRIVATE.search(middle) or "\ufffd" in middle
            or re.search(r"[\\{}$]", middle)):
        return None
    return middle


def read_site(pdf_bytes: bytes, site: Site, reader: Reader) -> Optional[str]:
    """두 크기로 읽어 같은 글자를 냈을 때만 그 글자."""
    results = {extract_between(reader(render_site(pdf_bytes, site, scale)), site.left, site.right) for scale in SCALES}
    return results.pop() if len(results) == 1 else None


def build_mapping(pdf_bytes: bytes, reader: Reader, sites: Optional[list[Site]] = None) -> RepairReport:
    sites = find_sites(pdf_bytes) if sites is None else sites
    report = RepairReport(sites=len(sites))
    unique, seen = [], set()
    for site in sites:
        key = (site.key, site.page, site.rect)  # 앞뒤 글자가 같아도 곳이 다르면 각각 읽는다(글꼴 부분집합이 다를 수 있다)
        if key not in seen:
            seen.add(key)
            unique.append(site)
    readings: dict[str, list] = {}
    for site in unique[:MAX_SITES]:
        readings.setdefault(site.key, []).append(read_site(pdf_bytes, site, reader))
        report.read += 1
    capped = {site.key for site in unique[MAX_SITES:]}
    for cluster, values in readings.items():
        distinct = set(values)
        if cluster in capped:
            report.skipped[cluster] = "읽을 곳 상한 초과"
        elif None in distinct:
            report.skipped[cluster] = "읽기 불확실(앞뒤 글자 불일치·두 크기 불일치)"
        elif len(distinct) > 1:
            report.skipped[cluster] = f"곳마다 다르게 읽힘 {sorted(distinct)}"
        else:
            report.mapping[cluster] = distinct.pop()
    for cluster in capped - set(readings):
        report.skipped[cluster] = "읽을 곳 상한 초과"
    return report


def apply_mapping(value, mapping: dict, protect: tuple = ()):
    """문자열·사전·목록 안의 깨진 기호 묶음을 바꾼다. 못 읽어 건너뛴 더 긴 묶음(protect)은 그대로 두고,
    깨진 기호 덩어리의 일부만 바꾸지 않는다(앞뒤가 깨진 기호가 아닐 때만)."""
    if isinstance(value, str):
        sets = {c[len(SET_MARK):]: v for c, v in mapping.items() if c.startswith(SET_MARK)}
        if sets:  # 합친 묶음: 연속한 깨진 기호 덩어리가 같은 글자들로 이뤄졌으면(순서 무관) 바꾼다
            value = re.sub("[\ue000-\uf8ff]+", lambda m: sets.get("".join(sorted(m.group(0))), m.group(0)), value)
        seq = {c: v for c, v in mapping.items() if not c.startswith(SET_MARK)}
        keep = [c for c in protect if not c.startswith(SET_MARK)]
        if seq:
            # 본문에는 묶음 글자 사이에 공백이 끼어 있을 수 있다(`\uf000 * \uf000`): 공백을 건너뛰고 맞춘다
            alternation = "|".join(r"[ \t]*".join(re.escape(ch) for ch in c) for c in sorted([*seq, *keep], key=len, reverse=True))
            pattern = re.compile(alternation)  # 긴 것 먼저라 건너뛴 긴 묶음이 짧은 묶음보다 먼저 잡힌다
            value = pattern.sub(lambda m: seq.get(_squash(m.group(0)), m.group(0)) if _isolated(value, m) else m.group(0), value)
        return value
    if isinstance(value, list):
        return [apply_mapping(item, mapping, protect) for item in value]
    if isinstance(value, dict):
        return {key: apply_mapping(item, mapping, protect) for key, item in value.items()}
    return value


def _isolated(text: str, match: "re.Match") -> bool:
    before = text[match.start() - 1:match.start()]
    after = text[match.end():match.end() + 1]
    return not (PRIVATE.fullmatch(before or " ") or PRIVATE.fullmatch(after or " "))


def repair_article(article: dict, pdf_bytes: bytes, reader: Reader) -> tuple[dict, RepairReport]:
    """다시 추출한 별표 글에서 읽은 깨진 기호 묶음만 바꾼 사본과 보고. 읽지 못한 기호는 그대로 둔다."""
    report = build_mapping(pdf_bytes, reader)
    if not report.mapping:
        return article, report
    annex = article.get("annex") or {}
    protect = tuple(report.skipped)
    repaired = {**article, "content": apply_mapping(article.get("content") or "", report.mapping, protect),
                "annex": {**annex, "document_blocks": apply_mapping(annex.get("document_blocks") or [], report.mapping, protect)}}
    return repaired, report
