# 일괄 작업의 외부 입력과 복구

[실행 예제와 작업 목록 형식](CLI.md#일괄-작업의-검사와-재개)을 먼저 확인한다. 작업에 쓸 폴더와 출력 폴더를 분리하고 실행 중에는 원본·설정과 폴더 구성을 유지한다. 배치에는 한 프로젝트에서 순서대로 실행할 수 있도록 검토한 명령만 넣을 수 있다. 개별 명령에 필요한 수정본 번호와 교체 확인 조건도 그대로 적용된다.

## 한 촬영본을 등록하고 검토 시트 대조하기

프로젝트를 새로 만들고 `video inspect`로 영상을 먼저 확인한다. 예시의 `input.ogv`는 첫 영상 스트림이 0이고 등록할 권한이 있는 로컬 촬영본을 뜻한다. 경로는 **CLI를 실행한 폴더 기준**이다. 같은 바이트의 사본은 정렬상 먼저 나올 수 있으므로 지문과 세션을 확인하고 대표 파일을 직접 고른다.

```json
[
  {"id":"clip","args":["video","import","input.ogv","--stream","0","--origin","recording","--rights","local","--session","S1"]},
  {"id":"view","args":["review","sheet","@clip.items.0.id","--samples","6","--out","sheet"]},
  {"id":"match","args":["review","verify","@view.manifest","--sha256","@view.manifest_sha256"]}
]
```

위 형식을 `jobs.json`에 저장한다. `@clip.items.0.id`는 앞 단계 응답 `result.items[0].id`를 읽는다. 다른 촬영을 등록할 때는 세 단계의 ID와 참조를 함께 바꾸고 경로·스트림·세션을 확인한다. 단계 출력은 해당 단계의 `files/` 아래에만 만든다. 표준 입력, 변경 권한과 전체 실행 옵션은 바깥 명령에서 정한다.

```sh
./scripts/vr -p "$p" --json batch check jobs.json --details
./scripts/vr -p "$p" --json batch run jobs.json --out "$run" --confirm "$confirmation" --apply
./scripts/vr -p "$p" --json batch verify "$run" --sha256 "$latest_sha256"
```

`p`는 창을 닫은 프로젝트, `run`은 새 결과 폴더다. 각 응답을 검토한 뒤 첫 응답의 `result.confirmation`과 두 번째의 `result.latest_sha256`을 각각 다음 명령에 넣는다. `result.report`가 가리키는 회차의 단계별 응답에서 영상 ID, 시트 경로와 검증 성공을 확인하고 실제 PNG도 본다. 완료한 쓰기 배치를 재개할 때도 **현재 프로젝트 상태로 `batch check`를 다시 실행**해 새 `--confirm`을 받고, 같은 목록과 `--out`에 `--resume --apply`를 지정한다. 검증한 기존 보고서와 지문을 반환하며 새 회차는 만들지 않는다.

## 검사한 입력을 고정하기

1. `batch check JOBS --details`의 `items`에서 인수와 의존 관계를, `inputs`에서 작업별 실제 경로와 파일 지문을 읽는다. 연구용·연속 입력의 `directories`에는 빈 폴더를 포함한 하위 폴더 경로가 담긴다. `input_files`는 중복 경로를 제외한 파일 수다. `unavailable_count`와 `unavailable`에는 누락 입력과 영상 후보가 없는 폴더의 개수와 예시 5건까지 나온다. 검사에 성공해도 누락된 자료를 사용하는 단계는 실패할 수 있다. 영상 폴더를 재귀 조사할 때는 [보호 폴더 제외](CLI.md)의 `excluded_managed_count`와 `excluded_managed`도 확인한다. 서로 다른 단계에서 건너뛴 같은 경로는 한 번만 센다. 해당 폴더는 실제 입력 지문에 포함되지 않는다.
2. 실행 전 `confirmation`을 따로 보관한다. `batch run JOBS --out DIR --confirm TOKEN`은 입력을 다시 검사한다. 목록·현재 폴더·프로젝트 상태·입력 지문이 맞지 않으면 새 작업 폴더를 만들기 전에 거부한다. 프로젝트 변경은 `--apply`도 붙인다. 조회만 있는 경우 `--confirm`을 생략하면 사전 검사와의 일치는 보장하지 않는다.
3. `jobs_sha256`은 목록·프로젝트 ID·실행 위치와 기록 형식, `inputs_sha256`은 외부 입력 기록 전체의 지문이다. 작업 목록을 파일로 지정하면 그 파일도 `$jobs`로 기록한다. 표준 입력과 직접 입력한 JSON은 파싱한 목록으로 비교한다. 단계가 참조하는 앞 단계의 응답·출력은 해당 단계 기록과 다시 대조한다. 입력 경로 자리에 `@작업.필드`를 쓰면 완료한 작업의 `files` 아래 생성한 파일만 허용한다. 외부 파일은 확인할 때 경로를 직접 지정한다.

| 입력 | 확인하는 범위 |
|---|---|
| 영상 조사·반입 | 명시한 파일과 실제 수집 함수가 선택하는 영상 후보. 하위 폴더는 `--recursive`를 따르며 숨김 항목·링크·관리 폴더·배치 결과를 순회에서 제외한다. |
| 편집·주석·시각·검토 | 편집 목록, 물체 조건, 주석 JSON·추적 제안·사건표·COCO, 동기화 쌍, 촬영 시계 CSV, 사건 목록과 프로젝트 검사 기준표 등 명시한 입력 파일. 직접 입력한 설정은 작업 인수에 남는다. |
| 추출본·검토 시트 검증 | 추출 목록과 `frame-*.png`, 검토 폴더의 목록과 시트. 목록을 직접 지정해도 검증 폴더에 심볼릭 링크를 쓸 수 없다. |
| `release verify`·`stream verify` | 지정한 폴더의 모든 파일과 하위 폴더. 최상위 폴더와 내부 항목에 심볼릭 링크를 쓸 수 없다. 영상이 없는 분할도 폴더를 유지한다. |
| 데이터셋 계획과 외부 대조 | 계획 파일 및 계획 속 대조 경로, 직접 지정한 `--reference`. `dataset.json`을 참조하면 같은 폴더의 `events.jsonl`까지 읽는다. 외부 대조에서 쓰지 않는 PNG는 `release verify`로 별도 확인한다. |

사전 검사, 실행 시작, 재개, 기록 검증에서 파일별 SHA-256을 계산한다. 같은 경로는 한 검사 안에서 지문을 재사용한다. 로컬 파일의 장치·아이노드·크기·수정 시각·상태 변경 시각도 기록하므로 같은 바이트로 교체해도 달라질 수 있다. 단계 전후와 SQLite 저장 직전에는 파일 식별 정보와 영상 후보·하위 폴더 목록을 다시 대조한다. 파일을 잠그거나 복사하지 않으므로 검사 사이에 바뀌었다가 원래 상태로 돌아간 모든 변화를 보장하지는 않는다. 프로젝트 내부 영상은 `project verify`로 별도 확인한다.

## 실패와 재개

실패 시 `error.details`의 `report`, `latest_sha256`, `resumable`과 실패 단계의 `response.json`을 확인한다. 이미 등록한 자료와 성공한 출력은 유지된다. 작업 목록, 실행 위치, 프로젝트와 출력 폴더를 유지하고 마지막 회차의 `after`와 현재 원장 상태가 같을 때만 재개한다.

Studio에서 위치·구간·선택을 그대로 두고 창을 닫으면 같은 화면 상태를 다시 쓰지 않는다. 실제 위치나 구간, 선택한 북마크가 바뀌어 저장되면 프로젝트 변경이다. GUI를 닫고 `batch verify`의 `same_state`와 `resumable`을 확인한다. 구판에서 이미 상태가 바뀐 회차는 무리하게 재개하지 않고 남은 단계만 새로 검사한다.

WAL 모드에서 Studio가 데이터를 바꾸지 않았거나 취소로 트랜잭션을 되돌린 뒤 연결을 닫을 때는 [SQLite의 자동 체크포인트](https://sqlite.org/c3ref/c_dbconfig_defensive.html#sqlitedbconfignockptonclose)를 억제한다. [Python의 SQLite 설정 상수](https://docs.python.org/3.12/library/sqlite3.html#sqlite3.SQLITE_DBCONFIG_NO_CKPT_ON_CLOSE)가 있는 빌드에 적용한다. 이 기능이 없거나 큰 트랜잭션이 취소 전부터 WAL 파일을 바꿨거나 외부 프로그램이 체크포인트를 실행하면 논리 내용이 같아도 파일 지문이 바뀌어 재개가 보류될 수 있다. 상태를 맞추려고 WAL 파일을 지우지 않는다.

| 관측 | 처리 |
|---|---|
| `confirmation_required` | 목록·대상·원장 상태와 외부 입력을 대조한다. 변경이 의도한 것인지 확인하고 `batch check`를 반복해 새 지문을 사용한다. |
| 조회 도중 누락 파일로 실패 | 앞서 없던 개별 파일만 복구하고 `--resume`으로 재시도할 수 있다. 기존 파일 교체, 폴더 목록 변경 또는 다른 조건 변경에는 재검사한 `--confirm`이 필요하다. |
| 이전에 성공하거나 일부 저장한 단계의 입력 변경 | 새 확인값으로도 해당 결과를 재사용하지 않는다. 여러 영상을 반입하다 일부 실패했다면 응답의 `items`와 실제 등록 ID를 대조하고 누락분만 새 목록·새 폴더에 기록한다. |
| 실행 도중 `inputs_changed` 또는 `state_changed` | 다음 단계를 중단한다. `resumable=false`이면 등록 내역을 대조해 미처리분만 다시 검사한다. Ctrl+C나 종료 요청으로 중단된 경우에도 `resumable`과 저장 결과를 먼저 본다. |
| 강제 종료·저장 실패 후 `invalid_run` | 회차 기록이 없을 때 `unverified_steps`는 해당 회차에 만들어진 작업 폴더, `missing_responses`는 응답 파일도 없는 작업이다. 응답 저장 전에 등록을 마쳤을 수 있다. `project verify`, `video list`, `label history`, `release list` 등으로 해당 결과를 확인한다. 애매한 쓰기는 일괄 재실행하지 않는다. |

정상 재개는 성공한 단계를 건너뛰고 미완료 단계만 다음 번호의 회차에 남긴다. 변경된 입력이 있는 회차는 `changed_inputs`에 해당 ID를 기록한다. 목록 파일 자체(`$jobs`)가 교체되면 같은 JSON이더라도 새 실행이 필요하다. 지난 회차와 출력은 편집하거나 이동하지 않는다.

## 결과 판독

`batch verify DIR --sha256 HASH`에 실행 응답에서 따로 보관한 `latest_sha256`을 사용한다. `HASH`는 마지막 `report.json`에서 `sha256` 필드를 제외한 본문 지문이다. 기록 누락·회차 추가·출력 변경이 확인되면 종료값 5를 반환한다. 지문은 우발적인 변경을 찾는 용도다.

- `valid`는 남은 회차·응답·출력의 일치 여부다. `pinned`는 별도로 보관한 마지막 지문과 대조했음을 뜻한다.
- `complete`는 모든 단계의 성공 여부다. 마지막 단계의 출력 지문을 저장하는 동안 입력이 바뀌면 이미 끝난 단계는 유지하고 `publication_error`와 `resumable=false`를 기록한다. `same_state`는 마지막 회차와 현재 프로젝트 원장의 일치 여부다.
- `same_inputs`는 마지막 회차와 현재 외부 입력의 일치 여부다. 거짓이면 `changed_inputs`와 `input_differences`의 추가·누락·변경 경로 예시 또는 `input_error`를 검토한다. 외부 입력의 빈 폴더만 바뀌면 기록 자체는 유효할 수 있다. 앞 단계가 만든 출력 안에서 빈 폴더가 바뀌면 출력 지문이 달라져 `invalid_run`으로 거부한다.
- 예전 `visualreflex.batch/2` 기록에 성공하거나 일부 저장한 연구용·연속 입력 검증 단계의 `directories`가 없으면 회차·응답·출력은 대조하되 `same_inputs=false`, `resumable=false`로 표시한다. `input_error`에서 해당 단계를 확인하고 저장 내역을 대조한 뒤 폴더 검증과 남은 작업만 새 목록·새 폴더에서 실행한다.
- 현재 기록 형식은 `visualreflex.batch/2`다. 기존 `visualreflex.batch/1` 기록은 출력까지 검증하지만 외부 입력 근거가 없어 `same_inputs=null`이며 재개할 수 없다. 터미널 JSON 응답은 두 형식 모두 `visualreflex.cli/1`이다.

기록에는 로컬 절대 경로, 인수, 메모와 영상·라벨 정보가 포함될 수 있다. 저장 위치와 공유 범위를 확인한다.
