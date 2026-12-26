# 촬영·판정 규약과 독립 판독 원장

Studio의 [주석 승인](ANNOTATION.md)과 물리적 연구 과제의 적격성은 별도로 확인한다. `study`는 입력 원본, 보호 대상·판정 규약, 별도 근거, 판독자의 답, 조정과 실제 사용 기록을 연결한다. 판독 의뢰나 제안은 기존 주석을 고치거나 승인하지 않는다.

**실습**은 [모의 연속 01](STUDY_DEMO.md)을 사용한다. 아래는 실제 연구를 준비할 때 쓰는 순서다. 터미널 예제는 저장소 루트 기준이다. `P`는 허가된 시험 사본, `V`는 주 시점 영상 ID, `L`은 현재 승인 주석 ID, `REV`는 그 수정본 번호로 설정한다. GUI에서 쓰기 잠금을 해제하려면 **시작 화면으로** 돌아간다.

## 촬영 전에 정할 것

| 준비 | 남겨야 할 근거 |
|---|---|
| 규약을 고정한다 | 연구자, 규약 이름·판본, 보호 대상·판본·모양과 경계, 좌표계·축·단위, 개입의 처리, 접촉·위험·근접·기준 시각을 판정하거나 보류하는 방법 |
| 촬영 계획을 정한다 | 촬영 묶음과 세션, 카메라 위치·보정·노출·배경 ID, 기기별 시계와 공통 동기화 사건, 기록을 시작하고 끝내는 규칙, 등록·활용 동의 |
| 사건 외 문맥을 확보한다 | 사건을 알기 전부터 정한 길이와 조건으로 촬영한다. 평상시, 가림, 비충돌 접근, 가까운 통과, 위험 개입, 관측 불가와 중단 사례를 별도 기록한다. 결과를 보고 촬영 시작을 결정한 자료는 구분한다. |
| 기준 자료를 남긴다 | 독립 시점·접촉계·위치계 등 근거의 ID, 방법, 시계 대응과 드리프트·측정 불확실성, 프레임 누락·외부 처리·미래 의존, 원본과 로그 지문 |
| 판독과 사용을 관리한다 | 두 사람에게 같은 규약·자료를 제공한다. 다른 답과 알고리즘 예측을 가리고 판독한 뒤 불일치와 제외 사유를 기록한다. 시험 정답으로 규칙을 조정하지 않는다. |

사람을 위험에 노출하는 시험은 전제하지 않는다. 측정 수단과 물리적 기준은 연구자가 정한다. 단안 영상에서 물체가 커지거나 가려진 사실만으로 깊이·속도·접촉·위험을 정하지 않는다. 물리적 방향은 보호 대상 기준의 축을 정하고 검증한 뒤 적는다. 화면상 운동 `movement`, 진입 위치 `direction`과 별개다.

## 양식과 순서

```sh
mkdir -p artifacts
d=$(mktemp -d "$PWD/artifacts/reading.XXXXXXXX")
./scripts/vr study template source --out "$d/source.json"
./scripts/vr study template case --out "$d/case.json"
./scripts/vr study template answer --out "$d/proposal.json"
```

사람이 합의한 내용으로 빈 양식을 채운다. 절대 경로·개인정보 대신 내부 자료 ID와 가명을 쓴다.

1. `video info`와 `label show`에서 원본 여부·승인 수정본·사용권을 확인한다. 필요하면 [촬영 시계](CAPTURE.md)를 가져오고 `sync set`으로 주 시점–근거 시점의 공통 관측 장을 대응시킨다. 표시 동기화는 노출 시각을 보증하지 않는다.
2. 각 원본의 `source.json`을 채운다. `recording`은 한 촬영에서 나온 전체·발췌·여러 카메라에 **같은 고유값**을 준다. `camera`는 시점, `first_ordinal`은 첫 장의 해당 촬영·카메라 원래 0 시작 순번이다. 불명은 `null`이다. 편집 후의 순번을 적지 않는다. `background`는 배경 ID 또는 빈 문자열이다. `availability`는 그때 얻을 수 있던 입력 `causal`, 나중 정보에 의존한 `future`, 미확인 `unknown` 중 하나다. `basis`에 그 판단과 구간 출처를 남긴다. 미래 장으로 보간한 자료를 `causal`로 바꾸지 않는다.
3. `case.json`의 `protocol`에는 `name`, `version`, `target`, `scope`, `risk_rule`, `near_rule`, `anchor_rule`, `axes`를 쓴다. 적용하지 않는 규칙에는 그 이유를 쓴다. 같은 이름·판본의 내용은 고정된다. 보호 대상과 주석에 명시한 위험 판정 규칙은 기존 승인 내용과 일치해야 한다. 다른 판단 기준을 쓰려면 새 판본을 만들고 해당 주석을 다시 검수한다.
4. `evidence`의 `kind`는 `video`, `multiview`, `measurement`, `simulation`, `none` 중 하나다. `source`, `method`, `uncertainty`에 근거 ID·측정법·불확실성을 기록한다. `reference`는 복수 시점일 때만 정렬을 저장한 다른 참조용 원본 ID다. 해당 영상도 촬영 정보를 등록한다. 계측은 `--evidence-file`로 원본 파일을 제공한다. `sha256`이 비었으면 채우고 있으면 대조한다. 외부 파일 자체는 별도 보관한다. 여러 로그는 각 파일의 지문을 적은 명세도 보존한다.

```sh
./scripts/vr -p "$P" study source "$V" --data "$d/source.json" --actor operator --apply
./scripts/vr -p "$P" study prepare "$V" --label "$L" --rev "$REV" --data "$d/case.json" --actor operator --apply
./scripts/vr -p "$P" study cases --status pending
```

계측 파일을 사용할 때는 `study prepare`에 `--evidence-file "$LOG"`를 추가한다. `study evidence "$CASE" "$LOG"`로 판독·사용 전에 바이트를 재확인한다. 원장의 지문만으로 외부 파일의 현재 상태를 알 수 없다. `study source`를 개정할 때는 `--previous`에 직전 촬영 정보 기록 ID를 붙인다. 이전 촬영 묶음도 계속 분할 연결에 남는다. 대량 의뢰에는 [검사한 배치](BATCH.md)를 사용한다.

## 독립 판독과 판단 보류

- 사건 외 관측 시간은 별도로 의뢰한다. `--label … --rev …` 대신 `--ordinary --start 20 --stop 80`처럼 **0 시작, 끝 제외** 원본 구간을 지정한다. 활성 주석 또는 기존 의뢰와 겹칠 수 없다. 나중에 사건을 추가하면 이전 일반 구간 판독은 보류된다.
- `CASE`는 `study cases`의 의뢰 ID다. `study suggest "$CASE" --actor agent --data "$d/proposal.json" --apply`는 검토 제안만 추가한다. 사람에게 답을 보여 주기 전에 [독립 판독](READING.md)을 마친다. 판독은 **프로젝트 → 독립 판독과 조정** 또는 **Shift+A**에서만 제출할 수 있다. CLI에는 독립 판정·승인 명령이 없다.
- 접촉 `hit/clear/unknown`과 위험 `danger/safe/unknown`을 따로 쓴다. 기존 Studio 규칙상 비위험은 전 구간 비접촉·무개입을 확인한다. 비접촉 위험이 가능하다. `near/far`나 `physical_direction`은 계측·복수 시점 또는 명시적인 모의 조건이 필요하다. `passage=unknown`은 거리 미확인이다. 불명과 미작업을 비위험으로 세지 않는다.
- `first_seen`은 처음 보인 순번, `contact`는 접촉 후보 장의 반열린 구간이다. `anchor_kind`는 위험 기준의 접촉 `contact`, 경계 `boundary`, 최근접 `closest`, 개입 `intervention`, 그 외 `other` 또는 미상 `unknown`이다. `anchor`는 기준 장 범위이며 접촉 없이도 기록할 수 있다. 같은 실측 시계의 `anchor_ns`가 있으면 정수 [하한, 상한) 범위를 쓴다. PTS에 배수를 곱해 채우지 않는다. 측정 시각과 장 범위가 대응한다는 별도 근거가 필요하다.
- 두 판독의 사유 외 모든 값이 같으면 `agreed`, 하나라도 다르면 `disputed`다. 불일치 때만 세 번째 사람이 사유와 함께 조정해 `adjudicated` 상태를 만들 수 있다. 의뢰자와 기존 주석 참여자는 독립 판독에서 제외한다. `conflict`는 판독 결과가 승인 주석과 다르거나 일반 관측 조건에 맞지 않는 경우다. `stale`은 주석·시계·시점·촬영 정보 등 근거가 달라진 상태다. 의뢰 종료는 `study withdraw "$CASE" --actor operator --reason "근거 변경" --apply`로 남긴다. 필요한 경우 주석을 정정·재승인하고 새 의뢰를 만든다.
- `study cases --details`, `study history --case "$CASE"`는 비공개다. 로컬 식별자 중복과 이력은 검사하지만 본인 신원, 두 사람의 실제 독립성, 외부 계측의 정확성은 감독자가 따로 확인한다. 직접 작성한 Python이나 원장 편집기가 검증 절차를 우회하지 않도록 접근 권한을 관리한다.

## 판본과 실제 사용

기존 DB 형식 3의 작업 표에 추가 전용 조사 기록을 두고 앞 기록 지문과 마지막 지문을 확인한다. [백업](RECOVERY.md)은 최신 이력 전체, 판본 보관본은 고정 시점까지만 포함한다. 조사 이력이나 연속 입력이 있는 보관본은 `visualreflex.local/3`이다. 예전 Studio는 이 확장 내용을 알 수 없으므로 새 기록이 있는 프로젝트를 구버전으로 수정하지 않는다.

[연속 입력](STREAM.md)의 비공개 `truth.json`에 촬영 정보와 현재 판독 상태, 확정 가능한 의뢰의 결정, 별도 일반 관측 구간을 둔다. 다른 분할로 섞이지 않도록 같은 촬영 묶음을 연결한다. 승인 사건용 CSV·COCO에는 조사 원장 전체가 들어가지 않는다. 미승인·판독 보류는 물리적 평가에서 제외하고 원인을 보고한다.

판본을 고정한 이력과 실제 사용은 다르다. 예를 들어 학습을 실제로 마친 뒤 `study use VERSION --split train --purpose training --experiment EXP --actor operator --apply`로 기록한다. `training`, `tuning`, `evaluation`, `inspection`은 각각 학습·조정·평가·열람이다. 그 분할 전체를 사용한 것으로 기록하므로 일부만 쓴 실험에는 별도의 소속 명세가 필요하다. 잘못 사용한 일도 빠짐없이 기록하고 `study history --kind use`로 확인한다. 이 기록은 외부 프로그램의 활동을 감시하지 않는다.
