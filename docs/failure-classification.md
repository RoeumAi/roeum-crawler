# 읽지 못한 응답의 분류 표

수집·정비 도구(별표·연혁·메타 칸·행정규칙 첨부)가 상세·목록 응답에서 읽지 못한 것을 가르는 표 하나다. 코드의 정본은
`scripts/core/failure_class.py` 의 `REASONS` 이고, 판정 지점은 사유 코드만 넘겨 `outcome()` 결과를 받는다.
이 표와 `REASONS` 가 같은지는 `tests/test_failure_class.py` 가 본다.

| 분류 | 뜻 | 결과(`outcome`) |
|------|----|----|
| A | 다시 받으면 고쳐질 수 있다(네트워크·일부 응답 누락) | `fail` — 문서·시행본 실패로 남겨 다음 실행이 다시 받는다 |
| B | 정상으로 없다(빈 값·삭제 자리·추출 안 하는 형식·개정 이력 없음) | `skip` — 건수만 센다 |
| C | 다시 받아도 안 고쳐지는 원자료 모양 | `warn` — 경고·건수만 남기고 진행한다(매일 재수집 방지) |

빈 값은 한 함수(`is_empty`)가 가른다: `None`·`""`(공백만)·`{}`·`[]` 모두 빈 값, `0`·`False` 는 값이다.

## 사유 코드

| 사유 코드 | 분류 | 설명 |
|-----------|------|------|
| `fetch_failed` | A | 상세·목록 조회 실패 |
| `unit_unreadable` | A | `별표단위`·조문·항·호·목 원소가 객체가 아님(응답 일부 누락) |
| `annex_block_unreadable` | A | `별표` 칸이 객체가 아님 |
| `annex_link_unreadable` | A | 저장 대상 별표의 파일 링크 값이 글자가 아님 |
| `history_row_unreadable` | A | 연혁 목록 행에서 시행일·일련번호를 못 읽음 |
| `law_id_unresolved` | A | 이름으로 법령ID를 정하지 못함 |
| `attachment_body_missing` | A | 본문이 첨부에 있는데 첨부 칸을 못 읽어 본문을 만들 수 없음 |
| `empty_value` | B | None·""·{}·[] 빈 값 |
| `deleted_slot` | B | 파일·본문 없는 삭제 자리 별표 |
| `unsupported_format` | B | 추출하지 않는 형식의 첨부 |
| `no_history` | B | 개정 이력이 없는 법령(연혁 목록에 이 법령 행 0) |
| `no_body` | C | 상세 응답에 본체 키(`법령`·`AdmRulService`)가 없음 |
| `meta_shape` | C | 메타 칸(부칙·연락부서·제개정이유·기본정보 등)의 알 수 없는 모양 |
| `meta_exception` | C | 메타 칸 해석 중 예외 |
| `attachment_field_shape` | C | 행정규칙 `첨부파일` 칸이 객체가 아님 |
| `no_source` | C | 삭제 표시도 없는데 파일·본문이 없는 별표 |
| `attachment_mismatch` | C | 첨부 링크 수와 이름 수가 다름 |

## 규칙

- 별표 링크 값 검사 대상은 실제 저장 대상 선택(`annex_units.select_units`)의 결과에서 파생한다: 별표, 본문이 넘긴 자료 별지,
  행정규칙이면 붙임·별첨. 법령의 붙임·별첨과 빈 서식은 검사하지 않는다. 서식 목록(`forms`)은 `form_list_units` 가 정한다.
- `별표단위` 원소를 하나라도 못 읽으면(A) 그 문서의 별표 행은 하나도 쓰지 않고 실패로 남긴다. 읽은 것만 저장하면 같은 번호
  별표의 -2·-3 접미가 밀려 다른 별표 내용이 그 번호로 저장된다(별표 대조·채우기·`fix:annex`·`fix:annex-reextract` 도 같다).
- 행정규칙 `첨부파일` 칸이 객체가 아니면 별표 단위 유무와 관계없이 `attachment_field_shape`(C)로 보고한다. 본문을 첨부에서 읽어야 하는
  문서(그림 본문·첨부 안내 문구)는 첨부 목록을 읽을 수 없으므로 문서 실패다(`attachment_body_missing`, A) — 화면 글만 성공으로 저장하지 않는다.
- 연혁 백필에서 이 법령 행이 0건이면 `no_history`(B)로 건수만 세고 `--apply` 를 막지 않는다.
