# CLI로 데이터셋 검토와 판본 관리하기

[CLI 공통 사용법](CLI.md)과 [승인·선별 기준](DATASETS.md)을 함께 본다. 터미널과 GUI가 같은 프로젝트와 같은 검증 코드를 사용한다. 판본 고정은 사용한 묶음의 분할을 이후 판본까지 잠근다. 먼저 계획을 검토하고, 승인·권리·사건 연결이 확인됐을 때만 고정한다.

## 모의 예제 사본에서 한 번 실행하기

저장소 루트에서 연습 프로젝트를 새로 만든다. 다른 프로젝트라면 `p`를 해당 경로로, `work`를 프로젝트 외부의 새 작업 폴더로 지정하고 생성 명령은 생략한다.

```sh
mkdir -p artifacts
work=$(mktemp -d artifacts/cli-dataset.XXXXXXXX)
p="$work/연습.vrstudio"
./scripts/vr -p "$p" project demo --apply
./scripts/vr -p "$p" project verify
./scripts/vr -p "$p" release list
./scripts/vr -p "$p" dataset plan --task observation --out "$work/plan.json"
./scripts/vr -p "$p" dataset selection "$work/plan.json" --status excluded
./scripts/vr -p "$p" dataset groups "$work/plan.json"
./scripts/vr -p "$p" dataset distribution --plan "$work/plan.json" --out "$work/구성.csv"
./scripts/vr -p "$p" --json dataset check "$work/plan.json"
```

모의 실습의 첫 판본에서는 사건 ID 3개에 주석 4개가 있다. 원본과 반전본이 같은 사건을 보여 준다. 연구 입력 159장과 별도로, 보관본에는 미작업 자료 등을 합쳐 226장이 있다. 모의 예제의 승인과 판정은 절차 연습용이다.

```sh
./scripts/vr -p "$p" dataset freeze "$work/plan.json" --name '연습 2차' --apply
./scripts/vr -p "$p" release show '연습 2차'
./scripts/vr -p "$p" release compare '모의 연습 01 · 자동 검수' '연습 2차'
./scripts/vr -p "$p" release check '연습 2차'
./scripts/vr -p "$p" release export '연습 2차' --out "$work/연구용"
./scripts/vr -p "$p" release verify '연습 2차' "$work/연구용"
```

`release export`는 [연구용 폴더](DATASETS.md#5-연구용-파일-사용과-주석-교환)에 PNG와 장별 시각표, 사건표 CSV·JSONL, [COCO 박스](COCO.md), `dataset.json`을 함께 저장한다. 모델 입력에는 해당 분할의 이미지 픽셀만 사용한다. 라벨이 없거나 판단 불가인 장을 음성 예로 간주하지 않는다. 기존 폴더에는 덮어쓰지 않는다.

### 분할 사이에 겹치는 장 확인하기

```sh
./scripts/vr -p "$p" --json --progress release verify '연습 2차' "$work/연구용" --audit-frames
```

`--audit-frames`를 붙이면 판본과 PNG를 대조하면서 검증한 장을 한 번씩 집계한다. 파일 검증과 현재 출력 자격 확인을 모두 통과한 `ok=true` 응답의 `result.frame_audit`를 사용한다. 전체는 `total`, 분할별 수는 `by_split.train`, `by_split.val`, `by_split.test`에 있다. 빈 분할은 0으로 표시한다.

| 항목 | 집계 기준 |
|---|---|
| `frames` | 입력 PNG 장수. 한 영상에 승인 구간이 겹치면 같은 출력 순번은 한 번만 센다. |
| `unique_source_frames` | `source_root`와 `source_ordinal`의 서로 다른 쌍 수. 원본과 좌우 반전본이 같은 원본 장을 가리키면 한 번 센다. |
| `unique_png_sha256` | PNG 파일 바이트의 서로 다른 SHA-256 수. 인코딩이 달라지면 같은 화소도 지문이 다를 수 있다. |

`cross_split.source_frames.count`와 `cross_split.png_sha256.count`는 각각 둘 이상의 분할에 나타난 고유 값의 수다. 세 분할 모두에 같은 값이 있어도 한 건이다. 각 `examples`는 최대 5건으로, 원본 장 또는 PNG 지문과 함께 `frames`에 분할별 첫 사례의 `split`, 영상 ID `asset`, 0부터 세는 `ordinal`을 담는다. 모의 예제에서는 학습 96장이 원본 48장에 대응한다. 전체 159장의 원본 장은 111개, PNG 지문은 159개이고 분할 간 겹침은 두 기준 모두 0개다.

`warnings`는 사람이 검토할 단서다. 겹침만으로 분할이나 검증 결과를 바꾸지 않는다. 별개 사건의 검은 화면도 같을 수 있고, 겹침이 0이어도 인접 장이나 다른 카메라의 같은 사건을 놓칠 수 있다. `scope`에 표시하듯 `source_root`는 기준 영상의 원본을 가리킨다. 합성 물체의 채취 시점과 빈 배경의 계보는 [분할 묶음](SPLIT.md)과 `edit show`에서 따로 확인한다. 추가 메모리는 분할별 고유 원본 장 수와 PNG 지문 수에 비례한다.

### 비공개 보관본 만들기와 복원

```sh
./scripts/vr -p "$p" release archive '연습 2차' --out "$work/보관.vrset"
./scripts/vr -p "$work/복원.vrstudio" release restore "$work/보관.vrset" --apply
./scripts/vr -p "$work/복원.vrstudio" project verify
./scripts/vr -p "$work/복원.vrstudio" release verify '연습 2차' "$work/연구용"
```

보관본은 고정 당시의 참조·권리 보류·미작업 영상과 주석 이력, 누적 배정을 포함한다. 편집 대기열과 다른 판본의 본문은 포함하지 않는다. 복원은 미디어와 분할 재계산을 통과한 새 프로젝트만 남긴다. 복원 후 양쪽의 변경은 동기화되지 않는다. 실제 연구의 최종 배정 관리는 한 프로젝트에서 진행한다.

## 과제와 분할 계획 바꾸기

| 선택 | 적용 범위 |
|---|---|
| `--task observation` | 승인한 관측 전체. 판단 불가도 포함한다. 기본 과제다. |
| `--task contact`, `--task risk`, `--task box` | 각각 접촉 확정, 위험 확정, 관측 박스가 있는 승인 주석을 선별한다. |
| `--local` | 로컬 전용 영상을 로컬 연구에 포함한다. 사용권 검토 대기 자료는 계속 제외한다. |
| `--no-simulations`, `--no-derivatives` | 각각 모의 자료와 그 후손, 파생 영상을 제외한다. |
| `--composites` | 물체 합성과 그 후손을 포함할 수 있다. 물리 정답·실시간 평가에는 쓸 수 없다. |
| `--ratios 70 15 15 --seed 42` | 기본 학습·검증·시험 비중과 시드다. 비중은 입력 영상 수 기준이고 이전 노출은 유지한다. |
| `--no-group-sessions` | 기본 세션 묶기를 해제한다. 촬영 세션의 독립성을 별도로 확인한다. |
| `--from-version VERSION` | 고정 판본의 조건을 가져와 현재 자료로 재계산한다. 추가 옵션으로 조건을 조정할 수 있다. |
| `--from-plan PLAN` | 저장한 계획의 조건·수동 배정·외부 대조 목록을 유지한다. 조건을 바꾸려면 새 계획을 만든다. |

새 계획에 별도 옵션을 주지 않으면 기본값을 쓴다. 실사 실습의 첫 판본 조건은 `--task observation --local --no-simulations`다. 영상에서 실제 충돌이나 위험 여부를 확정할 근거가 없어 위험 확정 과제의 입력은 0개다. 원본 3편과 파생본 1편에 포함된 62장 가운데 52장에 관측 박스가 있다.

- `dataset selection PLAN`으로 승인·제외와 사유를 읽는다. `--status included` 또는 `--status excluded`는 표시할 행만 바꾼다. `origin`은 기준 원본의 출처이고 `kind`와 `composite`는 파생·합성 여부를 나타낸다.
- `dataset groups PLAN --video VIDEO`로 그 영상에 연결된 묶음 전체와 `reasons`를 확인한다. `dataset plan --from-plan PLAN --move VIDEO=test --out NEW.json`은 미고정 묶음 전체를 옮긴다. `--move`는 여러 번 지정할 수 있다. 기존 노출이나 같은 묶음 안의 다른 지시와 충돌하면 거부한다.
- `dataset distribution --version VERSION`은 고정 당시의 [구성표](DATASETS.md#분할-구성표-읽기)를 보여 준다. `--plan PLAN`은 현재 계획을 읽는다. 분할별 사건 ID·출처 묶음·실사 원본·모의 원본·파생 영상·판정·입력 PNG·박스 수를 따로 확인한다. 한 분할에 출처 묶음이 하나뿐이거나 확정 판정이 한 종류뿐이면 경고한다. 빈 분할에는 평가 결과를 보고하지 않는다.

### 다른 프로젝트의 과거 노출 대조

`release footprint VERSION --out old.vrref`로 해당 판본까지 고정한 비공개 분할 대조표를 만든다. 새 프로젝트에서 `dataset plan --reference old.vrref --out PLAN`으로 미작업 연속 입력과 관련 묶음까지 확인한다. `references`에 이전 판본 ID와 지문, `exposed_assets`가 함께 표시된다. 파일 지문과 ID 정보가 있으므로 이 표도 외부에 올리지 않는다.

`dataset plan --reference OLD/dataset.json --out PLAN`으로 [기존 분할](SPLIT.md#다른-프로젝트의-기존-분할-대조)을 대조한다. 사건표 CSV 또는 JSONL도 허용한다. `--reference`를 반복하면 표 사이에 이어지는 관계까지 확인한다. `dataset check PLAN`의 `comparison`에서 연결 근거와 배정 차이, 과거 기록 간 충돌을 읽는다.

`dataset check PLAN`의 `evidence.items`는 충돌·차이가 있는 연결에 속한 **대조표의 영상 또는 사건표 행**을 보여 준다. 보류된 경우 `error.details.evidence`에 있다. `--limit`(기본 10), `--offset`으로 넘기고 일치한 연결까지 보려면 `--include-matches`를 쓴다. 대조한 표 전체 행 수나 고유 사건 수, 충돌 개수와 구분한다.

- `reference`는 `references`의 0 기준 위치다. `row`는 헤더·빈 줄을 제외한 1 기준 레코드 번호다. `.vrref`에서는 저장된 묶음과 영상 순서로 1부터 세며, 사건명과 촬영 묶음은 지문으로 대조한다. `record`에서 표가 주장하는 사건·판본·라벨 수정 번호·영상·스트림·분할과 구간을 읽는다. 표에 기록한 범위를 사용할 수 없으면 구간은 null이다.
- `same_file`은 파일 지문이 같은 로컬 영상이다. 스트림 번호는 따로 대조한다. `local_groups`의 `split`은 새 계획의 배정, `locked_splits`는 누적 노출로 고정된 모든 배정이다. 정확히 하나일 때만 `locked`가 그 값을 갖는다. 이력이 다른 두 묶음을 합친 경우 양쪽 배정을 확인한다. `reference_splits`는 간접 연결을 포함한 대조 기록의 분할 목록이다. 이벤트명이 같아 연결된 별개 촬영본일 수도 있어 출처를 확인한다.
- `reference_conflict`는 대조 기록끼리, `locked_conflict`는 과거 노출과 대조 기록이 충돌한다. `assignment_diff`는 미고정 사용 묶음의 배정 차이, `inactive_diff`는 미사용 묶음만 다른 경우다. `match`는 연결된 배정 일치다. 실제 학습·시험에 사용한 사실은 별도 실험 기록으로 확인한다.

과거 기록이 서로 일치하고 현재 미고정 묶음만 다르면 `dataset plan --from-plan PLAN --align --out NEW.json`으로 이전 배정을 적용한다. 이미 다른 분할에 노출된 자료가 연결되면 고정과 연구용 출력을 보류하고 영향받은 평가를 확인한다. 대조 목록은 로컬 계획에만 남는다. 다음 판본에서는 다시 지정한다. 대조 자료에 누락된 사건과 미등록 사본은 알아낼 수 없다.

### 중복 후보와 결정

이미 고정한 판본은 `release list`에서 `id`를 찾아 `version`에 넣는다. 판본에 실제로 입력된 영상 중 서로 다른 분할에 걸친 쌍만 조회할 수 있다.

```sh
./scripts/vr -p "$p" --json duplicates list --cross-split "$version" --scan --pending --details
```

`snapshot_sha256`과 `inputs`는 판본 지문과 분할별 입력 영상 수다. `--pending`을 적용하면 미결만 남는다. `total`, `pending_count`와 `by_kind`는 필터를 적용한 전체, `items`는 현재 페이지다. 각 쌍의 `a_split`과 `b_split`, 각 영상의 표시 순번을 함께 확인한다. 파생 영상에서의 순번은 그 영상 기준이며 원본의 순번과 다를 수 있다. 조건을 맞춘 새 모의 판본에서도 배경·크기·움직임이 비슷한 후보가 나올 수 있다.

분할과 입력 목록은 고정 시점, 이름·세션·중복 결정과 지문 색인은 현재 프로젝트 기준이다. 사건 과제에서도 선택된 **영상 전체**를 비교하므로 실제 반출한 구간 바깥이 비슷할 수도 있다. `--scan`을 빼면 등록 파일 일치와 저장된 결정만 찾는다. 후보가 없더라도 미검출·외부 편집·다른 촬영 각도의 가능성이 있다. [현재 분할과 과거 노출](SPLIT.md) 및 `release check`도 확인한다. 참조 전용 영상, 제외된 촬영본과 파생본까지 살필 때는 아래처럼 프로젝트 전체를 검사한다.

```sh
./scripts/vr -p "$p" --json duplicates list --scan --pending --details
./scripts/vr -p "$p" --json duplicates compare '모의 01 · 접촉과 반사' '모의 01 · 좌우 반전'
```

`duplicates list`는 같은 파일과 저장된 검수 기록을 간단히 반환한다. `--scan`으로 보관함과 참조 영상까지 연속 장의 지문과 저장한 화면 표본을 대조한다. `--pending`은 미결 후보만 남긴다. `--details`는 현재 페이지의 각 쌍에 다음 정보를 추가한다. `duplicates compare VIDEO OTHER`도 지정한 순서대로 같은 정보를 제공한다.

- `a`, `b`는 영상 ID다. `a_info`, `b_info`에서 표시명 `name`, 영상 종류 `kind`, 촬영 세션 `session`과 직접 부모 `parents`를 읽는다. 각 부모에는 ID `parent`, 역할 `role`(기준 영상 `source` 또는 빈 배경 `plate`), 사용 구간 `[start, stop)`이 있다.
- 쌍의 `kind`는 비교 근거다. `samples`는 0부터 세는 표시 순번 `[a, b]` 쌍이다. `sample_basis`는 연속 장 지문 `frames`, 화면 유사 `visual`, 상대 위치로 고른 참고용 표본 `relative`를 구별한다. `mirrored`가 참이면 좌우 반전한 화면으로 대조했다.
- `result.warnings`를 확인한다. [후보 탐색](DUPLICATES.md)과 표본 순번만으로 같은 사건이나 동기화를 입증할 수 없다. `review sheet`로 원본의 해당 장을 열고 촬영 기록을 대조한다. 조회는 검수 결정을 저장하지 않는다.

`duplicates decide VIDEO OTHER together --note '확인 근거' --apply`로 한 묶음에 둔다. `separate`는 이 쌍의 직접 연결만 해제하고 `clear`는 결정과 메모를 지운다. 기존 결정을 변경하거나 지울 때는 `duplicates compare`의 `updated`를 `--expected-updated`에 지정한다. 같은 파일 지문은 분리할 수 없다. 변경 뒤 계획을 다시 계산한다.

## 자동화에서 중단해야 할 때

`--json`으로 호출해 종료값과 `ok`를 함께 확인한다. 실패하면 `error.code`, `message`, `hint`와 제공된 `details`를 읽는다. 목록은 `--limit`과 `--offset`으로 이어서 조회한다.

- `dataset plan`의 종료값 5는 원인을 구분한다. 입력 없음·누수 등으로 `plan_blocked`가 되고 `--out`을 지정했다면 `error.details.out`에 검토용 계획이 남는다. 조회와 구성표 출력은 가능하다. 고정 묶음을 옮기려다 `split_locked`가 되면 계획을 저장하지 않는다. `--move`를 빼고 다시 계획해 고정 배정을 확인한다.
- 계획 JSON에는 프로젝트 ID와 조건, 영상별 배정, 외부 파일 절대 경로와 지문이 들어간다. `stamp`는 프로젝트 선별·배정, `plan_sha256`은 외부 대조까지 포함한 계획을 식별한다. 계획은 로컬에서 관리한다.
- `dataset check`는 계획과 현재 카탈로그·이전 배정·대조 자료를 다시 확인한다. 프로젝트 내용이나 판본이 달라지면 종료값 4다. `dataset freeze`는 트랜잭션에서 계획과 영상을 다시 검증하므로 고정에 성공한 뒤에는 이전 계획을 그대로 재사용할 수 없다.
- `project verify`는 관리 영상과 장별 시간·화소·편집 재현·주석 이력과 판본 연결을 검사한다. 무결성 오류는 종료값 5다. 등록 자료가 통과했어도 미등록 파일이나 재검수 대상이 있으면 `project_review`와 종료값 5를 반환한다.
- `release show`는 과거 판본과 현재 상태를 비교한다. `release compare BEFORE AFTER`는 고정 시점끼리 비교하고 `--details`로 변경 전후 기록을 표시한다. 현재 출력 허용을 검사하려면 `release check VERSION`을 쓴다.
- `release verify VERSION DIR`은 연구용 파일을 판본과 대조하고 현재 출력 자격도 검사한다. 권리 철회 등으로 보류됐다면 기존 파일이 일치해도 종료값 5다. 이때 `error.details.files_valid`가 참이고 `eligible`은 거짓이다. 검증 성공이 외부 공유 권한을 만들지는 않는다.
