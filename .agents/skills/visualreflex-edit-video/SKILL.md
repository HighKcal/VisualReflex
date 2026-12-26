---
name: visualreflex-edit-video
description: VisualReflex 실사·모의 영상에서 밝기, 노이즈, 해상도, 배속·경로 완주, 물체 이동과 배경 복원·합성 품질을 조건별로 편집하고 재현하는 실험에 사용한다. 실제 충돌 결론이나 일반 생성 영상 작업에는 사용하지 않는다.
---

# 편집 조건을 대조하고 재현하기

저장소 루트 또는 research-app에서 `./scripts/vr -p "$P" --json` 뒤에 아래 명령을 붙인다. 입력은 `video info ID --verify`로 원본 지문과 출처를 확인한다. 관심 구간은 0 시작, 끝 제외다. 원본을 보존하고 결과 경로를 프로젝트 밖에 둔다. 계획 요청이면 미리보기와 조건 수까지, 실제 생성 요청이면 승인 범위에서 등록·대조까지 진행한다.

여러 편을 추가할 때 기존 자료가 유지돼야 하면 편집 전에 `project verify --out BEFORE.json`으로 기준표와 `manifest_sha256`을 남긴다. 작업 후 `project verify --against BEFORE.json --sha256 HASH --allow-additions`로 기존 영상·라벨 이력의 누락·변경과 추가 건수를 한꺼번에 확인한다. 기준표에는 임시 작업 목록이 없으므로 편집 조건은 별도로 보관한다.

1. 비교할 변수와 고정할 조건을 정한다. 가능한 값은 `./scripts/vr edit options`에서 찾는다. 예를 들어 같은 구간에 `edit plan ID --start A --stop B --brightness=-20,20 --noise 0,6 --seed 7,9 --out QUEUE.json`이면 잡음이 없는 중복 시드는 합쳐진다. 각각 따로 바꿀 때는 `--one-factor --brightness=-18,18 --noise 5 --seed 11`처럼 쓴다. 무잡음 원본이면 시드는 잡음에만 적용돼 3편이 된다. 기본 조건도 생성하려면 `--baseline`을 붙인다. 비교용 시드, 분할과 실험 입력을 기록한다.
2. 물체를 옮길 때는 `review sheet`의 시작·중간·끝과 가림을 직접 확인한다. 전 구간에 보이는 승인 박스라면 `--motion '{"label":"LABEL","revision":3}'`에 **실제** ID와 수정본을 넣는다. 없으면 영상 좌표로 `frame track ID --start A --stop B --box X,Y,W,H --method color --out TRACK.json`을 시도하고 검토한다. 색이 불명확하면 template을 시험한다. 끊기면 중단된 장 전후로 구간을 나누고 박스를 재확인한다. 유사도는 확률이 아니다.
3. `edit plan`에 같은 구간, `--motion TRACK.json --paths front,left,right,miss_left,miss_right --tempos 1/2,1,2`를 조합할 수 있다. 배경 길이를 고정하면 기본 `--tempo-scope object`에서 빠른 물체가 일찍 사라지고 느리면 경로가 잘릴 수 있다. 모든 물체 표본을 살리려면 `--tempo-scope clip --fps 원래 --stride 1`을 쓴다. 이때 배경도 함께 배속되며 `--speed`와 곱해진다. `restore,remove` 대조군으로 재합성·제거 자체의 영향을 본다. 빈 배경 정렬·가림·직접 경로·투영은 [편집 안내](../../../research-app/docs/CLI_EDIT.md)를 따른다. 단일 영상에서 추정한 공간 궤적·접촉 여부를 검증된 정답으로 쓰지 않는다.
4. 계획의 수량·장수·용량·재사용과 `items[].motion_quality`의 `path_complete`, `object_frames`, 가림·반복·누락을 확인한다. `alignment_fallback_frames`는 중복을 뺀 정렬 보류 출력 장수다. `alignment_fallbacks`(복원)와 `object_alignment_fallbacks`(물체 분리)를 모두 본다. 보간이 0장이어도 물체 경계가 달라질 수 있다. `review_ordinals`는 출력 순번이다. `edit preview ID --queue QUEUE.json --item I --at N --out NEW.png`에서 N은 출력 순번이다. `removal_shift`와 `object_shift`의 보류 사유를 구분하고 실제 PNG에서 잔상, 배경 복원, 경계 잘림을 본다. `edit render ID --queue QUEUE.json --apply` 후 생성·재사용·실패·남은 항목을 분리한다. 중단 시 같은 계획의 지문과 원본을 대조하고 재실행한다. `edit reproduce`는 새 사본을 만든다.
5. `review compare ID CHILD1 CHILD2 --mode source --frames I,J --out NEW`로 상대 1~20편을 한 번에 비교한다. 전체 120쌍 이내로 나누고 PNG를 순차로 연다. 빠른 물체는 표본이 끝나기 직전과 직후도 확인한다. 배경과 물체 순번, 시각과 가림을 대조한다. `review verify DIR --sha256 HASH`와 앞서 정한 프로젝트 검사로 재현을 확인하고 조건 지문, 결과 ID, 불확실한 장과 사용 제한을 남긴다. 합성·제거·미래 표본 의존과 추정 시각을 명시한다. 파생 제안은 검수 전이며 원본과 같은 분할에 둔다.

[일괄 실행](../../../research-app/docs/BATCH.md)은 `batch check JOBS --details`에서 누락·입력 지문과 변경 범위를 확인한다. `batch run JOBS --out NEW --confirm TOKEN --apply`에 검사한 `confirmation`을 넣고 `batch verify DIR --sha256 HASH`에 마지막 `latest_sha256`을 쓴다. `valid`, `complete`, `same_inputs`, `same_state`는 각각 다르다. 일부 저장·중단 때는 등록 ID와 `resumable`을 확인한다. 이미 쓴 입력이 바뀌면 새 확인값으로 밀어붙이지 말고 미처리분만 새 목록으로 검사한다.
