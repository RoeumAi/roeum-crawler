"""인권위·개인정보위 결정문 '검토 대기' 도구(roeum-work#82) — `python3 -m scripts.core.committee_review`.

판정이 애매한 결정문(인권위 사건명 규칙·'교육' 조건부·고용 맥락 없는 성희롱, 개인정보위 본문 표현만 맞은 건 등)은
저장하지도 버리지도 않고 `lawgokr_scope_checks` 에 verdict='review' 로 보관한다(판례와 같은 이름(in·review·out)). 예은 님이
목록에서 고른다. 이 도구는 세 가지를 한다.

  --list [--target nhrck|ppc]   검토 대기 목록을 md 표로 출력(조회만, DB 읽기)
  --reject ID [ID ...] [--apply] 검토 대기이거나 기록 없는·옛 판 기록 건(빈 응답으로 실패하던 건 포함, 상세를 한 번 조회해 실제
                                있는 문서일 때만)을 제외(manual_verdict='out')로 바꿈. 저장된 문서·이미 판정된 건은 거절한다
  --add ID [ID ...] [--apply]   고른 결정문(예: nhrck_2782 ppc_10899)을 범위 판정 없이 저장하고 사람 결정(manual_verdict='in')으로 남긴다

기본은 미리 보기다. 운영 DB 에는 --apply 를 줄 때만 쓴다(공용 도구 `scripts/tools/scope_review.py`(#105)의 ADAPTERS 에 `NHRCK_ADAPTER`·`PPC_ADAPTER` 가
등록돼 있어 `manual.py scope:review ... --collection nhrck_decision|ppc_decision` 으로도 쓴다).
"""
import argparse
import sys
from typing import Callable, Optional

from scripts.core import committee_scope as scope
from scripts.core import lawgokr_committee as com
from scripts.core.lawgokr_openapi import MANUAL_IN, MANUAL_OUT


def _targets(only: Optional[str]) -> list:
    return [name for name, spec in com.TARGETS.items() if spec.scoped and (only is None or name == only)]


def review_rows(targets: list, store_for: Callable = com.skip_store) -> list:
    rows = []
    for target in targets:
        spec = com.TARGETS[target]
        for rec in store_for(spec.collection).find_by_verdict(scope.RECORD_REVIEW):
            rows.append({"target": target, "doc_id": rec["doc_id"], "title": rec.get("title") or "",
                         "case_number": rec.get("case_number") or "", "decided_at": rec.get("decided_at") or "",
                         "reason": rec.get("reason") or "", "url": rec.get("source_url") or ""})
    return rows


def review_table(rows: list) -> str:
    """검토 대기 md 표(예은 님께 보낼 자료). 당사자 이름 칸은 기록에 없다."""
    lines = ["| 기관 | 일련번호 | 사건·안건번호 | 제목 | 의결일 | 검토 이유 | 공개 링크 |", "|---|---|---|---|---|---|---|"]
    for r in sorted(rows, key=lambda r: (r["target"], r["decided_at"] or "", r["doc_id"])):
        title = str(r["title"] or "(제목 없음)").replace("|", "/")
        lines.append(f"| {r['target']} | {r['doc_id']} | {r['case_number']} | {title} | {r['decided_at']} "
                     f"| {r['reason']} | {('[보기](' + r['url'] + ')') if r['url'] else ''} |")
    return "\n".join(lines)


def split_doc_id(doc_id: str, target: Optional[str] = None):
    """'nhrck_2782' 꼴을 (대상, 번호)로. target 을 주면(어댑터) 접두가 다른 ID 는 거절한다(다른 컬렉션에 저장되는 사고 방지)."""
    found, _, seq = str(doc_id).partition("_")
    if found not in com.TARGETS or not com.TARGETS[found].scoped or not seq.isdigit():
        raise ValueError(f"nhrck_<번호> 또는 ppc_<번호> 꼴이 아님: {doc_id}")
    if target and found != target:
        raise ValueError(f"{doc_id} 는 {target} 컬렉션의 ID 가 아님")
    return found, seq


def reject_docs(doc_ids: list, apply: bool, *, target: Optional[str] = None, store_for: Callable = com.skip_store,
                is_stored: Callable = com.is_stored, get: Optional[Callable] = None) -> dict:
    """검토 대기 건을 제외로 바꾼다(사람 결정 manual_verdict='out', 판 번호를 올려도 유지, 이후 수집은 상세 요청 없이 건너뜀).
    기록이 없거나 옛 판 번호의 자동 기록(빈 응답으로 계속 실패하던 건 포함)은 상세를 한 번 조회해 실제 있는 문서일 때만 받는다.
    저장된 문서·사람 결정이 있는 건·현재 판의 검토 대기가 아닌 기록은 거절한다. 미리 보기면 쓰지 않는다."""
    get = get or com.paced_get
    out = {"rejected": [], "preview": [], "failed": []}
    for doc_id in doc_ids:
        try:
            found, seq = split_doc_id(doc_id, target)
            store = store_for(com.TARGETS[found].collection)
            rec = store.record(doc_id)
            current = rec.get("manual_verdict") or rec.get("verdict")
            current_version = rec.get("fingerprint") == store.fingerprint
            if rec.get("manual_verdict") or (rec and current_version and current != scope.RECORD_REVIEW):
                raise ValueError(f"검토 대기가 아님(현재 판정: {current or '없음'}) — 거절")
            if is_stored(com.TARGETS[found].collection, doc_id):
                raise ValueError("이미 저장된 문서라 제외로 바꾸지 않음 — 거절")
            note = ""
            if not rec or not current_version:
                try:
                    com.fetch_detail(found, seq, get)
                except Exception as exc:  # noqa: BLE001
                    raise ValueError(f"기록이 없고 상세도 확인하지 못함({type(exc).__name__}) — 거절") from exc
                note = ("기록 없음" if not rec else "옛 판 기록") + " — 상세 확인됨"
            if not apply:
                out["preview"].append({"doc_id": doc_id, **({"note": note} if note else {})})
                continue
            store.save_manual(doc_id, MANUAL_OUT)
            out["rejected"].append(doc_id)
        except Exception as exc:  # noqa: BLE001 - 한 건 실패가 나머지를 막지 않게
            out["failed"].append({"doc_id": doc_id, "error": f"{type(exc).__name__}: {exc}"})
    return out


def add_docs(doc_ids: list, apply: bool, *, only: Optional[str] = None, get: Optional[Callable] = None, store_for: Callable = com.skip_store) -> dict:
    """고른 결정문을 판정 없이 저장한다(사람 결정 manual_verdict='in'). 미리 보기면 아무것도 쓰지 않고 제목만 돌려준다."""
    get = get or com.paced_get
    out = {"added": [], "preview": [], "failed": []}
    for doc_id in doc_ids:
        try:
            target, seq = split_doc_id(doc_id, only)
            spec = com.TARGETS[target]
            body = com.fetch_detail(target, seq, get)
            field = com.scoped_fields(target, body)
            decision = com.parse_decision(target, body, seq, field=field, reason=scope.REASON_MANUAL)
            if not decision.sections:
                raise ValueError("No sections parsed")
            if not apply:
                out["preview"].append({"doc_id": doc_id, "title": decision.title, "sections": [n for n, _ in decision.sections]})
                continue
            if not com.save_decision(decision, com.fetch_public_url(target, seq, get), target):
                raise RuntimeError("MongoDB save failed")
            store_for(spec.collection).save_manual(doc_id, MANUAL_IN, reason=scope.REASON_MANUAL,
                                                   **com.review_info(target, field, seq))
            out["added"].append(doc_id)
        except Exception as exc:  # noqa: BLE001 - 한 건 실패가 나머지를 막지 않게
            out["failed"].append({"doc_id": doc_id, "error": f"{type(exc).__name__}: {exc}"})
    return out


def _list_adapter(target: str):
    def run(args) -> int:
        rows = review_rows([target])
        print(f"검토 대기 {len(rows)}건\n")
        print(review_table(rows))
        return 0
    return run


def _admit_adapter(target: str):
    def run(args) -> int:
        result = add_docs(args.ids, args.apply, only=target)
        for key in ("preview", "added", "failed"):
            for item in result[key]:
                print(key, item)
        if not args.apply:
            print("미리 보기입니다. 실제 저장은 --apply")
        return 1 if result["failed"] else 0
    return run


def _reject_adapter(target: str):
    def run(args) -> int:
        result = reject_docs(args.ids, args.apply, target=target)
        for key in ("preview", "rejected", "failed"):
            for item in result[key]:
                print(key, item)
        if not args.apply:
            print("미리 보기입니다. 실제 반영은 --apply")
        return 1 if result["failed"] else 0
    return run


# scope_review.ADAPTERS 에 등록할 어댑터(list·admit·reject, 인자는 argparse Namespace: ids·apply). migrate 는 없다(옛 기록이 없음).
NHRCK_ADAPTER = {"list": _list_adapter("nhrck"), "admit": _admit_adapter("nhrck"), "reject": _reject_adapter("nhrck")}
PPC_ADAPTER = {"list": _list_adapter("ppc"), "admit": _admit_adapter("ppc"), "reject": _reject_adapter("ppc")}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="python3 -m scripts.core.committee_review", description=__doc__.split("\n\n")[0])
    ap.add_argument("--list", action="store_true", help="검토 대기 목록을 md 표로 출력(조회만)")
    ap.add_argument("--target", choices=["nhrck", "ppc"], help="--list 대상 기관")
    ap.add_argument("--add", nargs="+", metavar="ID", help="저장할 결정문(예: nhrck_2782)")
    ap.add_argument("--reject", nargs="+", metavar="ID", help="제외로 바꿀 결정문")
    ap.add_argument("--apply", action="store_true", help="--add·--reject 를 운영 DB 에 실제로 쓴다(없으면 미리 보기)")
    args = ap.parse_args(argv)
    if [bool(args.list), bool(args.add), bool(args.reject)].count(True) != 1:
        ap.error("--list·--add·--reject 중 하나를 고르세요")
    if args.list:
        print(review_table(review_rows(_targets(args.target))))
        return 0
    if args.reject:
        result = reject_docs(args.reject, args.apply)
        keys = ("preview", "rejected", "failed")
    else:
        result = add_docs(args.add, args.apply)
        keys = ("preview", "added", "failed")
    for key in keys:
        for item in result[key]:
            print(key, item)
    print("" if args.apply else "미리 보기입니다. 실제 반영은 --apply")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
