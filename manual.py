#!/usr/bin/env python3
"""수동 실행 도구 모음 — 일일 크롤링(run_daily.sh) 밖에서 사람이 따로 돌리는 작업.

    python3 manual.py                       # 목록
    python3 manual.py <작업> --help         # 작업별 인자
    python3 manual.py <작업> [인자...]      # 실행

안전 규칙
- `기본=쓰기` 작업(인자 없이 돌리면 운영 MongoDB 에 쓰거나 지우는 것)은 `--yes` 를 붙여야 돈다.
  먼저 그 작업의 미리 보기(`--dry-run`, `--no-db` 등)로 확인한다.
- `기본=미리보기` 작업은 작업 자체의 `--apply`/`--execute` 를 줘야 쓴다.
- `조회만` 작업은 DB 에 쓰지 않는다(사이트·DB 를 읽기만).

새 수동 도구를 만들면 TASKS 에 추가하고 docs/manual-tasks.md 에 한 줄 적는다.
"""
import runpy
import sys
from dataclasses import dataclass

READ_ONLY = "조회만"
DRY_RUN_DEFAULT = "기본=미리보기"
WRITES_DEFAULT = "기본=쓰기"


@dataclass(frozen=True)
class Task:
    name: str
    module: str
    group: str
    safety: str
    summary: str
    args: tuple = ()  # 모듈에 앞세워 넘기는 인자(범용 러너의 작업 종류)
    keep_yes: bool = False  # --yes 를 모듈에 그대로 넘긴다(모듈이 --yes 없이는 미리 보기만 하는 작업)


TASKS = [
    # 목록·URL 점검 (사이트만 읽음) — scripts/manual_runners.py 가 종류별 표로 처리한다
    Task("list:adrule", "scripts.manual_runners", "목록·URL 점검", READ_ONLY,
         "행정규칙 목록 URL 을 JSONL 로 뽑는다", ("list", "adrule")),
    Task("list:case", "scripts.manual_runners", "목록·URL 점검", READ_ONLY,
         "판례 목록 URL 을 JSONL 로 뽑는다", ("list", "case")),
    Task("list:judgment", "scripts.manual_runners", "목록·URL 점검", READ_ONLY,
         "주요판정사례 목록 URL 을 JSONL 로 뽑는다", ("list", "judgment")),

    # 문서 하나·지정 목록 다시 수집
    Task("scrape:law", "scripts.manual_runners", "지정 문서 수집", WRITES_DEFAULT,
         "법령 상세 URL 하나를 수집해 저장(--no-db 로 미리 보기)", ("scrape", "law")),
    Task("scrape:adrule", "scripts.manual_runners", "지정 문서 수집", WRITES_DEFAULT,
         "행정규칙 상세 URL 하나를 수집해 저장(--no-db 로 미리 보기)", ("scrape", "adrule")),
    Task("scrape:case", "scripts.manual_runners", "지정 문서 수집", WRITES_DEFAULT,
         "판례 상세 URL 하나를 수집해 저장(--no-db 로 미리 보기)", ("scrape", "case")),
    Task("scrape:judgment", "scripts.manual_runners", "지정 문서 수집", WRITES_DEFAULT,
         "주요판정사례 상세 URL 하나를 수집해 저장(--no-db 로 미리 보기)", ("scrape", "judgment")),
    Task("cherry-pick:law", "scripts.law.runners.run_cherry_pick", "지정 문서 수집", WRITES_DEFAULT,
         "지정 법령(TARGET_LAWS)을 찾아 수집·저장"),

    # 자료 넣기
    Task("scope:review", "scripts.tools.scope_review", "자료 넣기", DRY_RUN_DEFAULT,
         "수집 범위 검토 대기 보관함: list 목록·migrate 규칙 판 이전·admit --ids ID... 고른 문서 저장·reject --ids ID... 넣지 않음, --collection case·nhrck_decision·ppc_decision(--apply 로 저장)"),
    Task("datagokr:sync", "scripts.datagokr.cli", "자료 넣기", DRY_RUN_DEFAULT,
         "산재 판결문·질병판정서·심사결정서(data.go.kr)와 법제처 산재판례 받기(--dataset, --yes 로 저장)", keep_yes=True),
    Task("pdf-ingest", "scripts.pdf_ingest.pdf_to_mongo", "자료 넣기", WRITES_DEFAULT,
         "PDF 디렉터리(--pdf-dir 또는 PDF_DB_DIR)의 판례·행정해석·결정례 PDF 를 파싱해 넣기(--dry-run 로 미리 보기)"),
    Task("pdf-reparse", "scripts.pdf_ingest.reparse", "자료 넣기", DRY_RUN_DEFAULT,
         "PDF 로 넣은 판례·행정해석·결정례를 지금 파서로 다시 파싱(--apply 로 저장)"),
    Task("import:law-history", "scripts.migrations.law_history_backfill", "자료 넣기", DRY_RUN_DEFAULT,
         "핵심 법령 18건의 과거 시행본(행위시법)을 law 옛 판본 행으로 넣기(--apply --backup 으로 저장, 기본 미리 보기)"),
    Task("move:adrule-history", "scripts.migrations.adrule_history_to_adrule", "자료 넣기", DRY_RUN_DEFAULT,
         "고시 연혁(adrule_history)을 adrule 옛 판본 행으로 옮기기(--apply --backup 으로 저장, 기본 미리 보기)"),
    Task("import:adrule-history", "scripts.adrule.history_import", "자료 넣기", DRY_RUN_DEFAULT,
         "행정규칙 과거 버전(산재·임금 연도 고시 등)을 adrule 옛 판본 행으로 넣기(--apply --backup 으로 저장, 기본 계획만)"),

    # 법령 관계 정보(law_relation) — 모두 기본=미리보기, --apply 로만 운영 DB 에 쓴다. 일일 실행 시간(00:00~00:30)을 피한다.
    Task("relation:sync", "scripts.core.relations.cli", "법령 관계 정보", DRY_RUN_DEFAULT,
         "법령 위임·체계도를 법제처 API 로 계산해 law_relation 에 넣기(--kind --owner --scope --recheck --force, --apply 로 저장)", ("sync",)),
    Task("relation:init-indexes", "scripts.core.relations.cli", "법령 관계 정보", DRY_RUN_DEFAULT,
         "law_relation 컬렉션·색인 만들기(1회, --apply 로 생성 — 운영 DB 변경 승인 필요)", ("init-indexes",)),
    Task("relation:prune", "scripts.core.relations.cli", "법령 관계 정보", DRY_RUN_DEFAULT,
         "주인(현행 법령)이 없어진 관계 문서 정리(--apply 로 삭제)", ("prune",)),
    Task("relation:change-candidates", "scripts.core.relations.cli", "법령 관계 정보", READ_ONLY,
         "대법원 전원합의체 판례 변경 표시 후보 목록(CSV, --out 경로, 읽기 전용·저장 없음)", ("change-candidates",)),
    Task("relation:penalty-review-export", "scripts.core.relations.cli", "법령 관계 정보", READ_ONLY,
         "벌칙 검수 파일(CSV) 내보내기: 그 법의 검수 단위 전부와 목록에만 남은 옛 줄(--owner --out, 읽기만)", ("penalty-review-export",)),
    Task("relation:penalty-accept", "scripts.core.relations.cli", "법령 관계 정보", READ_ONLY,
         "사람이 '결정' 칸을 채운 벌칙 검수 파일을 받아 검수 목록(penalty_reviewed.json)을 고침(--owner --file, 목록 파일만 고침·DB 쓰기 없음)", ("penalty-accept",)),
    Task("relation:report", "scripts.core.relations.cli", "법령 관계 정보", READ_ONLY,
         "검수용 CSV: 해석 못 한 위임 대상 목록", ("report",)),

    Task("terms:definitions", "scripts.migrations.law_term_definitions", "법령 용어", READ_ONLY,
         "핵심 법령 현행판 제2조(정의)에서 용어 정의를 뽑아 건수·못 읽은 호·CSV 로 보기(쓰기 없음, --source db|api)"),

    # 데이터 정비(문단·텍스트 정리 — 순서는 docs/manual-tasks.md)
    Task("fix:rescrape-paragraphs", "scripts.migrations.rescrape_paragraphs", "데이터 정비", DRY_RUN_DEFAULT,
         "문단 없이 한 줄로 저장된 재결례·결정례·판례를 원문에서 다시 받아 문단 살리기"),
    Task("fix:split-paragraphs", "scripts.migrations.split_flat_paragraphs", "데이터 정비", DRY_RUN_DEFAULT,
         "원문이 없는 한 줄 본문(CSV 판례 등)을 번호 앞에서 문단으로 나누기(글자 그대로)"),
    Task("fix:law-current-version", "scripts.migrations.law_current_version", "데이터 정비", DRY_RUN_DEFAULT,
         "같은 doc_id 를 쓰는 법령 버전을 나누고 그 때문에 꺼진 현행본을 되살린다"),
    Task("fix:law-subtitle-noise", "scripts.migrations.law_subtitle_noise", "데이터 정비", DRY_RUN_DEFAULT,
         "법령 부제 끝의 수집 잡음(현재시행법령확인·입법예고안)을 떼고 공포일·개정 구분·공포번호를 채우고, 제목·부제에 남은 HTML 엔티티(&#8231; 등) 풀기(--apply --backup 으로 저장)"),
    Task("fix:judgment-decision-date", "scripts.migrations.judgment_decision_date", "데이터 정비", DRY_RUN_DEFAULT,
         "주요판정사례 부제에 본문의 판정일을 싣고 놓친 사건번호를 채운다"),
    Task("fix:case-judgment-date", "scripts.migrations.case_judgment_date", "데이터 정비", DRY_RUN_DEFAULT,
         "판례의 빈 선고일(metadata.effective)을 부제와 법제처 API 가 같을 때만 채우기(--apply --backup 으로 저장)"),
    Task("fix:nlrc-committee", "scripts.migrations.nlrc_committee_swap", "데이터 정비", DRY_RUN_DEFAULT,
         "노동위 결정문의 뒤바뀐 위원회 이름·사건번호 칸 바로잡기(--apply --backup 으로 저장)"),
    Task("fix:adrule-record-meta", "scripts.migrations.adrule_record_meta", "데이터 정비", DRY_RUN_DEFAULT,
         "행정규칙에 고시일·고시번호·소관부처·제개정 구분을 상세 API 로 채우기(--apply 로 저장)"),
    Task("fix:adrule-attachment-body", "scripts.migrations.adrule_attachment_body", "데이터 정비", DRY_RUN_DEFAULT,
         "화면에 표 그림·첨부 안내만 있던 행정규칙을 첨부 원문으로 다시 넣기(--apply 로 저장)"),
    Task("fix:dept-name", "scripts.migrations.fill_dept_name", "데이터 정비", DRY_RUN_DEFAULT,
         "빠진 기관명(metadata.dept_name)을 기존 행과 같은 값으로 채우기 — 헌재·법제처·행정심판·조정·행정규칙·판례·판정사례(--apply 로 저장)"),
    Task("fix:decision-meta", "scripts.migrations.decision_sub_title_meta", "데이터 정비", DRY_RUN_DEFAULT,
         "행정심판 재결·헌재 결정·법제처 해석례의 사건번호·날짜(YYYY-MM-DD)·결과를 부제에서 읽어 metadata 에 채우기(--apply 로 저장)"),
    Task("fix:annex", "scripts.migrations.annex_backfill", "데이터 정비", DRY_RUN_DEFAULT,
         "빠진 법령·행정규칙 별표를 채우고 머리글만 남은 깨진 표를 법령 API 선 그림으로 되살리기(--apply 로 저장)"),
    Task("fix:annex-text", "scripts.migrations.annex_text_cleanup", "데이터 정비", DRY_RUN_DEFAULT,
         "별표 본문의 <br> 흔적 정리(--apply --backup 으로 저장)와 깨진 수식 글자·재검토 필요·못 읽은 쪽 건수 확인"),
    Task("fix:annex-reextract", "scripts.migrations.annex_reextract", "데이터 정비", DRY_RUN_DEFAULT,
         "깨진 기호·못 읽은 쪽이 남은 별표를 원본 PDF 에서 다시 추출(기본 목록만, --extract 미리 보기, --apply --backup 으로 저장)"),
    Task("fix:annex-wrapped", "scripts.migrations.annex_wrapped_cells", "데이터 정비", DRY_RUN_DEFAULT,
         "PDF 추출이 흩어 놓은 별표 칸 안 줄바꿈을 API 선 그림으로 잇기(연혁 판본 포함, --apply --backup 으로 저장)"),
    Task("fix:law-meta", "scripts.migrations.law_meta_backfill", "데이터 정비", DRY_RUN_DEFAULT,
         "법령 대표 행 metadata 에 부칙·제개정이유·약칭·담당부서·조문 시행일·삭제 조문 목록 채우기(--apply 로 저장)"),
    Task("fix:former-titles", "scripts.migrations.law_former_titles_backfill", "데이터 정비", DRY_RUN_DEFAULT,
         "법령 행 metadata 에 제명이 바뀌기 전 옛 이름(former_titles) 채우기(--apply --backup 으로 저장)"),
    Task("fix:text-cleanup", "scripts.migrations.text_cleanup", "데이터 정비", DRY_RUN_DEFAULT,
         "깨진 가운뎃점(？)·HTML 흔적(<br>, &nbsp;)·법령 조문 제목 뒤 공백 정리(--apply 로 저장)"),
]

BY_NAME = {task.name: task for task in TASKS}
PREVIEW_FLAGS = {"--help", "-h", "--dry-run", "--no-db"}


def print_tasks() -> None:
    print(__doc__.split("\n\n")[0])
    group = None
    for task in TASKS:
        if task.group != group:
            group = task.group
            print(f"\n[{group}]")
        print(f"  {task.name:<32} {task.safety:<8} {task.summary}")
    print("\n자세한 설명: docs/manual-tasks.md")


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    if not argv or argv[0] in ("-h", "--help", "list"):
        print_tasks()
        return 0

    task = BY_NAME.get(argv[0])
    if task is None:
        print(f"없는 작업: {argv[0]} (python3 manual.py 로 목록 확인)", file=sys.stderr)
        return 2
    args = argv[1:]

    if task.safety == WRITES_DEFAULT and not PREVIEW_FLAGS.intersection(args):
        if "--yes" not in args:
            print(f"'{task.name}' 은 운영 MongoDB 에 쓰거나 지운다. 미리 보기로 확인한 뒤 --yes 를 붙여 다시 실행한다.",
                  file=sys.stderr)
            return 2
    if not task.keep_yes:
        args = [a for a in args if a != "--yes"]

    sys.argv = [task.module, *task.args, *args]
    runpy.run_module(task.module, run_name="__main__", alter_sys=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
