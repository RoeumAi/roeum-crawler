"""공공데이터포털(data.go.kr) 근로복지공단 API 호출. 요청 인자는 pageNo·numOfRows 뿐이고 목록에 본문까지 온다.

서비스 키는 주소 인자라 예외 문구에 섞일 수 있어, 여기서 올리는 예외에는 주소를 넣지 않는다.
"""
import logging
import os
import threading
import time
import xml.etree.ElementTree as ET
from urllib.parse import unquote

import requests

logger = logging.getLogger(__name__)

KEY_ENV = "DATA_GO_KR_SERVICE_KEY"
BASE_URL = "https://apis.data.go.kr/B490001"
SERVICES = {
    "rulings": ("sjbPrecedentInfoService", "getSjbPrecedentNaeyongPstate"),
    "disease": ("jilbyeongPstateInfoService", "getJilbyeongResultNaeyongPstate"),
    "review": ("simsaPstateInfoService", "getSimsaResultNaeyongPstate"),
}
PAGE_ROWS = 1000
CONNECT_TIMEOUT = 10
READ_TIMEOUT = 60  # 소켓 읽기 한 번의 상한. 한 쪽 전체 시간은 REQUEST_WALL_SECONDS 로 따로 끊는다
REQUEST_TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)
REQUEST_WALL_SECONDS = 150  # 응답이 오기 시작한 뒤 본문을 다 받기까지의 벽시계 상한(감시 타이머가 응답을 닫는다)
FETCH_ATTEMPTS = 3
# 시도 하나의 최악: 연결 + 첫 응답 읽기 + 벽시계 상한 + 닫힘을 못 알아챈 읽기 한 번(소켓 읽기 상한까지).
ATTEMPT_WORST_SECONDS = CONNECT_TIMEOUT + READ_TIMEOUT + REQUEST_WALL_SECONDS + READ_TIMEOUT
# 쪽 하나를 받는 최악 시간: 시도마다 위 시간을 다 쓰고 시도 사이 5·10초를 쉰다.
PAGE_WORST_SECONDS = ATTEMPT_WORST_SECONDS * FETCH_ATTEMPTS + 5 + 10
DAILY_LIMIT_CODE = "22"  # 일일 호출 한도 초과 — 다시 불러도 같다


class DataGoKrError(Exception):
    pass


class QuotaExceeded(DataGoKrError):
    pass


def service_key() -> str:
    key = os.getenv(KEY_ENV, "").strip().strip("\"'")
    return unquote(key)  # 포털의 '인코딩' 키를 넣어도 두 번 인코딩되지 않게


def parse_response(body: bytes) -> tuple[int, list[dict]]:
    """(totalCount, 항목). 결과 코드가 00 이 아니거나 XML 이 아니면 DataGoKrError."""
    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        raise DataGoKrError("XML 이 아닌 응답") from None
    # 게이트웨이 오류는 <OpenAPI_ServiceResponse><cmmMsgHeader> 모양이다.
    gateway = root.findtext(".//returnReasonCode")
    code = gateway or root.findtext("header/resultCode")
    if gateway == DAILY_LIMIT_CODE:
        raise QuotaExceeded("일일 호출 한도 초과")
    if gateway or code != "00":
        raise DataGoKrError(f"결과 코드 {code}")
    total = root.findtext("body/totalCount")
    if total is None or not total.strip().isdigit():
        raise DataGoKrError("totalCount 없음")
    return int(total), [{c.tag: (c.text or "") for c in item} for item in root.iter("item")]


def read_body(response, *, wall: float = REQUEST_WALL_SECONDS) -> bytes:
    """응답 본문을 받는다. 감시 타이머가 wall 초 뒤에 응답을 닫아 조각 크기와 무관하게 전체 시간을 끊는다."""
    if not hasattr(response, "iter_content"):
        return response.content
    close = getattr(response, "close", None)
    expired = threading.Event()

    def cut() -> None:
        expired.set()
        if close:
            try:
                close()
            except Exception:  # noqa: BLE001 - 닫다 난 오류는 아래 시간 초과로 보고한다
                pass

    timer = threading.Timer(wall, cut)
    timer.daemon = True
    timer.start()
    try:
        chunks = []
        try:
            for chunk in response.iter_content(65536):
                chunks.append(chunk)
        except Exception:  # noqa: BLE001
            if expired.is_set():
                raise TimeoutError("요청 전체 시간 초과") from None
            raise
        if expired.is_set():  # 닫힌 응답이 오류 없이 끝나도 잘린 본문은 쓰지 않는다
            raise TimeoutError("요청 전체 시간 초과")
        return b"".join(chunks)
    finally:
        timer.cancel()
        if close:
            close()

def fetch_page(dataset: str, page: int, rows: int = PAGE_ROWS, *, get=None, sleep=time.sleep,
               attempts: int = FETCH_ATTEMPTS, wall: float = REQUEST_WALL_SECONDS) -> tuple[int, list[dict]]:
    key = service_key()
    if not key:
        raise DataGoKrError(f"{KEY_ENV} 없음")
    service, operation = SERVICES[dataset]
    get = get or requests.get
    for attempt in range(1, attempts + 1):
        try:
            response = get(f"{BASE_URL}/{service}/{operation}",
                           params={"serviceKey": key, "pageNo": page, "numOfRows": rows},
                           timeout=REQUEST_TIMEOUT, stream=True)
            body = read_body(response, wall=wall)
            if response.status_code != 200:
                # 게이트웨이는 한도 초과를 200 이 아닌 상태로 주기도 한다. 본문 코드를 먼저 본다.
                if b"<returnReasonCode>22<" in body:
                    raise QuotaExceeded("일일 호출 한도 초과")
                raise DataGoKrError(f"HTTP {response.status_code}")
            return parse_response(body)
        except QuotaExceeded:
            raise
        except Exception as exc:  # noqa: BLE001
            reason = str(exc) if isinstance(exc, DataGoKrError) else type(exc).__name__
            if attempt == attempts:
                raise DataGoKrError(f"{dataset} {page}쪽 실패: {reason}") from None
            logger.warning("%s %d쪽 다시 시도(%d/%d): %s", dataset, page, attempt, attempts, reason)
            sleep(5 * attempt)
