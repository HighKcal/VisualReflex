---
name: visualreflex-build-dataset
description: VisualReflex 연구 데이터셋 구성·편향과 적격성, 중복·분할 누수, 판본 차이, 조기 경보용 연속 입력과 오경보 관측 시간, 내보내기·백업·복원 검증에 사용한다. 외부 공개나 모델 학습은 별도 작업이다.
---

# 연구 데이터셋 구성과 검증

저장소 루트 또는 research-app에서 `./scripts/vr -p "$P" --json` 뒤에 명령을 붙인다. P는 프로젝트 폴더다. 조회와 계획은 프로젝트를 변경하지 않는다. 새 파일은 관리 폴더 밖에 둔다. 승인한 선별·판본·반입 작업만 `--apply`로 실행한다.

## 현재 자료와 기존 판본을 구분한다

- `project status`, `release list`로 현재 작업과 기존 판본을 확인한다. “지난 판본과 현재”가 **미고정 작업**이면 `release show OLD`의 changes·issues와 `dataset plan --from-version OLD --out NEW.json`을 대조한다. 비교만 요청받고 새 판본을 만들지 않는다. 두 고정 판본은 `release compare OLD NEW`를 쓴다.
- `dataset distribution --version ID`와 `dataset distribution --plan NEW.json`에서 사건·출처 묶음, 입력 영상, 라벨, 고유 장수의 분모를 구분한다. 분할별 실사·모의·파생 비중과 한 종류에 쏠린 판정, 빈 분할, 표본 부족과 제외 사유를 제시한다. 미작업과 판단 불가는 비위험 음성 예가 아니다.
- 기존 조건을 재사용할 수 없으면 과제와 사용권을 먼저 확인한다. `observation`과 접촉·위험 확정 과제의 모집단은 다르다. 로컬 연구 전용을 포함할 근거가 있을 때만 `--local`을 쓴다. 보류를 통과시키려고 권리·세션·과제·승인을 변경하지 않는다.
- `dataset fitness --version ID --summary` 또는 `dataset fitness --plan NEW.json --out REPORT.json`으로 원장상 출력 가능 여부와 [과제별 조건](../../../research-app/docs/FITNESS.md)을 구분한다. `blocked_by`의 코드를 `findings`와 대조한다. 지정한 `--require early` 등이 미달이면 종료 5의 `error.details`를 확인한다. 별도 계측을 필수로 하는 연구는 `--measurement-only`를 적용하고 근거 파일도 검증한다. `missing_direction`은 방향 원문·규약을 확인한다. `study cases`의 `reference_time_status`가 `mismatch`·`uncertain`·`unverified`이면 판독 일치와 별개로 보류한다. 장별 `issues`가 비어도 기본 응답의 `critical_mismatches`에 접촉·위험 기준의 불일치가 남을 수 있다. `--details`로 해당 사건·일반 구간의 [장별 대조](../../../research-app/docs/FITNESS.md#복수-시점-근거의-시간-보류)를 확인한다. `details.events[].confirmed`가 거짓이면 승인값을 독립 판정으로 쓰지 않는다. 충돌 시 `time_candidates`의 장 구간과 시계·측정 범위를 함께 보고한다. `clock_order`면 `details.segments`와 `details.windows`에서 앞뒤 파일을 대조한다. 입력에서 제외된 자료도 관련될 수 있다. 시각 비교에는 ns 정수를 보존하는 파서를 쓴다. 임의 하한을 정하지 않는다. `study history --kind use`에서 실제 학습·평가 사용 기록까지 확인한다.

## 누수와 반출 전 점검

1. 고정 판본의 분할 누수는 `duplicates list --cross-split ID --scan --pending --details`로 실제 입력 영상끼리 확인한다. 유사 표본이 반출 구간 밖일 수 있다. 참조·제외 자료까지 보려면 `duplicates list --scan --details`를 쓴다. 유사도만으로 묶거나 분리하지 않는다. 같은 사건, 인접 장, 파생 계보, 세션·배경·기존 노출 연결을 `dataset groups PLAN --video ID`에서 추적한다. 외부 판본과 비교하려면 `release footprint OLD --out OLD.vrref`로 미작업과 참조까지 포함한 비공개 표를 얻어 새 계획에 `--reference OLD.vrref`를 지정한다. dataset.json·사건표만 있으면 그 범위를 밝힌다.
2. `dataset check PLAN`과 `dataset selection PLAN --status excluded`를 대조한다. 계획이 보류되면 `plan_blocked`의 `error.details.out`을 확인한다. `split_locked`이면 저장되지 않았으니 `--move`를 빼고 다시 조사한다. `dataset check`의 `error.details.evidence.items`에서 사건표 행, 실제로 같은 파일·스트림인지, 현재·고정·외부 분할과 충돌 범위를 확인한다. 과거 기록만으로 실제 학습·시험 사용을 단정하지 않는다. 지문·근거가 달라지면 원인을 확인해 새 계획을 만든다. 요청된 비율보다 묶음과 과거 분할 보존이 우선이다. 시험용 정답으로 임계값을 튜닝하지 않는다.
3. 고정을 요청받았고 검사에 통과한 경우만 `dataset freeze PLAN --name NAME --apply`로 노출 이력을 남긴다. 사건 구간 출력은 `release check ID`, `release export ID --out NEW`, `release verify ID NEW --audit-frames`로 검증한다. `frame_audit`의 원본 시점 수, PNG 지문 수와 분할 간 중복을 구별한다. 같은 PNG는 검토 후보이며 물체·배경을 포함한 전체 계보 검사는 별도다. 파일 일치와 현재 사용 자격을 따로 보고한다. 실제 소비 시험에는 research-app에서 `./scripts/python scripts/read_samples.py --help`를 확인한다.
4. 조기 경보·오경보는 `dataset plan --task stream --out PLAN.json`으로 허용 원본 전체를 선별한다. 고정 뒤 `stream export ID --out NEW`와 `stream verify ID NEW --sha256 PIN`에 생성 응답의 `manifest_sha256`을 쓴다. [연속 판독기](../../../research-app/docs/STREAM.md)에는 입력만 순서대로 주고, 별도 정답과 파일명·미래 프레임을 알고리즘에 노출하지 않는다. 미표시 시간을 비위험 분모에 합치지 않는다.
5. 판본 복원은 로컬 보관본을 `./scripts/vr --json -p NEW release restore FOLDER --apply`로 **새** 프로젝트에 가져온 뒤 `project verify`와 판본별 대조까지 수행한다. 보관본에는 비공개·미승인·참조 자료도 있다. 연구용 사건표·COCO 반입은 검수 전 초안을 만들며 기존 분할 연결에 영향을 줄 수 있다.

편집 대기열까지 포함하는 전체 백업과 중단 복구는 [복구 절차](../../../research-app/docs/RECOVERY.md)를 따른다. 원본에서 `project verify --out BASE.json`을 남겨 복원 후 [같은 기준표와 지문으로 비교](../../../research-app/docs/CLI.md#작업-전후-원본라벨-대조)한다. 복합 작업, 계획 이동, 충돌 복구는 [판본 안내](../../../research-app/docs/CLI_DATASET.md)와 [CLI 안내](../../../research-app/docs/CLI.md)를 필요할 때만 읽는다. 판본 ID와 지문, 정책·시드, 누수 검사의 범위, 실제 산출물과 보류 항목을 보고한다.
