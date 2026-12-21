"""벌칙 검수 명령의 판단(리뷰 7차 J1~J7). **DB·파일을 만지지 않는 순수 함수**다 — 내보내기 줄 만들기(`export_rows`)와 받아들이기(`decide`).

방식: `penalty-review-export` 가 그 법의 지금 단위 전부와 목록에만 남은 옛 줄을 파일로 내보내고, 사람이 `결정`(검수·삭제)과 시행일·조건을 적은 그 파일을
`penalty-accept` 가 그대로 받아들인다. 줄의 신원은 (법, 별표 또는 조·항, 해시)이고 행 번호는 보이기용이다."""
from typing import Dict, List, Optional, Tuple

from scripts.core.relations import penalty_reviewed as pr

COLUMNS = ["상태", "단위", "이름", "해시", "글 전체", "시행일", "조건", "결정"]
REVIEWED, UNREVIEWED, STALE = "검수됨", "검수 전", "옛 줄"
ACCEPT, DELETE = "검수", "삭제"


def identity(entry: dict) -> Tuple[str, str]:
    """줄의 신원: 별표 행은 (별표, 해시), 그 밖은 (단위 이름, 해시). 행 번호는 들어가지 않는다(J5)."""
    annex = pr.annex_of(entry.get("unit", ""))
    return (f"annex:{annex}" if annex is not None else entry.get("unit", ""), entry.get("hash", ""))


def effective_renewals(units: List[dict], stored: Dict[Tuple[str, str], dict]) -> set:
    """K3: 시행일 글이 저장된 목록에 없는(새 글) 별표들의 행 신원 접두("annex:<별표>")."""
    out = set()
    names = {unit["unit"] for unit in units}
    for unit in units:
        name = unit["unit"]
        if name.startswith("annex:") and name.endswith(":effective") and identity(unit) not in stored:
            out.add(name[: -len(":effective")])
    for key in stored:      # N6: 목록엔 시행일 글 줄이 있는데 지금 별표엔 시행일 글이 없다
        if key[0].startswith("annex:") and key[0].endswith(":effective") and key[0] not in names:
            out.add(key[0][: -len(":effective")])
    return out


def export_rows(units: List[dict], listed: List[dict]) -> List[dict]:
    """J1: 지금 단위 전부(검수됨·검수 전)와 목록에만 남은 옛 줄. 검수됨·옛 줄은 저장된 시행일·조건을 채운다."""
    stored = {identity(e): e for e in listed}
    rows, used = [], set()
    renew = effective_renewals(units, stored)
    for unit in units:
        key = identity(unit)
        entry = stored.get(key)
        used.add(key)
        # K3: 별표 시행일 글이 새 글이면 그 별표에서 시행일·조건이 적힌 줄은 검수 전으로 본다(같은 파일에서 다시 '검수'로 정해야 한다)
        pending = bool(entry) and key[0] in renew and bool(entry.get("effective") or entry.get("condition"))
        rows.append({"상태": REVIEWED if entry and not pending else UNREVIEWED, "단위": unit["unit"], "이름": unit["label"], "해시": unit["hash"],
                     "글 전체": unit["text"], "시행일": (entry or {}).get("effective") or "", "조건": (entry or {}).get("condition") or "", "결정": ""})
    for entry in listed:
        if identity(entry) not in used:
            rows.append({"상태": STALE, "단위": entry["unit"], "이름": entry.get("label", ""), "해시": entry["hash"], "글 전체": "",
                         "시행일": entry.get("effective") or "", "조건": entry.get("condition") or "", "결정": ""})
    return rows


def decide(units: List[dict], listed: List[dict], rows: List[dict]) -> Tuple[Optional[List[dict]], List[str]]:
    """J2~J6: 사람이 채운 파일의 줄들 → (새 목록 줄들, 오류들). 오류가 하나라도 있으면 새 목록은 None 이고 아무것도 쓰지 않는다."""
    errors: List[str] = []
    now = {identity(u): u for u in units}
    stored = {identity(e): e for e in listed}
    accepts: Dict[Tuple[str, str], dict] = {}
    deletes = set()
    for number, row in enumerate(rows, start=2):
        where = f"{number}번째 줄({row.get('단위')})"
        status, decision = (row.get("상태") or "").strip(), (row.get("결정") or "").strip()
        effective, condition = (row.get("시행일") or "").strip(), (row.get("조건") or "").strip()
        key = identity({"unit": row.get("단위", ""), "hash": (row.get("해시") or "").strip()})
        if status not in (REVIEWED, UNREVIEWED, STALE):
            errors.append(f"{where}: 상태가 {status!r} 입니다")
            continue
        if decision not in ("", ACCEPT, DELETE):
            errors.append(f"{where}: 결정은 '검수' 또는 '삭제'(옛 줄만)만 됩니다: {decision!r}")
            continue
        if effective and not pr.valid_date(effective):
            errors.append(f"{where}: 시행일은 YYYY-MM-DD(달력에 있는 날)만 됩니다: {effective!r}")
            continue
        if (effective or condition) and pr.annex_of(row.get("단위", "")) is None:
            errors.append(f"{where}: 시행일·조건은 별표 행에만 쓸 수 있습니다")
            continue
        if not decision:
            current = stored.get(key) or {}
            if (current.get("effective") or "") != effective or (current.get("condition") or "") != condition:   # 검수 전·옛 줄에 적은 값도 조용히 버리지 않는다
                errors.append(f"{where}: 시행일·조건을 적거나 바꾸려면 결정에 '검수'를 적어야 합니다")
            continue
        if decision == DELETE:
            if status != STALE or key not in stored or key in now:
                errors.append(f"{where}: '삭제'는 목록에만 남은 옛 줄에만 쓸 수 있습니다")
            else:
                deletes.add(key)
            continue
        # 검수
        if status == STALE:
            errors.append(f"{where}: 옛 줄은 검수할 수 없습니다(삭제만 됩니다)")
            continue
        if key not in now:
            errors.append(f"{where}: 해시가 지금 글에 없습니다 — 내보낸 뒤 글이 바뀌었으니 다시 내보내세요")
            continue
        if row.get("글 전체") is not None and pr.text_hash(row.get("글 전체")) != key[1]:
            errors.append(f"{where}: 파일의 해시와 글이 서로 맞지 않습니다")
            continue
        previous = accepts.get(key)
        wanted = {"effective": effective or None, "condition": condition or None}
        if previous and previous != wanted:
            errors.append(f"{where}: 같은 글의 다른 줄과 시행일·조건이 다릅니다")
            continue
        accepts[key] = wanted
    if errors:
        return None, errors
    # K3: 별표 시행일 글을 새 글로 검수하면 그 별표에서 시행일·조건이 적힌 모든 줄이 같은 파일에서 '검수'로 다시 정해져야 한다
    renewed = {k[0][: -len(":effective")] for k in accepts if k not in stored and k[0].startswith("annex:") and k[0].endswith(":effective")}
    names_now = {u["unit"] for u in units}
    for key in stored:      # N6: 지금 별표에 시행일 글이 없는데 목록에 그 줄이 남아 있으면 같은 흐름으로 다룬다
        if key[0].startswith("annex:") and key[0].endswith(":effective") and key[0] not in names_now:
            renewed.add(key[0][: -len(":effective")])
            if key not in deletes:
                errors.append(f"{key[0]}: 지금 별표에 시행일 글이 없으니 옛 줄을 '삭제'로 정해야 합니다")
    for entry in listed:
        key = identity(entry)
        if key[0] not in renewed or not (entry.get("effective") or entry.get("condition")) or key in deletes:
            continue
        if key not in accepts:
            errors.append(f"{entry['unit']}({entry.get('effective')}·{entry.get('condition')}): 시행일 글이 새 글이라 같은 파일에서 '검수'"
                          + ("(또는 옛 줄이면 '삭제')" if key not in now else "") + "로 다시 정해야 합니다")
    if errors:
        return None, errors
    # J4: 시행일·조건이 적힌 옛 줄은 같은 별표의 검수 전 줄을 새로 검수하기 전에 '삭제'로 정해져야 한다(파일에 그 줄이 빠져 있어도 같다)
    annexes_gaining = {k[0] for k in accepts if k not in stored and k[0].startswith("annex:")}
    for entry in listed:
        key = identity(entry)
        if key in now or key in deletes or not (entry.get("effective") or entry.get("condition")):
            continue
        if key[0] in annexes_gaining:
            errors.append(f"시행일·조건이 적힌 옛 줄 {entry['unit']}({entry.get('effective')}·{entry.get('condition')})를 '삭제'로 정하기 전에는 "
                          f"{key[0].replace('annex:', '')} 의 검수를 받아들일 수 없습니다")
    if errors:
        return None, errors
    # 새 목록: 삭제를 빼고, 지금 글과 맞는 줄은 지금 번호·이름으로 새로 적고(시행일·조건 유지), 새로 검수한 줄은 뒤에 더한다
    out: List[dict] = []
    done = set()
    for entry in listed:
        key = identity(entry)
        if key in deletes:
            continue
        if key in now:
            refreshed = {"unit": now[key]["unit"], "label": now[key]["label"], "hash": key[1]}
            for field in ("effective", "condition"):
                value = accepts[key][field] if key in accepts else entry.get(field)
                if value:
                    refreshed[field] = value
            out.append(refreshed)
            done.add(key)
        else:
            out.append(dict(entry))
    for key, wanted in accepts.items():
        if key in done:
            continue
        added = {"unit": now[key]["unit"], "label": now[key]["label"], "hash": key[1]}
        for field, value in wanted.items():
            if value:
                added[field] = value
        out.append(added)
    return out, []
