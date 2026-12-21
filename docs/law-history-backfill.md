# 법령 과거 시행본 → `law` 옛 판본 행 (crawler#69 1단계)

행위시법(과거 시점에 시행된 조문)을 우리 DB 에서 바로 읽게 하려고, 핵심 법령 18건의 과거 시행본을 기존 `law` 컬렉션에 **옛 판본 행**으로 채운다.
새 컬렉션은 만들지 않는다(11-30 결정). chat_generation 의 시점 검색·`legal_source_recall` 이 `law` 옛 판본 행을 이미 읽는다.
도구: `python3 manual.py import:law-history`(기본 미리 보기). 법제처 공식 Open API(`eflaw` 목록·상세)만 쓴다. 화면 수집·다른 출처는 쓰지 않는다.

## 범위

- 법령 18건: 근로기준법·최저임금법·근로자퇴직급여 보장법·남녀고용평등과 일·가정 양립 지원에 관한 법률·고용보험법·산업안전보건법의 법률·시행령·시행규칙.
- 시행일 2015-01-01 이후 시행된 **연혁**(`eflaw nw=1`) 시행본. 현행·시행 예정은 일일 수집이 맡는다(이 도구는 건드리지 않는다).
- 법령 이름은 현행 법령 이름과 정확히 같아야 하고(띄어쓰기·가운뎃점 차이는 무시), 법령ID 가 하나로 정해질 때만 대상이 된다. 목록은 `LID={법령ID}&nw=1` 로 받는다.

## 행 규칙

일일 수집이 저장하는 조 단위 행과 같은 칸을 쓰고, 옛 판본임을 나타내는 칸만 다르다.

| 칸 | 값 |
|---|---|
| `doc_id` | `<MST>-<시행일 YYYYMMDD>` (`version_doc_id` 규칙). **같은 MST 에 시행일이 여러 개**(조항별 분할 시행)여도 시행일마다 다른 시행본이라 키가 겹치지 않는다. 일일 수집이 쓰는 `<MST>`·`<MST>-<시행일>` 과도 겹치지 않는다(겹치면 아래 "겹침") |
| `chunk_id` | `law:<doc_id>:article:<조번호>` (별표는 `별표N`). 조번호는 `5`, 가지 조는 `5.2` — 일일 수집과 같다 |
| `metadata.law_id` | 법령ID(안정 ID). `(law_id, article_number, effective)` 가 AI 시점 조회 키이므로 같은 키가 둘이 되지 않게 한다 |
| `metadata.effective` | 시행일(`YYYY-MM-DD`) |
| `metadata.is_active` | **false** (현행 판정·신구 대비·공개 내보내기가 켜진 행만 읽는다) |
| `metadata.is_upcoming` | false |
| `metadata.history` | true (옛 판본 표시, 임베딩 대상 고르기에 쓸 수 있다) |
| `content_hash`·`source_version_id` | 본문으로 계산해 반드시 채운다 |
| `metadata.updated_at` | 넣은 시각(`datetime.now().isoformat()`, 일일 수집의 `updated_at` 과 같은 형식). `created_at` 은 날짜 |
| `metadata.source_url` | `https://www.law.go.kr/LSW/lsInfoP.do?lsiSeq=<MST>&efYd=<시행일>` — 일일 수집이 쓰는 주소 모양과 같다 |
| 출처 칸 | `source_type`·`source_id`(`lawgokr-eflaw-history`)·`source_name`·`acquisition_method`(openapi)·`acquisition_query`·`license_note`·`acquired_at` (`scripts/core/provenance.py`) |
| 그 밖 | `law_id`·`dept_name`·`dept_code`·`article_index`·`total_articles`·`promulgation_date/number`·`revision_kind` |
| 대표 행(첫 행) | 일일 수집과 같은 문서 단위 정보: 부칙(`addenda`)·제개정이유·약칭·조문 시행일(`article_effective_dates`)·삭제 조 목록(`law_meta.py`). 행위시법의 적용례·경과조치를 보려면 부칙이 필요하다. `--skip-doc-meta` 로 뺄 수 있다 |
| 안 쓰는 칸 | `embedding`·`embedding_hash`·`is_searchable` — 임베딩 작업이 채운다(아래) |

본문은 응답의 조문(조·항·호·목)을 일일 수집과 같은 모양(제목 줄 다음에 항·호·목을 한 줄씩)으로 편다. 제목이 있는 '조문'만 행이 된다
(장·절 제목, 제목 없는 삭제 조는 일일 수집과 같이 행이 없다). 별표는 **응답의 `별표내용` 글만** 쓴다(PDF 추출 없음). 글이 없는 별표(파일만 있음)는
넣지 않고 센다. 별표 행은 검색 조각으로 쪼개지 않는다.

### 시행본을 고르는 규칙

- 같은 (법령ID, 시행일)에 공포본이 둘 이상이면(예: 같은 날 시행되는 개정 둘) **나중에 공포된 것 하나만** 쓴다. 먼저 공포된 것은 그 시행일에 이미 다음 개정으로 덮여 시행된 적이 없다. 미리 보기에 "같은 시행일 먼저 공포본 제외"로 센다.
- 같은 MST 가 시행일을 나눠 갖는 경우는 시행일마다 한 시행본(`MST+시행일`)이다. 응답은 그 시행일의 조문 스냅숏이다.

### 판본 사슬(`version`·`previous_version_id`)

기존 행의 사슬은 **조문 행마다** `metadata.version`(정수)·`previous_version_id`(앞 행의 `_id`)다. 이 도구는 현행·보관 행은 바꾸지 않고, 저장된 **연혁 행**은 새 판본이 앞에 붙을 때 사슬 칸 3개(`version`·`current_version`·`previous_version_id`)만 다시 매긴다(본문·해시·`updated_at`·`effective_to`·`superseded_by` 불변). 같은 법령ID의 저장 연혁 행 전체와 새 행을 `scripts/core/law_history_chain.py` 한 함수로 다시 세우므로 몇 번 돌려도 같고 끊긴 사슬은 다음 실행이 고친다. 저장된 판본 **사이에 끼우는** 새 판본은 앞 판본의 종료일(`effective_to`)·다음 판본(`superseded_by`)까지 고쳐야 해서 실패로 멈춘다. 연혁 판본끼리 사이에 끼는 경우는 I5, 이번에 실제로 넣을 시행본 D 가 저장된 연혁 시행본 P 의 적용 기간 안(`P.effective < D.effective <= P.effective_to`)에 끼면 I7 이 잡는다(마지막 연혁 판본과 현행·겹친 판본 사이에 끼는 경우 포함, P 의 `effective_to` 가 비어 있으면 끝 없는 기간으로 본다). 순서·이웃·`superseded_by` 는 보지 않는다. 이미 DB 에 있는 판본(매일 수집이 넣은 겹침 등)은 I5·I7 의 "새 판본"이 아니다. 앞 붙이기와 이어 하기(앞 판본의 종료일이 새 판본 시행일 전날)는 통과한다. 이 도구는 저장 행의 `effective_to`·`superseded_by` 를 고치지 않고 차단만 한다. 미리 보기는 사슬 검사(I1~I7) 위반이 있으면 `--apply` 를 막는다.

- 한 법령의 시행본을 시행일 순으로 세우고, 같은 조번호의 앞 시행본 행 `_id` 를 `previous_version_id` 로 잇는다. 가장 오래된 행은 `None`, `version` 은 1부터다(`current_version` 도 같은 값).
  조문이 없다가 다시 생긴 경우는 가장 최근에 있던 행에 잇는다.
- 가장 오래된 **기존(현행 쪽) 행의 `previous_version_id` 는 채우지 않는다.** 기존 행을 고치지 않는 것이 이 작업의 안전 조건이고, 읽는 쪽이 실제로 쓰는 연결 키는 `(law_id, article_number, effective)` 이다
  (`previous_version_id` 는 읽는 코드가 없고 기존 행에서도 대부분 비어 있다). 그래서 `version` 번호는 이 법령의 옛 판본 안에서만 순서 의미를 가지며, 시간 순서는 항상 `effective` 로 판단한다.
- 이미 저장된 시행본보다 **앞선 새 시행본**(예: 기준일 시행본이 뒤늦게 앞에 붙는 경우)은 저장 연혁 행의 사슬 칸 3개만 다시 매겨 붙인다(위 설명). 멈추는 것은 저장된 판본 **사이·뒤에 끼는** 새 시행본이다(I5·I7, 기존 행 불변). 해결은 별도 지시(저장 행 종료일·다음 판본 정리)로 한다.
- 대신 시행본 단위 연결을 옛 행에 남긴다: `effective_to`(다음 시행본 시행일 전날), `superseded_by`(다음 시행본 doc_id). 가장 최근 옛 판본은 DB 에 이미 있는 그 뒤 시행본(같은 법령ID 의 가장 이른 이후 `effective`)을 가리킨다.

### 이미 있는 행과 겹칠 때

- 같은 `doc_id` 의 행이 이미 있으면(다시 실행·중간에 끊긴 경우) **빠진 행만** 채우고, 있는 행은 같은 `_id` 를 쓴다. 삭제·덮어쓰기는 하지 않는다.
- 같은 `source_url` 이나 같은 (`law_id`, `effective`) 가 **다른 doc_id** 로 이미 있으면 그 시행본은 건너뛰고 "겹침"으로 센다(2026-07 이후 일일 수집이 남긴 비활성 옛 버전 등).

## 저장·되돌리기

- 미리 보기(기본): 법제처 API 를 읽고 `law` 는 읽기만 한다. 상세 응답은 `--cache-dir` 에 저장해 저장 실행이 같은 응답을 쓰게 할 수 있다(호출 한도는 비공개라 호출 사이에 `--pause` 초를 둔다, 기본 1초).
- `--apply` 는 `--backup <새 파일>` 이 없으면 시작하지 않는다. 백업 파일에는 넣을 행의 `_id` 를 **넣기 전에** 한 줄씩 남긴다. 사슬을 고친 저장 행은 고치기 직전에 `{"relink": true, "_id", "before", "after"}` 줄(사슬 3칸의 이전·새 값)을 남긴다. 쓰기 순서는 새 행 넣기 → DB 를 다시 읽어 이전 값 조건부로 사슬 고치기이고, 넣기가 실패한 법령은 사슬을 고치지 않는다(다시 실행하면 이어서 한다). 그사이 값이 바뀐 행은 경합으로 세고 종료 코드 1. 되돌리기는 `python3 manual.py import:law-history --undo <백업>`(미리 보기) → `--undo <백업> --apply`: ① relink 줄을 역순으로 `before` 로(지금 값이 `after` 일 때만) ② 넣은 행 삭제(`_id`·같은 `history_run_id`·`history=true` 일 때만). 지우기는 별도 승인 뒤에 한다.
- 계획 단계에서 조회 실패가 하나라도 있으면 저장하지 않는다. 저장 중 실패한 시행본은 실패로 보고하고, 다시 실행하면 빠진 행만 채운다.
- 인덱스는 만들지 않는다.

## 서버·AI 영향(코드로 확인, 수정 안 함)

옛 행이 `is_active=false` 이므로 켜진 행만 읽는 경로는 영향이 없다.

| 읽는 곳 | 옛 판본 행을 | 영향 |
|---|---|---|
| 내보내기·사이트맵(`LegalDbExportService.filterWithoutCursor`) | `is_active != false` 로 뺌 | 없음 |
| 현행 문서 조회(`findDocumentsByDocId`)·현행 doc_id 찾기(`findCurrentDocIdByTitle`)·`findCollectionByDocId` | 뺌 | 없음 |
| 인용 조회(`getCitationDocumentsByDocId`, `includeArchived=true`) | doc_id 로 읽음 | 좋은 영향 — 옛 판본 doc_id 인용이 열린다 |
| 법률 DB 목록·건수·검색(`LegalCriteria.buildFilterCriteria`, Atlas 검색 `LegalAtlasSearchQueryBuilder`) | `LegalActiveFilter`로 `is_active != false` 만(manage#1110, 운영 반영 — Atlas 검색은 `$search` 뒤 `$match` 후처리) | 없음 |
| 신구 대비(`update_summary`, `upcoming_diff_sync`)·현행 재계산(`refresh_current_status_flow`) | 활성 행만 읽음 | 없음. `doc_id` 가 `<MST>-<시행일>` 이라 승격이 옛 판본을 켜지 않는다 |
| chat_generation 기본 벡터 검색 | `is_active != false`·`is_searchable=true` 만 | 기본 검색 결과는 그대로 |
| `legal_source_recall` 시점 조회(`law_dates`) | `(law_id, article_number, effective)` 로 읽음 | 이 키로 옛 판본 행이 바로 쓰인다 |
| `fetch_newest_in_force`(search_agent) | `effective ≤ today` 로 `is_active` 와 무관하게 읽은 뒤 최신 1건 | 읽는 행이 늘어난다(결과는 그대로, 최신 시행본이 고른다). 인덱스가 `effective` 단일뿐이라 읽는 양이 늘어난다 — AI 영역 확인 요청 |

## 임베딩(첫 임베딩 1회, AI 영역 — 요청 재료)

- 옛 행은 임베딩 없이 들어간다(`embedding`·`embedding_hash` 없음, `is_searchable` 없음). 임베딩 대상 목록·`is_searchable` 분류·검색 대상은 AI 영역이라 이 도구는 정하지 않는다.
- 대상 고르는 조건 후보: `{"metadata.history": true, "embedding": {"$exists": false}}`. 행 수·크기는 미리 보기 요약(법령별 행 수, 벡터 포함 크기)을 쓴다.
- 방법 후보: (1) 맥미니에서 일괄 1회, (2) 야간 `mongo_embed_refresh` 에 "벡터 없는 옛 판본 행" 규칙을 추가.
- 확인이 필요한 것: `mongo_embed_refresh` 가 `is_active=false` 행을 건너뛰는지, 시점(옛 판본) 검색이 `is_searchable=true` 를 요구하는지.
- Atlas 용량: 지금 약 9.8/15GB. 미리 보기가 법령별 행 수·문서 크기·벡터 포함 크기를 낸다(행당 임베딩 1024칸 ≈ 13KB, 인덱스·Atlas 벡터 검색 인덱스는 제외한 값).
