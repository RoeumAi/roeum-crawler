# 읽지 못한 응답의 분류 표

수집·정비 도구(별표·연혁·메타 칸·행정규칙 첨부)가 상세·목록 응답에서 읽지 못한 것을 가르는 표다. 판정은 **두 단계**이고 둘 다 코드가
정본이다(`scripts/core/failure_class.py`). 이 문서와 코드가 같은지는 `tests/test_failure_class.py` 가 본다.

1. **사유 코드 → 분류**(`REASONS`): 응답의 모양이 정한다. **같은 응답 모양은 어느 호출처에서도 같은 사유 코드다.**
2. **분류 × 호출처 → 동작**(`SITES`): 호출처는 판정하지 않고 사유 코드만 넘겨 동작을 받는다(`behavior(site, reason)`).

| 분류 | 뜻 | 원칙 |
|------|----|----|
| A | 다시 받으면 고쳐질 수 있다(네트워크·일부 응답 누락) | 저장하지 않거나 실패로 표시해 다음 실행이 다시 받는다. 정비 도구는 `--apply` 를 막거나 종료코드 1 |
| B | 정상으로 없다(빈 값·삭제 자리·추출 안 하는 형식·개정 이력 없음) | 건수만 센다 |
| C | 다시 받아도 안 고쳐지는 원자료 모양 | 읽은 것은 저장하고 경고 건수만 남긴다(매일 재수집 방지) |

빈 값은 한 함수(`is_empty`)가 가른다: `None`·`""`(공백만)·`{}`·`[]` 모두 빈 값, `0`·`False` 는 값이다.

## 호출처 × 분류 → 결과

저장 = 그 문서·행을 저장하나(전부 / 읽은 칸·행만 / 안 함). 재시도 = 다음 실행·다음 대조가 다시 받는 대상인가. 건수 이름 = 실행 보고·도구
결과에 남는 이름(`<사유 코드>` = 사유 코드가 곧 건수 이름). 차단 = 문서 실패 표시·`--apply` 차단·종료코드.

| 호출처 | 분류 | 저장 | 재시도 | 건수 이름 | 차단 |
|---|---|---|---|---|---|
| 일일 스크레이퍼(법령) (`daily_law`) | A | 읽은 칸·행만 | 예 | failed | 문서 실패 표시 |
| 일일 스크레이퍼(법령) (`daily_law`) | B | 전부 | 아니오 | <사유 코드> | - |
| 일일 스크레이퍼(법령) (`daily_law`) | C | 전부 | 아니오 | <사유 코드> | - |
| 일일 스크레이퍼(행정규칙) (`daily_adrule`) | A | 읽은 칸·행만 | 예 | failed | 문서 실패 표시 |
| 일일 스크레이퍼(행정규칙) (`daily_adrule`) | B | 전부 | 아니오 | <사유 코드> | - |
| 일일 스크레이퍼(행정규칙) (`daily_adrule`) | C | 전부 | 아니오 | <사유 코드> | - |
| `collect_annex_articles`(일일 두 스크레이퍼 공용) (`collect_annex_articles`) | A | 읽은 칸·행만 | 예 | failed | 문서 실패 표시 |
| `collect_annex_articles`(일일 두 스크레이퍼 공용) (`collect_annex_articles`) | B | 전부 | 아니오 | <사유 코드> | - |
| `collect_annex_articles`(일일 두 스크레이퍼 공용) (`collect_annex_articles`) | C | 전부 | 아니오 | <사유 코드> | - |
| `repair_document`(일일 별표 대조 채우기·`fix:annex` 넣기) (`repair_document`) | A | 안 함 | 예 | failed | 문서 실패 표시 |
| `repair_document`(일일 별표 대조 채우기·`fix:annex` 넣기) (`repair_document`) | B | 전부 | 아니오 | - | - |
| `repair_document`(일일 별표 대조 채우기·`fix:annex` 넣기) (`repair_document`) | C | 전부 | 아니오 | <사유 코드> | - |
| `annex_backfill`(`fix:annex`) (`annex_backfill`) | A | 안 함 | 예 | errors | 종료코드 1 |
| `annex_backfill`(`fix:annex`) (`annex_backfill`) | B | 전부 | 아니오 | - | - |
| `annex_backfill`(`fix:annex`) (`annex_backfill`) | C | 전부 | 아니오 | warnings | - |
| `annex_reextract`(`fix:annex-reextract`) (`annex_reextract`) | A | 안 함 | 예 | errors | 종료코드 1 |
| `annex_reextract`(`fix:annex-reextract`) (`annex_reextract`) | B | 전부 | 아니오 | - | - |
| `annex_reextract`(`fix:annex-reextract`) (`annex_reextract`) | C | 전부 | 아니오 | warnings | - |
| `annex_audit` 대조 탐지 (`annex_audit`) | A | 안 함 | 예 | failed | 문서 실패 표시 |
| `annex_audit` 대조 탐지 (`annex_audit`) | B | 전부 | 아니오 | - | - |
| `annex_audit` 대조 탐지 (`annex_audit`) | C | 전부 | 아니오 | <사유 코드> | - |
| 연혁 `build_rows`·`plan_law`·`version_unreadable`(`import:law-history`) (`history`) | A | 안 함 | 예 | failed | `--apply` 차단·종료코드 1 |
| 연혁 `build_rows`·`plan_law`·`version_unreadable`(`import:law-history`) (`history`) | B | 안 함 | 아니오 | no_history | - |
| 연혁 `build_rows`·`plan_law`·`version_unreadable`(`import:law-history`) (`history`) | C | 읽은 칸·행만 | 아니오 | doc_meta_warned | - |
| `law_meta_backfill`(`fix:law-meta`) (`law_meta_backfill`) | A | 안 함 | 예 | parse_failed | 종료코드 1 |
| `law_meta_backfill`(`fix:law-meta`) (`law_meta_backfill`) | B | 전부 | 아니오 | - | - |
| `law_meta_backfill`(`fix:law-meta`) (`law_meta_backfill`) | C | 읽은 칸·행만 | 아니오 | <사유 코드> | - |

- 일일 스크레이퍼의 A: 조문과 읽은 문서 칸은 저장하되 **별표 행은 하나도 쓰지 않고**(못 읽은 원소가 있으면 같은 번호의 -2·-3 접미가 밀린다)
  문서를 실패로 표시한다(`save_incomplete`). 이때 저장하는 행의 `total_articles` 는 **저장된 값보다 낮추지 않는다**(`save_articles(min_total=…)`).
  저장된 별표 행의 `article_index`·개수와 어긋나지 않게 하려는 것이다.
- 연혁(`history`)의 A 는 그 시행본에 넣을 새 행이 있거나 저장 행이 모자랄 때 계획의 실패로 센다(이미 다 저장된 시행본은 경고만). 서식 목록(메타)의 A 도
  같다. 저장 행이 모자라는지는 못 읽은 원소 수(상한)로 견준다.
- 정비 도구(`annex_backfill`·`annex_reextract`·`repair_document`·`annex_audit`)는 C 를 `warnings`(도구 결과)·사유 코드 건수(실행 보고)로 남기고
  **번호 불일치(`unmatched`)로 세지 않는다**: 본체가 없는 응답은 대조할 별표가 없는 것이지 번호가 어긋난 것이 아니다.
- `fix:law-meta` 의 C 는 읽은 칸을 쓴다(해석 예외로 아무것도 못 읽었으면 쓸 칸이 없고, 없어진 칸도 지우지 않는다). A 가 있는 문서는 쓰지 않는다.

## 사유 코드 × 호출처

판정 지점이 어느 호출처에 있는지다(✓ 검사함, – 해당 없음). 분류는 아래 '사유 코드' 표 하나다. 호출처 묶음: **일일** = 일일 두 스크레이퍼 +
`collect_annex_articles`, **별표 도구** = `repair_document`·`annex_backfill`·`annex_reextract`·`annex_audit`, **연혁** = `import:law-history`,
**메타** = `fix:law-meta`.

| 사유 코드 | 일일 | 별표 도구 | 연혁 | 메타 | 비고 |
|---|---|---|---|---|---|
| `fetch_failed` | ✓ | ✓ | ✓ | ✓ | 연혁은 상세에 `법령`이 없는 응답을 `history_version_no_body` 로 본다 |
| `unit_unreadable` | ✓ | ✓ | ✓ | ✓ | `별표단위` 원소(일일·별표 도구·연혁), `조문` 칸·`조문단위`·항·호·목 원소(일일 메타·연혁·메타) |
| `annex_block_unreadable` | ✓ | ✓ | ✓ | ✓ | `annex_findings` 를 부르는 곳 전부 |
| `annex_link_unreadable` | ✓ | ✓ | ✓ | ✓ | 연혁은 별표 파일을 받지 않아 별표 링크는 보지 않고 서식(`forms`) 링크만 본다 |
| `history_row_unreadable` | – | – | ✓ | – | |
| `history_list_empty` | – | – | ✓ | – | 연혁 목록 0건 = 응답 이상 |
| `history_version_no_body` | – | – | ✓ | – | 연혁 시행본 상세에 `법령` 본체 없음. 같은 모양의 `no_body`(C)와 사유 코드를 나눈 근거는 아래 '연혁 시행본 본체 없음' |
| `law_id_unresolved` | – | – | ✓ | – | |
| `attachment_body_missing` | ✓ | – | – | – | 행정규칙 본문이 첨부에 있을 때 |
| `attachment_annex_unreadable` | ✓ | ✓ | – | – | 행정규칙 별표가 첨부로만 올 때(읽을 `별표단위` 없음) |
| `empty_value` | ✓ | ✓ | ✓ | ✓ | `is_empty` |
| `deleted_slot` | ✓ | – | – | – | 건수는 일일만 센다 |
| `unsupported_format` | ✓ | – | – | – | 같음 |
| `no_history` | – | – | ✓ | – | 목록에 이 법령 행은 있으나 넣을 연혁 시행본 0 |
| `no_body` | ✓ | ✓ | – | ✓ | 연혁은 `history_version_no_body`(A)로 나눈다 |
| `meta_shape` | ✓ | – | ✓ | ✓ | 메타 칸(부칙·담당부서·기본정보·제개정이유 등) |
| `meta_exception` | ✓ | – | ✓ | ✓ | `read_document_meta` 가 앞선 판정에 합친다(덮지 않는다) |
| `attachment_field_shape` | ✓ | ✓ | – | – | 행정규칙 별표가 `별표단위`에서 오고 본문도 화면에 있을 때만 C. 첨부가 필요하면 위 두 A 코드 |
| `no_source` | ✓ | – | – | – | 일일만 센다 |
| `attachment_mismatch` | ✓ | – | – | – | 일일만 센다 |

## 사유 코드

| 사유 코드 | 분류 | 설명 |
|-----------|------|------|
| `fetch_failed` | A | 상세·목록 조회 실패 |
| `unit_unreadable` | A | `별표단위`·`조문` 칸·`조문단위`·항·호·목 원소가 객체가 아님(응답 일부 누락) |
| `annex_block_unreadable` | A | `별표` 칸이 객체가 아님 |
| `annex_link_unreadable` | A | 저장 대상 별표의 파일 링크 값이 글자가 아님 |
| `history_row_unreadable` | A | 연혁 목록 행에서 시행일·일련번호를 못 읽음 |
| `history_list_empty` | A | 법령ID를 정했는데 연혁 목록에 이 법령 행이 0건(응답 이상) |
| `history_version_no_body` | A | 연혁 시행본 상세에 본체 키(`법령`)가 없음(저장 안 된 시행본이면 실행 전체 `--apply` 차단, 저장된 시행본은 저장 행으로 사슬을 잇고 경고) |
| `law_id_unresolved` | A | 이름으로 법령ID를 정하지 못함 |
| `attachment_body_missing` | A | 본문이 첨부에 있는데 첨부 칸을 못 읽어 본문을 만들 수 없음 |
| `attachment_annex_unreadable` | A | 별표가 첨부로만 오는 행정규칙(읽을 `별표단위` 없음)의 `첨부파일` 칸이 객체가 아님 |
| `empty_value` | B | None·""·{}·[] 빈 값 |
| `deleted_slot` | B | 파일·본문 없는 삭제 자리 별표 |
| `unsupported_format` | B | 추출하지 않는 형식의 첨부 |
| `no_history` | B | 개정 이력이 없는 법령(연혁 목록에 이 법령 행은 있으나 넣을 연혁 시행본 0) |
| `no_body` | C | 상세 응답에 본체 키(`법령`·`AdmRulService`)가 없음 |
| `meta_shape` | C | 메타 칸(부칙·연락부서·제개정이유·기본정보 등)의 알 수 없는 모양 |
| `meta_exception` | C | 메타 칸 해석 중 예외 |
| `attachment_field_shape` | C | 행정규칙 `첨부파일` 칸이 객체가 아님(별표는 `별표단위`에서 오고 본문도 화면에 있을 때) |
| `no_source` | C | 삭제 표시도 없는데 파일·본문이 없는 별표 |
| `attachment_mismatch` | C | 첨부 링크 수와 이름 수가 다름 |

## 규칙

- **같은 응답 모양 = 같은 사유 코드.** 조문·`별표단위` 원소가 객체가 아니면 어디서든 `unit_unreadable`(A)이고, 행정규칙 `첨부파일` 칸이 객체가 아닐 때는
  그 문서가 첨부를 써야 하면(본문이 첨부에 있거나 별표가 첨부로만 옴) A(`attachment_body_missing`·`attachment_annex_unreadable`), 별표가 `별표단위`에서
  오고 본문이 화면에 있으면 C(`attachment_field_shape`)다. `별표단위` 에서 일부 원소를 못 읽는 것은 첨부가 있어도 A 다.
- 별표 링크 값 검사 대상은 실제 저장 대상 선택(`annex_units.select_units`)의 결과에서 파생한다: 별표, 본문이 넘긴 자료 별지,
  행정규칙이면 붙임·별첨. 법령의 붙임·별첨과 빈 서식은 검사하지 않는다. 서식 목록(`forms`)은 `form_list_units` 가 정한다.
- `별표단위` 원소를 하나라도 못 읽으면(A) 그 문서의 별표 행은 하나도 쓰지 않고 실패로 남긴다. 읽은 것만 저장하면 같은 번호
  별표의 -2·-3 접미가 밀려 다른 별표 내용이 그 번호로 저장된다(별표 대조·채우기·`fix:annex`·`fix:annex-reextract` 도 같다).
- 본문을 첨부에서 읽어야 하는 행정규칙(그림 본문·첨부 안내 문구)의 `첨부파일` 칸을 못 읽으면 문서 실패다 — 화면 글만 성공으로 저장하지 않는다.
- 연혁 백필에서 연혁 목록(`LID`)이 0건이면 `history_list_empty`(A): 법령ID를 정한 법령이므로 최소한 현행 행은 있어야 한다. 목록에 행은 있는데 넣을
  연혁 시행본이 없으면(현행·시행예정뿐, 기준 연도 이전뿐) `no_history`(B)로 건수만 세고 `--apply` 를 막지 않는다.
- 문서 단위 칸(`read_document_meta`)은 `meta_findings` 와 `law_document_meta` 를 **따로** 보호해 부른다. 한쪽 예외가 다른 쪽이 이미 모은 A 판정을 덮지
  않고, 예외는 `meta_exception`(C)로 합쳐진다. 스크레이퍼·연혁·`fix:law-meta` 가 같은 함수를 쓴다.

## 연혁 시행본 본체 없음 (`history_version_no_body`)

같은 응답 모양(`법령` 본체 없음)이라도 일일·별표·메타 도구에서는 그 문서 하나가 빠질 뿐이라 `no_body`(C)다. 연혁에서는 한 시행본만 빠지면
앞 판본의 `superseded_by`·`effective_to` 와 다음 판본의 `previous_version_id` 가 빠진 판본을 건너 이어지고, 이미 저장된 행은 다음 실행에서
고치지 않아 틀린 사슬이 영구히 남는다. 그래서 분류가 아니라 호출처 동작(사슬이 끊기면 `--apply` 차단)이 다르다. 호출처 표가 분류 단위라
C 칸에 "연혁만 차단"을 둘 수 없어, 연혁 전용 사유 코드 `history_version_no_body`(A)로 나눠 연혁 A 동작(저장 안 함·`--apply` 차단·`failed`)을 따른다.
단 그 시행본이 이미 저장돼 있으면 저장 행에서 조번호별 사슬 자리(`_id`·`version`)를 되살려 뒤 시행본 행이 그 저장 행에 이어지게 하므로
사슬이 끊기지 않아 경고만 낸다(같은 응답이 계속 와도 `--apply` 가 영구히 막히지 않는다). 저장 안 된 시행본만 실패다. 계획 실패는 한 법령이라도 있으면 실행 전체를 멈춘다(`run` 의 `aborted`).
