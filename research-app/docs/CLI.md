# VisualReflex CLI

Studio의 현재 프로젝트, 보관 자료와 로컬 파일을 터미널에서 다룬다. GUI를 실행하거나 설정을 바꿀 필요가 없다. 저장소 루트에서 `./scripts/vr`를 쓴다. 전용 환경은 [README](../README.md)의 실행 절차를 따른다. 기본 현황과 목록은 터미널용 요약이다. 상세 필드와 전체 ID, 자동 처리에는 `--json`을 쓴다.

| 목적 | 시작할 곳 |
|---|---|
| 명령 찾기 | `./scripts/vr system commands --query 시각`, `./scripts/vr --json label draft --help` |
| 프로젝트 상태 | `project status`, `video list --unworked`, `label events` |
| 화면·시각·미탐 조사 | [장별 검토와 사건별 시트](CLI_REVIEW.md), [시각과 동기화](VIDEO.md) |
| 조건 조합·물체 궤적·재현 | [편집과 미리보기](CLI_EDIT.md) |
| 중복·분할·판본·출력·복원 | [데이터셋 작업](CLI_DATASET.md), [실제 입력 읽기](INPUTS.md) |
| 독립 판독과 실제 사용 이력 | [촬영·규약 양식](STUDY.md), `study cases`, `study history` |
| 조기 경보와 비위험 관측 구간 | [15편 모의 연습](STUDY_DEMO.md), [연속 입력 판독기](STREAM.md) |
| 연구별 보류 이유와 교차 후보 | [과제별 적격성](FITNESS.md), [판본별 중복 검사](CLI_DATASET.md#중복-후보와-결정) |
| 수집부터 검토까지 일괄 처리 | [단계 참조와 재개](BATCH.md), [전체 백업과 중단 복구](RECOVERY.md) |
| 제출과 최종 검수 | [라벨 기준](ANNOTATION.md), 아래의 초안과 이력 절차 |
| 적용 범위와 한계 | [GUI 대조·에이전트 실습·실패 복구 기록](CLI_VALIDATION.md) |

## 실습 시작

기존 자료 없이도 새 모의 프로젝트를 만들 수 있다. 아래의 조각들은 같은 셸에서 실행한다. 예제는 프로젝트와 출력을 서로 다른 폴더에 보관한다.

```sh
mkdir -p artifacts
work=$(mktemp -d artifacts/vr-XXXXXXXX)
vr=./scripts/vr
p="$work/demo.vrstudio"
"$vr" -p "$p" project demo --apply
"$vr" -p "$p" --json project status
"$vr" -p "$p" video list --kind original --limit 3
"$vr" -p "$p" label events
"$vr" -p "$p" project verify
```

다음은 별도 실습이다. [촬영 파일의 출처와 지문](VALIDATION.md)을 확인한 뒤 허가된 파일만 `data/real`에 준비한다. 다른 폴더를 사용할 때는 권한·세션과 대상 순번을 바꾼다. 진행 중인 연구 프로젝트와는 구분한다.

```sh
p="$work/input.vrstudio"
"$vr" video inspect data/real --recursive --deep
"$vr" -p "$p" project create --name 관측 --apply
"$vr" -p "$p" video import data/real --recursive --origin recording --apply
"$vr" -p "$p" --json video list
v=Throwing-slowmotion-man2013.ogv
"$vr" -p "$p" video info "$v" --verify
"$vr" -p "$p" frame list "$v" --time 55/6 --stats
"$vr" -p "$p" mark add "$v" --start 275 --stop 301 --name 비행 --apply
"$vr" -p "$p" frame extract "$v" --mark 비행 --out "$work/flight"
"$vr" -p "$p" frame verify "$v" "$work/flight"
```

- `video inspect`는 기본 스트림 조사, `--deep`은 실제 디코딩과 내용 지문까지 수행한다. 다중 스트림은 `--stream`으로 고른다. `--deep`과 `video import`의 `unique_streams`는 이번 요청에 성공한 파일 지문·스트림 쌍의 고유 수다. 같은 쌍이 또 나오면 `duplicate_of`가 `items`의 첫 위치(0부터)를 가리킨다. 기존 프로젝트 등록 여부는 별도 `status`로 확인한다. 폴더 순회는 숨김·링크·관리 폴더와 이전·진행 중인 배치 결과를 건너뛴다. 건너뛴 관리 폴더가 있으면 `excluded_managed_count`에 중복 없는 폴더 수, `excluded_managed`에 경로와 첫 식별 파일(`marker`)을 최대 5곳까지 표시한다. `total`은 처리 후보 파일 수다. 관리 폴더 내부는 조사하지 않아 그 안의 영상 수는 알 수 없다. 부분 실패와 후보 없음은 `error.details`에서 확인한다. 입력과 작업 출력은 별도 폴더로 둔다. 기본 최대 100개를 넘으면 목록을 나누거나 전체 수를 확인해 `--max-files`를 조정한다.
- `studio.sqlite3`, `dataset.json`, `frames.json`, `manifest.json` 중 하나가 있어도 관리 폴더로 보호한다. `jobs.json`은 작업 기록으로 식별될 때 보호한다. 일반 촬영 목록이나 `project verify --out`으로 만든 지문표는 `inventory.json`처럼 구별되는 이름을 쓴다. 기존 프로젝트와 출력의 식별 파일은 옮기거나 이름을 바꾸지 않는다. 명시한 파일은 조사에 성공해도 `items[].import_blocked`에 보호 경로와 표식이 있으면 반입할 수 없다. 예상한 폴더가 빠졌다면 출처를 확인한 후 별도 원본 경로를 지정한다.
- `video import`는 관리 사본을 만들고 같은 파일과 스트림이 이미 있으면 기존 ID·메타데이터·보관 상태를 유지한다. 새 자료만 `--origin`, `--session`, `--tags` 등을 적용한다. 권리 미확인은 `pending`으로 둔다. `video set`은 여러 ID의 태그 추가·보관·복귀 등을 지원한다. `video copy`는 보관 파일의 바이트를 복사한다. `video relink`는 누락된 사본을 같은 지문의 파일로만 복구한다.
- 영상 순번과 편집 목록 순번은 0에서 시작한다. 구간은 `[start, stop)`이다. 화면상 276~301번은 `[275, 301)`에 해당한다. `frame list`의 PTS, 표시 시각과 추정 여부를 구분한다. 분수 초 문자열을 지원한다. `--time`은 요청 시각을 포함하는 표시 장이다. `--issues`는 시각이나 길이를 추정한 장을 찾는다. 프레임률 곱셈으로 순번을 대체하지 않는다.
- `sync set A B --pairs '[[0,1],[9,12]]' --apply`는 확인한 공통 순간의 표시 순번 쌍을 저장한다. `sync show A B --at 4`에서 잔차와 범위를 본다. `clock export ID --template --out NEW.csv`는 별도로 측정한 카메라 시각을 담을 서식이다. `clock import`와 `clock show`로 기록·검증한다. 기존 대응점이나 촬영 시계 교체는 `--expect`도 필요하다.

## 관측과 라벨

`project status`의 영상 요약은 활성 영상 위주이고 라벨 요약은 보관 영상까지 포함한 전체 프로젝트다. `labels.total`은 최신본 기준으로 철회 기록까지 센다. `labels.revisions`는 전체 수정 이력이다. `labels.events`는 철회 이외의 사건 ID 수다. `label events`에서 같은 사건의 여러 영상·물체·보호 대상을 확인한다. 필터를 적용하면 해당하는 라벨만 집계한다.

| 기록 | 해석 |
|---|---|
| `video list --unworked` | 활성 라벨이 없는 영상 |
| `label list --filter pending` | 미승인 또는 근거가 바뀌어 재검수할 기록 |
| `label list --filter stale` | 상위 판본이나 근거가 달라진 기록 |
| `label list --filter unknown` | 접촉 또는 위험을 판단할 수 없는 기록. 승인 후에도 가능 |
| `label list --risk safe` | 비위험이라고 명시한 기록. 검수 상태·근거와 선별 정책을 추가 확인 |

다음은 위에서 가져온 촬영 영상에 **관측 초안만** 남기는 예다. 실제 이미지에서 첫 박스의 위치와 이어지는 장을 확인한다. 첫 박스는 표시 픽셀 경계에서 잰 x, y, 너비, 높이다. 점은 픽셀 중심이다. 저장한 시트에서 자르기와 확대가 적용된 좌표를 그대로 옮기지 않는다.

```sh
"$vr" -p "$p" frame track "$v" --mark 비행 --box 199.5,129,18,14 --method color --out "$work/ball.json"
"$vr" -p "$p" label draft "$v" --mark 비행 --event E-01 --subject 노란공 --target '관측 기준 v1' \
  --basis '화면상 공의 이동만 기록, 접촉과 위험은 확인 불가' --track "$work/ball.json" --actor Codex --apply
"$vr" -p "$p" label list --event E-01
"$vr" -p "$p" label audit --event E-01
"$vr" -p "$p" review queue --event E-01 --samples 4 --out "$work/check"
"$vr" -p "$p" review verify "$work/check"
```

1. `label options`에 JSON 필드 예시와 허용값이 있다. `label draft VIDEO --data FILE --actor Codex --apply`는 접촉·위험을 기본 판단 불가로 둔다. `--track`은 같은 영상·구간에서 생성한 추적 제안이다. 유사도는 검수 근거 중 하나다.
2. 반환된 라벨 ID로 `label show ID --track`, `label history ID`, `label trace ID --kind box --out NEW.csv`를 조회한다. `label audit`는 제출 검사, 출처, 승인 충돌과 관측 불일치를 대조한다. 기록한 화면 운동과 반대 방향의 변화만 두 쌍 이상 보일 때도 후보로 낸다. 보이는 연속 장에서 같은 축의 0이 아닌 변화만 센다. 화면 운동, 진입한 쪽, 물리적 접근 방향과 위험 판단을 구분한다.
3. 수정은 `label revise ID --rev 1 --reason '가림 재확인' --data '{"notes":"가린 장 별도 확인 필요"}' --actor Codex --apply`처럼 확인한 수정본과 이유를 남긴다. 누락 필드는 유지하고 `track`은 전체를 교체한다. `label submit`은 검수 대기, `label return`은 수정 사유 기록, `label refresh`는 기존 파생 제안 갱신이다. 세 명령 모두 `--rev`가 필요하다. 승인·철회와 승인본 변경은 Studio의 검수자에게 맡긴다.
4. `label import events.jsonl --actor Codex --apply` 또는 `events.csv`로 Studio 사건표를 대조한다. Studio COCO는 `--video VIDEO`로 원본을 지정한다. 일반 COCO에는 `--frames 추출폴더 --event 사건ID --target 보호대상`도 지정한다. 반입은 검수 전이다. 같은 라벨이라도 출처 묶음이 늘 수 있으므로 `group_links_before`와 `group_links_after`를 확인하고 분할·판본 검사를 반복한다.

## 작업 전후 원본·라벨 대조

영상과 판본이 많은 프로젝트는 전체 검사 시간이 길다. 여러 편을 한꺼번에 추가할 때는 편집 전후에 한 번씩 검사하면 전체 장·계보·승인 이력을 대조하고, 기존 라벨마다 이력과 트랙을 따로 호출하는 수고를 줄일 수 있다.

1. `project verify --out BEFORE.json`으로 검사한 뒤 `manifest_sha256`을 따로 보관한다. 기준표에는 등록 정보와 영상별 색인·편집·촬영 시계·출처, 주석별 과거 수정본·관측 트랙, 판본, 관심 구간, 동기화·중복 기록의 ID와 내용 지문이 담긴다. 영상 바이트와 원장 원문은 들어 있지 않다.
2. 작업 후 `project verify --against BEFORE.json --sha256 HASH`로 이전과 정확히 같은지 확인한다. 기준표와 보유한 파일 지문을 대조한 경우 `pinned`가 참이다. 새 영상, 새 라벨 ID, 새 판본의 **추가만** 허용하려면 `--allow-additions`를 붙인다. 복원이나 복사 후에도 같은 프로젝트 ID가 필요하다.
3. `changes`의 유형별 `changed`, `missing`, `added`와 `examples`를 검토한다. 허용 범위를 벗어나면 종료값 5와 `error.details.changes`를 반환한다. 유효한 라벨 수정도 기존 이력의 변경으로 보고한다. 미등록 미디어나 재검수 대상을 발견하면 전체 검사 단계에서 먼저 보류한다.

편집 중인 임시 목록과 미리보기, 창 상태는 대조하지 않는다. 기준표는 복원용 보관본으로 사용할 수 없다. 파일이 없거나 이전 지문을 잃은 경우 새로 검사한 결과만으로 변경 전 보존을 단정하지 않는다.

## 일괄 작업의 검사와 재개

한 프로젝트의 작업을 순서대로 묶는다. 아래 예제는 앞서 가져온 영상에서 여섯 장의 밝기만 바꾼 두 편을 만들고 첫 결과와 원본을 비교한다. `batch check`로 실행 전 목록과 변경 범위를 검토한다.

```sh
cat > "$work/tasks.json" <<'JSON'
[
  {"id":"before","args":["project","verify","--out","before.json"]},
  {"id":"source","args":["video","info","Throwing-slowmotion-man2013.ogv","--verify"]},
  {"id":"edits","args":["edit","plan","@source.id","--start","275","--stop","281","--brightness=-12,12","--out","edits.json"]},
  {"id":"make","args":["edit","render","@source.id","--queue","@edits.queue"]},
  {"id":"pair","args":["review","compare","@source.id","@make.items.0.id","--frames","275,280","--out","pair"]},
  {"id":"proof","args":["review","verify","@pair.manifest","--sha256","@pair.manifest_sha256"]},
  {"id":"verify","args":["project","verify","--against","@before.manifest","--sha256","@before.manifest_sha256","--allow-additions"]}
]
JSON
"$vr" -p "$p" --json batch check "$work/tasks.json" --details > "$work/check.json"
cat "$work/check.json"
```

검사 결과에서 변경 대상, 작업별 인수, 외부 파일 지문(`inputs`)과 누락 경로(`unavailable`)를 검토한다. 필요한 자료와 저장 공간을 확인한 다음에만 같은 목록과 확인 지문으로 실행한다.

```sh
token=$(./research-app/scripts/python -c 'import json,sys; print(json.load(sys.stdin)["result"]["confirmation"])' < "$work/check.json")
"$vr" -p "$p" --json batch run "$work/tasks.json" --out "$work/run" --confirm "$token" --apply --summary > "$work/result.json"
cat "$work/result.json"
pin=$(./research-app/scripts/python -c 'import json,sys; print(json.load(sys.stdin)["result"]["latest_sha256"])' < "$work/result.json")
"$vr" -p "$p" --json batch verify "$work/run" --sha256 "$pin" --summary
```

- 입력은 1~256개 작업의 JSON 배열, 그 파일 경로 또는 표준 입력 `-`다. `id`는 영문자로 시작하는 1~48자의 영문·숫자·밑줄·하이픈이다. `args`는 명령과 옵션을 포함한 문자열 배열이다. 셸과 중첩 실행, 프로젝트 생성, 시스템 명령, 공통 옵션, 단계 안의 표준 입력을 허용하지 않는다.
- 참조는 앞 단계 응답의 `result`에서 문자열 하나를 읽는다. `@ID.id`, `@ID.asset`, `@ID.source`, `@ID.manifest`, `@ID.manifest_sha256`, `@ID.out`, `@ID.queue`, `@ID.items.0.id`를 사용할 수 있다. 배열은 0부터 센다. 문자열 한 항목 전체를 대체하며 JSON 내부에 치환하지 않는다. `--out`은 경로 구분자 없는 이름만 받는다. 출력은 `실행폴더/000001/작업ID/files/` 아래에 놓인다.
- `batch check`는 문법·순서·참조와 [외부 입력 지문](BATCH.md)을 확인한다. `confirmation`은 작업 목록과 실행 위치, 프로젝트 원장 상태, 입력 파일의 SHA-256·로컬 식별 정보와 폴더의 영상 후보 목록에 연결된다. 파일 형식·대상 ID와 실제 결과 개수는 각 단계에서 검증한다.
- 프로젝트 변경에는 `--confirm`과 `--apply`가 필요하다. 조회·출력만 있어도 검사한 입력을 그대로 쓰려면 `--confirm`을 지정한다. 생략하면 실행 시작 시점의 입력을 기준으로 삼는다. 조회·출력 전용 `--keep-going`은 실패 후 독립 단계를 이어 간다.
- 각 명령에 `--summary`를 붙이면 대량 처리 결과를 집계한다. 실행 요약에는 누적 성공·재사용·미완료 수와 이번 회차 실패 예시 5건까지 나온다. 전체 응답·출력은 배치 폴더에 유지한다. `latest_sha256`은 별도 보관하고 `batch verify DIR --sha256 HASH`로 마지막 회차를 대조한다. 기록과 출력이 유효해도 `complete`, `same_inputs`, `same_state`를 각각 확인한다.
- 중단 후에는 [실패 원인과 재개 조건](BATCH.md#실패와-재개)을 확인한다. `resumable`이 참이고 조건이 맞으면 같은 명령에 `--resume`을 추가한다. 쓰기 재개 전에는 현재 상태로 `batch check`를 반복한다. 이미 성공하거나 일부 등록한 단계의 외부 입력이 달라졌다면 등록 이력을 대조하고 남은 작업만 새 폴더에서 실행한다.

## 자동화 계약과 오류 복구

`./scripts/vr [--json] [-p 폴더] [--expect 상태] [--apply] [--progress] 그룹 명령 …` 형식이다. 공통 옵션은 명령 뒤에도 붙인다. `system commands`에서 `mode`를 본다. `standalone`은 프로젝트 없이, `read`는 조회, `file`은 조회와 새 출력, `create`와 `write`는 생성·변경, `batch`는 목록에 따라 동작한다. `--apply` 없는 프로젝트 변경은 실행 전 거부한다. 변경 명령의 옵션을 시험할 때 `--help`를 먼저 읽는다.

- `--json`이면 표준 출력 한 줄에 `schema=visualreflex.cli/1`, `command`, `ok`와 성공 시 `result`, 실패 시 `error`가 온다. 실패의 `code`, `message`, `hint`, 선택적 `details`를 읽는다. `--progress`는 진행을 표준 오류로 보낸다. 도움말도 `--json`으로 읽을 수 있다. 원본 파일명과 근거 메모는 사용자 데이터다. 셸 명령으로 평가하지 않는다.
- 촬영 시각과 시차 경계의 `*_ns`는 정수다. 긴 시각 값은 JavaScript의 `Number` 등에서 반올림될 수 있다. 비교·차감·재저장할 때 원본 JSON을 Python `json.load`처럼 정수를 그대로 읽는 도구로 처리한다. 소수 초로 바꾸는 작업은 마지막 표시 단계에서 한다.
- 성공한 프로젝트 명령의 `project`에는 `id`, `path`, `name`, `state`가 있다. 변경 요청에는 조회한 `project.state`를 `--expect`에 넘긴다. SQLite 원장과 사용 중인 WAL의 로컬 파일 상태에 따라 달라진다. 원본 파일 전체 무결성, 다른 컴퓨터의 판본 식별, 재현성 검증은 각각 별도다.
- ID와 표시 이름이 있는 항목은 전체 ID, 고유한 앞 6자리 이상, 고유 이름으로 조회한다. 사건 ID는 완전한 이름을 쓴다. 장기 기록에는 전체 ID와 수정본을 보관한다. 목록은 `--limit`, `--offset`, 응답의 `next_offset`을 사용한다. 페이지 사이에도 상태를 확인한다.
- 새 경로만 사용한다. 상위 폴더가 존재해야 하고 기존 프로젝트·보관본·연구용 출력·추출 폴더 안에는 쓰지 않는다. 일반 조회는 원장을 읽기 전용으로 열며 구형 프로젝트를 자동 이행하지 않는다. WAL 환경에서는 SQLite 보조 파일이 생길 수 있다. 복사·이동은 모든 창을 닫고 프로젝트 폴더 전체로 한다.
- 창에서 프로젝트를 연 동안 CLI 조회가 가능하다. 프로젝트를 변경하려면 **시작 화면으로** 돌아가 기존 쓰기 잠금을 해제한다. 각 저장 직전 상태를 확인하고 [SQLite의 연결별 변경 감지](https://www.sqlite.org/pragma.html#pragma_data_version)로 별도 연결의 변경을 점검한다. GUI 실시간 연동과 전체 목록의 일괄 롤백은 제공하지 않는다. 대량 변경 전에 [전체 백업](RECOVERY.md)을 남긴다. 검토용 시트와 추출본·작업 기록에는 미승인 자료, 지문, 위치와 라벨이 포함될 수 있다. 로컬 검토용으로 제한한다.

| 종료 | 확인과 조치 |
|---|---|
| 0 | 요청 성공. 표본 누락·보류 경고, 분모와 검증 범위도 확인 |
| 2 | 사용법·범위·JSON·필수 옵션 오류. `--help`와 원본 정보 확인 |
| 3 | 경로·ID 없음. 보관함, 사건 ID와 대상 프로젝트 확인 |
| 4 | 충돌·모호한 ID·기존 출력·보호 대상. 최신 상태 및 이력 조회 후 대상 재선택 |
| 5 | 무결성·품질 검사 실패. `details`와 원본·계보·참조·누수 근거 대조 |
| 6 | 처리·파일 입출력 오류. 저장 공간과 권한, 디코딩 가능 여부 확인 |
| 7 | 일부 완료. 성공 경로와 실패 목록을 분리해 보고하고 누락분만 처리 |
| 130 | 중단. 최근에 발행된 항목을 확인한 뒤 검증된 절차로 재개 |

실행기 자체를 시작할 수 없는 경우에는 위 응답이 없다. 전용 환경과 `scripts/vr` 실행 권한부터 확인한다.
