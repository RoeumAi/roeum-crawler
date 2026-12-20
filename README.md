# Roeum Crawler

노동 관련 법령·행정규칙·판례·해석례·위원회 결정문 등 14종을 매일 수집해 MongoDB `original_db`에 저장한다. 저장된 문서는 별도 임베딩 작업을 거쳐 AI 상담 검색(RAG)에 쓰인다.

## Commands

```bash
pip install -r requirements.txt -r requirements-dev.txt
playwright install chromium        # 헤드리스 브라우저 (최초 1회)

python3 crawl.py --list                                   # 스크래퍼 목록
python3 crawl.py --mode update --scraper law adrule      # 증분 수집(DB에 있는 문서는 건너뜀)
python3 crawl.py --pages 1 --concurrent 1 --scraper case # 시험 실행
./run_daily.sh                                            # 일일 실행(수집 → 시행 버전 재계산 → BATCH_RESULT)

# 테스트 — 운영 DB에 닿지 않게 가짜 로컬 주소로
MONGODB_URI=mongodb://127.0.0.1:1/x CRAWLER_ENV=local python -m pytest tests -q
```

⚠️ 크롤러는 **운영** MongoDB `original_db`에 쓴다. 실제 수집 실행은 승인된 경로(일일 예약)로만 한다.

## 스크래퍼

`scripts/core/config.py`의 `SCRAPERS`에 정의(14개): `law` 법령, `adrule` 행정규칙, `case` 판례, `decision` 심의결정례, `interpretation` 해석례, `mediation_case` 조정사건례, `judgment` 주요판정사례, `constitutional_decc` 헌재결정례, `legislation_expc` 법제처해석례, `admin_decc` 행정심판재결례, `nlrc_decision` 노동위원회 결정문, `committee_decision` 산재보험재심사·고용보험심사 결정, `nhrck_decision` 국가인권위원회 결정문(고용 차별·성희롱·직장 내 괴롭힘 건), `ppc_decision` 개인정보보호위원회 결정문(근로자·직원 정보 건). 컬렉션 이름은 키와 같다.

## 구조

```
run_daily.sh (일일 실행, ECS 진입점 docker/entrypoint.sh 가 호출)
  ├─ crawl.py --mode update --result-json …   # 스크래퍼 14개를 스레드로 병렬 실행
  │    └─ scripts/<스크래퍼>/logic/{list_scraper,scraper}.py
  │         └─ scripts/core/database/unified_repository.py → MongoDB original_db
  ├─ scripts/core/flows/refresh_current_status_flow.py   # law/adrule 현재 시행 버전 재계산
  └─ scripts/report/batch_result.py                       # 마지막 줄 BATCH_RESULT + 종료코드
```

- 이미 수집했는지는 전부 DB로 판단한다(`data/`·`logs/`는 쓰기 전용이며 git 에 올리지 않는다). PDF·HWP 본문은 전부 수집 전용 워커 `/api/extract-text`(`DOCUMENT_EXTRACTION_URL`, 미지정 시 기존 `CHAT_GENERATION_URL`)로 추출한다(`scripts/utils/document_extraction.py`). 표는 `document_blocks`의 칸 구조로 Markdown 표를 만든다(`scripts/utils/document_blocks.py`). 크롤러 안에서 OCR·PDF 파싱을 따로 하지 않는다.
- 법령·행정규칙 별표는 본문 HTML에 없어 국가법령 Open API의 별표 원본 파일로 읽어 `article_number="별표N"` 행으로 저장한다(`scripts/core/lawgokr_annex.py`). 행정규칙 PDF 뷰어 문서도 뷰어의 원본 파일을 받아 같은 파서로 읽는다. 행정규칙의 `붙임`·`별첨` 단위(가이드라인·기관 목록 등)도 별표처럼 `별표-붙임N`·`별표-별첨N` 행으로 저장한다(빈 서식 판정 없음). 별표 목록에 없어 일일 별표 대조는 보지 않고 저장 경로와 `fix:annex` 만 넣는다. 파일에 글이 없으면 API `별표내용` 글을 쓰고, 그것도 없으면 온전히 읽은 빈 파일은 그 단위만 경고하고 빼며(저장돼 있던 행은 유지) 다 읽지 못한 파일은 문서 실패로 남겨 다시 받는다. 본문을 첨부 원문으로 읽는 고시는 이 단위의 파일(이름의 붙임·별첨 번호와 제목이 단위와 같은 파일)을 본문에서 뺀다(남는 본문 파일이 없으면 빼지 않는다).
- **별표 누락 대조**(`scripts/core/annex_audit.py`, 설정 `annex_audit`): update 모드는 시행일이 같은 문서를 다시 받지 않으므로, 건너뛴 법령·행정규칙의 별표 번호를 저장 행과 대조해 빠진 별표만 새 행으로 넣는다(조문 행·기존 별표 행의 본문은 건드리지 않고, 문서의 활성 행 `metadata.total_articles` 만 넣은 수에 맞춘다. `total_articles` 를 바꾼 대표 행은 `metadata.updated_at` 도 갱신한다. 해시는 본문이 바뀐 행에만 다시 계산한다). 현행은 별표 목록 API(`licbyl`·`admbyl`, `knd=1`, 하루 약 11번), 시행 예정본은 목록에 없어 상세를 문서당 한 번(약 40번) 본다. 빠졌는지는 번호별 개수로 판정하고 채우기도 같은 기준을 쓴다. 목록에는 있는데 상세 응답에 빠진 별표가 없으면 실패가 아니라 '번호 불일치'로 센다(30문서 상한에 넣지 않는다. 한 번 실행에서 불일치가 10문서 확인되면 그 뒤의 불일치 후보(저장 별표 수가 목록 이상인 현행 문서)는 상세를 부르지 않고 '번호 불일치 상한으로 확인 안 한 문서'로 따로 세며 누락·다음 실행 합계에서 뺀다. 저장 별표 수가 모자란 문서는 계속 확인해 상한이 실제 채우기를 멈추지 않는다). 새 별표의 검색 조각은 비검색으로 넣고 대표 행을 저장한 뒤 켠다. 도중에 실패하면 넣은 행을 꺼서 다음 실행이 다시 채운다. 건너뛴 항목에 맞는 저장 문서가 없으면 목록 API 를 부르지 않는다. 한 번 실행에 수집기당 30문서·20분까지 채우고 나머지는 다음 실행이 채운다. 시간은 목록을 부르기 전·목록 쪽 사이·문서 사이·별표 사이에서 확인하고, 20분·수집 시간 예산(있으면)·일일 실행 시작 후 110분(법령·행정규칙은 수집 예산이 없어 ECS 상한 170분 보호용) 가운데 하나라도 넘기면 새 일을 시작하지 않는다(미룬 건수는 '다음 실행 문서'·'시간 부족으로 미룬 별표'·'시간 부족 미대조'·'시간 부족으로 대조 건너뜀'). 목록의 한 쪽이 실패하면 `annex-list:<부처>:list-page:N` 으로 남기고 받은 행으로 대조를 계속하며, 빠진 것이 확인되지 않은 문서는 대조함·목록에 없음이 아니라 '판단 못 함'으로 센다. 채우는 순서는 날마다 (날짜, doc_id) 해시로 섞어, 계속 실패하는 문서가 뒤 문서를 막지 않는다(DB 에 상태를 남기지 않는다). 저장에만 있는 별표는 지우지 않는다. 일일 요약의 `📎 … 별표` 줄에 대조·누락·채움·실패·번호 불일치·목록에 없음·추출 실패(별표 수)·미판독·표 복원·보류 건수가 보인다. **별표 대조·채우기 실패는 문서 실패(`total_failed`·`failedTargets`)로 세지 않는다.** `📎` 줄, 배치 요약의 별표 건수, 실패 첨부(`<수집기>:annex:doc:<id>` 는 '별표 실패', 목록 조회·대조 자체의 실패 `annex-list…`·`annex-audit` 는 '별표 목록·대조 실패'로 세며 둘 다 '실패 문서'에 넣지 않는다), 결과의 `annex_failed_targets` 에 남고, 대조 자체를 못 하거나 일부를 못 하면(목록 API·쪽 실패, 예외, 시간 부족으로 건너뜀·미대조, 시행 예정본 상세 조회 실패) 일일 요약이 WARN 이 된다. 일일 목록에 없는 타 부처 문서는 대조하지 않으므로 `manual.py fix:annex` 로 본다.
- **법령 문서 단위 정보**(`scripts/core/law_meta.py`): 법령을 새로 저장할 때 이미 받은 상세 응답(`target=law`)에서 부칙(`addenda`)·제개정이유(`revision_reason`)·약칭(`abbreviation`)·담당부서(`contact_departments`)·문서 시행일과 다른 조문 시행일(`article_effective_dates`)·삭제 조 목록(`deleted_articles`: `article_number`·`deleted_on`, 시행 전이면 `effective`)·별지 서식 목록(`forms`: `number`·`title`·`pdf_url`·`hwp_url`, '삭제' 자리는 `deleted`. 파일 본문 추출·임베딩 없음)을 **대표 행**(첫 조문 행, 문서당 하나)의 `metadata` 에 넣는다. 추가 호출·본문·해시 변경은 없다. 읽지 못한 응답은 분류 표(`docs/failure-classification.md`, 코드 `scripts/core/failure_class.py`)가 가른다: `별표단위` 원소·서식 링크처럼 다시 받으면 고쳐질 수 있는 것(A)은 그 문서의 별표 행을 쓰지 않고 문서를 실패로 남기며(`save_incomplete`, 이때 새 행의 `total_articles` 는 저장된 값보다 낮추지 않는다), 메타 칸(부칙·담당부서 등)의 알 수 없는 모양·해석 예외·본체 키 없음(C)은 경고 건수만 남기고 저장을 이어 간다(다시 받아도 같아 매일 재수집되지 않게). 파일·본문이 없는 삭제 별표 자리와 추출하지 않는 형식의 첨부는 실패가 아니라 건수만 센다(일일 요약 '삭제 자리'·'추출 안 하는 형식 첨부'). 이미 저장된 문서는 `manual.py fix:law-meta` 로 한 번 채운다.
- **법령 부제 정리**(`scripts/core/law_subtitle.py`): 화면 부제 끝에 붙는 수집 잡음(`현재시행법령확인`·`입법예고안`)을 떼고 저장한다. 정리한 부제가 `<번호>, YYYY. M. D., <구분>` 모양이면 공포일(`metadata.promulgation_date`, ISO)·개정 구분(`metadata.revision_kind`)·공포번호(`metadata.promulgation_number`, 앞의 0 뗀 숫자)를 모든 행에 싣는다(연혁 행과 같은 칸. 못 읽으면 칸을 넣지 않는다). 수집 비교(`change_detector`)는 저장된 부제의 잡음도 떼고 견주므로 잡음 유무만 다른 판본은 새 버전이 되지 않는다. 이미 저장된 행은 `manual.py fix:law-subtitle-noise` 로 한 번 고친다(잡음이 붙은 판본의 부제 정리 + 부제는 있는데 공포일이 비어 있는 행 전부의 칸 채우기 + 제목·부제에 남은 HTML 엔티티 해제, `--apply --backup <새 파일>`). 노동위 목록 제목은 `scripts/core/entities.decode_entities` 로 `&amp;#8231;` 같은 겹 엔티티까지 풀어 저장한다.
- **신구 대비의 별표 비교**(`update_summary`, `run_daily.sh` 가 수집 뒤에 계산): 켜진 대표 행만 견주고 적는다(검색 조각·비활성 행 제외. 정리 단계에서 그 시행 예정본 검색 조각의 옛 `update_summary` 도 지운다. 승격은 옛 현행본을 끄기 전에 읽고, 새 현행본의 일부러 끈 행(`metadata.is_active=false`)은 켜지 않는다). 별표 행은 저장 글이 달라도 **글자 서명**(공백·표 기호·선 문자를 뺀 글자, 가운뎃점은 하나로 봄)이 같으면 '변경 없음'이다. 두 판본 중 **한쪽만** 표를 선 그림으로 되살린 경우(`metadata.extraction_quality.table_source`)에는 글자 순서를 보지 않고 글자와 그 수를 견주며, 쪽마다 되풀이된 표 머리 줄은 뺀다(깨진 PDF 표는 칸의 글이 줄마다 섞여 순서가 다르다). 그래서 서식이 다른 두 판본 사이에서 글자 위치만 바뀐 개정(두 금액을 맞바꿈)은 알 수 없고, PDF 표에서 글자가 빠져 있던 별표는 '개정'으로 남는다. 조문 행은 저장 글 그대로 견준다. **일일 실행은 저장된 별표 행의 표를 고치지 않는다**(다른 판본도, 다시 저장하는 같은 판도). 이미 저장된 깨진 표는 수동 `fix:annex --only tables --apply --backup` 만 고친다(`scripts/core/annex_restore.py`).
- **`total_articles` 다시 맞춤·호출 간격**: 별표를 넣은 뒤 개수 맞추기가 실패해도 넣은 별표는 채움으로 둔다. 같은 실행의 끝에서 **맞추기가 실패한 문서만** 저장된 대표 행(활성 조문·별표, 검색 조각 제외) 수로 한 번 더 맞춘다(값이 다른 행만, `updated_at` 은 값을 바꾼 대표 행만). 그래도 실패하면 '맞춤 실패'(`<수집기>:annex:doc:<id>:total`)로 남긴다. 실패 기록은 실행을 넘어 남지 않아 **다음 실행은 다시 맞추지 않으며**, 별표를 넣지 않은 문서의 값은 서로 달라도 건드리지 않는다. 맞춤 실패 문서는 첨부를 보고 사람이 확인한다. 대조의 상세 호출 앞에는 목록 쪽 사이와 같은 간격(1초)을 둔다. 목록 전체가 실패하면 쪽 실패는 세지 않고 `annex-list` 하나로 남긴다.
- **깨진 별표 표 복원**(`scripts/core/annex_box_table.py`): 새로 받는 별표에만 적용한다. 일일 수집이 같은 판(doc_id)을 다시 저장할 때, 복원 없이 저장된 별표 행의 번호는 복원하지 않는다(이미 복원해 저장한 번호는 다시 복원해 저장 글을 유지한다. 새 판·그 판에 없던 별표는 복원한다). 과태료 부과기준처럼 가로선이 없는 긴 표는 PDF 추출에서 머리글만 표가 되고 본문 칸이 문단에 섞인다. 머리글만 있는 표(2행 이하) 뒤에 문단이 이어지고 표에 담긴 글자가 API `별표내용`(선 그림 표)의 80%에 못 미치면 선 그림으로 칸을 다시 만든다(`metadata.extraction_quality.table_source="lawgokr_box_text"`). 원문 글자가 하나라도 다르거나, PDF 추출 결과의 글자(머리 줄·표 앞뒤 문단·'비고'·각주 포함)가 복원본에 하나라도 없거나(쪽마다 되풀이된 표 머리 줄과 가운뎃점 모양 차이는 제외), 금액이 한 칸에 겹치거나, PDF 본문에 없는 숫자가 생기거나, 선 그림이 어긋나면 PDF 결과를 그대로 두고 '표 복원 보류'로 센다. 선 그림을 읽지 못해도 PDF 표에 선 그림 표 글자의 80% 이상이 있으면 깨진 표가 아니므로 보류로 세지 않는다.
- **옛 법령 이름**(`scripts/core/law_former_titles.py`): 법령을 새로 저장할 때 법령 연혁 목록(`target=eflaw&LID=`)을 한 번 더 불러, 제명이 바뀐 적이 있으면 그 문서의 **모든 행** `metadata.former_titles`(옛 이름 문자열 배열, 그 판본 이름보다 앞서 쓰인 이름만)에 넣는다. 확인하지 못해도(법령ID 없음·연혁 없음·제목 불일치·조회 실패) 문서 실패가 아니라 일일 요약·배치 요약의 '옛 이름 확인 못 함' 사유별 건수로 알린다. 추정하지 않으며, 새 판을 저장할 때는 같은 법령·같은 이름 저장 행의 값을 이어받는다(없으면 칸을 비운다). 일일 저장의 연혁 호출은 다시 시도하지 않는다. 남은 것은 수동 `fix:former-titles` 로 고친다. AI 법령 이름 색인이 읽는다. 본문·해시는 그대로다. 이미 저장된 문서는 `manual.py fix:former-titles` 로 한 번 채운다.
- 별표의 사용 가능한 텍스트가 있으면 OCR·표 구조 보완이 일부 실패해도 수집 성공으로 센다. `pdf_extraction_status`·`unread_page_numbers`·`extraction_quality`에 품질과 출처를 보존한다. 본문이 전혀 없거나 원본 다운로드·목록 조회가 실패한 경우만 실패로 집계하며, 다른 별표에서 읽은 결과는 그대로 저장한다.

- **추가 대상 법령·행정규칙**(`scripts/core/extra_targets.py`): 고용노동부 소관이 아니지만 노동 실무에 필요한 법령(관공서 공휴일 규정·민법·행정소송법·행정심판법과 시행령)·행정규칙(퇴직연금감독규정·시행세칙)을 **이름 목록**으로 일일 수집에 더한다. 법령은 `eflaw` 이름 검색에서 이름이 정확히 같은 현행·시행예정만, 행정규칙은 전체 목록에서 이름이 같은 것만 받고 `dept_name` 은 법제처 목록의 실제 소관부처다. 목록에 없으면 `list-extra:<이름>` 실패로 보고한다. `SCOPE_ORG_CODES`(판례·헌재·법제처해석례 범위)는 건드리지 않는다. 별표 대조(`annex_audit`)는 소관 부처 목록 기준이라 추가 대상에는 하지 않는다(새로 저장할 때 별표는 받는다). AI 검색 대상 지정은 이 저장소 밖(AI 영역)이다.
- **법제처 자료 목록(2026-11-15~)**: law.go.kr 화면 개편으로 목록 화면이 목록을 돌려주지 않아 법령·판례·헌재결정례·법제처해석례·해석례 목록을 국가법령 Open API(`scripts/core/lawgokr_openapi.py`)로 받는다(행정규칙·행정심판재결례는 원래 Open API). '소관부처 분류'가 Open API 에 없어 **고용노동부 소관 법령 이름**(현행 + 연혁 이름)으로 범위를 정한다: 판례는 참조 법령(JO)별로 받아 합치고, 헌재결정례·법제처해석례는 법령 이름 검색 후보 중 제목·심판대상조문·참조조문(해석례는 안건명·질의요지)에 법령 이름이 그대로 나오는 것만 남긴다(상세로 판정한 결과는 `lawgokr_scope_checks` 컬렉션에 남겨 다음 날 다시 묻지 않는다). 해석례는 고용노동부 전용 목록(`moelCgmExpc`)을 쓰고 상세도 Open API 로 받는다(번호는 화면 `cgmExpcDatSeq` 와 같다). 나머지 상세는 화면을 읽고, 부제·본문 자리는 `scripts/core/lawgokr_markup.py` 한 곳에서 찾는다(제목·부제·본문 선택자, Playwright 로케이터 포함). Open API 호출은 목록·상세·안정 ID·행정규칙 연혁 모두 `lawgokr_openapi`(`search`·`service`·`request_json`) 하나로 한다 — 결과 대신 안내 문구·HTML 이 오면 `OpenApiError`, 중간 쪽 실패는 `list-page:N` 으로 기록. 점검 확인(`lawgokr_maintenance`)만 인증키 없이 따로 부른다.
- **위원회 결정문**(`scripts/core/lawgokr_committee.py`): 목록·상세 모두 Open API(`nlrc`·`iaciac`·`eiac`)이고 위원회 수집기 네 개(노동위·재심사·인권위·개인정보위)가 요청 간격 2.5초를 같이 쓴다(번호표 순서라 스레드 수만큼 몫을 나눈다: 노동위 3·나머지 각 1 → 시간 예산 110분 ≈ 2,640요청을 6등분, 스레드당 하루 약 440요청). 저장 원문 주소는 law.go.kr 공개 화면이다(iaciac·eiac 는 화면 번호가 달라 상세 HTML 을 한 번 더 받는다). doc_id 는 `<대상>_<결정문일련번호>`. 노동위 사건번호는 가려져 있어 `metadata.masked_case_number` 에만 두고, 날짜는 nlrc `registered_at`(등록일), iaciac·eiac `decided_at`(의결일)이다. 청구인 등 당사자 칸은 저장하지 않는다. 노동위 조정사례·내용 없는 건은 저장하지 않고 `lawgokr_scope_checks` 에 남겨 다시 묻지 않는다. nlrc 상세 응답에 `NlrcService` 가 없거나 비어 있으면 제외하지 않고 실패로 보고한다. 섹션 없음·공개 화면 주소 없음은 그날 실패로만 보고하고 기록을 남기지 않아 다음 날 다시 시도한다(점검·안내 화면 같은 일시 응답으로 영구히 빠지지 않게). 노동위 판정결과는 섹션이 아니라 부제·`metadata.result` 에만 둔다. 첫 적재는 `max_new_per_run`(nlrc 2,200·재심사 500. nlrc 는 요청 간격 때문에 보통 시간 예산에 먼저 걸려, 수집기 네 개가 함께 도는 날에는 하루 약 1,300건(혼자 돌 때는 약 2,000건)이고, 1건씩 받는 재심사·인권위·개인정보위는 각각 스레드 하나 몫인 하루 약 400건(목록 쪽 받기가 쪽당 2.5초를 먹으므로 목록이 긴 수집기는 그만큼 덜)이라 재심사 상한 500에는 못 미친다. 지금은 재심사에 밀린 분량이 없고 새 결정만 받는다)과 `time_budget_seconds`(일일 실행 시작 후 110분, ECS 상한 170분 보호)로 며칠에 나누며 날짜(의결일·등록일) 최신순으로 받는다. 남은 건은 일일 요약에 '다음 실행'으로 보이고, 남았는데 한 건도 처리하지 못한 날은 경고로 보인다.
- **판례 키워드 보강**(`scripts/case/logic/keywords.py`): 참조 법령 목록에 없는 판결을 사건명·본문 키워드로 더 받는다. 법원 판결(`데이터출처명=대법원`)만 받고 비노동 사건명은 뺀다. 다른 검색어를 품은 낱말은 부분 일치 결과에 이미 들어 있어 넣지 않는다. 키워드로 잡힌 새 판례만 한 번 실행에 300건(`max_new_per_run`), 일일 실행 시작 후 40분(`time_budget_seconds`)까지 받는다(`limit_item_key`). 예산을 넘기면 키워드 목록도 다음 쪽을 받지 않는다(경고 로그). 참조 법령 목록으로 받은 판례는 제한이 없고 저장 모양도 그대로다.
  - **키워드·거르기(roeum-work#82)**: 키워드는 예은 님 기준 1·2·3순위(`CASE_NAME_KEYWORDS`, 다른 검색어를 품은 낱말은 뺌)에 본문 검색 '직장 내 괴롭힘'·'직장 내 성희롱'을 더했다. 목록 호출에 `datSrcNm=대법원`을 붙여 산재판례·국세 자료 쪽을 받지 않는다(요양 12,880→328건). 공무원·교원 징계 사건명(파면·해임·견책·감봉·소청)은 받지 않는다. 키워드마다 수집 뒤 거르기 규칙(`scripts/case/logic/screening.py`)이 붙는다: [A] 산재(요양·유족급여·장해·휴업급여) — 【주문】 앞 당사자 영역에 '근로복지공단'(옛 산재는 '노동청'·'노동사무소'·'노동부 ○○지방사무소')이 없으면 제외(【주문】이 없으면 앞 1,000자), [B] 형사·민사(전직금지·경업금지·영업비밀·개인정보·통신비밀보호·정보통신망침해·비밀침해·전자기록등내용탐지·위치정보) — 노동 단어 합계 3회 이상이면 저장, 1~2회이거나 0회여도 판결문에 '업무상배임'(띄어 쓴 것 포함, 노동 단어로 세지는 않음)이 있으면 **검토 대기**(저장하지 않고 `case_screened_out` 에 `verdict='review'` 로 보관(값 in·review·out) — 예은 님이 직접 고르고 `manual.py scope:review admit --collection case --ids ID…` 로 저장, 안 넣을 건 `reject`; 사람 결정은 `manual_verdict`('in'|'out')·`manual_at` 칸에 남아 규칙 판 변경·재수집에도 자동 판정보다 우선), 0회이고 업무상배임도 없으면 제외(`LABOR_WORDS_MIN_TOTAL`·`LABOR_WORDS_REVIEW_MIN`, 규칙 판 `RULES_VERSION`=3, 노동 단어는 근로자·근로계약·취업규칙·입사·퇴사·퇴직·재직·인사팀·인사부·인사담당·이직·전직·해고·징계·채용(`직원·근무`는 넣지 않음). 새 단어는 다른 뜻·다른 단어 안의 것을 빼고 센다(`screening.py` `NON_LABOR_USES`): 합성어('피해고객'·'통상해고'가 아닌 '상해고의'·'남해고속'·'운전직'·'안전직'·'베이직' 등), '채용'의 증거 채택 동사구('채용한 갑 제1호증'·'증거로 채용'·'주장은 채용할 수 없다')와 방식·기술 도입, '직원 채용을 가장' 같은 개인정보 빼내기 구실, '전직'의 검색어 '전직금지' 계열(금지·제한, 경업·겸업 결합 포함)·'전직원'·전직 공직자. 앞 글자만 보고 빼지 않는다('통상해고'·'피해고자'가 지워진다). 목록에 없는 형태는 받아들인 한계이고, '증인을 채용한 것'처럼 증거 채택과 모양이 같은 사람 채용은 세지 않는다; 기록 칸에 `verdict`·`rules_version` 추가, 판정 칸 없는 옛 기록은 제외로 본다), 본문 검색 — 공백을 지운 본문에 해당 낱말이 2회 미만이면 제외. **걸러진 판례는 `case` 에 저장하지 않는다.** 대신 본문 없는 제외 기록(`case_screened_out`: doc_id·source_url·keyword·acquisition_query·rule·score·threshold·reason·screened_at)만 doc_id 기준으로 덮어써 남기고, 목록 단계에서 이 doc_id 는 건너뛴다(매일 같은 판례를 새 건으로 받아 300건 한도를 쓰지 않게). 남긴 판례의 저장 모양은 그대로다(거르기 칸 없음). 거르기 규칙이 없는 키워드·참조 법령 경로 판례는 거르지 않는다. '직무발명' 사건명 키워드는 규칙이 없어, 다른 [B] 검색어에 함께 잡혀도 거르지 않는다. 다른 검색어로 이미 제외·검토 대기 기록이 있어도 '직무발명' 검색에 잡히면 다시 받는다(사람이 '넣지 않음'으로 닫은 건은 제외). **거르기 기준 바꾸기**: `screening.py` 상수(`LABOR_WORDS_MIN_TOTAL` 등)를 고친 뒤, 다시 판정할 규칙의 `case_screened_out` 기록 중 **사람 결정(`manual_verdict`)이 없는 것만** 지우면(운영 DB 삭제라 미리 보기·건수 보고 후 수동; 노동 단어·당사자 조건을 바꿔 규칙 판을 올렸으면 `scope:review migrate` 가 옛 판 기록만 다시 판정한다. 본문을 못 읽은 판 1 B 1~2회 기록은 저장된 점수로 검토 대기에 올린다) 다음 일일 실행들이 그 판례를 새 건으로 받아(하루 300건) 다시 판정한다. 기록이 남은 doc_id 는 기준을 바꿔도 자동으로 되살아나지 않는다. 이미 case 에 저장된 판례는 기록과 상관없이 재수집(`save_incomplete`)에서 다시 거르지 않고 채우기만 하며, `reject`·검토 목록도 case 에 있는 판례를 받지 않는다.
- **국가인권위원회·개인정보보호위원회 결정문**(`nhrck_decision`·`ppc_decision`, 같은 `lawgokr_committee.py` 틀, roeum-work#82): 판례 DB 와 섞지 않는 별도 컬렉션이다. 목록은 전체(`nhrck` 약 4,100건·`ppc` 약 4,300건)를 받고, 상세를 받은 뒤 순수 함수(`scripts/core/committee_scope.py`)가 **3단으로 판정**한다(판례 '검토 대기'와 같은 verdict 이름). 판정 기록은 `lawgokr_scope_checks`(판 번호 `nhrck-ppc-scope-v7`, 판 번호를 올리면 다시 판정)에 남아 다시 받지 않는다.
  - **keep(저장)** — 인권위: 분류명 앞 토막이 고용 단계(2026-12-10 목록 전체 4,092건의 앞 토막 58가지 중 실제 나온 것은 채용·모집·임금지급·임금외 금품지급·정년·승진·배치·해고·퇴직이고, 코드의 집합에는 아직 나온 적 없는 교육훈련·전보·복리후생·징계·휴직·근로조건·고용도 표기 변형 대비로 넣었다. 합쳐 쓴 '모집·채용'은 '·'·','·'/'로 나눠 하나라도 맞으면 받고 띄어쓰기는 무시)이거나, 사건명·결정요지·주문요지·분류명에 `직장 내 괴롭힘`이 나오는 건, `성희롱`이 나오면서 고용 맥락(분류명 고용 단계, 또는 사건명·요지·주문요지에 직장·사업장·사업주·근로자·직원(교직원 제외)·종사자·비정규직·고용 같은 직장 말(교원·공무원만 있으면 검토 대기)('사용자'는 서비스 이용자 뜻도 있어 뺐다. '고용'은 고용노동부·고용보험·고용센터를 뺀다))이 있는 건. 개인정보위: 안건명(제목)에 근로자·노동자·종업원·임직원·피용자·직원(`교직원` 제외, `계약직원`처럼 붙여 쓴 말은 포함)·근로계약·인사 관련 말·채용이 있는 건(법령 개정안 '침해요인 평가' 건 제외). 제목에 `채용`만 있으면 검토 대기.
  - **review(검토 대기: 저장하지 않고 `verdict='review'` 로 보관, 다시 묻지 않음)** — 인권위: `성희롱`인데 고용 맥락이 없는 건, 사건명이 `고용 차별`·'임금·채용·승진·해고·근로자·공무직·종사자·직원 … 차별'인데 분류명이 고용 단계가 아닌 건(정책·의견표명 제외), `교육-` 분류(직원 교육과 학생 대상 입시 전형이 섞여 제목·요지에 근로자·직원·공무원·교원·종사자·비정규직·고용 말이 있을 때만). 개인정보위: 제목 말은 없고 결정요지·주문·이유·별지에 근로자·직원의 개인정보를 다루는 표현(직원의 주민등록번호·영상정보, 인사기록, 근로계약서 등)만 있는 건 — '개인정보 보호 교육·조치', '개인정보 취급자·처리시스템·처리자' 꼴과 주문의 '전 직원 교육'처럼 직원이 조치 주체로만 나오는 건은 넣지 않는다.
  - **exclude(제외: `verdict='out'`)** — 나머지. 인권위 분류가 재화·용역·교통수단·교육시설 이용이면 사건명에 `차별`이 있어도 제외한다.
  - **사람 결정**: 검토 도구의 add·reject 는 판 번호와 무관한 `manual_verdict`('in'·'out')·`manual_at` 칸에 남는다. 목록 거르기·수집(`save_incomplete` 재수집 포함)은 사람 결정을 자동 판정보다 먼저 따르고(in 이면 판정 없이 저장, out 이면 상세도 받지 않고 건너뜀), 판 번호를 올려도 유지된다. 판정 기록·사람 결정 쓰기 실패는 삼키지 않고 그 문서의 실패로 보고한다(도구는 종료 코드 1). 기록 시각은 KST.
  - **저장된 문서는 다시 판정하지 않는다**: 이미 저장된 문서의 재수집(`save_incomplete`)은 판정 없이 채우기만 하고 기록은 그대로 둔다(판정 기준이 바뀌어도 저장된 문서는 그대로). 판 번호는 기준이 실제로 바뀔 때만 올린다.
  - **인덱스**: `lawgokr_scope_checks` `(collection, doc_id)` 고유 인덱스는 운영 작업으로 만들어졌다(수집기가 만들지 않는다). `nhrck_decision`·`ppc_decision` 은 기존 위원회 수집기와 같이 `ensure_indexes`(doc_id·doc_type·chunk_seq)로 첫 저장·`is_stored` 조회 전에 만든다.
  - **운영 안내**: 검토 목록은 주 1회 `python3 manual.py scope:review list --collection nhrck_decision`(또는 `ppc_decision`)로 확인한다(수집 때 로그에 `검토 대기 n건`이 한 줄 남는다 — 일일 요약에는 싣지 않는다). 판정 기록을 읽지 못하면 사람 결정(제외)을 모른 채 받게 되므로 그 실행의 인권위·개인정보위 상세 수집은 건너뛰고 실패 1건(`scope-load:<대상>`)으로 보고한다. 사람 결정은 판 번호를 올려도 목록·reject 에 그대로 남는다.
  - **검토 대기 도구**(공용 `scripts/tools/scope_review.py`, `manual.py scope:review`): `list|admit|reject --collection nhrck_decision|ppc_decision`, ID 는 `--ids nhrck_2782 …`, 기본은 미리 보기이고 `--apply` 로 쓴다(`docs/manual-tasks.md`). `list` 는 md 표(읽기만), `admit` 은 고른 건을 판정 없이 저장하고 사람 결정 `manual_verdict='in'` 으로, `reject` 는 제외 `out` 으로(검토 대기이거나 기록 없는·옛 판 기록 건 — 빈 응답으로 계속 실패하던 건 포함, 상세를 한 번 조회해 실제 있는 문서일 때만, 미리 보기에 '상세 확인됨' 표시 — 만 받고 저장된 문서·이미 판정된 건은 거절). 어댑터는 `scripts/core/committee_review.py`(`python3 -m scripts.core.committee_review --list|--add|--reject` 로 직접 실행도 가능, 같은 플래그 규칙).
  - **빈 응답**: 판정 칸이 모두 빈 응답은 그 문서의 실패로 보고하고 다음 날 다시 받는다(영구 기록·횟수 세기 없음, 무한 재시도 비용은 하루 상한 안에서 감수). 일일 요약의 원인별 실패 건수에 `판정 칸 빈 응답 n`(실패이므로)으로 보이고, 계속 비는 문서는 실패 목록에 남아 사람이 판단한다.
  - 저장 칸은 `metadata.scope_reason`(성희롱·직장내괴롭힘 / 고용차별 / 제목에 근로자·직원)·`decided_at`·`case_number`·`category`(인권위 분류명)·`decision_type`·`meeting_type`(인권위 소위원회·개인정보위 회의 종류, 인권위 `committee` 는 '국가인권위원회' 하나)이고, 신청인·피해자·피신청인·위원 이름 칸은 저장하지 않는다. 개인정보위 결정요지는 '안건번호·안건명·신청인·사업자등록번호·대표자·의결연월일 + 날짜' 머리말이 처음부터 끝까지 맞을 때만 앞부분을 잘라 쓰고, 맞지 않거나 자른 뒤에도 신청인·대표자 키가 남으면 결정요지 섹션을 저장·판정·길이 계산에서 통째로 뺀다(로그 전용 — 일일 요약·배치 결과에는 싣지 않는다). 인권위 별지의 진정인·피해자 명단 토막도 지운다. 결정요지와 판단요지가 같은 말을 되풀이하면 짧은 쪽(같으면 판단요지)만 빼고 주문은 빼지 않는다. 본문 짧음(`body_missing`)은 이유 길이(200자 미만, 개인정보위는 '별지와 같다.' 줄을 빼고 별지까지) 기준이다. 개인정보위는 값이 없을 때 문자열 `null`을 주므로 빈 값으로 본다(안건명이 비면 '개인정보보호위원회 결정 <번호> (<날짜> 의결)'). 원문 주소는 `nhrckInfoP.do?nhrckSeq=<번호>&mode=3`·`ppcInfoP.do?ppcSeq=<번호>&mode=8` 로 상세 요청 없이 만든다.
  - 요청 간격 2.5초는 다른 위원회 수집기와 같이 쓴다. 범위 밖도 상세를 한 번은 받으므로 목록 전체의 상세 요청이 들고, 네 수집기가 함께 도는 동안은 하루 약 400건이라 첫 적재는 각 약 10~11일, 노동위·재심사가 한가해지면 하루 상한(각 600건)까지 올라 약 7일이다.
- **출처 칸·검색 제외**(`scripts/core/provenance.py`, 위 두 수집분): `metadata.source_id`·`source_name`·`source_url`·`acquisition_method`·`acquisition_query`·`data_provider`(있을 때)·`license_note`·`acquired_at`(처음 저장할 때만, 한국 시간). 본문이 500자 미만이면(재심사 결정은 이유가 200자 미만이어도) `metadata.body_missing=true`·`is_searchable=false`. `is_searchable` 은 임베딩 작업이 다시 쓸 수 있어 오래가는 표시는 `body_missing` 이다. 다시 저장한 본문이 충분하면 수집 경로와 상관없이 모든 조각 저장이 성공한 뒤에 `body_missing=true` 인 행에서만 두 칸을 지운다(임베딩 작업이 쓴 `is_searchable=true` 는 그대로). **위원회 결정은 `body_missing` 으로 저장된 문서를 다시 확인하지 않는다(의도)** — doc_id 가 있으면 건너뛰므로 원문에 나중에 본문이 채워져도 자동으로 풀리지 않는다(일부만 저장된 `save_incomplete` 는 다시 받는다). 제외 표시는 판례 키워드 보강분과 위원회 결정에만 붙이고, 참조 법령 경로의 판례에는 붙이지 않는다.
- **요청 재시도**: 목록·상세 페이지 요청은 `scripts/core/run_report.py` 의 `call_with_retry`(동기)·`call_with_retry_async`(비동기)를 쓴다. 목록 페이지는 5·10초 간격 3회, 어떤 예외든 다시 시도한다(Open API 가 잠깐 404 를 주기도 한다). 상세 페이지는 `retry_detail_fetch(_async)` 로 같은 간격·횟수지만 네트워크 오류·시간 초과·5xx 만 다시 시도하고(4xx·파싱 오류는 바로 실패), 문서 하나당 90초·스크래퍼 한 번 실행당 총 900초(스레드 시간)를 넘기면 더 시도하지 않아 일일 실행 상한(170분)을 늘리지 않는다. 소진되면 마지막 예외가 그대로 올라가 예전과 같은 실패 결과가 된다.
- **첨부 추출 재시도 상한**: 주요판정사례·조정사건례는 첨부 추출이 3회 연속 실패하면 `metadata.pdf_retry_needed` 를 끄고(옛 본문 유지, `pdf_retry_count`·`pdf_last_attempt_*` 는 남김) 더는 매일 밤 다시 추출하지 않는다.
- **결과 보고 규칙**: 실패를 경고 로그로만 남기지 않는다. 목록 페이지 실패는 `scripts/core/run_report.record_failure()`로, 문서 실패는 `scrape_and_save`가 `status: "failed"`를 돌려줘서 `failedTargets`에 잡히게 한다. 종료코드: 0(끝까지 돎, failed>0이면 부분 실패) / 2(재시도 후에도 목록 전체 실패) / 1(비정상 종료·재계산 실패). 목록 수집 밖에서 난 예상 밖 오류(DB 인증 실패·코드 오류 등)는 결과에 `error_kind: "unexpected"`·`failedTargets: <스크래퍼>:run` 으로 남고 목록 실패가 아니므로 재시도(2회×15분) 없이 0(부분 실패)로 보고한다. 문서 실패 원인 중 분류되는 것(추출 서버·Open API·시간 초과)은 `run_report.note_reason`으로 세어 일일 요약 '실패 원인' 줄에 들어가고, 나머지는 '기타 저장 실패'다. 일부 섹션만 저장된 문서(해석례·판례·헌재·법제처·행정심판)는 `metadata.save_incomplete` 표시로 update 모드가 다시 수집한다.
- **목록 실패 재시도 상한**: `run_daily.sh` 는 재시도 실행을 `timeout` 으로 감싸 `170분(RUN_LIMIT_SECONDS) − 경과 − 마무리 여유 10분`까지만 돌린다. 대기 뒤 남는 시간이 15분 미만이면 재시도하지 않는다(`timeout` 명령이 없는 환경도 같다). ECS 상한 안에 재계산·일일 요약·`BATCH_RESULT` 를 남기기 위함이며, 상한에 끊긴 재시도는 비정상 종료(`crawl:run`, 종료코드 1)로 보고한다.
- 운영 실행 위치: ECS Fargate ARM64 예약 실행 `roeum-crawler-daily`(매일 00:00 KST, `Dockerfile`, `ecs/task-definition.json`, `.github/workflows/crawler-image.yml`). 맥미니 launchd 는 꺼 두었다(`run_daily.sh` 의 맥미니 분기는 로컬 실행용으로만 남아 있다). 시작·종료는 `ops/batch_report.py`(원본: roeum-manage-server `tools/batch-report/`)가 배치 관리 시스템에 보고한다. 보고가 끊기면 그 자리에서 5·15·45초 간격으로 다시 보내고(컨테이너는 끝나면 사라져 스풀이 남지 않는다), 시작 보고를 끝내 못 하면 종료 때 원래 시작 시각으로 함께 보낸다. 설계: 상위 작업 공간 `docs/crawler-ecs-migration-design-20261025.md`.
- **법령 관계 정보**(`scripts/core/relations/`, 설정 `config.RELATION_SYNC`, 켜짐·핵심 18건): 법령 위임(3단 비교)·체계도 관계를 새 컬렉션 `original_db.law_relation`에 키만 저장한다(주인 법령 하나당 문서 하나, 원문 미저장). 법제처 `lsDelegated`(주)·`thdCmp knd=2`(법률 주인에만 보조)·`lsStmd`·`eflaw nw=1`을 부르고, 일일 단계(범위는 핵심 18건만 된다)는 판본이 그대로여도 매번 다시 계산해 추가·보충은 바로 `replace_one` 하고, **빠진 간선의 3회차 보류는 일일 단계만** 한다: 저장된 간선은 판본이 바뀌었어도 **그 법을 실제로 검사한 회차**에 3번 이어 빠질 때만 뺀다(간선마다 센다. 같은 날 재실행은 1번, 검사하지 못한 날은 아무것도 바꾸지 않고, 간선이 다시 보이면 기록을 지운다. 그동안 간선을 남기고 문서에 `held`, 결과의 `changed_same_version`·`pending_targets`·`removed_targets`). 수동 `relation:sync` 는 빠진 간선을 바로 반영한다(50% 미만 급감은 어느 쪽이든 저장하지 않고, `--force` 로만 저장). 수동 `relation:sync` 는 판본이 바뀐 것만 계산한다(`--recheck` 면 같은 판본도). 일일 단계에서는 개정으로 없어진 연결도 최대 3회 검사 동안 남는다. 일일 단계는 시간 상한에 걸리면 다음 날 이어서 계산한다(마지막으로 마친 법령을 `original_db.law_relation_state` 에 남긴다). 실패는 그 법령만 건너뛰고 옛 문서를 유지하며 수집 실패로 세지 않는다(일일 요약 `🔗` 줄이 WARN). `run_daily.sh`가 재계산 뒤 `scripts.core.relations.daily`를 부른다(실패해도 종료코드 불변). 컬렉션·색인 생성과 첫 채우기는 수동(`manual.py relation:*`, 운영 DB 변경은 승인 뒤). 설명: `docs/manual-tasks.md`.

## 산재 자료(data.go.kr, roeum-work#82)

근로복지공단 공공데이터 3종(`scripts/datagokr/`). 스크래퍼 14개와 별도 단계이며, 실패해도 다른 수집과 종료코드에 영향이 없다(BATCH_RESULT 의 `datagokr:<자료>` 실패, 일일 요약 `🏥` 줄).

| 자료 | 저장 컬렉션 | 일일 증분 |
|---|---|---|
| 산재 판결문 15041878 | `case`(`doc_id=comwel-…`) | 매일 전체를 받아 (법원, 사건번호)·해시 비교 |
| 업무상질병 판정서 15110836 | `comwel_disease_verdict` | totalCount 가 바뀔 때만 |
| 산재 심사결정서 15110818 | `comwel_review_decision` | totalCount 가 바뀔 때만 |

- 일일 증분은 **수동 초기 적재가 끝까지 성공한 자료만** 돈다(`metadata.source_total` 이 있을 때). 자료당 하루 500건까지, 실행 상한까지 남은 시간이 10분 미만이면 건너뛴다. 남은 시간은 `--budget` 으로 넘겨 기한을 `min(남은 시간 − 30초, 15분)` 으로 쓰고, 쪽을 받기 전에 남은 시간이 한 쪽의 최악 시간(약 735초: 시도마다 벽시계 150초+읽기 60초, 3회)보다 적으면 실패가 아니라 "시간 부족, 다음 실행에서 이어서"로 멈춘다. 받기 기한은 단계 기한에서 처리 여유 120초를 뺀 값이고, 받은 뒤 남은 시간이 60초 미만이면 그 묶음은 다음 실행으로 미룬다. **이어받기**: 자료별 상태 문서(`original_db.datagokr_state`: `dataset`·`cursor_page`·`cycle_started_at`·`cycle_seen`·`updated_at`, 저장 문서 모양은 그대로)에 다음에 받을 쪽을 두고, 쪽(판결문은 받은 묶음)을 저장까지 끝낸 뒤에만 올린다. `source_total`·판결문 `missing_since` 판정은 1쪽부터 시작한 한 바퀴가 끝났을 때만 하고(`cycle_seen` 에 쌓은 doc_id 로 판정, 약 4MB 를 넘으면 경고), 그 뒤 커서를 1로 되돌린다. 같은 원본 안 중복 정리(`dup_key`·`dup_body`)는 받은 묶음 안에서만 한다(날을 넘는 같은 본문은 각자 저장, 삭제·덮어쓰기 없음). 세 자료는 기한을 할 일 있는 자료 수로 나누고(몫이 한 쪽 받기보다 작으면 첫 자료가 다 씀) 시작 자료는 날짜(KST)로 돌린다. 한 바퀴가 3일 넘게 끝나지 않으면 일일 요약 WARN·BATCH_RESULT 에 `산재 자료 경고 n` 이 나온다. 키(`DATA_GO_KR_SERVICE_KEY`)가 없으면 건너뛴다.
- 판결문은 법제처 산재판례(`manual.py datagokr:sync --dataset moleg`)가 먼저다. 이미 `case`(꺼진 행 포함)나 '넣지 않음' 기록에 있는 (법원, 번호)는 건너뛰고 기존 문서를 덮어쓰지 않는다. 판례 수집기가 같은 사건을 저장하면 보충 문서를 끈다(`metadata.superseded_by`, 삭제 안 함). 끄기에 실패했으면 다음 판결문 증분이 겹친 문서를 끈다.
- '넣지 않음' 판례의 (법원, 번호)는 처음 한 번 법제처 부제를 읽어 `case_screened_out.case_keys` 에 남기고 그 뒤로는 저장된 값만 쓴다. 읽지 못한 건은 그 건만 비교에서 빠지고 다음 실행에서 다시 읽는다.
- 본문 100자 미만(취하)은 받지 않는다. 심리불속행 정형문·900자 미만 판결은 저장하되 `metadata.public_hidden=true` 와 검색 제외 표시를 남긴다(법제처 산재판례도 같은 기준, 본문이 길어지면 풀린다). **서버가 `case` 의 `metadata.public_hidden` 을 거르는 수정이 운영에 반영된 뒤에만 초기 적재를 한다.**
- 생년월일·생년·주민등록번호·전화번호 표기는 가리고 저장한다(`records.mask_personal`). data.go.kr 3종과, `case` 중 데이터출처명이 `근로복지공단산재판례` 인 판결(일일 판례 수집·법제처 경로)에 적용한다. 다른 판례는 바꾸지 않는다. 질병판정서는 `metadata.public_hidden=true`(기본).
- 전체 totalCount 가 0 이거나 1% 넘게 줄면 아무것도 바꾸지 않고 실패한다. 저쪽에서 사라진 판결문은 지우지 않고 `metadata.missing_since` 만 남긴다.
- AI 검색·임베딩 포함 여부는 이 저장소 밖(AI 영역)이다.

## 수동 실행 도구

일일 실행 밖에서 따로 돌리는 작업(지정 문서 재수집, PDF 넣기·다시 파싱, 문단·텍스트 정비)은 `python3 manual.py`로 목록을 보고 실행한다. 운영 DB에 쓰는 작업은 미리 보기 후 `--yes`가 필요하다. 설명: `docs/manual-tasks.md`.

## 새 스크래퍼 추가

1. `scripts/core/config.py`의 `SCRAPERS`에 `ScraperConfig` 추가
2. `scripts/<이름>/logic/list_scraper.py`(`fetch_urls`)와 `scraper.py`(`scrape_and_save`) 작성 — 실패 보고 규칙을 지킨다
3. 같은 `ScraperConfig` 항목에 목록 참조 URL(`list_page_url`)·update 방식(`update_strategy`)·재수집 필터(`retry_filter`, `retry_save_incomplete`)를 채운다. 동시 처리 상한(`max_concurrent` — CLI `--concurrent` 가 더 커도 이 값까지)·한 번 실행 상한(`max_new_per_run`)·시간 예산(`time_budget_seconds`)과 이 둘을 받을 항목을 고르는 칸(`limit_item_key`, 비우면 전부)도 같은 항목의 설정이다. `crawl.py` 는 컬렉션 이름으로 갈라지지 않는다 — 설정 칸으로 표현되는 동작이면 고치지 않고, 새 공통 동작이 필요할 때만 설정 칸을 더해 고친다(일일 실행 경로 변경이므로 PR 에 밝힌다)
   - 목록 항목에 `doc_id` 를 담으면 update 모드가 URL 의 번호 대신 이 값으로도 이미 받은 문서를 거른다
   - 시간 예산은 일일 실행 시작 시각(`run_daily.sh` 가 넘기는 `CRAWLER_RUN_STARTED_AT`)부터 재시도까지 합쳐 센다(수동 실행은 스크래퍼 시작부터)

## 환경 변수

전체 목록과 설명은 `.env.example`이 정본이다. 실제 값은 `.env`(git 추적 안 함)나 ECS 태스크 정의에 둔다. 필수는 `MONGODB_URI`뿐이고, PDF 추출(`CHAT_GENERATION_URL`)·Discord 알림·배치 보고(`BATCH_REPORT_*`)·`LAWGO_OC`(비우면 코드 기본값)가 선택이다.

## 저장소 위생

- 공개 저장소다. 접속 주소·키·웹훅·내부 IP·개인 계정을 코드, 문서, 테스트에 적지 않는다.
- 새 소스 파일이 조용히 무시되지 않게 `.gitignore`는 좁은 패턴만 둔다. 임시 분석 스크립트는 `scratch/`에 둔다.
- 일회성 정비 도구는 끝나면 삭제한다(이력은 git에 남는다). `scripts/migrations/`에는 아직 진행 중인 것만 둔다.

## 수집 전용 추출 컨테이너

운영 ECS 태스크는 크롤러와 `extraction-worker`를 함께 실행한다. 채팅 ECS와 분리하며
태스크 2 vCPU / 8192MiB 중 각 컨테이너에 4096MiB를 배정한다. 워커의 health가 정상인 뒤
크롤러를 시작하고 localhost:8000으로만 추출을 요청한다. 채팅 서버로 fallback하지 않는다.
워커는 문서마다 새 프로세스에서 전체 파싱/OCR을 실행하고 종료하므로 모델 메모리가 누적되지 않는다.
문서별 768MiB 제한은 없으며 전용 컨테이너 전체 메모리 상한·840초 시간 제한을 적용한다.

파서 코드는 chat_generation의 `extraction_service.py`와 공용 파서를 사용한다.
`ecs/extraction-image.txt`는 사전 검증·게시된 추출 이미지 digest다. 파서 업데이트 시
이미지를 먼저 게시하고 실문서 검사 후 이 파일을 갱신한다. 다음 크롤러 배포에서도 이 digest를 유지한다.
실행 역할은 이 이미지 pull 및 `/app/chat/ANTHROPIC_API_KEY` SSM 읽기 권한이 필요하다.

문서 거절은 원인 코드와 함께 그 문서만 실패로 남는다. 대기열 포화는 Retry-After 후
최대 2회 재시도한다. 연결 불가만 health 회복 대기를 사용한다. 로그는 같은
`/ecs/roeum-crawler` 그룹의 `extraction/extraction-worker/<태스크 ID>`에서 확인한다.
