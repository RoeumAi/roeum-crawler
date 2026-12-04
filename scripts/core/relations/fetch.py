"""관계 계산에 쓰는 Open API 호출 4종(`lawgokr_openapi` 의 service·search 재사용, 재시도 포함)."""
from typing import Callable, List, Optional

from scripts.core import lawgokr_openapi as api
from scripts.core.run_report import call_with_retry


def _call(params: dict, get: Optional[Callable]) -> dict:
    # 잠깐 나는 404 는 다시 시도하고, 안내·오류 응답(OpenApiError)은 바로 올린다.
    return call_with_retry(lambda: api.request_json(api.SERVICE_URL, params, get),
                           retry_if=lambda exc: not isinstance(exc, api.OpenApiError))


def fetch_delegated(law_id: str, get: Optional[Callable] = None) -> dict:
    return _call({"target": "lsDelegated", "ID": law_id}, get)


def fetch_thdcmp(mst: str, get: Optional[Callable] = None) -> dict:
    return _call({"target": "thdCmp", "MST": mst, "knd": "2"}, get)


def fetch_hierarchy(mst: str, get: Optional[Callable] = None) -> dict:
    return _call({"target": "lsStmd", "MST": mst}, get)


def fetch_history(law_id: str, get: Optional[Callable] = None) -> List[dict]:
    return list(api.search("eflaw", {"LID": law_id, "nw": "1"}, row_keys=("law",), get=get))
