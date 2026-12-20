"""빠진 별표를 채우고 깨진 별표 표를 법령 API 선 그림으로 되살린다(manual.py fix:annex).

대상은 `law`·`adrule` 의 활성 문서 전부다(일일 목록에 없는 타 부처 문서 포함). 문서마다 상세 API 를 한 번 부른다.

- 빠진 별표: 상세 응답에 있고 저장 행에 없는 별표만 새 행으로 넣는다(일일 대조와 같은 경로). 추출 서버가 필요하다.
- 깨진 표: 저장된 별표 행을 제자리에서 고친다. 본문(`content`)·`content_hash`·`source_version_id`·
  `metadata.document_blocks`·`metadata.extraction_quality` 와 `metadata.updated_at`(공개 페이지·사이트맵 lastmod·
  서버 내보내기가 바뀐 문서로 보게)을 바꾼다. `is_active`·`is_upcoming`·`version`·`previous_version_id`·
  `update_summary`·임베딩 칸은 그대로 둔다. 야간 임베딩 작업은 `content_hash` 가
  `embedding_hash` 와 달라진 행을 다시 임베딩한다. 긴 별표의 검색 조각은 새 본문으로 다시 나눈다.

기본은 미리 보기다. 표를 고치는 `--apply` 는 바꾸기 전 행을 남길 `--backup <새 파일>` 이 필요하다.
"""
import argparse
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Callable, Optional

project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
if project_root not in sys.path:
    sys.path.insert(0, project_root)

from scripts.core.annex_audit import (  # noqa: E402
    KINDS, absent_annexes, document_body, document_seq, repair_document, stored_documents,
)
from scripts.core.annex_box_table import HELD, RESTORED, TableRestore, restore_broken_table  # noqa: E402
from scripts.core.annex_restore import apply_restore, restored_rows  # noqa: E402
from scripts.core.lawgokr_annex import assess_record, record_reference_text  # noqa: E402
from scripts.core.lawgokr_stable_id import fetch_record  # noqa: E402
from scripts.core.run_report import start_run_report  # noqa: E402

REQUEST_INTERVAL_SECONDS = 1.2


@dataclass
class DocumentPlan:
    collection: str
    doc_id: str
    title: str
    missing: list = field(default_factory=list)    # [(별표 번호, 파일 이름)]
    restores: list = field(default_factory=list)   # [(저장된 대표 행, TableRestore)]
    held: list = field(default_factory=list)       # [(별표 번호, 사유)]
    warnings: list = field(default_factory=list)   # 응답 모양 경고(C)의 사유 코드. 번호 불일치·오류가 아니다
    record: Optional[dict] = None
    document: object = None
    error: str = ""
    body: str = ""     # 저장 본문(자료 별지 판정)

    @property
    def empty(self) -> bool:
        return not (self.missing or self.restores or self.held or self.error)


def amount_rows(blocks: list) -> int:
    """표에서 숫자만 있는 칸이 둘 이상인 행 수(과태료 1·2·3차 금액 행을 세는 어림값)."""
    count = 0
    for block in blocks or []:
        if block.get("kind") != "table":
            continue
        rows: dict = {}
        for cell in block.get("cells") or []:
            text = str(cell.get("text") or "").replace(",", "").strip()
            rows[cell["row"]] = rows.get(cell["row"], 0) + text.isdigit()
        count += sum(1 for numbers in rows.values() if numbers >= 2)
    return count


def plan_document(collection, kind, document, record: Optional[dict], only: str) -> DocumentPlan:
    plan = DocumentPlan(kind.collection, str(document.doc_id), document.template.get("title", ""),
                        record=record, document=document)
    if record is None:
        plan.error = "상세 API 조회 실패"
        return plan
    plan.body = document_body(collection, kind, document.doc_id)
    assessment = assess_record(kind.collection, record, body=plan.body)
    if assessment.failures:  # 번호가 밀릴 수 있어 넣기·표 복원을 모두 하지 않는다(fix:annex-reextract 와 같은 규칙)
        plan.error = "; ".join(assessment.failures)
        return plan
    plan.warnings = [finding.reason for finding in assessment.warnings]
    annexes = kind.annexes(record, plan.body)
    stored = document.annex_numbers
    if only in ("all", "missing"):
        plan.missing = [(a.article_number, a.file_name) for a in absent_annexes(annexes, stored)]
    if only in ("all", "tables") and stored:
        layouts = {a.article_number: a.layout for a in annexes}
        reference = record_reference_text(record)
        rows = collection.find({"doc_id": document.doc_id, "metadata.is_active": True, "metadata.is_annex": True,
                                "metadata.search_only": {"$ne": True}})
        for row in rows:
            number = str(row.get("article_number"))
            result: TableRestore = restore_broken_table(
                row.get("content", ""), row["metadata"].get("document_blocks") or [],
                layouts.get(number, ""), reference)
            if result.status == RESTORED:
                plan.restores.append((row, result))
            elif result.status == HELD:
                plan.held.append((number, result.reason))
        plan.restores.sort(key=lambda pair: str(pair[0].get("article_number")))
        plan.held.sort()
    return plan


def describe(plan: DocumentPlan) -> list[str]:
    lines = [f"[{plan.collection}] {plan.doc_id} {plan.title}"]
    if plan.error:
        lines.append(f"  ! {plan.error}")
    if plan.missing:
        lines.append(f"  + 넣을 별표 {len(plan.missing)}개: " +
                     ", ".join(f"{number}({name.rsplit('.', 1)[-1].lower()})" for number, name in plan.missing))
    if plan.warnings:
        lines.append(f"  ? 응답 모양 경고(다시 받아도 같음): {', '.join(plan.warnings)}")
    for row, result in plan.restores:
        old_blocks = row["metadata"].get("document_blocks") or []
        parts = len(restored_rows(row, result, plan.collection)) - 1
        lines.append(f"  ~ 표 복원 {row['article_number']} {row.get('article_title', '')}: "
                     f"숫자 2칸 이상인 행 {amount_rows(old_blocks)} → {amount_rows(result.blocks)}, "
                     f"본문 {len(row.get('content', '')):,} → {len(result.content):,}자, 검색 조각 {parts}개")
    for number, reason in plan.held:
        lines.append(f"  ? 복원 보류 {number}: {reason}")
    return lines


def run(db, collections: list, *, only: str = "all", doc_ids: Optional[set] = None, apply: bool = False,
        backup: Optional[str] = None, fetch: Optional[Callable] = None, extract: Optional[Callable] = None,
        interval: float = REQUEST_INTERVAL_SECONDS, out: Callable[[str], None] = print) -> dict:
    """계획을 출력하고, apply 면 반영한다. 건수를 돌려준다."""
    fetch = fetch or fetch_record
    totals = {"documents": 0, "missing_documents": 0, "missing": 0, "restore": 0, "held": 0, "errors": 0, "warnings": 0,
              "filled": 0, "restored": 0, "failed": 0, "warnings": 0}
    backup_file = None
    for name in collections:
        kind = KINDS[name]
        collection = db[name]
        query = {"doc_id": {"$in": sorted(doc_ids)}} if doc_ids else {}
        documents = sorted(stored_documents(collection, query), key=lambda d: str(d.doc_id))
        repo = None
        for document in documents:
            totals["documents"] += 1
            url = (document.template.get("metadata") or {}).get("source_url") or ""
            record = fetch(kind.record_target, document_seq(url, kind) or str(document.doc_id).split("-")[0])
            if interval:
                time.sleep(interval)
            plan = plan_document(collection, kind, document, record, only)
            totals["warnings"] += len(plan.warnings)
            if plan.empty:
                if plan.warnings:
                    out(f"[{plan.collection}] {plan.doc_id} {plan.title}")
                    out(f"  ? 응답 모양 경고(다시 받아도 같음): {', '.join(plan.warnings)}")
                continue
            for line in describe(plan):
                out(line)
            totals["errors"] += bool(plan.error)
            totals["missing_documents"] += bool(plan.missing)
            totals["missing"] += len(plan.missing)
            totals["restore"] += len(plan.restores)
            totals["held"] += len(plan.held)
            if not apply or not (plan.missing or plan.restores):
                continue
            if repo is None:
                from scripts.core.database.unified_repository import UnifiedDocumentRepository
                repo = UnifiedDocumentRepository(db, collection_name=name)
            for row, result in plan.restores:
                if backup_file is None:
                    backup_file = open(backup, "x", encoding="utf-8")
                write_backup(backup_file, collection, name, row)
                try:
                    apply_restore(repo, row, result)
                    totals["restored"] += 1
                except Exception as e:  # noqa: BLE001 - 한 행의 실패가 나머지를 막지 않게
                    totals["failed"] += 1
                    out(f"  ! 표 복원 실패 {row['article_number']}: {type(e).__name__}: {e}")
            if plan.missing:
                outcome = repair_document(repo, kind, plan.document, plan.record, extract=extract, body=plan.body,
                                          attachments=True)
                totals["filled"] += len(outcome.filled)
                totals["failed"] += len(outcome.failures)
                if outcome.rejected:
                    out(f"  ? 넣지 않음(빈 서식인 별지·글 없는 붙임): {', '.join(outcome.rejected)}")
                if outcome.unmatched:
                    out("  ! 번호 불일치: 상세 응답에는 빠진 별표가 없음")
                for reason, detail in outcome.failures:
                    out(f"  ! 채우기 실패: {reason} — {detail}")
                if outcome.sync_error:
                    totals["failed"] += 1
                    out(f"  ! total_articles 맞추기 실패(넣은 별표는 남음): {outcome.sync_error}")
    if backup_file:
        backup_file.close()
    return totals


def write_backup(handle, collection, name: str, parent: dict) -> None:
    """바꾸기 전의 대표 행과 활성 검색 조각을 Extended JSON 한 줄씩 남긴다(벡터 포함)."""
    from bson import json_util
    children = collection.find({"metadata.parent_chunk_id": parent["chunk_id"], "metadata.search_only": True,
                                "metadata.is_active": {"$ne": False}})
    for row in [parent, *children]:
        handle.write(json_util.dumps({"collection": name, "row": row}, ensure_ascii=False) + "\n")
    handle.flush()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="manual.py fix:annex", description=__doc__.split("\n")[0])
    parser.add_argument("--collections", nargs="+", choices=sorted(KINDS), default=["law", "adrule"])
    parser.add_argument("--only", choices=["all", "missing", "tables"], default="all",
                        help="missing: 빠진 별표 넣기, tables: 깨진 표 되살리기")
    parser.add_argument("--doc-id", action="append", default=[], help="이 문서만(여러 번 줄 수 있다)")
    parser.add_argument("--dry-run", action="store_true", help="미리 보기(기본값)")
    parser.add_argument("--apply", action="store_true", help="운영 DB 에 반영")
    parser.add_argument("--backup", help="표를 고치기 전 행을 남길 새 파일 경로(--apply 로 표를 고칠 때 필수)")
    args = parser.parse_args(argv)
    if args.apply and args.dry_run:
        parser.error("--apply 와 --dry-run 은 함께 쓰지 않는다")
    if args.apply and args.only != "missing" and not args.backup:
        parser.error("표를 고치는 --apply 에는 --backup <새 파일> 이 필요하다")
    if args.backup and os.path.exists(args.backup):
        parser.error(f"백업 파일이 이미 있다: {args.backup}")

    from scripts.core.database.mongo_client import get_mongo_db
    start_run_report("annex-backfill")
    totals = run(get_mongo_db(), args.collections, only=args.only, doc_ids=set(args.doc_id) or None,
                 apply=args.apply, backup=args.backup)
    print(f"\n문서 {totals['documents']:,}건 확인 · 빠진 별표 {totals['missing']}개(문서 {totals['missing_documents']}건) · "
          f"표 복원 {totals['restore']}개 · 복원 보류 {totals['held']}개 · 상세 조회·읽기 실패 {totals['errors']}건 · "
          f"응답 모양 경고 {totals['warnings']}건")
    if not args.apply:
        print("미리 보기만 했다. 반영하려면 --apply")
        return 1 if totals["errors"] else 0
    print(f"반영: 별표 채움 {totals['filled']}개 · 표 복원 {totals['restored']}개 · 실패 {totals['failed']}건")
    if totals["filled"] or totals["restored"]:
        # 공개 법률 페이지를 다시 만들라는 신호(일일 실행과 같은 경로). 토큰이 없으면 건너뛴다고 출력한다.
        from scripts.notify.repo_dispatch import dispatch_legaldb_changed
        dispatch_legaldb_changed()
    return 1 if totals["failed"] or totals["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
