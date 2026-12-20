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
READ_TIMEOUT = 60  # 소켓 읽기 한 번의 상한. 한 쪽 전체 시간은 아래 감시 타이머가 따로 끊는다
REQUEST_TIMEOUT = (CONNECT_TIMEOUT, READ_TIMEOUT)
REQUEST_WALL_SECONDS = 150  # 요청을 시작한 때(연결 전)부터 응답을 닫기까지의 상한. 연결·첫 응답·본문을 모두 포함한다
FETCH_ATTEMPTS = 3
PAGE_WORST_SECONDS = REQUEST_WALL_SECONDS + 10  # 요청 한 번의 최악 시간(+여유). 재시도는 직전 남은 시간을 보고 따로 정한다
RETRY_PAUSE_SECONDS = 5
DAILY_LIMIT_CODE = "22"  # 일일 호출 한도 초과 — 다시 불러도 같다


class DataGoKrError(Exception):
    pass


class QuotaExceeded(DataGoKrError):
    pass

class OutOfTime(DataGoKrError):
    """재시도할 시간이 모자란다. 실패가 아니라 '다음 실행에서 이어서'로 다룬다."""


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


class Watchdog:
    """요청 시작 때 켜서 wall 초 뒤에 응답을 닫는다. 닫히면 읽기가 끝나므로 닫힘 뒤 대기를 따로 더하지 않는다."""

    def __init__(self, wall: float = REQUEST_WALL_SECONDS):
        self.expired = threading.Event()
        self.response = None
        self._lock = threading.Lock()
        self._timer = threading.Timer(wall, self._cut)
        self._timer.daemon = True

    def start(self) -> "Watchdog":
        self._timer.start()
        return self

    def attach(self, response) -> None:
        with self._lock:
            self.response = response
            late = self.expired.is_set()
        if late:
            self._close()

    def _close(self) -> None:
        close = getattr(self.response, "close", None)
        if close:
            try:
                close()
            except Exception:  # noqa: BLE001 - 닫다 난 오류는 시간 초과로 보고한다
                pass

    def _cut(self) -> None:
        with self._lock:
            self.expired.set()
            has_response = self.response is not None
        if has_response:
            self._close()

    def stop(self) -> None:
        self._timer.cancel()
        if self.response is not None:
            self._close()

def read_body(response, *, wall: float = REQUEST_WALL_SECONDS, watchdog: Watchdog | None = None) -> bytes:
    """응답 본문을 받는다. 감시 타이머가 응답을 닫아 조각 크기와 무관하게 전체 시간을 끊는다."""
    if not hasattr(response, "iter_content"):
        return response.content
    own = watchdog is None
    dog = watchdog or Watchdog(wall).start()
    dog.attach(response)
    try:
        chunks = []
        try:
            for chunk in response.iter_content(65536):
                chunks.append(chunk)
        except Exception:  # noqa: BLE001
            if dog.expired.is_set():
                raise TimeoutError("요청 전체 시간 초과") from None
            raise
        if dog.expired.is_set():  # 닫힌 응답이 오류 없이 끝나도 잘린 본문은 쓰지 않는다
            raise TimeoutError("요청 전체 시간 초과")
        return b"".join(chunks)
    finally:
        if own:
            dog.stop()

def fetch_page(dataset: str, page: int, rows: int = PAGE_ROWS, *, get=None, sleep=time.sleep,
               attempts: int = FETCH_ATTEMPTS, wall: float = REQUEST_WALL_SECONDS, give_up_at=None,
               clock=time.monotonic, retry_margin: float = 0) -> tuple[int, list[dict]]:
    """give_up_at(단계 기한, clock 기준)이 있으면 재시도 직전에 남은 시간이 PAGE_WORST+retry_margin 이상인지 본다."""
    key = service_key()
    if not key:
        raise DataGoKrError(f"{KEY_ENV} 없음")
    service, operation = SERVICES[dataset]
    get = get or requests.get
    for attempt in range(1, attempts + 1):
        dog = Watchdog(wall).start()  # 연결 전에 켠다
        try:
            response = get(f"{BASE_URL}/{service}/{operation}",
                           params={"serviceKey": key, "pageNo": page, "numOfRows": rows},
                           timeout=REQUEST_TIMEOUT, stream=True)
            dog.attach(response)
            body = read_body(response, watchdog=dog)
            if response.status_code != 200:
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
            pause = RETRY_PAUSE_SECONDS * attempt
            if give_up_at is not None and clock() + pause + PAGE_WORST_SECONDS + retry_margin > give_up_at:
                raise OutOfTime(f"{dataset} {page}쪽: 재시도할 시간이 모자람({reason})") from None
            logger.warning("%s %d쪽 다시 시도(%d/%d): %s", dataset, page, attempt, attempts, reason)
            sleep(pause)
        finally:
            dog.stop()
