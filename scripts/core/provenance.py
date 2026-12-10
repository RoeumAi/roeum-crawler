"""새 수집분의 출처 메타데이터와 검색 제외 표시를 만드는 순수 함수(#61).

칸은 모두 `metadata.*` 에 평평하게 넣는다(기존 `source_type`·`source_url` 과 같은 자리).
`acquired_at` 은 처음 저장한 시각이라 저장 쪽에서 `$setOnInsert` 로만 쓴다(save_section_chunks 의 insert_only_meta).
"""
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

KST = timezone(timedelta(hours=9))

OPENAPI = "openapi"
OPENAPI_LIST_HTML_DETAIL = "openapi-list+html-detail"

MANUAL_REVIEW_SOURCE = "manual_review"  # 사람이 검토 대기에서 골라 수동 저장한 행의 metadata.acquisition_source
LICENSE_NOTE = "저작권법 제7조 비보호 저작물(판결·결정). 국가법령정보 공동활용 Open API 이용(OC 신청)"

# 본문(섹션 글자 합)이 이보다 짧으면 AI 검색에 쓰지 않는다.
MIN_BODY_CHARS = 500
BODY_MISSING_FIELD = "body_missing"
# 검색 제외 때 함께 쓰는 칸. 본문이 다시 길어지면 body_missing=true 인 행에서만 둘 다 지운다
# (is_searchable=false 가 남으면 계속 검색에서 빠지고, 그 밖의 행의 is_searchable 은 임베딩 작업이 쓴 값이다).
SEARCH_EXCLUSION_FIELDS = (BODY_MISSING_FIELD, "is_searchable")


def public_url(url: str) -> str:
    """저장·노출하는 주소에서 Open API 인증값(OC)을 뺀다."""
    parts = urlsplit(url)
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True) if k.upper() != "OC"]
    return urlunsplit(parts._replace(query=urlencode(query)))


def provenance(*, source_id: str, source_name: str, source_url: str, method: str,
               query: Optional[str] = None, data_provider: Optional[str] = None,
               now: Optional[datetime] = None) -> dict:
    """문서의 모든 행에 합칠 출처 칸. 값이 없는 선택 칸은 넣지 않는다."""
    fields = {
        "source_type": "web",
        "source_id": source_id,
        "source_name": source_name,
        "source_url": public_url(source_url),
        "acquisition_method": method,
        "license_note": LICENSE_NOTE,
        "acquired_at": (now or datetime.now(KST)).astimezone(KST).isoformat(timespec="seconds"),
    }
    if query:
        fields["acquisition_query"] = query
    if data_provider:
        fields["data_provider"] = data_provider
    return fields


def split_insert_only(fields: dict) -> tuple[dict, dict]:
    """(매번 갱신할 칸, 처음 저장할 때만 쓸 칸)."""
    rest = dict(fields)
    first = {"acquired_at": rest.pop("acquired_at")} if "acquired_at" in rest else {}
    return rest, first


def body_length(texts: Iterable[str]) -> int:
    """앞뒤·연속 공백을 하나로 본 본문 글자 수."""
    return sum(len(" ".join(str(t or "").split())) for t in texts)


def is_body_too_short(texts: Iterable[str]) -> bool:
    return body_length(texts) < MIN_BODY_CHARS


def search_exclusion_meta(excluded: bool) -> dict:
    """검색 제외 표시. `body_missing` 이 오래가는 표시다(`is_searchable` 은 임베딩 작업이 다시 쓸 수 있다)."""
    return {BODY_MISSING_FIELD: True, "is_searchable": False} if excluded else {}
