#!/usr/bin/env python3
"""일일 크롤링 결과를 Discord 로 보고한다(embed 한 장).

run_daily.sh 가 `python -m scripts.notify.daily_summary` 로 부른다. 시도마다 남긴 crawl.py --result-json 파일을 읽는다. 배치 관리 보고(BATCH_RESULT)와
같은 데이터라서 두 보고의 숫자가 어긋나지 않는다. 메시지 생성(build_message)은 순수 함수라
tests/test_daily_summary_message.py 로 검증한다.

보이는 순서(10-29 사용자 요청 — 예전 글은 '세부:' 아래 줄이 한 덩어리로 붙어 읽기 어려웠다):
    제목: 상태 한 줄(성공·일부 실패…)
    실행 시각·소요 시간
    자료 유형마다 한 줄 — 실패 → 업데이트 → 변경 없음 순
    실패가 있으면 원인별 건수와 로그 위치
    전체 합계
    꼬리말: 환경·대상·심각도 같은 기술 정보
"""
import argparse
import csv
import io
import json
import os

from scripts.core.config import SCRAPERS
from scripts.core.lawgokr_maintenance import probe_maintenance
from scripts.core.run_report import EXTRACT_PARTIAL, EXTRACT_SERVER_DOWN
from scripts.notify.alert_format import get_env_name, resolve_webhook, send_discord_payload
from scripts.report.batch_result import (
    EXIT_LISTING_FAILURE, EXIT_OK, is_listing_failure, load_attempt, merge_attempts,
)

# 로그 위치 안내. 환경변수 CRAWLER_LOG_LOCATION 으로 정한다(ECS 는 Dockerfile 이 CloudWatch 위치를 넣는다).
DEFAULT_LOG_LOCATION = "로그 위치 미설정(환경변수 CRAWLER_LOG_LOCATION)"
TITLE = "법률 자료 일일 수집"
COLORS = {"INFO": 0x2ECC71, "WARN": 0xE67E22, "ERROR": 0xE74C3C}
DESCRIPTION_LIMIT = 4000  # Discord embed description 4096자 제한 여유
OTHER_REASON = "기타 저장 실패"

# 줄 정렬 순서: 실패 → 수집원 오류 → 업데이트 → 변경 없음 → 미실행
_ORDER = {"partial": 0, "listing": 1, "empty_burst": 2, "stalled": 3, "updated": 4, "unchanged": 5, "missing": 6}


def _n(result: dict, key: str) -> int:
    return int(result.get(key) or 0)


def is_lawgokr(key: str) -> bool:
    """목록을 law.go.kr 에서 받는 스크래퍼인지(점검이면 함께 멈춘다)."""
    config = SCRAPERS.get(key)
    return bool(config and "law.go.kr" in (config.list_page_url or ""))


def lawgokr_listing_failed(scrapers: dict) -> bool:
    """law.go.kr 자료 중 목록을 못 받은 것이 있는지 — 있을 때만 점검 여부를 물어본다."""
    return any(is_lawgokr(key) and isinstance(result, dict) and is_listing_failure(result)
               for key, result in scrapers.items())


def describe_scraper(name: str, result: dict | None, under_maintenance: bool = False) -> tuple[str, str]:
    """스크래퍼 한 줄과 상태(partial·listing·stalled·updated·unchanged·missing).

    stalled: 받을 문서가 남았는데(다음 실행으로 미룸) 이번에 한 건도 처리하지 못했다.
    """
    if result is None:
        return f"⬜ {name}: 미실행", "missing"
    if is_listing_failure(result):
        if under_maintenance:
            return f"⚠️ {name}: law.go.kr 점검 중 (목록을 못 받음)", "listing"
        return f"⚠️ {name}: 수집원 일시 오류 (목록을 못 받음)", "listing"
    success, no_change = _n(result, "total_success"), _n(result, "total_no_change")
    skipped, failed = _n(result, "skipped"), _n(result, "total_failed")
    deferred = _n(result, "deferred")
    later = f" · 다음 실행 {deferred:,}" if deferred else ""
    empty = _n(result, "empty_source")
    if empty:
        later += f" · 원본 빈 문서 {empty:,}건(건너뜀)"
    if failed:
        return f"❌ {name}: 실패 {failed:,}건 (업데이트 {success:,} · 변경없음 {no_change:,}{later})", "partial"
    if result.get("empty_source_burst"):
        return (f"⚠️ {name}: 원본 빈 문서 {_n(result, 'empty_source_new'):,}건이 새로 생김 — 법제처 칸 이름 변경·파싱 깨짐 확인 필요"
                f" (업데이트 {success:,} · 변경없음 {no_change:,}{later})"), "empty_burst"
    if success:
        return f"✅ {name}: {success:,}건 업데이트 (변경없음 {no_change:,} · 건너뜀 {skipped:,}{later})", "updated"
    if no_change:
        return f"✅ {name}: 변경 없음 (재확인 {no_change:,} · 건너뜀 {skipped:,}{later})", "unchanged"
    if deferred:
        return f"⚠️ {name}: 처리 0건 (건너뜀 {skipped:,}{later})", "stalled"
    return f"✅ {name}: 변경 없음 (건너뜀 {skipped:,})", "unchanged"


FORMER_UNKNOWN_LABELS = {"no_history": "연혁 없음", "title_mismatch": "제목 불일치", "fetch_failed": "조회 실패",
                         "no_law_id": "법령ID 없음"}


def former_title_lines(scrapers: dict) -> list[str]:
    """옛 법령 이름을 확인하지 못한 문서 줄(실패는 아니다). 사유별로 나눈다."""
    lines = []
    for key, result in scrapers.items():
        reasons = {k: int(v) for k, v in (result.get("former_unknown") or {}).items() if int(v)}
        if not reasons:
            continue
        name = SCRAPERS[key].display_name if key in SCRAPERS else key
        parts = " · ".join(f"{FORMER_UNKNOWN_LABELS.get(k, k)} {v:,}" for k, v in sorted(reasons.items()))
        lines.append(f"🏷 {name} 옛 이름 확인 못 함 {sum(reasons.values()):,}건({parts})")
    return lines


ARTICLE_SKIPPED_LABELS = {"unreadable": "조 머리를 못 읽음", "repeated": "번호가 겹침"}


def article_skipped_lines(scrapers: dict) -> list[str]:
    """조문으로 나누다 저장하지 않은 조의 줄. 어느 조인지는 실행 로그의 경고에 있다."""
    lines = []
    for key, result in scrapers.items():
        reasons = {k: int(v) for k, v in (result.get("articles_skipped") or {}).items() if int(v)}
        if not reasons:
            continue
        name = SCRAPERS[key].display_name if key in SCRAPERS else key
        parts = " · ".join(f"{ARTICLE_SKIPPED_LABELS.get(k, k)} {v:,}" for k, v in sorted(reasons.items()))
        lines.append(f"⚠️ {name} 저장하지 않은 조 {sum(reasons.values()):,}개({parts})")
    return lines


def annex_lines(scrapers: dict) -> list[str]:
    """법령·행정규칙 별표 줄. 대조했으면 빠진 것이 없어도 보여 대조가 돌았는지 알 수 있게 한다."""
    lines = []
    for key, result in scrapers.items():
        counts = result.get("annex") or {}
        if not counts:
            continue
        name = SCRAPERS[key].display_name if key in SCRAPERS else key
        parts = [f"대조 {_n(counts, 'checked'):,}건", f"누락 {_n(counts, 'missing'):,}"]
        parts += [f"{label} {_n(counts, count_key):,}" for count_key, label in (
            ("filled", "채움"), ("check_failed", "대조 실패"), ("check_skipped", "시간 부족으로 대조 건너뜀"),
            ("upcoming_unreadable", "시행 예정본 상세 실패 문서"),
            ("list_page_failed", "목록 쪽 실패"), ("list_row_unreadable", "문서 번호를 못 읽은 목록 행"), ("list_unknown", "목록 일부 실패로 판단 못 함 문서"),
            ("failed", "채우기 실패 문서"), ("deferred_documents", "다음 실행 문서"),
            ("deferred_annexes", "시간 부족으로 미룬 별표"), ("unmatched", "목록·상세 번호 불일치 문서"),
            ("unmatched_capped", "번호 불일치 상한으로 확인 안 한 문서"),
            ("unlisted", "목록에 없어 판단 안 함"), ("no_seq", "문서 번호 없음"), ("unchecked", "시간 부족 미대조"),
            ("extract_failed", "수집 중 추출 실패 별표"), ("partial", "일부 쪽 미판독"),
            ("table_restored", "표 복원"), ("table_held", "표 복원 보류"),
            ("form_rejected", "빈 서식으로 뺀 별지"), ("form_empty", "내용 없이 뺀 별지"), ("form_kept", "기존 별지 유지"),
            ("deleted_slot", "삭제 자리"), ("unsupported_format", "추출 안 하는 형식 첨부"),
            ("no_source", "파일·본문 없는 별표"), ("no_body", "상세 응답 본체 없음"),
            ("meta_shape", "메타 칸 모양 경고"), ("meta_exception", "메타 해석 예외 경고"), ("attachment_field_shape", "첨부파일 칸 모양 경고"), ("attachment_mismatch", "첨부 링크·이름 수 불일치 문서"),
            ("total_sync_failed", "total_articles 맞춤 실패 문서"),
            ("total_resynced", "total_articles 다시 맞춘 문서")) if _n(counts, count_key)]
        lines.append(f"📎 {name} 별표: {' · '.join(parts)}")
    return lines


def failure_reasons(scrapers: dict) -> dict[str, int]:
    """원인별 실패 건수. 원인을 모르는 문서 실패는 '기타 저장 실패'로 센다."""
    totals: dict[str, int] = {}
    for result in scrapers.values():
        reasons = {k: int(v) for k, v in (result.get("failure_reasons") or {}).items() if int(v) > 0}
        for reason, count in reasons.items():
            totals[reason] = totals.get(reason, 0) + count
        unexplained = _n(result, "total_failed") - sum(reasons.values())
        if unexplained > 0:
            totals[OTHER_REASON] = totals.get(OTHER_REASON, 0) + unexplained
    return dict(sorted(totals.items(), key=lambda item: -item[1]))


def failed_document_rows(scrapers: dict) -> list[dict]:
    """첨부할 실패 문서 목록. 상세가 없는 실패(예: 목록 전체 실패)는 대상만 남긴다."""
    rows = []
    for key, result in scrapers.items():
        name = SCRAPERS[key].display_name if key in SCRAPERS else key
        detailed = list(result.get("failed_documents") or [])
        known = {row.get("target") for row in detailed}
        detailed += [{"target": t, "title": "", "reason": "", "detail": ""}
                     for t in result.get("failed_targets") or [] if t not in known]
        rows += [dict(row, kind=name) for row in detailed]
    return rows


def failure_kind(row: dict) -> str:
    """첨부 한 줄의 종류. 별표 실패 대상은 `<수집기>:annex…` 이고, 그중 `annex-list…`·`annex-audit` 는 목록 조회·대조
    자체의 실패다. 별표 실패는 문서 실패(total_failed)가 아니라 따로 센다."""
    target = str(row.get("target") or "").partition(":")[2]
    if target.startswith(("annex-list", "annex-audit")):
        return "annex_check"
    return "annex" if target.startswith("annex:") else "document"


FAILURE_KIND_LABELS = {"document": "실패 문서", "annex": "별표 실패", "annex_check": "별표 목록·대조 실패"}


def attachment_summary(rows: list[dict]) -> str:
    """첨부 안내 한 줄. 실패가 없으면 빈 글."""
    kinds = [failure_kind(row) for row in rows]
    counted = [f"{label} {kinds.count(kind):,}건" for kind, label in FAILURE_KIND_LABELS.items() if kind in kinds]
    if not counted:
        return ""
    described = "문서명·원인·상세" if set(kinds) == {"document"} else "대상·원인·상세"
    return f"📎 {' · '.join(counted)}의 {described}는 첨부 파일에 있습니다."


def failure_csv(rows: list[dict]) -> bytes:
    """실패 문서 목록 CSV(엑셀에서 한글이 깨지지 않게 BOM)."""
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["자료 유형", "대상", "문서명", "원인", "상세"])
    for row in rows:
        writer.writerow([row["kind"], row.get("target", ""), row.get("title", ""),
                         row.get("reason", ""), row.get("detail", "")])
    return out.getvalue().encode("utf-8-sig")


def relation_line(relation: dict | None) -> tuple[str | None, bool]:
    """관계 동기화 요약 한 줄과 WARN 여부. 꺼져 있어 결과가 없으면 줄을 만들지 않는다."""
    if not relation:
        return None, False
    updated = relation.get("updated") or {}
    held, failed = _n(relation, "held"), _n(relation, "failed")
    parts = [f"위임 {_n(updated, 'delegation')}", f"체계도 {_n(updated, 'hierarchy')}", f"벌칙 {_n(updated, 'penalty')}",
             f"판례 {_n(updated, 'case_citation')}"]
    line = f"🔗 관계 {'·'.join(parts)} 갱신, 보류 {held}, 실패 {failed}"
    if relation.get("maintenance"):
        line += " (위임·체계도는 법제처 점검으로 건너뜀)"
    if relation.get("stopped_early"):
        line += " (시간 예산 초과로 중단)"
    pending, removed = _n(relation, "pending"), len(relation.get("removed_targets") or [])
    if pending:
        line += f" · 삭제 확인 중 {pending}건"
    if removed:
        line += f" · 간선 삭제 반영 {removed}건"
    changed = len(relation.get("changed_same_version") or [])
    if changed:
        line += f" · 같은 판본 변경 {changed}건"
    skipped = sum((relation.get("skipped") or {}).values())
    if skipped:
        line += f" · 키 없는 대상 {skipped:,}건 제외"
    review = relation.get("review_needed") or []
    if review:
        shown = ", ".join(f"{r.get('law', '')} {r.get('unit', '')}" for r in review[:3])
        line += f" · ⚠️ 벌칙 검수 전 글 {len(review)}건 연결 안 함({shown}{' 외' if len(review) > 3 else ''})"
    lost = _n(relation.get("penalty") or {}, "links_removed")
    if lost:
        line += f" · ⚠️ 벌칙 연결 {lost}건 줄어듦"
    return line, bool(held or failed or removed or review or lost or _n(relation, "pending_new") or relation.get("stopped_early"))


DATAGOKR_NAMES = {"rulings": "산재 판결문", "disease": "질병판정서", "review": "심사결정서"}
DATAGOKR_STATUS = {"not_loaded": "초기 적재 전", "unchanged": "변경 없음", "failed": "실패"}

def datagokr_line(datagokr: dict | None) -> tuple[str | None, bool]:
    """산재 3종 증분 한 줄과 WARN 여부. 결과가 없으면 줄을 만들지 않는다."""
    if not datagokr:
        return None, False
    parts = []
    paused = False
    for key, result in (datagokr.get("datasets") or {}).items():
        text = DATAGOKR_STATUS.get(result.get("status"))
        if result.get("status") in ("synced", "paused"):
            text = f"저장 {_n(result, 'saved'):,}"
            if result.get("paused"):
                paused = True
                text += "·시간 부족으로 멈춤(다음 실행에서 1쪽부터)"
            if _n(result, "deferred"):
                text += f"·다음 실행 {_n(result, 'deferred'):,}"
            if _n(result, "failed"):
                text += f"·실패 {_n(result, 'failed'):,}"
        parts.append(f"{DATAGOKR_NAMES.get(key, key)} {text}")
    return f"🏥 산재 자료: {', '.join(parts) or '실행 실패'}", bool(datagokr.get("failed") or paused)

def build_message(
    scrapers: dict,
    *,
    duration_min: int,
    attempts: int,
    date_str: str,
    missing_attempt: bool = False,
    exit_code: int = 0,
    refresh_exit_code: int = 0,
    target: str = "roeum-crawler(daily)",
    env: str = "prod",
    log_location: str = DEFAULT_LOG_LOCATION,
    lawgokr_maintenance: str | None = None,
    relation: dict | None = None,
    datagokr: dict | None = None,
) -> dict:
    """Discord 웹훅 payload(embed 한 장).

    심각도: 크롤러·재계산 비정상 종료나 문서 실패 → ERROR, 외부 수집원 목록 실패, 남은 문서를 한 건도 처리 못 함,
    별표 대조 자체를 못 함 → WARN, 그 외 INFO. 문서별 별표 채우기 실패는 심각도를 올리지 않고 📎 별표 줄과
    첨부 파일에 보인다.
    lawgokr_maintenance: law.go.kr 점검 시간(점검 중일 때만). law.go.kr 자료의 목록 실패를 점검으로 적는다.
    """
    hours, mins = divmod(duration_min, 60)
    duration_str = f"{hours}시간 {mins}분" if hours else f"{mins}분"
    total_updated = sum(_n(r, "total_success") for r in scrapers.values())
    total_no_change = sum(_n(r, "total_no_change") for r in scrapers.values())

    rows = []
    maintenance_names = set()
    for index, (key, config) in enumerate(SCRAPERS.items()):
        under_maintenance = bool(lawgokr_maintenance) and is_lawgokr(key)
        line, state = describe_scraper(config.display_name, scrapers.get(key), under_maintenance)
        if under_maintenance and state == "listing":
            maintenance_names.add(config.display_name)
        rows.append((_ORDER[state], index, line, state, config.display_name))
    rows.sort()
    partial = [name for *_, state, name in rows if state == "partial"]
    listing = [name for *_, state, name in rows if state == "listing"]
    stalled = any(state == "stalled" for *_, state, _name in rows)
    annex_unchecked = any(_n(r.get("annex") or {}, key) for r in scrapers.values()
                          for key in ("check_failed", "check_skipped", "list_page_failed", "unchecked",
                                      "upcoming_unreadable"))
    listing_maintenance = [name for name in listing if name in maintenance_names]
    listing_other = [name for name in listing if name not in maintenance_names]

    errors = []
    if missing_attempt or exit_code not in (EXIT_OK, EXIT_LISTING_FAILURE):
        errors.append(f"크롤러 비정상 종료(코드 {exit_code})")
    if refresh_exit_code != 0:
        errors.append(f"현재 시행 버전 재계산 실패(코드 {refresh_exit_code})")

    if errors:
        severity, status, icon = "ERROR", "실패", "🚨"
    elif partial:
        severity, status, icon = "ERROR", "일부 실패", "❌"
    elif listing:
        severity, icon = "WARN", "⚠️"
        status = "법제처 점검" if listing_maintenance else "수집원 일시 오류"
    elif any(state == "empty_burst" for *_, state, _name in rows):
        severity, status, icon = "WARN", "원본 빈 문서 다수", "⚠️"
    elif stalled:
        severity, status, icon = "WARN", "처리 못 한 자료 있음", "⚠️"
    elif annex_unchecked:
        severity, status, icon = "WARN", "별표 대조 못 함", "⚠️"
    elif datagokr_line(datagokr)[1]:
        severity, status, icon = "WARN", "산재 자료 일부 못 함", "⚠️"
    elif relation_line(relation)[1]:
        severity, status, icon = "WARN", "관계 정보 갱신 일부 못 함", "⚠️"
    else:
        severity, status, icon = "INFO", "성공", "✅"

    when = f"🕛 {date_str} 실행 · {duration_str} 소요"
    if attempts > 1:
        cause = "법제처 점검으로" if listing_maintenance else "수집원 오류로"
        when += f" · {cause} {attempts - 1}회 재시도"
    lines = [when, ""]
    lines += [line for _, _, line, _, _ in rows]
    annex = annex_lines(scrapers) + former_title_lines(scrapers) + article_skipped_lines(scrapers)
    if annex:
        lines += ["", *annex]
    relation_text, _ = relation_line(relation)
    if relation_text:
        lines += ["", relation_text]
    datagokr_text, _ = datagokr_line(datagokr)
    if datagokr_text:
        lines += ["", datagokr_text]

    reasons = failure_reasons(scrapers)
    attachment_line = attachment_summary(failed_document_rows(scrapers))
    if errors or reasons or listing:
        lines += ["", "**실패 원인**"]
        lines += [f"• {e}" for e in errors]
        lines += [f"• {reason} {count:,}건" for reason, count in reasons.items()]
        if listing_maintenance:
            lines.append(f"• law.go.kr 시스템 점검({lawgokr_maintenance})으로 {', '.join(listing_maintenance)} "
                         "목록 미수집 — 데이터 유실 아님")
        if listing_other:
            source = "외부 수집원" if listing_maintenance else "law.go.kr 등 외부 수집원"
            lines.append(f"• {source} 일시 오류로 {', '.join(listing_other)} 목록 미수집 — 데이터 유실 아님")
        if EXTRACT_SERVER_DOWN in reasons:
            # 10-29·10-30: 서버 쪽(운영 chat_generation 메모리 초과 재시작)이 그대로면 다음 실행에서도 같은 문서가 실패했다.
            lines.append("추출 서버 연결 또는 응답 오류가 발생했습니다. 개별 문서 거절과 서버 종료 여부는 추출 로그에서 확인할 수 있습니다.")
        if EXTRACT_PARTIAL in reasons:
            lines.append("일부 쪽을 읽지 못한 별표는 읽은 만큼 저장했지만 실패로 셉니다. 못 읽은 쪽은 첨부 파일 상세에 있습니다.")
        if listing_maintenance:
            lines.append("점검이 끝난 뒤 다음 실행에서 다시 받습니다.")
        if reasons or listing_other:
            lines.append("실패한 문서는 다음 실행에서 다시 시도합니다.")
        if attachment_line:
            lines.append(attachment_line)
        lines.append(f"로그: {log_location}")
    elif attachment_line:  # 별표 실패만 있는 날 — 실패 원인 묶음 없이 첨부와 로그 위치를 알린다
        lines += ["", attachment_line, f"로그: {log_location}"]

    lines += ["", f"🔢 전체 업데이트 {total_updated:,}건 · 변경없음 {total_no_change:,}건"]

    description = "\n".join(lines)
    if len(description) > DESCRIPTION_LIMIT:
        description = description[: DESCRIPTION_LIMIT - 1] + "…"
    return {"embeds": [{
        "title": f"{icon} {TITLE} — {status}",
        "description": description,
        "color": COLORS[severity],
        "footer": {"text": f"[{severity}] 데이터 수집 · {target} · 환경 {env}"},
    }]}


def date_tag() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y%m%d")


def main(argv=None):
    parser = argparse.ArgumentParser(description="크롤러 실행 요약 Discord 알림 전송")
    parser.add_argument('--attempt-json', action='append', default=[], help='시도별 crawl.py --result-json 파일')
    parser.add_argument('--duration', type=int, default=0, help='소요 시간(분)')
    parser.add_argument('--attempts', type=int, default=1, help='크롤링 시도 횟수 (재시도 포함)')
    parser.add_argument('--date', default='', help='표시용 날짜 문자열')
    parser.add_argument('--target', default='roeum-crawler(daily)', help='알림 대상 표기')
    parser.add_argument('--env', default=None, help='prod | staging (기본 ROEUM_ENV 또는 prod)')
    parser.add_argument('--exit-code', type=int, default=0, help='마지막 crawl.py 종료코드')
    parser.add_argument('--refresh-exit-code', type=int, default=0, help='버전 재계산 종료코드')
    parser.add_argument('--relation-json', default='', help='관계 동기화 결과 JSON(없거나 비면 줄을 만들지 않음)')
    parser.add_argument('--datagokr-json', default='', help='산재 3종 증분 결과 JSON')
    args = parser.parse_args(argv)

    datagokr = load_attempt(args.datagokr_json) if args.datagokr_json else None
    relation = None
    if args.relation_json and os.path.exists(args.relation_json):
        try:
            with open(args.relation_json, encoding="utf-8") as handle:
                relation = json.load(handle) or None
        except (OSError, ValueError):
            relation = None
    scrapers, missing = merge_attempts([load_attempt(path) for path in args.attempt_json])
    # 웹훅은 argv(ps 노출)가 아닌 환경변수로만 받는다: DISCORD_WEBHOOK_DATA_COLLECT → DISCORD_WEBHOOK
    url = resolve_webhook('data_collect')
    if not url:
        print("Discord 알림 건너뜀: 웹훅 환경변수 없음")
        return
    # 점검 중이면 law.go.kr 자료가 한꺼번에 목록 실패한다. 그런 밤에만 한 번 물어 점검 시간을 보고에 넣는다.
    maintenance = probe_maintenance() if lawgokr_listing_failed(scrapers) else None
    payload = build_message(
        scrapers,
        duration_min=args.duration, attempts=args.attempts, date_str=args.date,
        missing_attempt=missing or not args.attempt_json,
        exit_code=args.exit_code, refresh_exit_code=args.refresh_exit_code,
        target=args.target, env=args.env or get_env_name(),
        log_location=os.environ.get("CRAWLER_LOG_LOCATION") or DEFAULT_LOG_LOCATION,
        lawgokr_maintenance=maintenance, relation=relation,
        datagokr=datagokr,
    )
    try:
        rows = failed_document_rows(scrapers)
        attachment = (f"crawl-failures-{date_tag()}.csv", failure_csv(rows)) if rows else None
        send_discord_payload(url, payload, attachment)
        print("Discord 알림 전송 완료")
    except Exception as e:  # noqa: BLE001 - 알림 실패가 크롤링을 막지 않도록 (URL 노출 방지로 타입만 출력)
        print(f"Discord 알림 전송 실패: {type(e).__name__}")


if __name__ == '__main__':
    main()
