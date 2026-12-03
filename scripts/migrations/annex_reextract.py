"""깨진 기호·못 읽은 쪽이 남은 별표를 원본 PDF 에서 다시 추출한다(manual.py fix:annex-reextract).

대상: `law`·`adrule` 활성 별표 대표 행 중 본문에 깨진 기호(U+E000~F8FF)가 있거나 못 읽은 쪽이 있는 것.
방식과 이유는 scripts/core/annex_reextract.py 머리말 참고(글자 대응표 대신 이미지 인식으로 다시 읽는다).

세 단계다. 앞 단계일수록 안전하다.
1. 기본(목록): DB 만 읽는다. 대상 별표·이유·읽을 쪽 수·비용 어림·재검토 필요 행 수를 보인다. 추출 서버·API 를 부르지 않는다.
2. `--extract`: 원본 PDF 를 받아 추출 서버(이미지 인식은 유료 API)로 다시 읽고 고쳐질 내용을 보인다. DB 에는 쓰지 않는다.
   보이는 건수는 '저장될 것'(깨진 기호·못 읽은 쪽이 줄고 늘지 않으며 글이 빠지지 않은 것)과 '보류'다. 실제 비용도 보인다.
3. `--apply --backup <새 파일>`(`-` 이면 표준 출력에 `BACKUP_JSONL <json>` 줄로 — ECS 일회성 실행용): 2단계와 같이 읽어 저장될 것만 제자리에서 고친다(바꾸기 전 행·검색 조각을 백업).
   `content`·`content_hash`·`source_version_id`·`metadata.document_blocks`·`extraction_quality`·`unread_page_numbers`·
   `pdf_extraction_status`·`updated_at` 과 검색 조각을 바꾼다. `is_searchable`·`is_active`·`version`·임베딩 칸은 그대로다.
   야간 임베딩 작업이 `content_hash` ≠ `embedding_hash` 인 행을 다시 임베딩한다.
"""
import argparse
import os
import sys
import time
from typing import Callable, Optional

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.annex_audit import KINDS, document_seq  # noqa: E402
from scripts.core.annex_reextract import (  # noqa: E402
    EST_USD_PER_PAGE, apply_reextract, estimated_pages, judge, needs_review, pick_annex, reasons,
)
from scripts.core.annex_glyph_repair import repair_article  # noqa: E402
from scripts.utils.annex_text import private_use_count  # noqa: E402
from scripts.core.lawgokr_annex import TABLE_RESTORED_QUALITY, annex_articles, record_reference_text  # noqa: E402
from scripts.core.lawgokr_stable_id import fetch_record  # noqa: E402
from scripts.migrations.annex_backfill import write_backup  # noqa: E402

REQUEST_INTERVAL_SECONDS = 1.2
STDOUT_BACKUP = "-"
BACKUP_LINE_PREFIX = "BACKUP_JSONL "


class StdoutBackup:
    """`--backup -`: 백업 줄을 표준 출력(ECS 에서는 CloudWatch 로그)에 `BACKUP_JSONL <json>` 으로 남긴다.

    일회성 ECS 태스크는 끝나면 파일이 사라지고 태스크 역할도 없어서 S3 에 못 쓰므로 로그가 유일한 영속 경로다.
    복원용 파일은 로그에서 접두어를 떼어 만든다: grep -h BACKUP_JSONL <로그> | sed 's/^.*BACKUP_JSONL //' > backup.jsonl
    """

    def write(self, text: str) -> None:
        for line in text.split("\n"):  # splitlines 는 JSON 안의 U+2028 도 갈라 놓는다
            if line:
                sys.stdout.write(BACKUP_LINE_PREFIX + line + "\n")

    def flush(self) -> None:
        sys.stdout.flush()

    def close(self) -> None:
        self.flush()
COLLECTIONS = ("law", "adrule")
ACTIVE_ANNEX = {"metadata.is_annex": True, "metadata.is_active": {"$ne": False}}


def scan(collection) -> tuple[list, dict]:
    """(대상 대표 행 목록, {(doc_id, 별표): 재검토 필요 행 수}). 검색 조각 행도 재검토 표시를 물려받아 함께 센다."""
    targets, review = [], {}
    for row in collection.find(ACTIVE_ANNEX):
        meta = row.get("metadata") or {}
        key = (str(row.get("doc_id")), str(row.get("article_number")))
        if needs_review(row):
            review[key] = review.get(key, 0) + 1
        if meta.get("search_only"):
            continue
        if reasons(row):
            targets.append(row)
    targets.sort(key=lambda r: (str(r.get("doc_id")), str(r.get("article_number"))))
    return targets, review


def run(db, args, *, fetch: Optional[Callable] = None, extract: Optional[Callable] = None,
        interval: float = REQUEST_INTERVAL_SECONDS, out: Callable[[str], None] = print) -> dict:
    fetch = fetch or fetch_record
    do_extract = args.extract or args.apply
    totals = {}
    backup_file = None
    for name in args.collections:
        kind = KINDS[name]
        collection = db[name]
        targets, review = scan(collection)
        if args.doc_id:
            targets = [r for r in targets if str(r.get("doc_id")) in set(args.doc_id)]
        stat = totals[name] = {
            "annexes": len(targets), "docs": len({str(r["doc_id"]) for r in targets}),
            "pages": sum(estimated_pages(r) for r in targets), "review_rows": sum(review.values()),
            "fixable_review_rows": sum(review.get((str(r["doc_id"]), str(r["article_number"])), 0) for r in targets),
            "ok": 0, "held": 0, "errors": 0, "written": 0, "failed": 0, "cost_usd": 0.0,
            "review_rows_fixed": 0}
        out(f"[{name}] 대상 별표 {stat['annexes']}개(문서 {stat['docs']}건) · 읽을 쪽 어림 {stat['pages']}쪽 · "
            f"재검토 필요 행 전체 {stat['review_rows']}행 중 대상 별표가 가진 것 {stat['fixable_review_rows']}행")
        repo = None
        records: dict = {}
        for row in targets:
            doc_id, number = str(row["doc_id"]), str(row["article_number"])
            found = " · ".join(reasons(row))
            out(f"  {doc_id} {number} {row.get('title', '')[:30]} [{found}] 읽을 쪽 어림 {estimated_pages(row)}")
            if not do_extract:
                continue
            if doc_id not in records:
                url = (row.get("metadata") or {}).get("source_url") or ""
                records[doc_id] = fetch(kind.record_target, document_seq(url, kind) or doc_id.split("-")[0])
                if interval:
                    time.sleep(interval)
            record = records[doc_id]
            annex = pick_annex(kind.annexes(record), number) if record else None
            if annex is None:
                stat["errors"] += 1
                out(f"    ! 원본을 찾지 못함({'상세 API 조회 실패' if record is None else '상세 응답에 이 별표 없음'})")
                continue
            if not annex.url:
                stat["held"] += 1
                out("    ? 보류: 원본 파일 없음(API 글만 있는 별표)")
                continue
            cost, pdf = [], []

            def measured(data, file_name, _cost=cost, _pdf=pdf):
                result = (extract or _default_extract)(data, file_name)
                _cost.append(float(result.get("cost_usd") or 0))
                if not _pdf:
                    _pdf.append(data)  # 원본 PDF(깨진 기호 글자 읽기에 다시 쓴다)
                return result

            def read_glyph_image(png, _cost=cost):
                result = (extract or _default_extract)(png, "glyph.png")
                _cost.append(float(result.get("cost_usd") or 0))
                return result.get("structured_text") or result.get("full_text") or ""

            stored_table = ((row.get("metadata") or {}).get("extraction_quality") or {}).get("table_source")
            keep = () if stored_table == TABLE_RESTORED_QUALITY["table_source"] else (number,)
            try:
                article = annex_articles([annex], extract=measured, reference_text=record_reference_text(record),
                                         keep_pdf_tables=keep)[0]
            except Exception as e:  # noqa: BLE001 - 한 별표의 실패가 나머지를 막지 않게
                stat["errors"] += 1
                out(f"    ! 다시 추출 실패: {type(e).__name__}: {e}")
                continue
            glyph_note = ""
            if pdf and private_use_count(article.get("content") or ""):
                try:
                    article, glyphs = repair_article(article, pdf[0], read_glyph_image)
                except Exception as e:  # noqa: BLE001 - 글자 읽기 실패는 재추출 결과를 막지 않는다
                    glyph_note = f" · 깨진 기호 글자 읽기 실패 {type(e).__name__}: {e}"
                else:
                    stat["glyph_read"] = stat.get("glyph_read", 0) + len(glyphs.mapping)
                    glyph_note = (f" · 깨진 기호 글자 읽기 {len(glyphs.mapping)}종 바꿈 {glyphs.mapping!r}"
                                  f"{' · 못 읽음 ' + repr(glyphs.skipped) if glyphs.skipped else ''}")
            stat["cost_usd"] += sum(cost)
            verdict = judge(row, article)
            line = (f"깨진 기호 {verdict.old_private}→{verdict.new_private} · 못 읽은 쪽 {verdict.old_unread}→"
                    f"{verdict.new_unread} · 재검토 {verdict.old_review}→{verdict.new_review} · 비용 ${sum(cost):.4f}{glyph_note}")
            if verdict.new_review:
                projection = (((article.get("annex") or {}).get("extraction_quality") or {}).get("paragraph_projection") or {})
                line += (f" · 재검토 이유: 문단 확인 실패 쪽 {projection.get('failed_page_numbers') or []}"
                         f"(못 읽은 쪽이 아니어도 쪽 구조 미확인이면 남는다)")
            if not verdict.ok:
                stat["held"] += 1
                out(f"    ? 보류({verdict.reason}): {line}")
                continue
            stat["ok"] += 1
            if not verdict.new_review:
                stat["review_rows_fixed"] += review.get((doc_id, number), 0)
            out(f"    ✓ 저장 대상: {line}")
            if not args.apply:
                continue
            if repo is None:
                from scripts.core.database.unified_repository import UnifiedDocumentRepository
                repo = UnifiedDocumentRepository(db, collection_name=name)
            if backup_file is None:
                backup_file = StdoutBackup() if args.backup == STDOUT_BACKUP else open(args.backup, "x", encoding="utf-8")
            write_backup(backup_file, collection, name, row)
            try:
                apply_reextract(repo, row, article)
                stat["written"] += 1
            except Exception as e:  # noqa: BLE001
                stat["failed"] += 1
                out(f"    ! 저장 실패: {type(e).__name__}: {e}")
        if do_extract:
            out(f"[{name}] 저장 대상 {stat['ok']} · 보류 {stat['held']} · 오류 {stat['errors']} · "
                f"재검토 필요 행 {stat['review_rows']} → {stat['review_rows'] - stat['review_rows_fixed']}(저장 대상 반영) · "
                f"추출 비용 ${stat['cost_usd']:.4f}" + (f" · 저장 {stat['written']} · 저장 실패 {stat['failed']}"
                                                         if args.apply else ""))
        else:
            out(f"[{name}] 재검토 필요 행 {stat['review_rows']} → 최대 {stat['review_rows'] - stat['fixable_review_rows']}"
                f"(대상이 모두 고쳐지고 재검토 표시가 풀릴 때) · 비용 어림 ${stat['pages'] * EST_USD_PER_PAGE:.2f}")
    if backup_file:
        backup_file.close()
    if not do_extract:
        out("목록만 봤다. 실제로 다시 읽어 보려면 --extract(DB 쓰기 없음·유료 이미지 인식 호출), 저장은 --apply --backup <새 파일>")
    elif not args.apply:
        out("미리 보기만 했다. 저장하려면 --apply --backup <새 파일>")
    return totals


def _default_extract(data: bytes, file_name: str) -> dict:
    from scripts.utils.document_extraction import call_extract_text
    return call_extract_text(data, file_name)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="manual.py fix:annex-reextract", description=__doc__.split("\n")[0])
    parser.add_argument("--collections", nargs="+", choices=COLLECTIONS, default=list(COLLECTIONS))
    parser.add_argument("--doc-id", action="append", default=[], help="이 문서만(여러 번 줄 수 있다)")
    parser.add_argument("--extract", action="store_true", help="원본을 다시 추출해 결과를 보인다(DB 쓰기 없음, 유료 호출)")
    parser.add_argument("--apply", action="store_true", help="다시 추출해 저장 대상을 운영 DB 에 반영")
    parser.add_argument("--backup", help="저장 전 행을 남길 새 파일 경로(--apply 에 필수). `-` 이면 표준 출력(로그)에 BACKUP_JSONL 줄로 남긴다")
    args = parser.parse_args(argv)
    if args.apply and not args.backup:
        parser.error("--apply 에는 --backup <새 파일> 이 필요하다")
    if args.backup and args.backup != STDOUT_BACKUP and os.path.exists(args.backup):
        parser.error(f"백업 파일이 이미 있다: {args.backup}")
    return args


def main(argv=None) -> int:
    args = parse_args(argv)
    from scripts.core.database.mongo_client import get_mongo_db
    from scripts.core.run_report import start_run_report
    start_run_report("annex-reextract")
    totals = run(get_mongo_db(), args)
    if args.apply and any(t["written"] for t in totals.values()):
        from scripts.notify.repo_dispatch import dispatch_legaldb_changed
        dispatch_legaldb_changed()
    return 1 if any(t["failed"] or t["errors"] for t in totals.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
