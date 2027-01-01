"""법령·행정규칙 공통 저장 로직 — 조문 분리, JSONL 저장, 조문별 저장 루프, 스레드 실행 래퍼.

두 스크래퍼가 같은 뼈대를 복사해 쓰던 부분만 모았다. 컬렉션마다 다른 것(파서, 조문 문서 스키마, 로그 문구,
저장소 생성, 별표 수집, 결과 dict 모양)은 스크래퍼에 남기고 콜백으로 주입한다.
"""
import asyncio
import contextvars
import functools
import json
import logging
import os
import re
from typing import Callable, Dict, List

from scripts.core.run_report import note_article_skipped

logger = logging.getLogger(__name__)

# 조의 경계: 스크래퍼가 조를 이어 붙일 때 넣는 빈 줄 바로 뒤(또는 글의 맨 앞)의 `[제N…]` 한 줄.
# 조 본문은 스크래퍼가 빈 줄을 없애므로 본문 속 대괄호(`10일[제3호에 따라 …`)는 경계가 될 수 없다(work#211).
ARTICLE_BOUNDARY = re.compile(r'(?:\A|\n\n)\[(제\s*\d[^\n]*)\][^\S\n]*(?=\n|\Z)')
# 조 머리의 번호와 제목. 제목은 `(제목)`·` (제목)`·`[제목]` 세 꼴이고, 제목 없는 `제3조` 는 삭제된 조다.
_ARTICLE_LABEL = re.compile(r'제\s*(\d+)\s*조(?:\s*의\s*(\d+))?\s*(?:\((.+)\)|\[(.+)\])?\s*')
# 조의 이동 주석(`[제3조에서 이동, 종전 제2조는 …]`). 전부터 저장하지 않던 글이라 계속 뺀다. 남기면 내용이 그대로인 조가 '개정'으로 보인다.
# "이동식"·"이동통신"이 든 본문 대괄호를 지우지 않게 `제N조에서 이동`·`제N조는 제M조로 이동` 꼴만 본다.
_MOVED = (r'\[제\d+조(?:의\d+)?(?:에서|[은는]\s*제\d+조(?:의\d+)?로)\s*이동(?=\s*[,<\]])'
          r'(?:[^\[\]\n]|\[[^\[\]\n]*\])*\]+')
_MOVED_NOTE = re.compile(rf'^[^\S\n]*{_MOVED}[^\S\n]*(?:\n|\Z)|[^\S\n]*{_MOVED}', re.MULTILINE)


def split_articles_by_number(content: str) -> List[Dict[str, str]]:
    """
    통합 content를 조별로 분리

    예: "[제1조(목적)]\n내용..." → [{"article_number": "1", "article_number_numeric": 1.0, "article_title": "제1조(목적)", "content": "내용..."}]
    예: "[제5조의1(정의)]\n내용..." → [{"article_number": "5.1", "article_number_numeric": 5.1, "article_title": "제5조의1(정의)", "content": "내용..."}]

    Returns:
        조별로 분리된 딕셔너리 리스트 (article_number, article_number_numeric, article_title, content 포함)
    """
    articles = []
    seen = set()
    headers = list(ARTICLE_BOUNDARY.finditer(content))
    for index, header in enumerate(headers):
        label = _ARTICLE_LABEL.fullmatch(header.group(1))
        if not label:
            logger.warning(f"조 번호나 제목을 읽지 못해 이 조를 저장하지 않습니다: {header.group(1)[:80]}")
            note_article_skipped("unreadable")
            continue
        article_num, sub_num = label.group(1), label.group(2)  # sub_num: "의" 다음 숫자 또는 None
        article_topic = label.group(3) or label.group(4)
        if not article_topic:  # 삭제된 조는 앞 조를 끝내기만 하고 행을 만들지 않는다
            continue
        # 저장은 문서와 조 번호로 행을 찾는다. 같은 번호가 또 오면 뒤의 것이 앞의 조를 끄므로 앞의 것만 둔다.
        if (article_num, sub_num) in seen:
            logger.warning(f"같은 번호의 조가 또 있어 뒤의 것을 저장하지 않습니다: {header.group(1)[:80]}")
            note_article_skipped("repeated")
            continue
        seen.add((article_num, sub_num))
        end = headers[index + 1].start() if index + 1 < len(headers) else len(content)
        article_content = _MOVED_NOTE.sub('', content[header.end():end]).strip()

        if sub_num:
            article_number = f"{article_num}.{sub_num}"
            article_number_numeric = float(f"{article_num}.{sub_num}")
            article_title = f"제{article_num}조의{sub_num}({article_topic})"
        else:
            article_number = article_num
            article_number_numeric = float(article_num)
            article_title = f"제{article_num}조({article_topic})"

        articles.append({
            "article_number": article_number,
            "article_number_numeric": article_number_numeric,
            "article_title": article_title,
            "content": article_content
        })
    return articles


def save_to_file(data, filename, logger) -> None:
    """JSONL 로 덤프한다(덮어쓰기)."""
    if not isinstance(data, list):
        data = [data]
    directory = os.path.dirname(filename)
    if directory and not os.path.exists(directory):
        os.makedirs(directory)
        logger.info(f"'{directory}' 폴더를 생성했습니다.")
    with open(filename, 'w', encoding='utf-8') as f:
        for item in data:
            f.write(json.dumps(item, ensure_ascii=False) + '\n')
    logger.info(f"데이터 {len(data)}건을 '{filename}' 파일로 성공적으로 저장했습니다.")


def save_articles(repo, articles: list, *, build_doc: Callable[[int, dict, int], dict],
                  log_action: Callable[[str, dict, dict], None], source_url, annex_failed: int, logger, min_total: int = 0,
                  split_doc_id: str = "") -> str:
    """조문(별표 포함)마다 변경 감지 upsert 를 하고 결과를 돌려준다.

    build_doc(idx, article, total) → 저장할 조문 문서(스키마 조립은 컬렉션 몫, 실패하면 그 조문만 실패로 센다)
    min_total: total 의 하한. 별표를 못 읽어 건너뛴 실행이 저장된 total_articles 를 낮추지 않게 부르는 쪽이 저장된 값을 준다.
    split_doc_id: 조문으로 나눈 문서의 doc_id(나누지 못했으면 빈 값). 조문을 모두 저장하면 전에 통째로 저장했던 행을 끈다.
    log_action(doc_id, action_result, article_doc) → 컬렉션별 저장 로그

    반환: 조문 하나라도 못 넣었거나 완료 표시에 실패하면 "" (save_incomplete 표시로 다음 실행이 다시 수집),
    아니면 새 버전·신규가 하나라도 있으면 "new_version", 없으면 "update_existing".
    """
    from scripts.core.annex_search_chunks import search_documents
    saved_count = 0
    failed_count = annex_failed  # 별표를 못 읽었으면 조문은 넣되 문서는 실패로
    any_changed = False
    articles_failed = False  # 별표가 아닌 조문

    for idx, article in enumerate(articles, 1):
        try:
            article_doc = build_doc(idx, article, max(len(articles), min_total))
            rows = search_documents(article_doc)
            for row in rows:
                doc_id, action_result = repo.upsert_with_change_detection(row)
                log_action(doc_id, action_result, row)
                if action_result["action"] in ("insert", "new_version"):
                    any_changed = True
            # Retire stale passages only after every replacement is saved.
            if article_doc.get('metadata', {}).get('is_annex'):
                repo.retire_annex_search_parts(article_doc['chunk_id'], [row['chunk_id'] for row in rows[1:]])
            saved_count += 1
        except Exception as e:
            logger.error(f"❌ 조문 저장 실패 ({article['article_title']}): {str(e)}")
            failed_count += 1
            articles_failed = articles_failed or "annex" not in article
            continue

    # 완료 표시보다 먼저 끈다. 끄지 못하면 문서를 실패로 남겨 다음 실행이 다시 한다. 별표만 실패한 문서도 조문은 모두 저장됐으므로 끈다.
    if split_doc_id and not articles_failed:
        try:
            retired = repo.retire_whole_rows(split_doc_id)
            if retired:
                logger.info(f"🧹 {split_doc_id}: 통째로 저장했던 옛 행 {retired}개 끔")
        except Exception as e:  # noqa: BLE001 - 저장한 조문은 그대로 두고 문서만 실패로 센다
            logger.error(f"통째로 저장했던 옛 행 끄기 실패: {split_doc_id}: {e}")
            failed_count += 1

    logger.info(f"📊 MongoDB 저장 완료: 성공 {saved_count}개, 실패 {failed_count}개")
    try:
        repo.mark_save_complete(source_url, complete=failed_count == 0)
    except Exception as e:  # noqa: BLE001 - 표시 실패는 저장 결과로 판단한다
        logger.error(f"저장 완료 표시 실패: {e}")
        failed_count += 1
    if failed_count > 0:
        return ""
    return "new_version" if any_changed else "update_existing"


async def run_in_executor_with_context(executor, fn, *args, **kwargs):
    """동기 저장 함수를 스레드에서 돌린다. 실행 보고(run_report)가 별표 실패 원인을 세도록 현재 컨텍스트를 넘긴다."""
    loop = asyncio.get_running_loop()
    if kwargs:
        fn = functools.partial(fn, **kwargs)
    return await loop.run_in_executor(executor, contextvars.copy_context().run, fn, *args)
