# 수동 실행 도구

일일 크롤링(`run_daily.sh`, ECS 예약 00:00)과 별개로 사람이 따로 돌리는 작업이다. 진입점은 하나다.

```bash
python3 manual.py                     # 목록과 안전 등급
python3 manual.py <작업> --help       # 작업별 인자 (실행하지 않음)
python3 manual.py <작업> [인자...]    # 실행
```

## 실행 위치·환경

- 크롤러 저장소를 받은 곳(로컬 또는 맥미니)에서 `pip install -r requirements.txt` 후 실행한다.
- `.env`의 `MONGODB_URI`가 **운영** `original_db`를 가리킨다. 확인만 할 때는 미리 보기 옵션을 쓴다.
- PDF 추출이 필요한 작업(`pdf-ingest`, `pdf-reparse`, `scrape:judgment`)은 `CHAT_GENERATION_URL`의 `/api/extract-text`를 부른다. 맥미니 기본값은 staging chat_generation(`127.0.0.1:8000`)이다. 운영과 같은 파서로 넣으려면 운영 chat_generation과 같은 버전인지 먼저 확인한다.
- 일일 실행(00:00~00:30 KST)과 겹치지 않게 낮에 돌린다.

## 안전 등급

| 등급 | 뜻 | 쓰는 법 |
|---|---|---|
| 조회만 | 사이트·DB를 읽기만 한다 | 바로 실행 |
| 기본=미리보기 | 인자 없이 돌리면 바꿀 내용만 보여 준다 | 확인 후 `--apply`(또는 `--execute`) |
| 기본=쓰기 | 인자 없이 돌리면 운영 DB에 쓰거나 지운다 | 미리 보기(`--dry-run`/`--no-db`)로 확인 → `--yes`를 붙여 실행. `--yes`가 없으면 `manual.py`가 막는다 |

## 작업 목록

### 목록·URL 점검 (조회만)
| 작업 | 하는 일 | 예 |
|---|---|---|
| `list:adrule` · `list:case` · `list:judgment` | 목록 URL을 JSONL로 뽑는다. 모두 Open API/목록을 바로 돌므로 URL 인자가 없다(판례는 고용노동부 소관 법령을 참조한 판례) | `python3 manual.py list:judgment -p 2 -o /tmp/j.jsonl` |

이 작업들(`list:*`·`scrape:*`)은 `scripts/manual_runners.py` 한 곳의 종류별 표로 처리한다. 목록이 Open API로 바뀌어 웹 화면 셀렉터를 보던 `check-url:*`(행정규칙·판례·법령·해석례)는 모두 없앴다. 실제 수집 경로가 맞는지는 `crawl.py --pages 1 --concurrent 1 --scraper <이름>`(시험 실행)으로 본다.

### 법령 관계 정보 (`relation:*`, 기본=미리보기, crawler#86)

`original_db.law_relation`에 법령의 위임(3단 비교)·체계도 관계를 **키만** 저장한다(원문은 저장하지 않음. 벌칙 문서만 항·호·별표 행 글과 형량·금액을 담는다). 설계: `meeting/wiki/설계/2026-12-03 법령 관계 정보 저장.md`. 쓰는 주체는 크롤러 하나이고, 서버·AI는 읽기만 한다. 일일 단계(`run_daily.sh`, 설정 `config.RELATION_SYNC`)는 켜져 있고 핵심 18건을 다룬다. 어디까지 계산했는지는 `original_db.law_relation_state`(문서 하나, `last_owner`)에 남기며 지우면 처음부터 돈다.

| 작업 | 하는 일 |
|---|---|
| `relation:sync` | (`--kind case_citation` 은 아래 판례 인용) 법령 위임·체계도를 법제처 Open API(`lsDelegated`·`thdCmp knd=2`·`lsStmd`·`eflaw nw=1`)로 계산해 문서 하나씩 `replace_one`. 기본은 미리 보기(쓰기 0, 문서별 간선 수·크기 출력), `--apply`로 저장. `--kind delegation,hierarchy`, `--owner <법령ID,…>`, `--scope core\|all`(핵심 18건 \| 현행 전체), `--force`(판정·간선 급감 막이 무시) |
| `relation:init-indexes` | 컬렉션·색인 `idx_kind_to_keys_decided`(`{kind, to_keys, owner.decided_at}`) 생성. 기본 미리 보기, `--apply`는 **운영 DB 변경이라 인웅 님 승인 뒤 1회** |
| `relation:prune` | 주인(현행 법령)이 없어진 관계 문서 정리. 기본 미리 보기, `--apply`로 삭제. 일일 단계는 지우지 않는다 |
| `relation:penalty-review-export` | 벌칙 검수 파일(CSV) 내보내기(`--owner --out`, 읽기만) |
| `relation:penalty-accept` | 사람이 '결정' 칸을 채운 검수 파일을 받아 검수 목록(`scripts/core/relations/penalty_reviewed.json`)을 고침(`--owner --file`, 목록 파일만 고침·DB 쓰기 없음) |
| `relation:report` | 검수용 CSV: 해석 못 한 위임 대상(`lawname:` 키·키 없는 대상) |

**판례 인용**(`relation:sync --kind case_citation`, 설계 5-4 D): `case`·`constitutional_decc`의 참조조문·참조판례를 판례 하나당 문서 하나로 만든다. **일일 단계에는 없고 이 명령으로만 돈다**(기본 미리 보기: 문서 수·용량·현행 법령에 잇지 않은 이름·표본). `--owner <판례 doc_id,…>`, `--sample N`, `--force`. 섹션 글·부제·선고일, 법령 이름 집합, 읽는 규칙, 인용한 법의 연혁이 그대로인 문서는 다시 쓰지 않는다. 판례가 비활성·삭제되었거나 간선이 없어진 문서는 `--apply` 때 지운다(10개를 넘고 저장 문서의 절반 넘게 지우게 되면 `--force`). `relation:prune` 도 함께 본다. 읽지 못한 글은 `type:"unparsed"` 로 남긴다. **확실하지 않으면 현행 조문에 잇지 않는다**(`lawname:` 키, `pre_full_revision: null`): "구"·"…되기 전의 것" 표시, 제정 전 선고, 전부개정 전 선고(`pre_full_revision: true`), 선고일을 모르는데 약칭이거나 전부개정된 법, 연혁 목록이 빈 법(간선에 `no_history`). 전부개정 시행일(`eflaw nw=1`)을 못 받은 법을 인용한 판례는 그 회차에 건너뛰고 실패로 센다. 판례 doc_id 를 `casenum:` 키로 바꾸는 값(법원·사건번호)은 부제에서 읽는다. `--apply` 는 운영 DB 쓰기라 승인 뒤 실행한다.

**판례 본문 인용**(`relation:sync --kind case_body_citation`, crawler#121): 참조조문 칸이 없는 판례도 본문(판시사항·판결요지·이유·전문·상고이유 …, 칸 섹션·주문·당사자 제외)의 "법 제N조" 꼴 인용을 `law_relation` 의 **별도 종류 `case_body_citation`** 문서로 만든다. `case_citation` 문서와 간선은 건드리지 않는다. **일일 단계에는 없고 이 명령으로만 돈다**(기본 미리 보기, `--apply` 만 쓰기 — 운영 DB 쓰기라 승인 뒤). 옵션은 `case_citation` 과 같고(`--owner`, `--force`, `--pause`) `--csv <경로>` 로 검수용 간선 표(판례·섹션·말한 쪽·법령·조·항·호·구법 표시·키·원문)를 남긴다. 법령 이름·조·항·호는 `citation_text.parse_statute_refs` 를 그대로 쓰고, 현행 조문에 잇는 판단(구법·전부개정 전·제정 전 선고)도 `case_citation` 과 같다. 간선마다 `source:"body"`, `speaker`(`party` 당사자 주장 문장·상고이유 섹션 / `lower_court` 원심 판단 문장 / `court`), `sections`. 처리하는 꼴: 「법령명」·약칭(`이하 '법'이라 한다` 로 앞서 정한 것만 `법 제N조` 로 읽음)·`같은 법`·`동법`·`같은 법 시행령`·`시행령 제N조`(바로 앞 법에서)·`구 …(…전의 것)`(표시만, `lawname:` 키). 앞 법령을 알 수 없는 `법`·`같은 법` 은 `type:"unparsed"`(`reason`)로 남긴다. 한계: 문장 단위로 말한 쪽을 가르므로 여러 문장에 걸친 당사자 주장은 `court` 로 읽힐 수 있다.

- 일일 실행(00:00~00:30 KST, ECS 태스크 실행 중)과 겹치지 않게 낮에 돌린다(잠금 없음, 같은 입력은 같은 문서라 멱등).
**행정해석·판정·재결의 판례 인용**(`relation:sync --kind decision_citation`, crawler#125): `interpretation`·`nlrc_decision`·`committee_decision`·`admin_decc` 본문에서 인용한 판례를 **같은 `case_citation` 종류**로 만든다(주인만 다르다: `owner.collection` 이 위 4개, `owner.case_key: null`, 간선은 `type:"판례"` 의 `to.key=casenum:법원|사건번호` 뿐). 자유 문장이라 **법원이 사건번호 바로 앞에 확실히 적힌 것**(대법원·헌재·고등/지방/행정/가정/특허법원)과 알려진 사건부호만 잇고, 법원 없는 번호는 만들지 않는다. 일일 단계에는 없고 이 명령만 돈다(기본 미리 보기, `--collection a,b`, `--owner <doc_id,…>`, `--force`). 원문이 비활성·삭제된 문서는 `relation:prune` 이 함께 본다.

**벌칙·과태료 연결**(`relation:sync --kind penalty [--scope core|all] [--owner 법령ID] [--csv 파일.csv]`, crawler#126): `law` 의 현행 법률 벌칙·과태료 조문(`article_title` 이 "벌칙"·"과태료"인 조, 양벌규정 제외)과 같은 법 시행령의 과태료 부과기준 별표(제목에 "과태료"·"부과기준", `metadata.document_blocks` 표)를 읽어 `law_relation` 의 `penalty` 문서(`_id=penalty:law:{법령ID}`)로 만든다. **외부 호출 0**, `law`·`adrule` 에는 쓰지 않는다. 간선: `형벌`·`과태료`(의무 조문 ← 벌칙 조·항·호; `relation`=`violation`(위반한 조) 또는 `basis`("…에 따른 의무를 이행하지 아니한"의 근거 조), 형량 전체 `sanction`, 대상 바로 뒤 괄호 글은 해석 없이 `condition`, 전단·후단·본문·단서·각 호 외의 부분은 `to.part`), 모든 연결에 `text`(조문은 그 항·호 글, 별표는 위반행위 글 전체)를 싣는다. `과태료기준`(별표 행: 위반행위 `text`·근거 법조문·`amount_text`, 1~3차가 모두 숫자와 단위로 읽힐 때만 `amounts`·`unit`), 확정하지 못한 것은 `unparsed`(`reason` 포함: 문장 전체가 M1~M3 모양에 맞지 않음·자격 설명이 앞에 붙음·호 범위·머리글에 조문 번호·머리글 없는 표·현행 법령에 없는 조 등. 조문을 가리키지 않는 호는 연결하지 않고 `unparsed`). 합친 칸 아래 하위 행(1)·2)·가))은 세부내용의 자기 조문이 먼저고 없을 때만 묶음 글을 쓴다. 글 전체가 아는 문장 모양에 맞을 때만 연결하며 조문 번호를 문장에서 골라내지 않는다(규칙: meeting/wiki/설계/2026-12-22 벌칙 파서 규칙.md). 파서 판은 `PENALTY_PARSER_VERSION`(현재 3, 공용 `PARSER_VERSION` 과 별개). 기본 미리 보기, `--apply` 만 쓰기(운영 DB 쓰기라 승인 필요). `--csv` 는 간선 한 줄씩 리드 검수표(조문·형량 원문 대조)를 남긴다 — **틀린 연결이 1건이라도 있으면 쓰지 않고 파서를 고친다.** 삭제 확인 보류는 쓰지 않고(항을 구분하지 못함) 급감(50% 미만) 보류는 `unparsed` 를 뺀 실제 연결 수로 견준다(파서가 읽지 못해 10건이 모두 `unparsed` 로 바뀌면 보류, `--force` 로만 반영). **검수 전이라 빠진 연결은 급감으로 보지 않아 절반을 넘어도 저장한다**(틀릴 수 있는 옛 연결을 남기지 않으려는 규칙). 벌칙 조문이 없어 `--force` 로 비운 문서는 다음 실행에서 `unchanged`. 저장 문서 `source` 에는 현행 조 번호 목록 해시(`articles_hash`)가 있어 조가 더해지거나 빠지면 다시 계산하고, 별표 해시는 언제나 표(`document_blocks`)에서 만든다. 읽은 뒤에는 따로 셈 검사를 한다(C1 괄호 밖 조문 번호가 모두 대상·허용된 꾸밈인지, C2 형량 글 안에 조문 번호·위반·"제N호의 경우"가 없는지, C3 표의 모든 행이 연결·`unread`·묶음 머리·삭제 중 정확히 하나인지, C4 금액 머리글 아래 칸을 모두 `amount_text` 에 담는지(1·2·3차가 아니면 `amounts` 없음, 머리글 단위는 `unit` 에 남김), C5 "과태료"가 든 별표를 건너뛰면 `source.annexes_skipped`·요약에 이유를 남기는지). 법률·시행령 행에 `metadata.save_incomplete` 가 있거나 현행으로 켜진 판본(`doc_id`)이 둘 이상이면(현행 재계산이 실패한 날) 계산하지 않고 옛 문서를 유지하며 보류로 센다. 별표 3단(가) 행)은 묶음을 바꾸지 않고 `unparsed`, 별표의 조문은 "법"이 붙은 것만 연결한다. 읽기 규칙(리뷰 2차 R1~R10, 3차 R15~R19): 대상 앞이 다른 법령 이름이거나(「…」·…법/영/령), 위반 뒷글에 다른 조문 번호·또 다른 위반·목(가. 나.)·자격 설명이 있거나, 형량 뒤에 조문 번호·다른 형량이 있거나, 읽지 못한 `[시행일…` 글이 남거나, 형량 앞에 배·분율·앞 형량 조각이 남으면 `unparsed`. `relation:prune` 이 폐지 법령의 `penalty` 문서도 정리한다. 일일 단계(`RelationSyncConfig.penalty`)는 운영 저장·검수를 마치고 2026-12-22 에 **켰다**(핵심 법률, 하루 한 번). 개정으로 글이 바뀐 항·행은(별표의 시행일 글이 바뀌면 그 별표 전체가) 새 글로 자동 연결하지 않고 연결을 뺀 뒤 일일 요약에 "벌칙 검수 전 글 n건 연결 안 함"과 빠진 날의 "벌칙 연결 n건 줄어듦"(WARN)으로 알린다 — 아래 검수 절차로 목록을 고쳐 머지하면 다음 일일 실행에서 다시 연결된다. 끄려면 `penalty=False` 로 바꾸는 PR(저장된 문서는 그대로 남는다).

**벌칙 검수 목록(G 규칙, 2026-12-22 리뷰 4차)**: 벌칙 연결은 **사람이 검수한 글만** 만든다. 목록 `scripts/core/relations/penalty_reviewed.json` 에 없는 글(처음 보는 글·글자가 하나라도 바뀐 글)은 파서가 읽어도 간선마다 `unparsed`(이유 "검수 전 글")로 저장하고, 요약의 `review_needed`(법·조·항 또는 별표·행)에 실어 일일 요약이 WARN 으로 알린다. 바뀐 항·행 하나만 빠지고 나머지 연결은 그대로다. 단위는 조문=항(머리글+호, 그 항의 시행일 줄 포함), 별표=행(묶음 글+행 글+금액 칸)과 별표마다 시행일 글 하나이고, 해시는 공백을 줄인 글로 만든다. **별표 행은 번호가 아니라 글(해시)로 맞춘다**(개정으로 행이 끼어 번호가 밀려도 같은 글이면 검수한 것이고, 번호는 표시용이며 같은 글의 행이 둘이면 한 줄이다). 별표의 `[시행일…` 글이 검수 전이면 그 별표 전체가 `unparsed`, 행의 `effective`(YYYY-MM-DD)가 아직 안 왔으면 그 행은 `unparsed`("시행 전")이고 그날이 되면 다시 계산한다. 시행 조건이 규모 등으로 갈리면 검수 파일의 `조건` 칸에 적는다(원문 조건이 있으면 " / " 로 잇는다).
관문은 파서보다 먼저 모든 단위(조문 항·별표 행·시행일 글)를 세므로, 파서가 못 읽은 글·보류된 법·`unchanged` 문서도 `review_needed` 에 매일 나온다. 별표 행 해시에는 머리글 줄 전체(단위·차수)가 들어가고, 목록 파일의 `effective` 모양이 틀리면 그 법은 실패로 센다. `--csv` 는 보류된 법도 싣고 "머리글"·"보류" 칸을 채운다. 
별표는 삭제 행을 뺀 모든 행(묶음 머리·금액이 빈 행 포함, 물려받은 묶음 근거도 해시에 들어간다), 머리글 없는 표(표 하나가 한 단위), 표 밖의 모든 글, 시행일 글이 각각 한 단위다. `--csv` 는 연결 줄에 더해 **검수 전 단위를 한 줄씩**(종류 "검수 전 단위", 비고에 `단위 <id>`) 모두 싣고, 그 id 는 검수 파일의 `단위` 칸과 같은 이름이다.
`--csv` 는 미리 보기 전용이라 `--apply` 와 함께 쓰면 종료 코드 2 로 거절한다(검수 칸·검수 전 줄이 없는 CSV 가 나오지 않게). `--owner` 로 지정한 법은 범위(core)와 상관없이 전체에서 찾고, 현행 법률이 아닌 법령ID 는 실패(종료 코드 1)로 센다.
검수 절차(J1~J7): ① `relation:sync --kind penalty --owner <법령ID> --csv 파일.csv`(미리 보기)로 연결 결과와 검수 전 단위를 본다(사람이 결과를 보는 용도이고 받아들이는 입력이 아니다) → ② `relation:penalty-review-export --owner <법령ID> --out 검수.csv` 로 그 법의 지금 단위 전부와 목록에만 남은 옛 줄을 내보낸다. 칸: 상태(검수됨/검수 전/옛 줄)·단위·이름·해시·글 전체·시행일·조건·결정. 검수됨·옛 줄은 저장된 시행일·조건이 채워져 있다 → ③ 사람이 법령 원문과 한 줄씩 대조해 맞는 줄의 `결정`에 `검수`, 목록에만 남은 옛 줄은 `삭제`를 적고, 필요하면 별표 행의 `시행일`(YYYY-MM-DD)·`조건`을 고친다. 빈칸은 그대로 둠(검수됨은 유지, 검수 전은 계속 검수 전) → ④ `relation:penalty-accept --owner <법령ID> --file 검수.csv` 로 받아들인다. 내보낸 뒤 글이 바뀌었거나(해시가 지금 단위에 없음), 파일의 해시와 글이 맞지 않거나, 시행일·조건이 적힌 옛 줄을 `삭제`로 정하지 않은 채 같은 별표의 검수 전 줄을 `검수`하려 하면(파일에서 그 옛 줄을 지워도 같다) 아무것도 쓰지 않고 종료 코드 2 로 그 줄을 보인다. 줄의 신원은 (법, 별표 또는 조·항, 해시)라 행 번호가 밀려도 같은 글이면 시행일·조건이 유지되고 저장할 때 지금 번호로 다시 적는다. 저장은 임시 파일에 쓴 뒤 바꿔 끼워 전부 되거나 전혀 안 된다. 별표 시행일 글이 새 글이면 그 별표에서 시행일·조건이 적힌 모든 줄을 같은 파일에서 다시 `검수`로 정해야 받아들이고, 그 전에는 그 줄들을 연결하지 않는다. ⚠️ 검수 파일(CSV)을 엑셀에서 고치면 `시행일` 칸이 날짜 서식(예: 2027. 1. 1.)으로 바뀌어 거절될 수 있으니 `시행일`·`해시`·`글 전체` 칸은 **텍스트로 두고**(칸 서식을 "텍스트"로, 또는 메모장·VS Code 로 편집) 저장할 때 UTF-8 CSV 로 둔다 → ⑤ 바뀐 `penalty_reviewed.json` 을 PR 로 올려 리뷰한다. 목록이 바뀌면 다음 일일 실행에서 그 법의 문서를 다시 계산한다. 법령이 개정돼 `review_needed` 가 뜨면 ①부터 다시 한다.

**대법원 변경 표시 후보**(`relation:change-candidates --out 파일.csv`, 읽기 전용): `case` 의 대법원 전원합의체 판결문 "…변경하기로 한다" 문장에서 (변경한 판결, 변경된 판결) 후보를 CSV 로 낸다. 저장하지 않는다. 사람이 `status`(`pending`→`confirmed`/`rejected`)·`reviewer`·`reviewed_at` 을 채운 목록만 이후 표시에 쓴다(`scope=partial` 은 일부 변경 가능성).

- 다시 계산하는 때: 수동 명령은 문서가 없거나 주인 판본(MST)·하위 법령 판본·파서 판이 바뀐 경우, 일일 단계는 매번(간선 해시가 다를 때만 저장). 새 간선 수가 옛 문서의 50% 미만이면 바꾸지 않는다(급감 보류, 볼 때마다 WARN — 정말이면 `relation:sync --owner <법령ID> --force`, 미리 보기 → `--apply`). **3회차 보류는 일일 단계의 위임·체계도만 한다(벌칙은 빠진 연결을 그날 바로 뺀다. 수동 `relation:sync` 는 빠진 간선을 바로 반영).** 일일 단계에서 저장된 간선이 새 결과에 없으면(판본이 바뀌었어도) 그 간선은 남긴 채 추가·보충만 반영하고 문서의 `held` 에 간선마다 `edge`(무엇을 잇는지)·`count`·`since`·`last` 를 남긴다. `count` 는 날짜가 아니라 **그 법을 실제로 검사한 회차**다: 검사에서 빠져 있으면 +1(같은 날 재실행은 그대로), 다시 있으면 기록 삭제, 검사하지 못한 날(시간 상한·점검·실패·미실행)은 변화 없음. 3회차가 된 간선은 뺀다. 범위 안 상위 법 체계도를 하나라도 받지 못하면 그 실행은 위임을 모두 건너뛰고 실패로 센다. **수동 실행은 `--owner` 를 줘도 범위(`--scope`, 기본 core) 전체의 상위 법 체계도를 읽는다**(이름이 일일 단계와 같아야 간선이 같다). `--scope all` 은 호출이 많고 하나라도 실패하면 위임이 모두 건너뛰어지므로, 보통은 기본 범위에서 `--owner <법령ID>` 를 쓴다. 수동 `sync` 는 판본(주인·하위 법령·파서)이 바뀐 문서만 다시 계산한다. 판본이 같은데 빼야 할 간선이 있으면 `--recheck`(급감 막이 유지)를 쓴다. 일일 단계에서는 개정으로 없어진 연결도 최대 3회 검사 동안 남는다. WARN 은 새 간선이 보류에 든 날과 뺀 날. 빈 칸(항·원문)이 채워진 간선은 빠진 것으로 보지 않는다.
- 실패(API 오류·모양 이상)는 그 법령만 건너뛰고 옛 문서를 유지한다. 수집 실패(`total_failed`)로 세지 않고 일일 요약 `🔗` 줄만 WARN으로 만든다.
- 키 없는 대상(제목 없는 "법/영 제N조"·위임자치법규·체계도 자치법규)과 「법령명」 없는 인용은 저장하지 않고 문서 `counts.skipped`와 요약 줄에 건수만 남긴다.
- 처음 채우는 순서: `init-indexes` 미리 보기 → (승인) `--apply` → `sync` 미리 보기(18건) → 검수 → `sync --apply` → 설정을 켜는 별도 PR.

### 지정 문서 수집 (기본=쓰기)
| 작업 | 하는 일 | 예 |
|---|---|---|
| `scrape:law` · `scrape:adrule` · `scrape:case` · `scrape:judgment` | 상세 URL 하나를 수집해 저장 | 미리 보기 `python3 manual.py scrape:law "<URL>" -d 1492000 -o test --no-db` → 저장 `… --yes` |
| `cherry-pick:law` | `TARGET_LAWS`(파일 안 목록)의 법령을 찾아 수집 | `python3 manual.py cherry-pick:law "근로기준법" --yes` |

여러 건을 한꺼번에 다시 받을 때는 수동 도구 대신 일일 실행과 같은 경로를 쓴다: `python3 crawl.py --mode update --scraper <이름>` (DB에 있는 문서는 건너뜀, 실패는 결과에 남음).

### 자료 넣기
| 작업 | 등급 | 하는 일 |
|---|---|---|
| `pdf-ingest` | 기본=쓰기 | PDF 디렉터리(`--pdf-dir` 또는 환경변수 `PDF_DB_DIR`, 하위 `판례`·`행정해석`·`결정례`)의 PDF를 chat_generation으로 파싱해 넣는다. `--type 판례 --dry-run`으로 먼저 확인 |
| `pdf-reparse` | 기본=미리보기 | 이미 넣은 PDF 문서를 지금 파서로 다시 파싱(아래 "PDF 다시 파싱") |
| `scope:review` | 기본=미리보기 | 수집 범위 '검토 대기' 보관함 공용 도구(판정 값 in·review·out). 판례는 `--collection case`(`case_screened_out`): `list` 목록 md 표, `migrate` 옛 규칙 판의 제외·검토 대기 기록(B 는 판 3 미만, A 는 판 2 미만)을 상세 페이지를 다시 읽어 재판정(통과하면 case 저장, 본문을 못 읽은 판 1 B 1~2회는 저장된 점수로 검토 대기), `admit --ids 167717 …` 예은 님이 고른 판례를 case 에 저장(사람 결정 `manual_verdict='in'`, 규칙 판·재수집에도 유지), `reject --ids …` 검토 대기 판례를 '넣지 않음'(`manual_verdict='out'`)으로 닫기. 쓰기는 `--apply`. 인권위·개인정보위 결정문은 `--collection nhrck_decision`·`ppc_decision`(`lawgokr_scope_checks`): `list`(검토 대기 md 표, 저장됐지만 지금 기준 제외 건 포함), `admit --ids nhrck_2782 …`(판정 없이 저장, 사람 결정 `manual_verdict='in'`·판 번호와 무관), `reject --ids …`(검토 대기이거나 기록 없는 건을 `manual_verdict='out'` 으로, 저장된 문서는 거절), `migrate` 없음 |
| `move:adrule-history` | 기본=미리보기 | 고시 연혁 `adrule_history` 를 `adrule` 옛 판본 행으로 옮긴다(아래 "고시 연혁 옮기기") |
| `import:adrule-history` | 기본=미리보기 | 행정규칙 과거 버전을 `adrule` 옛 판본 행으로 넣는다(아래 "행정규칙 과거 버전") |
| `import:law-history` | 기본=미리보기 | 핵심 법령 18건의 과거 시행본(행위시법)을 `law` 옛 판본 행으로 넣는다(아래 "법령 과거 시행본", 설계 `docs/law-history-backfill.md`) |
| `fix:adrule-attachment-body` | 기본=미리보기 | 화면 글만 저장된 행정규칙을 첨부 원문으로 다시 넣는다(아래 "본문이 첨부에 있는 행정규칙") |

`pdf-ingest`는 DB에 이미 있는 파일(`metadata.source_file`)은 건너뛴다. 이미 넣은 문서를 고치려면 `pdf-reparse`를 쓴다.

#### 행정규칙 과거 버전 (`import:adrule-history`)

해마다 새로 고시되는 행정규칙(산재보험료율·보상기준 금액·최저임금 고시 등)의 지난 버전을 근거로 인용할 수 있게 넣는다. 일일 크롤링은 현행·시행예정만 켜 두기 때문이다.

- 저장 위치는 `adrule` 의 **옛 판본 행**(`metadata.is_active=false`·`history=true`, 임베딩 칸 없음)이다. 현행 판정·시행예정 비교는 켜진 행만 읽는다. 서버가 이 행을 고시 연혁으로 읽어 **공개**하므로, 본문은 메모리에 먼저 받아 온전히 읽은 판본만 넣는다.
- 넣지 않고 실패로 세는 판본: 저장 실패·일부 추출(`save_incomplete`·`pdf_extraction_status=partial`)·행정규칙ID 확인 실패·본문과 연혁의 시행일 불일치, 본문이 "별지(N)와 같다"인데 그 번호의 별지가 저장 행에 없는 경우(별표로는 대신하지 않는다). 다음 실행에서 다시 시도한다.
- **본문 자료 별지**(산재보험료율 요율표, crawler#99): 저장 본문(첨부 원문이 본문인 고시는 그 글)이 "별지(N)와 같다"로 내용을 넘기고, 제목이 서식·삭제가 아니며, 작성자 빈칸(서명·귀하·접수번호 등)이 없는 `별지` 는 일일 수집·`fix:annex` 가 별표 행으로 저장한다(`annex_units.is_data_form_unit`). 번호는 `별표-별지N`(번호 없으면 `별표-별지`), 제목은 `[별지 N] …` 다. 빈 서식 판정은 작성자 빈칸과 '표의 데이터 칸이 모두 빔'이고, API 별표 글(`별표내용`)과 저장할 파일 글에 모두 적용한다. 파일 결과별 처리는 `lawgokr_annex._form_verdict` 의 표를 따른다. 요약: API 글(제목 줄 말고도 내용이 있는 것)이 있으면 파일 글이 없거나 파일 표가 비어도 API 글을 저장한다(`api_text`). 그 밖의 별지는 빈 서식이라 뺀다.
  - **이미 저장된 문서는 `fix:annex --collections adrule --only missing --doc-id <doc_id> --apply` 를 한 번 돌린다.** 일일 수집은 시행일이 같으면 다시 받지 않고, 일일 별표 대조는 별표 목록(`admbyl`, 별지 제외)으로 후보를 골라 별지만 빠진 문서는 잡지 않는다. 일일 대조는 자료 별지를 아예 다루지 않는다(새 고시는 저장 경로가 넣는다). 받아 보고서야 서식으로 드러난 별지를 날마다 다시 받지 않게 하려는 것이다.
- **행정규칙 `붙임`·`별첨` 단위**: 일일 수집이 `별표-붙임N`·`별표-별첨N` 행으로 저장한다. 이미 저장된 문서는 시행일이 같아 다시 받지 않고 일일 별표 대조 후보(별표 목록)에도 없으므로 `python3 manual.py fix:annex --collections adrule --only missing --doc-id 2100000231384 --doc-id 2100000229118`(미리 보기) 뒤 `--apply` 를 붙여 한 번 채운다. 추출 서버가 필요하다.
  - `2100000229118`(제로에너지건축물 인증기관)은 저장 본문이 첨부 고시 PDF 에서 읽은 것이고 그 PDF 안에 별첨 표가 함께 들어 있다. 별첨 행을 채우면 같은 표가 본문과 별첨 행에 있다. 본문을 다시 저장(`fix:adrule-attachment-body`)해도 같은 PDF 를 읽으므로 없어지지 않아, 따로 돌릴 단계는 없다.
  - 붙임·별첨 단위의 파일이 첨부에도 **같은 파일 식별자(flSeq)** 로 올라온 경우에만 본문에서 뺀다. 식별자가 다른 사본은 빼지 않아 중복 저장될 수 있다.
- law.go.kr 연혁 검색(`nw=2`)에서 같은 행정규칙ID의 확정 고시만 고른다. "…안 고시"(결정 전 공고), 적용 종료일이 오늘 이후인 판본(현행·시행예정은 일일 수집 몫), 자기 시행일에 뒤 발령본으로 바뀐 버전, 이미 `adrule` 에 있는 버전은 넣지 않는다.
- **기존 행은 지우거나 교체하지 않는다.** `adrule` 에 이미 있는 판본(행정규칙ID 나 doc_id 로 찾는다)은 다시 넣지 않는다.
- 일일 수집이 꺼 둔 판본은 '이미 있음(꺼진 판본 N건)'으로 알리기만 한다(서버 연혁에는 `history` 표시가 있는 행만 보인다).
- 같은 시행일의 앞 발령본이 이미 연혁에 있으면 뒤 발령본은 보류한다. 같은 시행일 판본 가운데 발령일자가 빠진 것이 있으면 순서를 추정하지 않고 그 판본들과 바로 앞 판본을 보류한다. 같은 시행일의 뒤 발령본이 있는 저장 판본(켜진 행·꺼진 행)은 '정리 대상'으로 알리기만 한다.
- **보류**(별지 표 누락·위 경우)는 설계상 거절이라 종료 코드에 넣지 않는다. 실패(조회·읽기·저장)는 종료 코드 1.
- `--annual` 은 판본 시행일 사이가 397일(1년 + 한 달)을 넘는 규칙을 **통째로 실패**로 두고 넣지 않는다(검색이 중간 판본을 놓치면 앞 판본의 종료일·다음 판본이 틀린다). 지금 목록 6종은 모두 통과하므로 종료 코드 0 이 정상이고, 실패가 나오면 새 빈틈이나 조회 오류다.
- 각 행에 `effective_to`(다음 버전 시행일 전날)·`superseded_by`(다음 버전 doc_id)·`history: true`를 남긴다. 같은 행정규칙ID의 연혁 행은 시행일 순으로 `version`·`previous_version_id` 를 잇고(`move:adrule-history` 와 같은 함수), 이미 있던 연혁 행은 이 두 값(과 `current_version`)만 바뀔 수 있다. 현행 행은 바꾸지 않는다. 연혁 표시는 판본의 행을 모두 넣은 뒤에 켜고, 넣다 실패하면 이번에 넣은 행을 되돌린다. 새 판본의 적용 기간이 저장된 연혁 판본과 겹치면 새 판본을 '불일치' 보류한다(저장 행은 고치지 않는다). 중단 저장이 남은 판본(되돌릴 수 없거나 이번에 다시 쓰지 못한 것)은 종료 코드 1이다. 프로세스가 끊겨 `history_pending` 이 남은 판본은(일부 행이 이미 공개됐을 수 있다) 다음 `--apply` 가 **그 판본을 다시 쓰기 직전에** 그 실행이 넣은 행 전체를 백업(`removed_interrupted` 줄)하고 지운다. 이번에 다시 쓰지 않으면(읽기 실패·보류·대상 밖) 남겨 두고 '보류'로 알린다 — 원인을 고쳐 다시 돌린다. 모든 행이 이 도구가 넣은 것이 아니면 건드리지 않고 알린다. 다음 판본을 이번에 넣지 못하거나(실패·보류) `adrule` 에도 이번 삽입에도 없으면 앞 판본도 보류하고 계획·결과에 사유를 적으며, 최신 판본부터 넣는다. 같은 명령을 다시 돌리면 사슬을 맞춘다(넣을 판본이 없어도 맞춘다).
- `--annual` 은 산재·임금 연도 고시 6종(`history_import.ANNUAL_NOTICES`)을 2015년 이후 적용분까지 다룬다. 한 규칙만 넣을 때는 `--adrule-id`·`--query`.
- **연혁에 보이지 않는 꺼진 판본 2건**(출산전후휴가 급여등 상한액 55577. 일일 수집이 꺼 둔 행이라 이 도구는 건드리지 않는다. 연혁 표시 방식은 따로 설계한다): `2100000271634`(시행 2026-01-01), `2100000285290`(시행 2026-09-18).
- **원문 확인 뒤 따로 넣을 대상 9종**(2026-12-09 연혁 검색에서 판본 사이가 비어 `--annual` 에서 뺐다). law.go.kr 원문으로 판본이 빠지지 않았는지 확인한 규칙만 `--adrule-id <ID> --query '<검색어>' --since-year 2015` 로 넣는다(이 경로는 빈틈 검사를 하지 않는다).

  | 사유 | 행정규칙ID | 이름 | 검색어 |
  |---|---|---|---|
  | 해마다 바뀌지 않는 것으로 보임(2년 넘는 간격) | 22274 | 직업재활급여 상한금액 | 직업재활급여 |
  | 〃 | 22268 | 간병급여 지급기준 | 간병급여 |
  | 〃 | 2002140 | 간병료 지급기준 | 간병료 |
  | 〃 | 38067 | 임금채권보장법 사업주 부담금비율 | 임금채권 |
  | 2016년판이 검색에 없음 | 22258 | 건설공사의 노무비율 | 노무비율 |
  | 〃 | 2036035 | 건설업 월평균보수 | 건설업 월평균보수 |
  | 〃 | 2035216 | 근로자의 기준보수 | 기준보수 |
  | 2024년판이 없음(2023-07 → 2025-01) | 85986 | 노무제공자 직종별 산재보험료율 | 노무제공자 직종별 산재보험료율 |
  | 〃 | 85988 | 노무제공자 최저 휴업급여 보장액 | 최저 휴업급여 |
- 기본은 계획만, `--extract` 는 본문까지 읽어 행 수·크기를 보고(쓰기 없음), `--apply --backup <새 파일 | ->` 로 저장한다. 되돌리기(별도 승인): 백업(확장 JSON, `_id` 형 유지)의 `_id` 가 있고 `relink` 표시가 없는 줄의 `_id` 를 지운다(`removed_interrupted` 줄은 반쪽 저장이라 되살리지 않는다). 기존 연혁 행의 사슬이 바뀐 실행이었으면(`relink: true` 줄) 그 행은 `before` 값으로 `$set` 한다. 줄은 `bson.json_util.loads` 로 읽는다(`_id` 가 `{"$oid": …}` 형식).
- **저장 행 때문에 보류가 이어질 때(수동 정리, 운영 삭제라 별도 승인)**: "같은 시행일의 X 가 이미 연혁에 있음"(뒤 발령본과 그보다 옛 판본이 줄줄이 보류)·"불일치: 저장된 판본 X 와 적용 기간이 겹침"은 이 도구가 저장 행을 고치지 않아 스스로 풀리지 않는다. ① law.go.kr 에서 어느 값이 맞는지 확인한다 ② `adrule` 의 `{doc_id: X, "metadata.history": true}` 행을 `bson.json_util.dumps` 로 파일에 백업한 뒤 지운다 ③ `import:adrule-history` 미리 보기에서 X(필요하면)와 보류가 풀린 판본을 확인하고 `--apply` 한다.
- 본문은 일일 크롤링과 같은 경로(상세 페이지 + 첨부 원본 추출)라 추출 서버가 필요하다. 운영에서는 크롤러 ECS 태스크로 돌린다.

```bash
python3 manual.py import:adrule-history --annual                    # 계획만
aws ecs run-task --cluster my-roum-cluster --task-definition roeum-crawler --launch-type FARGATE \
  --network-configuration '<예약과 같은 서브넷·보안그룹>' \
  --overrides '{"containerOverrides":[{"name":"crawler","command":["python3","manual.py","import:adrule-history","--annual","--apply","--backup","-"]}]}'
```

#### 법령 과거 시행본 (`import:law-history`)

핵심 법령 18건(근로기준법·최저임금법·퇴직급여법·남녀고용평등법·고용보험법·산업안전보건법과 각 시행령·시행규칙)의 2015년 이후 과거 시행본을 `law` 컬렉션에 **옛 판본 행**(`is_active=false`, `metadata.history=true`)으로 새로 넣는다. 새 판본이 저장된 판본 앞에 붙으면 저장된 연혁 행의 사슬 칸 3개만 다시 매긴다(현행·보관 행·본문·해시는 불변, 이전 값은 백업에 남김). 법제처 공식 Open API(`eflaw`)만 쓰며 추출 서버가 필요 없다. 규칙·서버 영향·되돌리기: `docs/law-history-backfill.md`.

- 미리 보기(기본)는 법령별 시행본 수·행 수·문서 크기(벡터 포함 추정)·겹침과 사슬 연결 표본을 출력한다. `--cache-dir` 에 상세 응답을 저장해 두면 저장 실행이 같은 응답을 쓴다. 법제처 호출은 시행본마다 1번(약 420번, 호출 사이 `--pause` 초)이라 수십 분 걸린다.
- `--apply` 는 `--backup <새 파일>`(넣은 행의 `_id` 목록)이 필수이고, 계획에 실패(법령ID를 정하지 못한 이름, 연혁 목록이 0건인 법령(응답 이상), 시행일·일련번호를 못 읽은 목록 행, 넣을 행이 있거나 저장 행이 없는 시행본의 응답에서 읽지 못한 조문·별표)가 있으면 저장하지 않고, 미리 보기도 종료코드 1이다. 개정 이력이 없는 법령(목록에 이 법령 행은 있으나 넣을 연혁 시행본 0), 본체가 없는 시행본(`no_body`), 문서 단위 칸의 알 수 없는 모양·해석 예외는 다시 받아도 같아 실패가 아니다(건수만 보이고 `--apply` 를 막지 않는다. 서식 목록·조문 단위·링크를 못 읽은 시행본은 실패다. 분류는 `docs/failure-classification.md`). 다시 실행하면 빠진 행만 채운다.

```bash
python3 manual.py import:law-history --cache-dir /tmp/law-history-cache                # 미리 보기(운영 DB 읽기만)
python3 manual.py import:law-history --law "최저임금법 시행령" --limit-versions 2       # 한 법령만 시험
python3 manual.py import:law-history --no-db --cache-dir /tmp/law-history-cache        # DB 없이 크기만
python3 manual.py import:law-history --cache-dir /tmp/law-history-cache --apply --backup law-history-backup.jsonl
python3 manual.py import:law-history --undo law-history-backup.jsonl                  # 백업으로 되돌리기 미리 보기(실행은 --apply)
```

#### 고시 연혁 옮기기 (`move:adrule-history`, crawler#69 P1-2)

`adrule_history` 의 고시 과거 버전을 법령 옛 판본(`import:law-history`)과 같은 원칙으로 `adrule` 컬렉션의 **옛 판본 행**(`metadata.is_active=false`·`history=true`)으로 옮긴다. 법제처를 다시 부르지 않고 DB 안에서 행을 옮기므로 추출 서버가 필요 없다.

- 옮길 행: `adrule_history` 의 켜진 행을 문서(`doc_id`) 단위로 고른다. 켜진 행이 없거나(추출 실패로 꺼 둔 버전) 일부만 읽은 행(`save_incomplete`·`pdf_extraction_status=partial`)이 있거나 `adrule` 에 같은 `doc_id` 가 이미 있는 문서는 건너뛰고 미리 보기에 이유를 낸다. 화면의 첨부 안내 문구("자세한 내용은 … 버튼을 이용")만 저장된 판본은 "본문 없음 보류"로 옮기지 않는다 — 이어서 그 행정규칙을 `import:adrule-history` 로 돌려 첨부 원문을 읽어 넣는다. 그때까지 앞 판본의 `superseded_by` 는 아직 연혁에 없는 판본을 가리킨다.
- `_id`·`doc_id`(행정규칙일련번호)·`chunk_id`·본문·`content_hash`·`source_version_id`·`effective_to`·`superseded_by` 는 그대로다. 같은 `_id` 를 쓰므로 다시 실행하면 빠진 행만 채운다. 임베딩 칸(`embedding`·`embedding_hash`·`embed_recipe`·`embedding_updated_at`·`is_searchable`)은 비운다. `metadata.moved_from="adrule_history"`·`history_run_id` 를 더한다.
- 사슬: 같은 행정규칙ID 안에서 시행일 순으로 같은 칸(chunk_id 에서 doc_id 를 뺀 것)의 앞 행 `_id` 를 `previous_version_id`, 순서를 `version`·`current_version`(1부터)로 매긴다. **현행 `adrule` 행은 바꾸지 않는다**(법령과 같은 안전 조건). 시간 순서는 `effective` 로 읽는다. 앞 판본이 나중에 옮겨지거나(추출을 고친 뒤) 더 옛 연혁이 더해지면, 저장된 연혁 행(옮긴 것·`import:adrule-history` 가 넣은 것)의 `version`·`previous_version_id` 만 다시 잇는다(바꾸기 전 값은 백업에 남긴다).
- 일일 흐름 보호: 현행 판정(`refresh_current_status_flow`)·시행예정 비교(`upcoming_diff_sync`)는 `is_active=true` 행만 읽고, 승격은 `is_active != false` 행만 켜므로 옮긴 행을 건드리지 않는다(시험: `tests/test_adrule_history_to_adrule.py`). 일일 수집의 "이미 수집" 판단(`get_crawled_effective_dates`)은 꺼진 행도 존재로 본다.
- 이 도구는 `adrule_history` 를 지우지 않는다(서버는 `adrule` 의 연혁 행을 읽는다). 되돌리기(별도 승인): 백업에서 `relink` 표시가 없는 줄의 `_id` 는 이번에 넣은 행이라 `adrule` 에서 `metadata.moved_from=adrule_history` 인 것만 지운다. `relink: true` 줄은 이미 있던 행이라 **지우지 않고** `before` 의 `version`·`current_version`·`previous_version_id` 로 되돌린다. 백업 줄은 `bson.json_util.loads` 로 읽는다 — `_id` 가 문자열이 아니라 `{"$oid": …}` 형식이라 `json.loads` 로 읽은 값을 그대로 조건에 넣으면 아무 행도 안 잡힌다.
- `--apply` 는 `--backup <새 파일 | ->` 이 필수다(`-` 는 ECS 일회성 실행용 `BACKUP_JSONL` 로그 줄).

```bash
python3 manual.py move:adrule-history                                  # 미리 보기(운영 DB 읽기만)
python3 manual.py move:adrule-history --apply --backup adrule-history-move-backup.jsonl
```

#### 본문이 첨부에 있는 행정규칙 (`fix:adrule-attachment-body`)

law.go.kr 화면이 표를 그림으로 싣거나("1. 최저임금액 [그림]") "자세한 내용은 상단 메뉴 … 버튼을 이용하십시오"만 보여 주는 행정규칙은
화면 글만 저장하면 금액·기준표가 빠진다. 수집기는 상세 API로 이런 문서를 알아보고(조문 형식이 아닌 본문의 그림, 또는 첨부 안내 문구)
첨부 중 고시 원문을 읽는다(별표·이유서·신구조문 대비표·검토 의견서는 뺀다, 안(案) 이름은 다른 후보가 없을 때만, 같은 파일은 PDF 우선).
원문 첨부를 못 읽으면 문서를 실패로 센다. 첨부 안내 문구뿐인데 원문 첨부가 없어도 실패다. 그림만 있고 원문 첨부가 없으면(장식 그림 등) 화면 글을 저장한다.
비정형 화면인데 상세 API 조회가 실패하면 판정할 수 없어 실패로 돌린다(다음 실행에서 다시 시도). 판정·고르기 규칙은 `scripts/adrule/logic/attachment_body.py`.

일일 수집은 시행일이 같으면 다시 저장하지 않으므로, 이미 화면 글로 저장된 현행 문서(`adrule`)는 이 도구로 한 번 다시 넣는다. `adrule_history` 문서는 공개 경로가 아니라 대상에서 빼고 수만 알린다.
저장은 일일 수집과 같은 경로이고, 성공한 문서는 이번에 쓰지 않은 옛 행을 끈다.
추출 서버가 필요하므로 운영에서는 ECS 태스크로 돌린다(위 `import:adrule-history`와 같은 `run-task`, 명령만 바꾼다).

```bash
python3 manual.py fix:adrule-attachment-body                       # 미리 보기: 대상 문서와 읽을 첨부
python3 manual.py fix:adrule-attachment-body --adrule-id 2002374   # 최저임금 고시만
python3 manual.py fix:adrule-attachment-body --apply
```

본문이 적용 기간을 밝히는 행정규칙("적용 기간 : 2027. 1. 1. ~ 2027. 12. 31.")은 저장할 때 끝나는 날(`metadata.effective_to`)을 싣는다
(시작일이 시행일과 같을 때만). 이미 저장된 현행 문서는 `fix:adrule-record-meta`가 같은 규칙으로 채운다.

#### PDF 다시 파싱 (`pdf-reparse`)

원본 PDF가 있는 곳(`--pdf-dir` 또는 환경변수 `PDF_DB_DIR`으로 지정)에서 실행한다. 파서는 `CHAT_GENERATION_URL`의 chat_generation이다.

```bash
python3 manual.py pdf-reparse --pdf-dir <PDF 디렉터리> --type 행정해석 --limit 20     # 미리 보기: 상태·글자 보존율·표 수 변화
python3 manual.py pdf-reparse --doc-id <doc_id>              # 한 건만
python3 manual.py pdf-reparse --apply                        # 지난 파싱이 불완전한 문서 전부 저장
python3 manual.py pdf-reparse --include-complete --apply     # complete 였던 문서까지(표 인식 개선 반영)
```

- 대상: `metadata.source_type=pdf` + `metadata.pdf_retry_needed=true`(지난 파싱이 partial).
- 문서·청크 ID와 청크 수는 그대로, 본문만 바꾼다. 새로 읽은 글이 없거나 35% 넘게 줄면 기존 문서를 유지한다. 한 문서는 트랜잭션 하나로 바꾼다.
- 임베딩: 기존 벡터는 남겨 둔다. 판례·행정해석은 대표 행의 `embedding_hash`를 지워 맥미니 03:30 `mongo_embed_refresh`가 새 본문으로 다시 임베딩한다. 결정례는 그 작업의 대상 컬렉션이 아니므로 다시 임베딩하려면 그 작업에 `decision`을 넣어 돌린다.
- OCR이 필요한 스캔 PDF는 chat_generation이 OpenAI OCR을 부른다(10-28 시험: 문서당 약 $0.002~0.013).

#### 빠진 별표·깨진 표 (`fix:annex`)

`law`·`adrule` 활성 문서 전부(일일 목록에 없는 타 부처 문서 포함)를 상세 API 와 대조한다. 문서마다 API 1번(약 640번, 15~20분).

- 빠진 별표: 일일 대조와 같은 경로로 별표 행만 새로 넣는다. 추출 서버가 필요하므로 ECS 태스크로 돌린다.
- 깨진 표: 저장된 별표 행의 본문·`content_hash`·`source_version_id`·`metadata.document_blocks`·`extraction_quality`·`updated_at` 만 제자리에서 바꾼다(`is_active`·`is_upcoming`·`version`·`previous_version_id`·`update_summary`·임베딩 칸은 그대로). `updated_at` 이 바뀌므로 공개 페이지·사이트맵 lastmod·서버 내보내기가 바뀐 문서로 본다. 검색 조각은 본문이 바뀐 것만 해시와 `updated_at` 을 바꾼다. 빠진 별표를 넣은 문서는 `total_articles` 를 바꾼 대표 행의 `updated_at` 도 갱신한다(본문이 그대로라 해시는 두고, 이 두 칸은 `--backup` 에 남지 않는다). 야간 임베딩 작업은 `content_hash` 가 `embedding_hash` 와 달라진 행을 다시 임베딩한다. 긴 별표는 검색 조각을 새 본문으로 다시 나누고, 짧아져 더 나누지 않으면 `metadata.search_part_count` 를 지운다. 추출 서버가 필요 없어 로컬에서 돌릴 수 있고, `--backup` 파일(바꾸기 전 행, 벡터 포함)이 필수다.
- 상세 응답의 별표를 다 읽지 못한 문서(깨진 원소·링크 값 등)는 넣기·표 복원을 **하나도 하지 않고** 실패로 센다(같은 번호의 별표 순번이 밀려 다른 별표를 고칠 수 있다). 미리 보기도 종료코드 1이다. 본체가 없는 응답(`no_body`)은 오류도 번호 불일치도 아니라 `warnings` 건수다. 파일 없는 삭제 자리와 추출하지 않는 형식(zip·xlsx 등)의 첨부는 실패가 아니다.
- 복원 보류: PDF 추출 결과의 글자(머리 줄·표 앞뒤 문단·'비고'·각주 포함)가 복원본에 하나라도 없으면 그 별표는 고치지 않는다(쪽마다 되풀이된 표 머리 줄과 가운뎃점 모양 차이는 제외). 미리 보기의 '복원 보류' 줄에 사유가 나온다.
- 반영하면 공개 법률 페이지 갱신 신호(`LEGALDB_DISPATCH_TOKEN`)를 보낸다. 토큰이 없으면 건너뛰었다고 출력하며, 다음 일일 실행이 같은 신호를 보낸다.
- **이미 저장된 깨진 표를 고치는 길은 이 명령(`--only tables --apply --backup`)뿐이다.** 일일 실행은 저장된 별표 행의 표를 고치지 않는다. 새 판이나 그 판에 없던 별표만 되살려 저장하고, 같은 판을 다시 저장할 때 복원 없이 저장된 별표는 PDF 결과 그대로 둔다(이미 되살려 저장한 별표는 다시 되살려 유지한다).
- **인용 영향:** 고친 행은 본문이 바뀌므로 `content_hash`·`source_version_id` 가 바뀐다. 서버의 인용 확인은 저장 당시 `contentHash` 로 판본을 찾으므로, 그 행을 인용한 옛 답변은 '내용 바뀜'으로 보일 수 있다(금액·글이 같아도 표 모양이 바뀐 것). `--backup` 파일에 바꾸기 전 행이 남는다.
- 시행 예정본의 신구 대비(`update_summary`)는 다음 일일 실행이 다시 만든다. 현행본·예정본 중 한쪽만 고쳐져 있어도 표 서식 차이는 '변경 없음'이다(README '신구 대비의 별표 비교').

```bash
python3 manual.py fix:annex                                        # 미리 보기: 문서별로 넣을 별표와 복원할 표
python3 manual.py fix:annex --only tables --doc-id 270551          # 한 문서의 표만
python3 manual.py fix:annex --only tables --apply --backup annex-tables-backup.jsonl
python3 manual.py fix:annex --only missing --apply                 # ECS run-task (위 import:adrule-history 와 같은 방식)
```

#### 칸 안 줄바꿈이 흩어진 요율표 (`fix:annex-wrapped`)

두 단 표에서 한 칸만 두 줄이면 PDF 추출이 그 행의 다른 칸을 두 줄 사이에 끼워 둔다(2024년도 산재보험료율 "금속제련업 10 6"). 새로 읽는 별표는 수집 때 API 선 그림과 대조해 잇고, 이미 저장된 행(연혁 판본 포함)은 이 도구로 고친다. 낱말 끝만 넘어간 칸(두 줄, 둘째 줄 4자 이하)이고 선 그림의 칸 줄바꿈과 저장 글의 줄이 정확히 맞는 곳만, `content` 와 `document_blocks` 를 함께 바꾼다. 붙일지 띄울지 글에서 확인하지 못하거나 블록 쪽이 같은 수만큼 맞지 않으면 그 행은 건드리지 않는다. 검색 조각으로 나뉜 행은 알리기만 한다.

```bash
python3 manual.py fix:annex-wrapped                                  # 미리 보기: 바뀌는 행과 전후 줄
python3 manual.py fix:annex-wrapped --doc-id 2100000234686 --apply --backup annex-wrapped-backup.jsonl
```

#### 별표 본문 `<br>` 정리 (`fix:annex-text`)

`law`·`adrule` 활성 별표 행(대표 행과 검색 조각)의 본문에 남은 `<br>`을 걷어 낸다. 표 칸 안은 공백 하나, 표 밖은 줄바꿈이다(`scripts/utils/annex_text.py`, 새로 저장하는 별표에도 같은 함수를 쓴다). 글자·숫자는 그대로이고 `document_blocks` 표 구조는 건드리지 않는다. API·추출 서버 호출이 없어 DB만 읽고 쓴다.

- 바뀐 행은 `content`·`content_hash`·`source_version_id`·`metadata.updated_at` 을 갱신한다. 야간 임베딩 작업이 `content_hash` ≠ `embedding_hash` 인 행을 다시 임베딩한다(미리 보기에 재임베딩 대상 검색 행 수가 나온다). 인용 영향은 `fix:annex` 와 같다(`contentHash` 가 바뀜).
- 미리 보기는 고치지 못하는 것의 건수도 센다: 깨진 수식 글자(U+E000~F8FF, 원본 PDF 글꼴 문제), 문단 추출 `needs_review`, 못 읽은 쪽(`unread_page_numbers`). 지우거나 숨기지 않는다.
- `--apply` 에는 바꾸기 전 본문을 남길 `--backup <새 파일>` 이 필수다.

```bash
python3 manual.py fix:annex-text                                   # 미리 보기
python3 manual.py fix:annex-text --apply --backup annex-text-backup.jsonl
```

#### 깨진 기호·못 읽은 쪽 다시 추출 (`fix:annex-reextract`)

`law`·`adrule` 활성 별표 중 본문에 깨진 기호(U+E000~F8FF)가 있거나 못 읽은 쪽(`unread_page_numbers`·`page_recovery`)이 있는 것을 원본 PDF(Open API 별표 파일)에서 다시 추출해 제자리에서 고친다. 글자 대응표(코드 → 글자)는 만들 수 없다: 한글 문서 프로그램 글꼴이 글자 대응 정보 없는 부분집합 글꼴이라 같은 `U+F000` 이 여는·닫는 따옴표처럼 서로 다른 글자이고 코드의 뜻도 글꼴 부분집합마다 다르다(자세한 설명은 `scripts/core/annex_reextract.py`). 그래서 추출 서버의 이미지 인식으로 다시 읽는다.

- 기본은 **목록만**(DB 읽기, 서버·API 호출 없음): 대상 별표·이유·읽을 쪽 어림·비용 어림·재검토 필요(`needs_review`) 행 수.
- `--extract`: 원본을 받아 다시 읽고 별표마다 깨진 기호·못 읽은 쪽·재검토 표시 전후와 실제 비용을 보인다. DB 쓰기 없음. 이미지 인식은 Anthropic 유료 API(haiku, 쪽당 약 $0.002 어림)라 `--doc-id` 로 좁혀 먼저 본다.
- `--apply --backup <새 파일>`: 같은 읽기 뒤 **저장 대상만** 반영한다. 깨진 기호·못 읽은 쪽이 줄고 어느 쪽도 늘지 않으며 본문이 절반 아래로 줄지 않은 별표만 저장 대상이고, 나머지는 보류다. 본문·`content_hash`·`document_blocks`·`extraction_quality`·`unread_page_numbers`·`pdf_extraction_status`·`updated_at`·검색 조각을 바꾸고 `is_searchable`·`is_active`·`version`·임베딩 칸은 그대로다(야간 임베딩이 다시 임베딩).
- 추출 서버가 필요하다(`DOCUMENT_EXTRACTION_URL`). 운영 ECS 의 추출 컨테이너가 쓰는 이미지와 같은 버전인지 확인한다.

```bash
python3 manual.py fix:annex-reextract                              # 목록
python3 manual.py fix:annex-reextract --extract --doc-id <doc_id>  # 한 문서 미리 보기(유료 호출)
python3 manual.py fix:annex-reextract --apply --backup annex-reextract-backup.jsonl
```

ECS 일회성 실행(`aws ecs run-task` 명령 덮어쓰기)은 끝나면 파일이 사라지고 크롤러 태스크에 태스크 역할(S3 권한)이 없으므로 `--backup -` 를 쓴다. 저장 전 행이 로그 그룹 `/ecs/roeum-crawler` 크롤러 스트림에 `BACKUP_JSONL <json>` 줄로 남는다(행마다 한 줄, 벡터 포함, 로그 보존 30일 — 적용 뒤 바로 내려받아 보관). 복원용 파일: `grep -h BACKUP_JSONL <내려받은 로그> | sed 's/^.*BACKUP_JSONL //' > backup.jsonl`.

#### 산재 3종 초기 적재 (`datagokr:sync`, roeum-work#82)

기본은 미리 보기(DB 읽기만)이고 `--yes` 를 줘야 쓴다. 저장은 `--dataset` 하나씩 한다. 환경 변수: `MONGODB_URI`, `DATA_GO_KR_SERVICE_KEY`.

```bash
python3 manual.py datagokr:sync                                            # 4단계 미리 보기
python3 manual.py datagokr:sync --dataset review --yes                     # 1) 심사결정서
python3 manual.py datagokr:sync --dataset moleg --limit 1500 --yes         # 2) 법제처 산재판례(남은 것이 0 이 될 때까지 반복)
python3 manual.py datagokr:sync --dataset rulings --yes                    # 3) data.go.kr 보충(2 가 끝나야 저장)
python3 manual.py datagokr:sync --dataset disease --limit 5000 --yes       # 4) 질병판정서(나눠서 반복)
```

- 2)·3)은 서버가 `metadata.public_hidden` 을 거르는 수정이 운영에 반영된 뒤에만 `--yes` 로 실행한다(짧은 판결이 숨김 표시로 저장된다).
- `--limit` 으로 나누면 마지막 실행(남김 0, 실패 0)에서만 `metadata.source_total` 이 남고, 그때부터 일일 증분이 돈다.
- 되돌리기(운영 DB 삭제라 미리 건수 확인 후): 새 컬렉션 2개는 컬렉션 삭제. `case` 는 `metadata.acquisition_source` 가 `data_go_kr_comwel`(보충분) 또는 `moleg_comwel`(법제처분)인 행 삭제, `metadata.superseded_by` 로 끈 행은 `is_active` 를 되살린다. `case_screened_out.case_keys` 는 남겨도 된다.

### 데이터 정비 (문단·텍스트 정리)
| 작업 | 등급 | 하는 일 |
|---|---|---|
| `fix:annex-reextract` | 기본=목록 | 깨진 기호·못 읽은 쪽 별표를 원본에서 다시 추출(위 "깨진 기호·못 읽은 쪽 다시 추출") |
| `fix:annex-wrapped` | 기본=미리보기 | PDF 추출이 흩어 놓은 별표 칸 안 줄바꿈을 API 선 그림으로 잇는다(연혁 판본 포함) |
| `fix:annex-text` | 기본=미리보기 | 별표 본문의 `<br>` 흔적 정리와 못 고치는 품질 문제 건수 확인(위 "별표 본문 `<br>` 정리") |
| `fix:annex` | 기본=미리보기 | 빠진 법령·행정규칙 별표를 채우고 깨진 표를 법령 API 선 그림으로 되살린다(위 "빠진 별표·깨진 표") |
| `fix:law-meta` | 기본=미리보기 | 법령(`law`) 켜진 문서마다 상세 API(`target=law&MST=`)를 한 번 불러 **대표 행**(별표 아닌 조문 행 중 `article_index` 가 가장 앞선 행, 문서당 하나)의 `metadata` 에 `addenda`(부칙)·`revision_reason`(제개정이유)·`abbreviation`(약칭)·`contact_departments`(담당부서·전화)·`article_effective_dates`(문서 시행일과 다른 조문 시행일)·`deleted_articles`(삭제 조 `article_number`·`deleted_on`, 시행 전이면 `effective`)·`forms`(별지 서식 목록 `number`·`title`·`pdf_url`·`hwp_url`, 삭제 자리는 `deleted`)를 넣는다. 본문·`content_hash`·`embedding_hash` 는 그대로(재임베딩 없음), 값이 바뀐 대표 행만 `updated_at` 갱신. 일일 수집은 새로 저장하는 문서에 같은 칸을 넣고 이미 저장된 문서는 이 도구로 한 번 채운다. 저장된 칸이 이번 응답에서 안 나오면 기본은 그대로 두고, `--unset-vanished` 를 함께 줄 때만 응답에 근거가 있는 `abbreviation`(빈 값으로 옴)·`article_effective_dates`(시행일 문자열 없음)·`forms`(별표 덩어리에 서식이 없음)를 지운다(미리 보기 `unset_keys`·`kept_keys`). 한 문서의 해석·쓰기 실패는 세고 계속한다(`parse_failed`·`write_failed`). 서식 목록 단위·링크를 읽지 못한 문서는 `parse_failed` 로 세고 쓰지 않는다. 메타 칸의 알 수 없는 모양·해석 예외는 `meta_shape`·`meta_exception`, 본체 없음은 `no_body`(모두 다시 받아도 같아 경고 건수, 실패가 아니다)로 센다. 경고 문서도 **읽은 칸은 쓴다**(해석 예외로 아무것도 못 읽었으면 쓰지도 지우지도 않는다). 조문 칸·`조문단위` 원소를 못 읽은 것도 서식 목록과 같은 A(`parse_failed`)다. 대표 행·MST 없음은 건수로만 센다. 조회 실패·`parse_failed`·`write_failed` 가 하나라도 있으면 종료코드 1. 되돌리기: 대표 행에서 위 일곱 칸을 지운다. `--doc-id`·`--limit`·`--samples`·`--unset-vanished` |
| `terms:definitions` | 조회만 | 핵심 법령 18건 현행판 제2조(정의)에서 `"용어"란 …` 정의를 뽑아 법령별 건수·못 읽은 호를 출력하고 용어 목록을 `--csv` 로 남긴다(쓰기 없음). `--source db`(기본, `law` 읽기만)·`--source api`(법제처 API), `--law <이름>`. 규칙 `scripts/core/law_terms.py`, 저장 모양 제안 `docs/law-terms.md`(1단계, crawler#127) |
| `fix:former-titles` | 기본=미리보기 | 법령(`law`)의 법령ID마다 연혁 목록(`target=eflaw&LID=`)을 한 번 불러, 제명이 바뀐 법의 **모든 행**에 `metadata.former_titles`(옛 이름 문자열 배열, 오래된 것부터. 행의 제목마다 그 이름보다 앞서 쓰인 이름만)를 넣는다. 그 칸만 바꾸고 본문·해시·`updated_at` 은 그대로(재임베딩 없음). `--apply` 는 `--backup <새 파일>` 필수(바꾸기 전 값). 되돌리기: 백업의 `before` 가 null 인 행은 칸을 지우고, 값이 있는 행은 그 값으로 `$set` 한다. 법령ID 가 숫자가 아닌 행은 건너뛰고 `rows_not_law_id` 로 센다. 옛 이름이 없는 행에 남은 값은 `--clear` 를 줄 때만 지운다. 연혁 조회 실패 법은 건너뛰고 종료코드 1. 연혁 목록에 아직 없는 법(`no_history`)과 제목이 연혁 이름과 맞지 않는 행(`rows_title_mismatch`)은 세기만 하고 건드리지 않는다. 저장된 행이 없는 `--law-id` 는 종료코드 1. 읽는 쪽 법령 이름 색인은 10분 캐시가 만료되면 `law` 를 다시 전부 읽어 따로 할 일이 없다. `--law-id` |
| `fix:rescrape-paragraphs` | 기본=미리보기 | 문단 없이 한 줄로 저장된 행정심판재결례·헌재결정례·법제처해석례·판례(웹 수집분)를 원문에서 다시 받아 문단을 살린다. `--collection admin_decc --limit 20`으로 먼저 확인 |
| `fix:split-paragraphs` | 기본=미리보기 | 원문을 다시 받을 수 없는 한 줄 본문(옛 CSV로 넣은 판례 등)을 판결문 번호(1. 가. 1) 가) (1) ○) 앞에서 문단으로 나눈다. 공백만 빈 줄로 바꿔 임베딩은 그대로. `--collection case --samples 5`로 먼저 확인 |
| `fix:law-current-version` | 기본=미리보기 | 같은 `doc_id`에 시행일이 둘 이상인 법령을 버전별 `doc_id`로 나누고(현행본은 유지), 그 때문에 꺼진 현행본을 되살린다. 본문·임베딩은 그대로. `--apply`에는 새 `--backup` 파일 필수. 적용 뒤 `refresh_current_status`가 겹친 현행본을 정리한다. | `python3 manual.py fix:law-current-version` |
| `fix:law-subtitle-noise` | 기본=미리보기 | 법령 `law` 두 집합을 따로 고친다. (a) `sub_title` 끝에 수집 잡음(`현재시행법령확인`·`입법예고안`)이 붙은 판본은 잡음을 뗀다(정리하면 빈 부제가 되는 행은 건너뛰고 센다). (b) 부제는 있는데 `metadata.promulgation_date`가 없거나 null·빈 값인 행 전부는 정리한 부제에서 `promulgation_date`·`revision_kind`·`promulgation_number`를 읽어 비어 있는 칸만 채운다(못 읽는 부제는 그대로). 칸 채우기를 먼저, 부제 정리를 나중에 해 재실행해도 안전하다. 본문·해시·`updated_at`·임베딩 칸은 그대로. `--report <파일>`에 두 집합의 건수·법령별 전후를 쓴다. (c) `title`·`sub_title` 에 해제 안 된 HTML 엔티티(`&#8231;` 등)가 남은 행은 수집기가 제목을 이미 푸는 판정(`judgment`)·조정(`mediation_case`)만 글자를 풀어 쓴다(본문·해시·임베딩 칸은 그대로). 수집기와 같은 함수(`nlrc_detail.clean_title`)로 써서 다음 수집이 변경으로 보지 않는다. (c)는 이 변경이 운영에 배포된 뒤에만 `--apply` 한다. 나머지 컬렉션은 세기만 한다 — 일일 수집은 저장된 doc_id 를 다시 찾지 않아 저절로 고쳐지지 않으므로(심의결정례 `decision`은 본문=제목, 행정규칙 `adrule`은 해시에 제목), 건수가 있으면 수집기를 고친 뒤 해당 doc_id 를 강제 재수집한다(별도 승인). `--apply`는 `--backup <새 파일>` 필수(쓰기 전 값을 줄마다 JSON으로 남김). 새로 저장되는 행은 크롤링이 직접 처리한다 | `python3 manual.py fix:law-subtitle-noise --report out.md` |
| `fix:judgment-decision-date` | 기본=미리보기 | 주요판정사례(nlrc.go.kr 수집분) `sub_title`에 본문의 판정일을 싣고 놓친 사건번호를 채운다. 본문·`metadata.effective`·임베딩은 그대로. | `python3 manual.py fix:judgment-decision-date --samples 5` |
| `fix:case-judgment-date` | 기본=미리보기 | 판례(`case`) 웹 수집 활성 행 중 선고일이 빈 것의 `metadata.effective` 를 채운다(`updated_at` 갱신, 본문·임베딩은 그대로). 부제의 날짜와 법제처 상세 API `선고일자` 가 같을 때, 또는 여러 심급이 이어진 부제에서 API 의 법원·사건번호와 맞는 토막의 날짜가 `선고일자` 와 같을 때 채운다. `--from-citations` 를 주면 날짜 없는 부제(원천에 선고일이 없는 근로복지공단 산재판례)를 다른 판례가 "<법원> <날짜> 선고 <사건번호>"로 적은 날짜로 채운다(원천 값이 아닌 2차 근거). 다른 판례 2건 이상이 같은 날짜를 적은 문서만 채우고, 1건 근거는 `--min-citations 1` 을 줄 때만 채운다. 날짜가 엇갈리면(자기 글에 다른 날짜가 있는 경우 포함) 채우지 않는다. 미리 보기는 근거 1건·2건 이상을 나눠 센다. `--apply` 는 `--backup <새 파일>` 필수(`_id` 별 이전 값). 되돌리기: `before` 에 있는 칸은 `$set`, 없는 칸은 `$unset` | `python3 manual.py fix:case-judgment-date` |
| `fix:nlrc-committee` | 기본=미리보기 | 노동위 결정문(`nlrc_decision`)에서 위원회 칸에 사건번호(`2026교섭○○○`)가 든 행을 바로잡는다(원본 API 가 담당부서와 사건번호를 바꿔 준 결정). 수집기와 같은 판정으로 `metadata.committee`·`dept_name`·`masked_case_number` 를 다시 고르고, 빈 칸은 지운다. 위원회 이름을 모르는 행의 `dept_name`·부제 앞머리는 '노동위원회'다. 위원회가 바뀐 행은 `sub_title` 을 다시 만들고, 옛 값으로 만든 제목(`{값} 결정 {번호}`)이면 `title`·`metadata.chapter` 도 바꾼다. `updated_at` 갱신, 본문·해시는 그대로, API 호출 없음. `--apply` 는 `--backup <새 파일>` 필수(`_id` 별 이전 값). 되돌리기: `before` 의 칸을 그 `_id` 에 `$set` 하고 `before` 에 없는 `metadata` 칸은 `$unset` 한다(`not_applied` 줄이 있는 `_id` 는 바꾸지 않은 행이라 뺀다) | `python3 manual.py fix:nlrc-committee` |
| `fix:adrule-record-meta` | 기본=미리보기 | 행정규칙(`adrule`·`adrule_history`) 활성 행에 고시일(`promulgation_date`)·고시번호(`promulgation_number`)·소관부처(`dept_name`)·제개정 구분·행정규칙 종류를 상세 API 기본정보로 채운다. 본문이 적용 기간을 밝히는 현행 행정규칙에는 끝나는 날(`effective_to`)도 채운다. 문서마다 API 1회, 본문·해시는 그대로. 새로 저장되는 행은 크롤링이 직접 싣는다 |
| `fix:dept-name` | 기본=미리보기 | 빠진 기관명(`metadata.dept_name`)을 기존 행과 같은 값으로 채운다: 헌재 `헌법재판소`·법제처해석례 `법제처`·행정심판 부제 첫 낱말·조정사건례와 행정규칙은 같은 문서 다른 행 값(없으면 중앙노동위원회·상세 API 소관부처). 판례는 `고용노동부`, 주요판정사례는 부제·사건번호·본문에서 읽은 판정 위원회(못 읽으면 건너뜀). 본문·해시·`updated_at`은 그대로 |
| `fix:decision-meta` | 기본=미리보기 | 행정심판 재결·헌재 결정·법제처 해석례 부제에서 사건번호(`metadata.case_number`)·사건 날짜(`effective`, `YYYY-MM-DD`)·결과(`result`)를 읽어 채운다. 이미 있는 칸은 덮어쓰지 않고, 본문·`sub_title`·해시·`updated_at`은 그대로. 미리 보기는 칸 채움률과 못 읽은 건 목록을 보여 준다. | `python3 manual.py fix:decision-meta --samples 30` |
| `fix:text-cleanup` | 기본=미리보기 | 한글 사이 `？`→`ㆍ`, `<br>`→줄바꿈, `&nbsp;`→공백, 법령 `제N조(제목)` 뒤 공백→줄바꿈. 마크다운 표 행의 `<br>`은 그대로. 바뀐 행은 `content_hash`·`source_version_id` 재계산(공백만 바뀌어도). 판례·행정해석은 글자가 바뀐 문서의 대표 행 `embedding_hash`를 지워 재임베딩(공백만 바뀌면 그대로), 행마다 벡터인 컬렉션(법령 등)은 `content_hash`가 바뀐 행이 03:30에 재임베딩. **순서: 이 작업을 `--apply`(기본 컬렉션 전부)로 먼저 돌린 뒤 저장 경로 정리·법령 스크래퍼 변경이 든 크롤러 이미지를 배포** — 반대면 다음 크롤에서 영향받은 법령 조문·문서마다 새 버전이 생긴다. `--collections case law --samples 3`로 먼저 확인 |

끝난 일회성 정비 도구(출처 필드·안정 ID·청크 식별자·prune·CSV 넣기 등)는 삭제했다. 필요하면 git 이력에서 꺼낸다. 실수로 타 부처 법령을 지울 수 있던 `prune-*`도 함께 없앴다.

## 새 도구를 만들 때

1. `argparse`로 인자를 받고 `if __name__ == "__main__":` 아래에서만 실행한다(`--help`가 실행 없이 떠야 한다).
2. DB에 쓰는 도구는 미리 보기를 기본으로 하고 `--apply`로 쓰게 만든다.
3. `manual.py`의 `TASKS`와 이 문서에 한 줄 추가한다. 수집·목록·URL 점검 종류를 더할 때는 `scripts/manual_runners.py`의 표에 한 줄 넣는다. `tests/test_manual_tasks.py`가 모든 작업의 `--help`를 확인하고, 없앤 작업이 다시 등록되지 않는지도 본다.

## 파싱이 제대로 안 된 문서 다루기

| 증상 | 어떻게 드러나나 | 처리 |
|---|---|---|
| 일일 수집 중 문서 파싱 실패 | 일일 요약 `[ERROR]`·배치 관리 PARTIAL, `failedTargets` | 다음 실행이 자동으로 다시 시도한다(신규는 DB에 없어서, 법령·행정규칙 일부 저장은 `metadata.save_incomplete`, 판정·조정 첨부는 `pdf_retry_needed`, 본문 없이 메타데이터만 남은 문서는 매일 재확인). 같은 문서가 며칠째 실패하면 `scrape:<종류> <URL> --no-db`로 원인을 본다 |
| 수동으로 넣은 PDF가 일부 페이지만 읽힘 | `metadata.pdf_extraction_status=partial`, `pdf_retry_needed=true` | `pdf-reparse`로 지금 파서로 다시 읽는다(미리 보기 → `--apply`). 그래도 partial 이면 스캔 상태가 나쁜 원본이다 → 원본 파일을 다시 구하거나 그대로 둔다(읽은 부분은 검색됨) |
| 별표·첨부를 못 읽음 | 문서 실패 + `save_incomplete` | 다음 실행이 다시 받는다. 계속 실패하면 Open API 응답(`target=law&MST=` / `target=admrul&ID=`)의 별표 링크를 확인 |
| 법령·행정규칙 별표가 없음 | 일일 요약 `📎 별표` 줄의 누락·채우기 실패·번호 불일치(첨부 파일에 실패 원인) | 일일 실행이 대조해 채운다. 타 부처 문서는 `fix:annex` |
| 파서 자체 문제(표가 깨짐 등) | 사람이 화면에서 발견 | chat_generation 파서 담당자에게 원본 파일과 함께 전달. 고쳐진 뒤 `pdf-reparse --include-complete`(수동 PDF) 또는 해당 문서에 `save_incomplete` 표시(크롤링 문서) |
