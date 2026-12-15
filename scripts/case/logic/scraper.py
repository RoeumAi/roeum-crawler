import asyncio
import requests
from bs4 import BeautifulSoup, NavigableString
import json
import re
import os
from urllib.parse import urlparse, parse_qs
import sys
from collections import defaultdict
from datetime import date

# --- 프로젝트 루트 경로 설정 ---
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..', '..'))
sys.path.append(project_root)

# --- 로거 설정 ---
from scripts.core.run_report import retry_detail_fetch_async
from scripts.core.lawgokr_markup import TITLE_SELECTOR, content_html as lawgokr_content_html, subtitle_text
from scripts.utils.html_text import block_text
from scripts.utils.logger_config import get_logger
from scripts.core.database.section_chunks import save_section_chunks
from scripts.core import provenance as prov
from scripts.case.logic import screening, screened_out
from scripts.core.config import load_datagokr_config
from scripts.datagokr import records, supersede
logger = get_logger(__name__, scraper_type='case')

def clean_spaces(text: str) -> str:
    """텍스트에서 불필요한 공백과 줄바꿈을 정리합니다."""
    if not text:
        return ""
    text = text.replace("\xa0", " ")
    text = re.sub(r'(［\d+］)\n\s*', r'\1 ', text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r' +\n', '\n', text)
    text = re.sub(r'(\n\s*){2,}', '\n\n', text)
    return text.strip()

def get_doc_id_from_url(url: str) -> str | None:
    """URL에서 판례 고유 ID (precSeq)를 추출합니다."""
    try:
        parsed_url = urlparse(url)
        query_params = parse_qs(parsed_url.query)
        return query_params.get('precSeq', [None])[0]
    except Exception:
        return None

# 날짜 뒤에 선고·자(결정·재정) 또는 사건번호가 바로 오는 것만 선고일로 본다("2004. 3. 25. 선고", "1991. 3. 27.자",
# "25 선고", "2008. 8. 21. 2008두8239 처분청패소").
_JUDGMENT_DATE = re.compile(
    r"(\d{4})\.\s*(\d{1,2})\.\s*(\d{1,2})(?!\d)\.?\s*(?=선고|자(?![가-힣])|\d{2,4}[가-힣]{1,4}\d)")
# 가장 안쪽 괄호 한 쌍. 괄호 속 날짜(원심 선고일·재결일)는 이 문서의 선고일이 아니다.
_PARENTHESIZED = re.compile(r"[(（][^()（）]*[)）]")


def extract_judgment_date(subtitle: str) -> str | None:
    """
    판례 subtitle에서 선고(결정)일을 "YYYY-MM-DD" 로 추출합니다. 확실하지 않으면 None.
    예: "대법원 2004. 3. 25. 선고 2003다67359 판결" → "2004-03-25"
    괄호 속 글(원심·재결 날짜)은 보지 않습니다. 괄호 밖에 선고·결정 날짜가 서로 다른 값으로 둘 이상이거나 "][" 로 여러
    심급이 이어진 부제는 어느 것이 이 문서의 날짜인지 추측하지 않고 None 입니다.
    """
    text = subtitle or ""
    removed = 1
    while removed:
        text, removed = _PARENTHESIZED.subn(" ", text)
    if "][" in text:
        return None
    dates = {tuple(map(int, found)) for found in _JUDGMENT_DATE.findall(text)}
    if len(dates) != 1:
        return None
    try:
        return date(*dates.pop()).isoformat()
    except ValueError:
        return None

def parse_case_law_content(html: str, doc_id: str, url: str, doc_title: str):
    """판례 상세 페이지의 HTML을 파싱하여 의미 단위의 청크(Chunks)로 분할합니다."""
    soup = BeautifulSoup(html, 'html.parser')

    chunks = []
    current_chunk = None
    section_key_map = {
        "판시사항": "issue", "판결요지": "summary", "참조조문": "references",
        "참조판례": "ref_cases", "연관판결": "related_cases", "인정근거": "basis_of_recognition",
        "원고": "plaintiff", "피고": "defendant",
        "원심판결": "lower_court", "제1심판결": "first_court", "변론종결": "hearing_close",
        "청구취지": "claim_summary", "항소취지": "appeal_summary",
        "청구취지 및 항소취지": "claim_and_appeal_summary", "상고이유": "appeal_reason",
        "주문": "order", "이유": "reasoning", "전문": "full_text"
    }

    # [추가] 중복된 섹션 키의 개수를 세기 위한 딕셔너리
    section_key_counts = defaultdict(int)

    # h5 중 당사자·행정 정보(원고·피고·원심판결 등)만 부모 청크에 텍스트로 병합하고,
    # 나머지(주문·이유·청구취지 등 실질 법률 내용)는 h5여도 별도 청크로 분리
    PARTY_ADMIN_KEYS = {
        "plaintiff",     # 원고
        "defendant",     # 피고
        "lower_court",   # 원심판결
        "first_court",   # 제1심판결
        "hearing_close", # 변론종결
        "section",       # 매핑되지 않는 당사자 소제목 (피고보조참가인 등)
    }

    for element in soup.children:
        if isinstance(element, NavigableString):
            text = str(element).strip()
            if text and current_chunk:
                current_chunk["text"] += " " + text
            continue
        if not getattr(element, 'name', None):
            continue
        element_text = element.get_text(strip=True)
        if not element_text:
            continue

        if element_text.startswith('【'):
            section_title = element_text.strip('【】')

            if len(section_title) == 3 and section_title[1] == ' ':
                section_title = section_title.replace(' ', '')

            section_key_raw = section_title.split(',')[0].split('(')[0].strip()
            section_key = section_key_map.get(section_key_raw, "section")

            # h4는 항상 새 청크; h5는 당사자/행정 소제목만 부모 청크에 병합
            is_party_admin_h5 = (element.name == 'h5') and (section_key in PARTY_ADMIN_KEYS)

            if not is_party_admin_h5:
                if current_chunk and current_chunk.get('text'):
                    current_chunk['text'] = clean_spaces(current_chunk['text'])
                    chunks.append(current_chunk)

                section_key_counts[section_key] += 1
                count = section_key_counts[section_key]
                final_section_key = f"{section_key}_{count}" if section_key == "section" or count > 1 else section_key

                current_chunk = {
                    "chunk_id": f"doc:{doc_id}:{final_section_key}",
                    "doc_id": doc_id, "title": section_title, "text": "",
                    "metadata": {"chapter": doc_title}, "source_url": url
                }
            elif current_chunk:
                # 당사자·행정 소제목은 전문 청크 텍스트에 병합
                current_chunk["text"] += "\n" + element_text
        elif current_chunk:
            # 문단 경계를 살린다(예전에는 공백으로 이어 붙여 긴 본문이 한 줄이 됐다).
            current_chunk["text"] += "\n\n" + block_text(element)

    if current_chunk and current_chunk.get('text'):
        current_chunk['text'] = clean_spaces(current_chunk['text'])
        chunks.append(current_chunk)

    # 빈 텍스트를 가진 청크 최종 제거
    chunks = [chunk for chunk in chunks if chunk.get("text")]
    
    # [추가] 청크가 비어있으면, 최소한 제목과 URL은 포함하는 메타데이터 청크 생성
    if not chunks:
        logger.warning(f"⚠️  {doc_id}: 파싱된 청크가 없습니다. 메타데이터 청크 생성")
        chunks = [{
            "chunk_id": f"doc:{doc_id}:metadata",
            "doc_id": doc_id,
            "title": "메타데이터",
            "text": f"제목: {doc_title}\n출처: {url}",
            "metadata": {"chapter": doc_title, "is_metadata_only": True},
            "source_url": url
        }]
    
    return chunks

async def scrape_and_save(url: str, output_dir: str, output_name: str, process_chunks: bool = True, save_to_db: bool = True, dept_code: str = None, save_jsonl: bool = True):
    """
    requests로 판례 페이지를 가져와 청크로 분리 후 MongoDB에 저장합니다.
    law.go.kr 판례는 JS 렌더링 불필요 — requests + BeautifulSoup으로 처리합니다.
    """
    keyword_hit, data_provider, source_tag = None, None, None
    if isinstance(url, dict):
        data_provider = url.get("data_provider")
        source_tag = url.get("source_tag")    # 산재판례를 저장과 한 번에 표시할 출처(법제처 수동 경로)
        keyword_hit = url if url.get("acquisition_query") else None
        url = url.get("url", "")
    try:
        logger.info(f"페이지 요청 중: {url}")
        loop = asyncio.get_running_loop()

        def fetch():
            response = requests.get(url, timeout=30, headers={"User-Agent": "Mozilla/5.0"})
            response.raise_for_status()
            return response

        # 네트워크 오류·시간 초과·5xx 만 다시 시도한다(4xx 는 바로 실패).
        resp = await retry_detail_fetch_async(lambda: loop.run_in_executor(None, fetch))
        soup = BeautifulSoup(resp.text, "html.parser")

        doc_id = get_doc_id_from_url(url)
        if not doc_id:
            logger.error("URL에서 doc_id(precSeq)를 추출하지 못했습니다.")
            return {"doc_id": None, "status": "failed"}

        h2 = soup.select_one(TITLE_SELECTOR)
        if not h2:
            logger.error(f"{doc_id}: 제목(h2) 없음 — 파싱 실패")
            return {"doc_id": None, "status": "failed"}
        doc_title = clean_spaces(h2.get_text())

        doc_subtitle = clean_spaces(subtitle_text(soup))
        doc_subtitle = re.sub(r'^\[(.+)\]$', r'\1', doc_subtitle.strip())

        content_html = lawgokr_content_html(soup)
        chunks = parse_case_law_content(content_html, doc_id, url, doc_title)
        logger.info(f"✅ {doc_id}: {len(chunks)}개 청크 파싱 완료")

        if not chunks:
            # 빈 본문을 저장하면 doc_id가 생겨 다음 날부터 재수집되지 않는다 → 실패로 돌려 재시도.
            logger.warning(f"⚠️  {doc_id}: 청크 파싱 결과가 비었습니다!")
            return {"doc_id": doc_id, "status": "failed", "error": "No chunks parsed"}
        elif keyword_hit and keyword_hit.get("require_body") and all(
                (c.get("metadata") or {}).get("is_metadata_only") for c in chunks):
            # 수동 재판정·추가(scope:review)는 본문을 못 읽은 채 저장하지 않는다 — 실패로 돌려 다시 시도한다.
            return {"doc_id": doc_id, "status": "failed", "error": "No body parsed"}
        elif any(chunk.get('metadata', {}).get('is_metadata_only') for chunk in chunks):
            logger.warning(f"⚠️  {doc_id}: 메타데이터 청크만 생성됨 (실제 콘텐츠 파싱 실패)")

        if save_jsonl:
            doc_filename = os.path.join(output_dir, f'{output_name}_document.jsonl')
            save_to_file({"doc_id": doc_id, "title": doc_title, "subtitle": doc_subtitle, "source_url": url}, doc_filename)

        manual = None
        if save_to_db:
            try:
                manual = screened_out.manual_verdict(doc_id)
            except Exception as exc:  # noqa: BLE001 - 사람 결정을 못 읽으면 저장·판정하지 않고 실패로 돌려 다시 시도한다
                logger.error(f"{doc_id}: 사람 결정 읽기 실패: {type(exc).__name__}")
                return {"doc_id": doc_id, "status": "failed", "error": "manual verdict read failed"}
        if manual == "out" and (keyword_hit or {}).get("acquisition_source") != prov.MANUAL_REVIEW_SOURCE:
            # 사람이 '넣지 않음'으로 닫은 판례(scope:review reject)는 재수집·기준 변경에도, 참조 법령 경로에서도
            # 저장·재판정하지 않는다(다시 넣으려면 scope:review admit — 그 수동 저장만 이 건너뜀을 통과한다).
            logger.info(f"✋ {doc_id}: 사람 결정(out)이 있어 저장·재판정하지 않습니다")
            return {"doc_id": doc_id, "status": "success", "action": "no_change"}
        if save_to_db and (keyword_hit or {}).get("screens"):    # 거르기 규칙이 있는 키워드 판례만 저장 여부를 본다
            try:
                stored = await asyncio.to_thread(screened_out.in_case, doc_id)
            except Exception as exc:  # noqa: BLE001 - 저장 여부를 모르면 거르기 기록을 쓰지 않고 실패로 돌려 다시 시도한다
                logger.error(f"{doc_id}: case 저장 여부 읽기 실패: {type(exc).__name__}")
                return {"doc_id": doc_id, "status": "failed", "error": "case row read failed"}
        else:
            stored = False
        # 이미 case 에 있는 판례(save_incomplete 재수집 포함)는 다시 거르지 않고 채우기만 한다(기준이 바뀌어도 저장된 문서는 그대로).
        verdict = None if stored else screen_keyword_hit(keyword_hit, chunks)
        if verdict and verdict.excluded and manual == "in":
            # 사람이 넣기로 한 판례(scope:review admit)는 재수집·규칙 판 변경에도 자동 거르기로 다시 빠지지 않는다.
            logger.info(f"✋ {doc_id}: 사람 결정(in)이 있어 자동 거르기를 건너뜁니다")
            verdict = None
        if verdict and verdict.excluded:
            # 걸러진(제외·검토 대기) 판례는 case 에 저장하지 않고 가벼운 기록만 남겨 다음 날 새 건으로 다시 받지 않게 한다.
            if save_to_db and not screened_out.save(doc_id, url, keyword_hit, verdict):
                return {"doc_id": doc_id, "status": "failed", "error": "screened-out record save failed"}
            logger.info(f"🚫 {doc_id}: 거르기 {'검토 대기' if verdict.review else '제외'}({verdict.reason}, 점수 {verdict.score}/{verdict.threshold})")
            return {"doc_id": doc_id, "status": "success", "action": "no_change"}

        if save_to_db:
            logger.info(f"📝 {doc_id}: MongoDB 저장 시작...")
            try:
                # 산재판례 여부는 저장 전에 한 번 정한다: 표시가 있거나, 저장된 표시가 있거나, 같은 사건의 comwel- 문서가 있을 때.
                comwel = data_provider == records.COMWEL_PROVIDER or await asyncio.to_thread(
                    is_comwel_case, doc_id, doc_subtitle)
            except Exception as exc:  # noqa: BLE001 - 산재판례인지 모르면 가리지 않은 채 저장하지 않고 실패로 돌려 다시 시도한다
                logger.error(f"{doc_id}: 산재판례 여부 읽기 실패: {type(exc).__name__}")
                return {"doc_id": doc_id, "status": "failed", "error": "comwel check failed"}
            success = await save_case_chunks_to_mongodb_async(
                base_doc_id=doc_id,
                doc_title=doc_title,
                doc_subtitle=doc_subtitle,
                url=url,
                chunks=chunks,
                keyword_hit=keyword_hit,
                data_provider=data_provider,
                source_tag=source_tag,
                comwel=comwel,
            )
            if success:
                logger.info(f"✅ {doc_id}: MongoDB 저장 성공")
                # 가림을 거친 산재판례만, 숨김 저장이 아닐 때, 본문이 충분할 때 같은 사건의 보충 문서를 끈다.
                if comwel and not comwel_hidden(doc_title, doc_subtitle, chunks) and not is_case_body_too_short(chunks):
                    await asyncio.to_thread(retire_supplement, doc_id, doc_subtitle)
            else:
                logger.error(f"❌ {doc_id}: MongoDB 저장 실패")
                return {
                    "doc_id": doc_id,
                    "status": "failed",
                    "error": "MongoDB save failed",
                }

        if process_chunks and save_jsonl and chunks:
            chunk_filename = os.path.join(output_dir, f'{output_name}_chunks.jsonl')
            save_to_file(chunks, chunk_filename)

        # 본문 없이 메타데이터 줄만 다시 저장한 날(재확인)은 업데이트로 세지 않는다.
        metadata_only = bool(chunks) and all((c.get("metadata") or {}).get("is_metadata_only") for c in chunks)
        result = {"doc_id": doc_id, "status": "success", "action": "no_change" if metadata_only else "insert"}
        if stored:
            result["skipped_screening"] = True    # 이미 case 에 있어 거르기를 건너뛰고 채웠다(수동 재판정이 기록에 반영한다)
        if verdict:
            result["screen"] = verdict.record()  # 수동 재판정(scope:review migrate)이 통과 기록에 점수를 남기는 데 쓴다
        return result

    except Exception as e:
        logger.error(f"스크레이핑 중 에러 발생: {e}", exc_info=True)
        return {"doc_id": None, "status": "failed", "error": f"{type(e).__name__}: {e}"}
def retire_supplement(doc_id: str, doc_subtitle: str) -> None:
    """같은 (법원, 번호)의 data.go.kr 보충 문서가 있으면 끈다. 실패해도 이 판례 저장은 성공이다."""
    try:
        from scripts.core.database.mongo_client import get_mongo_db
        if supersede.supersede_comwel(get_mongo_db(), doc_id, doc_subtitle):
            logger.info(f"🔁 {doc_id}: 같은 사건의 data.go.kr 보충 문서를 껐습니다")
    except Exception as exc:  # noqa: BLE001 - 판례 수집 실패로 세지 않는다. 다음 판결문 증분이 겹친 문서를 끈다
        logger.warning(f"{doc_id}: data.go.kr 보충 문서 끄기 실패: {type(exc).__name__}")


def save_to_file(data, filename):
    """파싱된 데이터를 JSONL 형식으로 파일에 저장합니다."""
    if not isinstance(data, list): data = [data]
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    with open(filename, 'w', encoding='utf-8') as f:
        for item in data:
            f.write(json.dumps(item, ensure_ascii=False) + '\n')
    logger.info(f"데이터 {len(data)}건을 '{filename}' 파일로 성공적으로 저장했습니다.")


def save_case_chunks_to_mongodb(
    base_doc_id: str,
    doc_title: str,
    doc_subtitle: str,
    url: str,
    chunks: list,
    keyword_hit: dict | None = None,
    data_provider: str | None = None,
    source_tag: str | None = None,
    comwel: bool | None = None
) -> bool:
    """판례 청크를 공용 섹션 저장으로 저장한다(동기 함수).

    판례만의 규칙: 본문 해시가 같으면 건너뛰고, effective 에 부제의 선고일을 넣고,
    is_active 필드가 없는 옛 행도 비활성화 대상으로 본다.
    """
    # dept_name: 고용노동부 소관 법령을 참조한 판례(목록 범위)라는 표시 — 기존 판례 행과 같은 값.
    # 키워드 보강분도 같은 값을 쓰고(공개 페이지 필터), 범위 근거는 acquisition_query 로 구분한다.
    extra_meta = {"effective": extract_judgment_date(doc_subtitle), "dept_name": "고용노동부"}
    # 제외 표시 해제는 수집 경로와 상관없이 본문 길이로 정한다. 표시를 붙이는 것은 키워드 보강분만이다
    # (참조 법령 경로의 짧은 기존 판례는 지금 검색되는 대로 둔다).
    too_short = is_case_body_too_short(chunks)
    options = {"clear_search_exclusion": not too_short}
    if keyword_hit:
        source_meta, keyword_options = keyword_case_meta(url, too_short, keyword_hit)
        options.update(keyword_options)
        extra_meta.update(source_meta)
    if comwel is None:
        comwel = data_provider == records.COMWEL_PROVIDER or is_comwel_case(base_doc_id, doc_subtitle)
    if comwel:
        doc_title, doc_subtitle, chunks = mask_case(doc_title, doc_subtitle, chunks)
        hidden = _short_ruling(chunks)
        meta = {"data_provider": records.COMWEL_PROVIDER, "public_hidden": hidden,
                **prov.search_exclusion_meta(hidden)}
        if source_tag:
            meta["acquisition_source"] = source_tag
        if hidden:
            # 이미 저장된 옛 조각이 새 조각이 쓰이기 전·일부 실패 때 공개로 남지 않게, 저장에 앞서 먼저 숨긴다.
            from scripts.core.database.mongo_client import get_mongo_db
            get_mongo_db()["case"].update_many({"doc_id": base_doc_id}, {"$set": {"metadata.public_hidden": True}})
        extra_meta.update(meta)
        options["refresh_meta"] = {**options.get("refresh_meta", {}), **meta}
        options["clear_search_exclusion"] = not (hidden or too_short)
    return save_section_chunks(
        "case", base_doc_id, doc_title, doc_subtitle, url, chunks,
        hash_skip=True,
        extra_chunk_meta=extra_meta,
        include_unflagged_rows=True,
        **options,
    )


NON_BODY_SECTIONS = records.NON_BODY_SECTIONS


def is_case_body_too_short(chunks: list) -> bool:
    return prov.is_body_too_short(
        c.get("text", "") for c in chunks
        if c.get("title") not in NON_BODY_SECTIONS and not (c.get("metadata") or {}).get("is_metadata_only"))


def _short_ruling(chunks: list) -> bool:
    return records.is_short_ruling(
        "\n".join(c.get("text", "") for c in chunks if c.get("title") not in NON_BODY_SECTIONS
                  and not (c.get("metadata") or {}).get("is_metadata_only")),
        load_datagokr_config().short_chars)


def comwel_hidden(title: str, subtitle: str, chunks: list) -> bool:
    """산재판례로 저장할 때 숨김이 되는지(가린 본문 기준)."""
    return _short_ruling(mask_case(title, subtitle, chunks)[2])


def is_comwel_case(doc_id: str, subtitle: str = "") -> bool:
    """산재판례라는 증거가 있는지(조회 1회). 출처 표시 없는 재수집(수동 문단 정비·일반 경로)이 산재판례를
    가리지 않은 채 저장하고 보충 문서를 끄지 않게 한다.

    증거: 이미 산재판례로 표시해 저장됨, 또는 같은 (법원, 번호)의 comwel- 문서가 있음. 읽지 못하면 예외를 올린다.
    """
    from scripts.core.database.mongo_client import get_mongo_db
    clauses = [{"doc_id": doc_id, "metadata.data_provider": records.COMWEL_PROVIDER},
               {"doc_id": doc_id, "metadata.acquisition_source": "moleg_comwel"}]
    ids = [records.ruling_doc_id(court, number) for court, number in records.keys_from_subtitle(subtitle)]
    if ids:
        clauses.append({"doc_id": {"$in": ids}})
    return get_mongo_db()["case"].find_one({"$or": clauses}, {"_id": 1}) is not None


def mask_case(title: str, subtitle: str, chunks: list) -> tuple[str, str, list]:
    """산재판례의 제목·부제·본문에서 생년월일 같은 개인정보를 가린다(원본 청크는 그대로 둔다)."""
    masked = [{**c, "text": records.mask_personal(c.get("text", "")),
               "metadata": {k: records.mask_personal(v) if isinstance(v, str) else v
                            for k, v in (c.get("metadata") or {}).items()}} for c in chunks]
    return records.mask_personal(title), records.mask_personal(subtitle), masked


def case_full_text(chunks: list) -> str:
    """거르기 판정용 본문: 청크를 【제목】 머리말과 함께 원래 순서로 잇는다(【주문】 앞 당사자 영역을 찾으려고)."""
    return "\n".join(f"【{c.get('title', '')}】\n{c.get('text', '')}" for c in chunks
                    if not (c.get("metadata") or {}).get("is_metadata_only"))

def screen_keyword_hit(keyword_hit: dict | None, chunks: list) -> "screening.Verdict | None":
    """거르기 규칙이 붙은 키워드 판례의 판정. 규칙이 없거나 본문을 못 읽었으면(메타데이터 청크뿐) None.

    같은 판례를 잡은 검색어가 여럿이면 대안마다 판정해 하나라도 통과하면 받는다(제외면 가장 근접한 판정을 남긴다).
    """
    screens = (keyword_hit or {}).get("screens") or []
    if not screens or all((c.get("metadata") or {}).get("is_metadata_only") for c in chunks):
        return None  # 본문을 못 읽은 건은 기존 재시도 경로로 저장한다(영구 제외로 남기지 않는다)
    text = case_full_text(chunks)
    verdicts = [screening.screen(s["rule"], text, s.get("phrase") or "") for s in screens]
    for status in (screening.KEEP, screening.REVIEW):  # 저장 > 검토 대기 > 제외 순으로 좋은 판정을 쓴다
        found = next((v for v in verdicts if v.status == status), None)
        if found:
            return found
    return max(verdicts, key=lambda v: v.score / max(v.threshold, 1))

def keyword_case_meta(url: str, too_short: bool, keyword_hit: dict) -> tuple[dict, dict]:
    """키워드 보강분의 (모든 행 metadata, save_section_chunks 추가 인자): 출처 칸과 500자 미만 검색 제외."""
    source = prov.provenance(
        source_id="lawgokr-prec", source_name="국가법령정보센터 (판례)", source_url=url,
        method=prov.OPENAPI_LIST_HTML_DETAIL, query=keyword_hit.get("acquisition_query"),
        data_provider=keyword_hit.get("data_provider"))
    always, insert_only = prov.split_insert_only(source)
    meta = {**always, **prov.search_exclusion_meta(too_short)}
    if keyword_hit.get("acquisition_source"):  # 수동 도구(scope:review)로 저장한 건의 출처 표식
        meta["acquisition_source"] = keyword_hit["acquisition_source"]
    return meta, {"insert_only_meta": insert_only, "refresh_meta": meta}

async def save_case_chunks_to_mongodb_async(
    base_doc_id: str,
    doc_title: str,
    doc_subtitle: str,
    url: str,
    chunks: list,
    executor=None,
    keyword_hit: dict | None = None,
    data_provider: str | None = None,
    source_tag: str | None = None,
    comwel: bool | None = None
) -> bool:
    """MongoDB 청크 저장을 async로 처리"""
    loop = asyncio.get_running_loop()

    try:
        return await loop.run_in_executor(
            executor,
            save_case_chunks_to_mongodb,
            base_doc_id,
            doc_title,
            doc_subtitle,
            url,
            chunks,
            keyword_hit,
            data_provider,
            source_tag,
            comwel
        )
    except Exception as e:
        logger.error(f"MongoDB 비동기 청크 저장 실패: {e}")
        return False
